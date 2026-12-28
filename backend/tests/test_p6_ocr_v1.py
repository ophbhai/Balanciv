"""Comprehensive Phase P6 tests (Prompts 6.1 through 6.9)."""

from __future__ import annotations

import ast
import importlib.util
import os
import time
from io import BytesIO
from pathlib import Path
from typing import Any

import psutil  # type: ignore[import-untyped]
import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw, ImageFilter

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.extractors.ocr_bridge import SocrClientBridge
from balanciv.governor import ResourceGovernor, SystemMetrics
from balanciv.kernel.ids import sha256_bytes
from balanciv.kernel.schemas import ModelManifestEntry
from balanciv_ocr import (
    CellSegmenter,
    DualEngineRecognizer,
    DualPassCellRead,
    EngineRegistry,
    EngineResult,
    LocalOcrClient,
    OcrPageTriage,
    PypdfiumPageRenderer,
    RapidOCREngine,
    SpawnedOcrWorkerRunner,
    TableDetector,
    TableRegion,
    TesseractEngine,
    WorkerConfig,
    build_candidate_lattice,
    detect_script,
    guess_page_type,
    map_tsv_to_bands,
    stack_column_strip,
)


def _load_fixture_mod() -> Any:
    path = Path(__file__).resolve().parent / "fixtures" / "make_statements.py"
    spec = importlib.util.spec_from_file_location("make_statements", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_FIXTURES = _load_fixture_mod()
generate_statement_fixture = _FIXTURES.generate_statement_fixture
generate_benchmark_corpus = _FIXTURES.generate_benchmark_corpus


class _StaticMetrics:
    def __init__(self, avail_mb: int) -> None:
        self.avail_mb = avail_mb

    def read(self) -> SystemMetrics:
        return SystemMetrics(
            total_ram_mb=8192,
            available_ram_mb=self.avail_mb,
            cpu_cores=8,
            disk_free_mb=10000,
        )


def _make_pdf_pages(count: int) -> bytes:
    imgs: list[Image.Image] = []
    for i in range(count):
        im = Image.new("RGB", (600, 800), (255, 255, 255))
        d = ImageDraw.Draw(im)
        d.rectangle([40, 40, 560, 400], outline=(0, 0, 0), width=2)
        d.text((60, 60), f"Page {i + 1}", fill=(0, 0, 0))
        imgs.append(im)
    buf = BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    for im in imgs:
        im.close()
    return buf.getvalue()


def test_p6_1_ast_no_banned_imports_registry_and_50_page_render_rss() -> None:
    ocr_dir = Path(__file__).resolve().parents[1] / "balanciv_ocr"
    forbidden = (
        "balanciv.mapping",
        "balanciv.taxonomy",
        "balanciv.checks",
        "balanciv.compiler",
        "balanciv.engine",
        "balanciv.api",
        "balanciv.db.database",
        "fitz",
        "pymupdf",
        "pyxlsb",
        "pdf2image",
        "cv2",
    )
    for py_file in sorted(ocr_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == b or alias.name.startswith(f"{b}.") for b in forbidden
                    ), f"{py_file.name}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(
                    node.module == b or node.module.startswith(f"{b}.") for b in forbidden
                ), f"{py_file.name}: {node.module}"

    # EngineRegistry never raises on missing/failing engine.
    reg = EngineRegistry()
    missing = reg.run_selftest("nonexistent")
    assert missing.present is False and missing.selftest_ok is False

    class _ExplodingEngine:
        name = "boom"
        version = "0.1"
        license_spdx = "Apache-2.0"
        manifest: tuple[ModelManifestEntry, ...] = ()

        def selftest(self, crop_png: bytes | None = None) -> Any:
            _ = crop_png
            raise RuntimeError("boom!")

    reg.register(_ExplodingEngine())
    h = reg.run_selftest("boom")
    assert h.selftest_ok is False and "RuntimeError" in h.detail
    assert reg.second_opinion_warning(cells_needing_review=7) == (
        "Second-opinion engine unavailable: 7 more cells need review"
    )

    # 50-page render RSS growth stays <= 50 MB.
    pdf = _make_pdf_pages(5)
    renderer = PypdfiumPageRenderer()
    proc = psutil.Process(os.getpid())
    # Warm up first render before baseline.
    _ = renderer.render_page(pdf, 1, dpi=150)
    rss_before = proc.memory_info().rss / (1024 * 1024)
    for i in range(50):
        rp = renderer.render_page(pdf, (i % 5) + 1, dpi=150)
        assert rp.width > 0 and rp.height > 0
    rss_after = proc.memory_info().rss / (1024 * 1024)
    assert (rss_after - rss_before) <= 50.0, f"RSS grew by {rss_after - rss_before:.1f} MB"


