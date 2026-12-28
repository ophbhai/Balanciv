"""Phase P5 tests: OCR v0 (O0-O2, O8, O9, O10), AST isolation, DB v5 & API routes."""

from __future__ import annotations

import ast
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw  # type: ignore[import-untyped]

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.db.audit import verify_chain
from balanciv.governor import ResourceGovernor, SystemMetrics
from balanciv.kernel.ids import sha256_bytes
from balanciv_ocr import (
    OCR_FLAG_CODES,
    LocalOcrClient,
    OcrCache,
    OcrRequest,
    PypdfiumPageRenderer,
    bulk_accept_cells,
    confirm_manual_entry,
    evaluate_constraints_live,
    prepare_page_image,
    save_manual_table,
    triage_page_image,
)

_OCR_DIR = Path(__file__).resolve().parents[1] / "balanciv_ocr"
_FORBIDDEN_IMPORTS = (
    "balanciv.mapping",
    "balanciv.taxonomy",
    "balanciv.checks",
    "balanciv.compiler",
    "balanciv.engine",
    "balanciv.api",
    "balanciv.db.database",
    "fitz",
    "pymupdf",
    "pdf2image",
    "cv2",
)


class _MutableMetrics:
    def __init__(self, avail_mb: int) -> None:
        self.avail_mb = avail_mb

    def read(self) -> SystemMetrics:
        return SystemMetrics(
            total_ram_mb=8192,
            available_ram_mb=self.avail_mb,
            cpu_cores=8,
            disk_free_mb=10000,
        )