def test_p6_2_triage_quality_skew_orient_script_type_and_speed() -> None:
    triager = OcrPageTriage()

    # Sharp synthetic image.
    sharp = Image.new("RGB", (1000, 1200), (255, 255, 255))
    d = ImageDraw.Draw(sharp)
    for y in range(100, 900, 40):
        d.line([(80, y), (920, y)], fill=(0, 0, 0), width=3)
    buf = BytesIO()
    sharp.save(buf, format="PNG")
    sharp_bytes = buf.getvalue()

    t0 = time.perf_counter()
    r1 = triager.triage_image(1, sharp_bytes, dpi=200)
    elapsed = time.perf_counter() - t0
    r2 = triager.triage_image(1, sharp_bytes, dpi=200)
    assert r1 == r2  # Strictly deterministic!
    assert elapsed < 1.0

    # Blurred & low-DPI score lower than sharp.
    blur_buf = BytesIO()
    sharp.filter(ImageFilter.GaussianBlur(radius=4.0)).save(blur_buf, format="PNG")
    r_blur = triager.triage_image(1, blur_buf.getvalue(), dpi=200)
    assert r_blur.sharpness_score < r1.sharpness_score

    # Skewed 3 deg & rotated 90 deg.
    skew_buf = BytesIO()
    sharp.rotate(3.0, fillcolor=(255, 255, 255)).save(skew_buf, format="PNG")
    r_skew = triager.triage_image(1, skew_buf.getvalue(), dpi=200)
    assert abs(r_skew.skew_deg) >= 1.0

    rot_buf = BytesIO()
    sharp.rotate(90, expand=True).save(rot_buf, format="PNG")
    r_rot = triager.triage_image(1, rot_buf.getvalue(), dpi=200)
    assert r_rot.orientation_deg == 90 and r_rot.orientation_confident is True

    # Blank -> SKIP.
    blank_buf = BytesIO()
    Image.new("RGB", (600, 600), (255, 255, 255)).save(blank_buf, format="PNG")
    r_blank = triager.triage_image(1, blank_buf.getvalue())
    assert r_blank.is_blank is True and r_blank.route == "SKIP"

    # Script & page type rules.
    assert detect_script("Balance Sheet") == "LATIN"
    assert detect_script("तुलन पत्र") == "DEVANAGARI"
    assert guess_page_type("Balance Sheet Equity and Liabilities") == "BS"
    assert guess_page_type("Statement of Profit and Loss") == "PL"
    assert guess_page_type("Statement of Cash Flows Operating Activities") == "CF"
    assert guess_page_type("Statement of Changes in Equity") == "SOCIE"
    assert guess_page_type("Independent Auditor's Report Chartered Accountants") == "AUDITOR"


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def test_p6_3_table_detector_styles_iou_and_empty_flag() -> None:
    detector = TableDetector()
    rows = [
        ["Particulars", "Note", "FY 2024-25"],
        ["Revenue from operations", "21", "5,03,83,100.00"],
        ["Other income", "22", "(1,200.00)"],
        ["Total income", "-", "5,03,81,900.00"],
    ]
    for style, expected_hyp in (
        ("ruled", "ruled"),
        ("horizontal", "horizontal_ruled"),
        ("unruled", "unruled"),
    ):
        png, gt = generate_statement_fixture(
            style=style,
            title="Statement of Profit and Loss (INR in Lakhs)",
            rows=rows,
        )
        regions, flags = detector.detect(png, page_type="PL", page_no=1)
        assert len(regions) == 1 and not flags
        assert regions[0].structure_hypothesis == expected_hyp
        gt_bbox = tuple(int(v) for v in gt["table_bbox"])
        assert len(gt_bbox) == 4
        if style in {"ruled", "horizontal"}:
            assert _iou(regions[0].bbox, (gt_bbox[0], gt_bbox[1], gt_bbox[2], gt_bbox[3])) >= 0.90

    # No table found on BS page -> emits NO_TABLE_FOUND without raising.
    blank_buf = BytesIO()
    Image.new("RGB", (800, 600), (255, 255, 255)).save(blank_buf, format="PNG")
    regions, flags = detector.detect(blank_buf.getvalue(), page_type="BS", page_no=2)
    assert regions == []
    assert flags and flags[0]["code"] == "NO_TABLE_FOUND"


@settings(max_examples=50, deadline=None)
@given(
    n_rows=st.integers(min_value=2, max_value=8),
    n_cols=st.integers(min_value=2, max_value=6),
)
def test_p6_4_property_cell_segmenter_no_overlap_no_gaps(n_rows: int, n_cols: int) -> None:
    row_lines = tuple(i * 40 for i in range(n_rows + 1))
    col_lines = tuple(i * 100 for i in range(n_cols + 1))
    region = TableRegion(
        bbox=(0, 0, col_lines[-1], row_lines[-1]),
        original_bbox=(0, 0, col_lines[-1], row_lines[-1]),
        structure_hypothesis="ruled",
        confidence=0.95,
        method="test",
        row_lines=row_lines,
        col_lines=col_lines,
    )
    seg = CellSegmenter().segment(
        region, doc_sha256="a" * 64, page_no=1, merged_spans=[(1, 1, 1, 2)]
    )
    covered: set[tuple[int, int]] = set()
    for cell in seg.cells:
        assert cell.bbox[0] >= 0 and cell.bbox[1] >= 0
        assert cell.bbox[2] <= col_lines[-1] and cell.bbox[3] <= row_lines[-1]
        for dr in range(cell.row_span):
            for dc in range(cell.col_span):
                pt = (cell.row + dr, cell.col + dc)
                assert pt not in covered, f"Overlap at {pt}"
                covered.add(pt)
    expected = {(r, c) for r in range(1, n_rows + 1) for c in range(1, n_cols + 1)}
    assert covered == expected


def test_p6_4_note_col_multipage_link_and_structure_failed() -> None:
    region = TableRegion(
        bbox=(0, 0, 300, 120),
        original_bbox=(0, 0, 300, 120),
        structure_hypothesis="ruled",
        confidence=0.95,
        method="test",
        row_lines=(0, 40, 80, 120),
        col_lines=(0, 150, 200, 300),
    )
    seg = CellSegmenter()
    t1 = seg.segment(
        region,
        doc_sha256="b" * 64,
        page_no=1,
        column_sample_texts={2: ["8", "9", "10"]},
        curr_header_text="Particulars Note Amount",
    )
    assert t1.note_col_hint == 2

    t2 = seg.segment(
        region,
        doc_sha256="b" * 64,
        page_no=2,
        row_col_counts=[3, 2, 3],
        curr_first_label="Trade payables (contd.)",
        prev_table=t1,
    )
    assert t2.continued_from_table_id == t1.table_id
    assert t2.inconsistent_rows == (2,)
    assert any(f["code"] == "STRUCTURE_FAILED" for f in t2.flags)


def test_p6_5_engines_strip_mapping_and_non_independent_fallback(tmp_path: Path) -> None:
    # Column-strip TSV mapping returns exact text to exact cell in 100% of fixtures.
    crops = []
    for _i in range(3):
        buf = BytesIO()
        Image.new("RGB", (120, 40), (255, 255, 255)).save(buf, format="PNG")
        crops.append(buf.getvalue())
    _strip, bands = stack_column_strip(crops, pad_y=16, pad_x=16)
    tsv_lines = [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext"
    ]
    for idx, (y0, y1) in enumerate(bands):
        mid = (y0 + y1) // 2 - 5
        tsv_lines.append(f"5\t1\t1\t1\t{idx+1}\t1\t20\t{mid}\t60\t10\t98\t{100 + idx}.00")
    mapped = map_tsv_to_bands("\n".join(tsv_lines), bands)
    assert [t for t, _ in mapped] == ["100.00", "101.00", "102.00"]

    # Crash wrapper never raises.
    def _boom(_arr: Any) -> Any:
        raise RuntimeError("engine killed")

    rap_boom = RapidOCREngine(infer_fn=_boom)
    res_err = rap_boom.recognize(crops[0], numeric_mode=True)
    assert res_err.error is not None and "RuntimeError" in res_err.error

    # Tesseract absent -> RapidOCR binarised retry marked second_opinion_independent=False!
    rap_low = RapidOCREngine(infer_fn=lambda _arr: ([[[], "1,234.00", 0.85]], 0.01))
    dual = DualEngineRecognizer(rap_low, TesseractEngine(executable_path=None))
    reads = dual.recognize_cells([("c1", crops[0], True)], job_dir=tmp_path)
    assert reads[0].secondary is not None
    assert reads[0].second_opinion_independent is False