def _make_scanned_pdf_bytes(*, pages: int = 1) -> bytes:
    """Create a deterministic image-only PDF (zero text layer)."""
    images: list[Image.Image] = []
    for i in range(pages):
        img = Image.new("RGB", (600, 800), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([40, 80, 560, 420], outline=(0, 0, 0), width=3)
        for y in range(140, 400, 60):
            draw.line([40, y, 560, y], fill=(0, 0, 0), width=2)
        draw.text((60, 100), f"Scanned Statement Page {i + 1}", fill=(0, 0, 0))
        images.append(img)
    buf = BytesIO()
    images[0].save(buf, format="PDF", save_all=True, append_images=images[1:])
    for img in images:
        img.close()
    return buf.getvalue()


def _make_png_bytes(width: int, height: int, *, draw_box: bool = True) -> bytes:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    if draw_box:
        draw = ImageDraw.Draw(img)
        draw.rectangle([40, 40, width - 40, height - 40], outline=(0, 0, 0), width=4)
        draw.rectangle([80, 80, 200, 120], fill=(220, 40, 40))  # coloured stamp test
    buf = BytesIO()
    img.save(buf, format="PNG")
    img.close()
    return buf.getvalue()


def test_p5_balanciv_ocr_extended_ast_isolation() -> None:
    assert len(OCR_FLAG_CODES) == 15
    py_files = sorted(_OCR_DIR.glob("*.py"))
    assert len(py_files) >= 8
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in _FORBIDDEN_IMPORTS:
                        assert not (alias.name == bad or alias.name.startswith(f"{bad}.")), (
                            f"{py_file.name} imports forbidden {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for bad in _FORBIDDEN_IMPORTS:
                    assert not (node.module == bad or node.module.startswith(f"{bad}.")), (
                        f"{py_file.name} imports forbidden {node.module}"
                    )


def test_p5_db_v5_migration_and_renderer_prep_triage_cache(tmp_path: Path) -> None:
    db = Database(tmp_path / "p5.db")
    with db._connection() as con:
        mig = con.execute("SELECT name FROM schema_migrations WHERE version = 5").fetchone()
        assert mig is not None and str(mig["name"]) == "p5_ocr_v0"
        tables = {
            str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        expected = {
            "ocr_job",
            "ocr_page",
            "ocr_table",
            "ocr_cell",
            "ocr_constraint",
            "ocr_flag",
            "manual_entry",
            "ocr_cache",
        }
        assert expected <= tables

    renderer = PypdfiumPageRenderer(max_dimension=1024)
    pdf = _make_scanned_pdf_bytes(pages=2)
    assert renderer.page_count(pdf) == 2
    rendered = renderer.render_page(pdf, 1, dpi=200)
    assert rendered.width <= 1024 and rendered.height <= 1024
    assert rendered.downscaled is True

    # Prepare + TransformMap coordinate round-trip.
    sample_png = _make_png_bytes(600, 500, draw_box=True)
    prep_bytes, img_sha, xform = prepare_page_image(sample_png, suppress_watermarks=True)
    assert len(img_sha) == 64 and prep_bytes
    assert xform.watermark_suppressed is True
    orig_bbox = (100, 120, 260, 180)
    assert xform.to_original_bbox(xform.to_prepared_bbox(orig_bbox)) == orig_bbox

    # Triage blank vs valid scan.
    blank_png = _make_png_bytes(600, 600, draw_box=False)
    assert triage_page_image(1, blank_png).is_blank is True
    assert triage_page_image(1, blank_png).quality_too_low is True
    assert triage_page_image(1, sample_png).is_blank is False

    # O10 Cache hit & tampered-checksum rejection.
    cache = OcrCache(tmp_path / "ocr_cache")
    with db._connection() as con:
        cache.put(con, "k_test", b"cached-payload")
        assert cache.get(con, "k_test") == b"cached-payload"
        # Tamper file on disk -> cache poisoning guard must invalidate and return None.
        rel = str(
            con.execute("SELECT payload_blob_ref FROM ocr_cache WHERE key='k_test'").fetchone()[0]
        )
        (tmp_path / "ocr_cache" / rel).write_bytes(b"corrupted!")
        assert cache.get(con, "k_test") is None
        assert con.execute("SELECT 1 FROM ocr_cache WHERE key='k_test'").fetchone() is None


def test_p5_governor_low_memory_pause_and_resume(tmp_path: Path) -> None:
    db = Database(tmp_path / "pause.db")
    metrics = _MutableMetrics(avail_mb=512)  # Below floor 1024 MB
    gov = ResourceGovernor(metrics_provider=metrics, floor_mb=1024, hysteresis_mb=256)
    client = LocalOcrClient(db.path, tmp_path / "ocr_store", governor=gov)
    pdf = _make_scanned_pdf_bytes(pages=1)

    req = OcrRequest(document_id="doc-low", filename="scan.pdf", blob_sha256=sha256_bytes(pdf))
    paused = client.submit(req, pdf)
    assert paused.state == "PAUSED_LOW_MEMORY"
    assert paused.pages[1] == "PAGE_PENDING"

    # Recover RAM above floor + hysteresis -> resumes and completes page prep.
    metrics.avail_mb = 2048
    resumed = client.resume(paused.job_id, pdf)
    assert resumed.state == "PARTIAL_NEEDS_HUMAN"
    assert resumed.pages[1] == "PAGE_NEEDS_HUMAN"


def test_p5_e2e_manual_completion_maker_checker_and_bulk_guard(tmp_path: Path) -> None:
    db = Database(tmp_path / "e2e.db")
    gov = ResourceGovernor(metrics_provider=_MutableMetrics(avail_mb=4096))
    client = LocalOcrClient(db.path, tmp_path / "ocr_e2e", governor=gov)
    pdf = _make_scanned_pdf_bytes(pages=1)

    req = OcrRequest(document_id="doc-e2e", filename="scanned.pdf", blob_sha256=sha256_bytes(pdf))
    status = client.submit(req, pdf)
    assert status.state == "PARTIAL_NEEDS_HUMAN"
    assert status.pages[1] == "PAGE_NEEDS_HUMAN"
    assert status.open_flag_count >= 1

    # Save manual table with deliberate SUBTOTAL_MISMATCH (100000 + 50000 != 200000).
    constraints = [
        {
            "id": "k_tot",
            "kind": "SUM",
            "lhs": [{"cell_id": "r1c2", "coeff": 1}, {"cell_id": "r2c2", "coeff": 1}],
            "rhs": [{"cell_id": "r3c2", "coeff": 1}],
            "tolerance": 0,
        }
    ]
    with db._connection() as con:
        saved = save_manual_table(
            con,
            job_id=status.job_id,
            page_no=1,
            rows=[
                ["Revenue", "1,00,000.00"],
                ["Other income", "50,000.00"],
                ["Total income", "2,00,000.00"],  # Wrong!
            ],
            constraints=constraints,
            user="maker_alice",
            materiality_minor=150_000_00,  # Rs 1,50,000 -> r3c2 (2,00,000) is material!
        )
        assert saved["page_state"] == "PAGE_NEEDS_HUMAN"
        assert saved["constraints"][0]["satisfied"] is False
        assert saved["constraints"][0]["delta_minor"] == -50_000_00
        assert len(saved["material_entry_ids"]) == 1

        # Live delta preview fixes the mismatch before committing.
        table_id = str(saved["table_id"])
        preview = evaluate_constraints_live(con, table_id, overrides={"r3c2": "1,50,000.00"})
        assert preview[0]["satisfied"] is True and preview[0]["delta_minor"] == 0

        # Maker-checker: same user blocked unless blind retype matches!
        entry_id = str(saved["material_entry_ids"][0])
        with pytest.raises(PermissionError):
            confirm_manual_entry(con, entry_id=entry_id, confirmer="maker_alice")
        with pytest.raises(ValueError):
            confirm_manual_entry(
                con,
                entry_id=entry_id,
                confirmer="maker_alice",
                retyped_value="999",
                single_user_blind_retype=True,
            )
        confirm_manual_entry(con, entry_id=entry_id, confirmer="checker_bob")

        # Update cell r3c2 to 1,50,000.00 via apply_manual on the SUBTOTAL_MISMATCH flag.
        sub_flag = con.execute(
            "SELECT id FROM ocr_flag WHERE job_id = ? AND code = 'SUBTOTAL_MISMATCH'",
            (status.job_id,),
        ).fetchone()
        assert sub_flag is not None
        con.execute(
            "UPDATE ocr_flag SET detail_json = ? WHERE id = ?",
            (f'{{"table_id":"{table_id}","cell_id":"r3c2"}}', str(sub_flag[0])),
        )

    applied = client.apply_manual(
        str(sub_flag[0]),
        "1,50,000.00",
        user="maker_alice",
        materiality_minor=200_000_00,
    )
    assert applied["constraints"][0]["satisfied"] is True
    final_status = client.status(status.job_id)
    assert final_status.pages[1] == "PAGE_RESOLVED"
    assert final_status.state == "COMPLETE"

    # O9 packages valid TableBlock with parser_name='balanciv_ocr'.
    result = client.result(status.job_id)
    assert result.state == "COMPLETE"
    assert len(result.tables) == 1
    assert result.tables[0].parser_name == "balanciv_ocr"
    assert result.report.m_count == 6

    # Bulk-accept guard: V2 allowed with reason; V0/V1 rejected!
    with db._connection() as con:
        con.execute(
            "INSERT INTO ocr_cell "
            "(table_id, cell_id, row, col, candidates_json, verification_level) "
            "VALUES (?, 'v2_c', 9, 1, '[]', 'V2'), (?, 'v1_c', 9, 2, '[]', 'V1'), "
            "(?, 'v0_c', 9, 3, '[]', 'V0')",
            (table_id, table_id, table_id),
        )
        assert (
            bulk_accept_cells(
                con, table_id=table_id, cell_ids=["v2_c"], user="alice", reason="verified match"
            )["accepted_count"]
            == 1
        )
        with pytest.raises(ValueError, match="only V2"):
            bulk_accept_cells(
                con, table_id=table_id, cell_ids=["v1_c"], user="alice", reason="try v1"
            )
        with pytest.raises(ValueError, match="only V2"):
            bulk_accept_cells(
                con, table_id=table_id, cell_ids=["v0_c"], user="alice", reason="try v0"
            )
        assert verify_chain(con) is None


def test_p5_ocr_api_endpoints_smoke(tmp_path: Path) -> None:
    app = create_app(tmp_path / "ocr_api_p5.db")
    gov = ResourceGovernor(metrics_provider=_MutableMetrics(avail_mb=4096))
    app.state.ocr_client = LocalOcrClient(
        app.state.database.path,
        tmp_path / "ocr_api_store",
        governor=gov,
    )
    pdf = _make_scanned_pdf_bytes(pages=1)

    with TestClient(app) as client:
        create_resp = client.post(
            "/api/ocr/jobs",
            files={"file": ("scan.pdf", pdf, "application/pdf")},
            data={"document_id": "doc-api-1", "dpi": "150"},
        )
        assert create_resp.status_code == 201
        job_id = create_resp.json()["job_id"]

        st_resp = client.get(f"/api/ocr/jobs/{job_id}")
        assert st_resp.status_code == 200
        assert st_resp.json()["report"]["total_pages"] == 1

        img_resp = client.get(f"/api/ocr/jobs/{job_id}/pages/1/image")
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"] == "image/png"

        wb_resp = client.get(f"/api/ocr/jobs/{job_id}/workbench")
        assert wb_resp.status_code == 200
        assert wb_resp.json()["flags"]

        mt_resp = client.post(
            f"/api/ocr/jobs/{job_id}/pages/1/manual-table",
            json={
                "rows": [["Revenue", "100.00"], ["Total", "100.00"]],
                "constraints": [
                    {
                        "id": "k1",
                        "kind": "SUM",
                        "lhs": [{"cell_id": "r1c2", "coeff": 1}],
                        "rhs": [{"cell_id": "r2c2", "coeff": 1}],
                        "tolerance": 0,
                    }
                ],
                "user": "alice",
            },
        )
        assert mt_resp.status_code == 200
        table_id = mt_resp.json()["table_id"]
        assert mt_resp.json()["job_state"] == "COMPLETE"

        ld_resp = client.post(
            f"/api/ocr/tables/{table_id}/live-delta",
            json={"overrides": {"r2c2": "120.00"}},
        )
        assert ld_resp.status_code == 200
        assert ld_resp.json()["constraints"][0]["delta_minor"] == -2000

        assert client.get("/api/ocr/jobs/missing").status_code == 404