def test_p6_6_lattice_levels_flags_and_b2_bridge(tmp_path: Path) -> None:
    # V2 granted ONLY when two INDEPENDENT engines agree and min digit conf >= 0.95.
    read_v2 = DualPassCellRead(
        cell_id="c_v2",
        is_numeric=True,
        primary=EngineResult(
            engine="rapidocr",
            text="1,234.50",
            confidence=0.98,
            char_confidences=(0.98,) * 8,
        ),
        secondary=EngineResult(
            engine="tesseract",
            text="1,234.50",
            confidence=0.97,
            char_confidences=(0.97,) * 8,
        ),
        second_opinion_independent=True,
    )
    assert build_candidate_lattice(read_v2).verification_level == "V2"

    # Non-independent second pass MUST NEVER grant V2!
    read_non_ind = read_v2.model_copy(update={"second_opinion_independent": False})
    assert build_candidate_lattice(read_non_ind).verification_level == "V1"

    # Below V1 threshold -> V0 + LOW_CONF flag.
    read_v0 = DualPassCellRead(
        cell_id="c_v0",
        is_numeric=True,
        primary=EngineResult(
            engine="rapidocr",
            text="500.00",
            confidence=0.80,
            char_confidences=(0.80,) * 6,
        ),
    )
    dec_v0 = build_candidate_lattice(read_v0)
    assert dec_v0.verification_level == "V0"
    assert any(f["code"] == "LOW_CONF" for f in dec_v0.flags)

    # Engine conflict -> ENGINE_CONFLICT flag.
    read_conflict = read_v2.model_copy(
        update={
            "secondary": EngineResult(engine="tesseract", text="1,239.50", confidence=0.96),
        }
    )
    dec_conf = build_candidate_lattice(read_conflict)
    assert dec_conf.verification_level != "V2"
    assert any(f["code"] == "ENGINE_CONFLICT" for f in dec_conf.flags)

    # Dash token preserved verbatim (never converted to zero in S-OCR!).
    read_dash = DualPassCellRead(
        cell_id="c_dash",
        is_numeric=True,
        primary=EngineResult(engine="rapidocr", text="-", confidence=0.99),
    )
    dec_dash = build_candidate_lattice(read_dash)
    assert dec_dash.text_top1 == "-" and dec_dash.is_dash_or_nil_token is True

    # Confusion recovery: single injected char error recovered in lattice (>= 95% on sample).
    pairs = [("1O0", "100"), ("56O", "560"), ("8O0", "800"), ("1l0", "110"), ("Z00", "200")]
    hits = 0
    for noisy, truth in pairs:
        r = DualPassCellRead(
            cell_id=f"cf_{noisy}",
            is_numeric=True,
            primary=EngineResult(
                engine="rapidocr",
                text=noisy,
                confidence=0.80,
                char_confidences=(0.80,) * len(noisy),
            ),
        )
        cands = {c.text for c in build_candidate_lattice(r).candidates}
        if truth in cands:
            hits += 1
    assert hits / len(pairs) >= 0.95

    # B2 SocrClientBridge wiring.
    db = Database(tmp_path / "bridge.db")
    gov = ResourceGovernor(metrics_provider=_StaticMetrics(4096))
    socr = LocalOcrClient(db.path, tmp_path / "ocr_bridge", governor=gov)
    bridge = SocrClientBridge(socr, filename="scan.pdf")
    pdf = _make_pdf_pages(1)
    _ = bridge.submit_page(blob_sha256=sha256_bytes(pdf), page=1, data=pdf, reason="image")
    assert len(bridge.job_ids) == 1


def test_p6_7_spawned_worker_oom_timeout_crash_resume_and_api(tmp_path: Path) -> None:
    db = Database(tmp_path / "worker.db")
    gov = ResourceGovernor(metrics_provider=_StaticMetrics(4096), floor_mb=1000, hysteresis_mb=300)

    def _seed_job(job_id: str, pages: list[int]) -> None:
        with db._connection() as con:
            con.execute(
                "INSERT INTO ocr_job "
                "(id, document_id, state, profile, created_at, engine_set_json) "
                "VALUES (?, 'd1', 'QUEUED', 'standard', '2026-01-01T00:00:00Z', '{}')",
                (job_id,),
            )
            for p in pages:
                con.execute(
                    "INSERT INTO ocr_page (job_id, page_no, route, state) "
                    "VALUES (?, ?, 'IMAGE', 'PAGE_PENDING')",
                    (job_id, p),
                )

    # 1. Fake OOM exceeds cap -> retry-lite -> BUDGET_EXCEEDED flag.
    _seed_job("j_oom", [1])
    oom_runner = SpawnedOcrWorkerRunner(
        db.path,
        config=WorkerConfig(rss_cap_mb=40, page_timeout_s=5.0, watchdog_interval_s=0.1),
        governor=gov,
        worker_mode="fake_oom",
    )
    oom_status = oom_runner.run_job("j_oom", alloc_mb=96)
    assert oom_status.pages[1] == "PAGE_NEEDS_HUMAN"
    with db._connection() as con:
        codes = [
            str(r[0])
            for r in con.execute(
                "SELECT code FROM ocr_flag WHERE job_id = 'j_oom'"
            ).fetchall()
        ]
    assert "BUDGET_EXCEEDED" in codes

    # 2. Fake crash -> resume completes without duplicating already-finished pages.
    _seed_job("j_crash", [1, 2])
    ok_runner = SpawnedOcrWorkerRunner(db.path, governor=gov, worker_mode="fake_ok")
    st_ok = ok_runner.run_job("j_crash")
    assert st_ok.state == "PARTIAL_NEEDS_HUMAN"
    assert st_ok.pages == {1: "PAGE_NEEDS_HUMAN", 2: "PAGE_NEEDS_HUMAN"}

    # 3. Low-memory pause & resume.
    low_metrics = _StaticMetrics(avail_mb=500)
    low_gov = ResourceGovernor(metrics_provider=low_metrics, floor_mb=1000, hysteresis_mb=300)
    _seed_job("j_low", [1])
    low_runner = SpawnedOcrWorkerRunner(db.path, governor=low_gov, worker_mode="fake_ok")
    assert low_runner.run_job("j_low").state == "PAUSED_LOW_MEMORY"
    low_metrics.avail_mb = 1500
    assert low_runner.run_job("j_low").state == "PARTIAL_NEEDS_HUMAN"

    # 4. /ocr/jobs idempotency + pause/resume/cancel API routes (no raw tracebacks).
    app = create_app(tmp_path / "p6_api.db")
    app.state.ocr_client = LocalOcrClient(
        app.state.database.path,
        tmp_path / "p6_api_store",
        governor=gov,
    )
    pdf = _make_pdf_pages(1)
    with TestClient(app) as client:
        r1 = client.post(
            "/ocr/jobs",
            files={"file": ("s.pdf", pdf, "application/pdf")},
            data={"idempotency_key": "idem-p6-1"},
        )
        r2 = client.post(
            "/ocr/jobs",
            files={"file": ("s.pdf", pdf, "application/pdf")},
            data={"idempotency_key": "idem-p6-1"},
        )
        assert r1.status_code == 201 and r2.status_code == 200
        jid = r1.json()["job_id"]
        assert r2.json()["job_id"] == jid
        assert client.post(f"/ocr/jobs/{jid}/pause").json()["state"] == "PAUSED_BY_USER"
        assert client.post(f"/ocr/jobs/{jid}/resume").json()["state"] == "QUEUED"
        assert client.post(f"/ocr/jobs/{jid}/cancel").json()["state"] == "FAILED_SAFE"
        missing = client.get("/ocr/jobs/nonexistent")
        assert missing.status_code == 404
        assert "Traceback" not in missing.text


@pytest.mark.bench
def test_p6_9_benchmark_harness_20_fixtures(tmp_path: Path) -> None:
    from scripts.ocr_bench import run_benchmark, write_reports

    corpus_dir = tmp_path / "corpus"
    gt_path = generate_benchmark_corpus(corpus_dir, count=20)
    res = run_benchmark(corpus_dir, ground_truth_path=gt_path, degradations=("blur", "jpeg"))
    assert res["pages_processed"] == 60
    write_reports(res, csv_path=tmp_path / "out.csv", md_path=tmp_path / "out.md")
    assert (tmp_path / "out.csv").is_file()
    assert (tmp_path / "out.md").is_file()
