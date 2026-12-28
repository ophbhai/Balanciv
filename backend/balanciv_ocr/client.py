"""``LocalOcrClient`` (OCR v0: ``O0-O2`` + ``O8`` + ``O9`` + ``O10``, strictly isolated)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

from balanciv.db.audit import append_event
from balanciv.governor import ResourceGovernor, sample_tree_rss_mb
from balanciv.kernel.ids import canonical_json
from balanciv.kernel.numeric import parse_amount
from balanciv_ocr.cache import OcrCache, compute_ocr_cache_key
from balanciv_ocr.contracts import (
    OcrJobStatus,
    OcrPageState,
    OcrRequest,
    OcrResult,
)
from balanciv_ocr.engines import DualPassCellRead, RapidOCREngine, TesseractEngine
from balanciv_ocr.lattice import LatticeConfig, build_candidate_lattice
from balanciv_ocr.layout import TableDetector
from balanciv_ocr.packager import package_ocr_result
from balanciv_ocr.prepare import prepare_page_image
from balanciv_ocr.registry import EngineResult
from balanciv_ocr.renderer import PageRenderer, PypdfiumPageRenderer
from balanciv_ocr.resolver import (
    ResolverCandidate,
    ResolverConstraint,
    candidate_to_minor,
    resolve_cells,
)
from balanciv_ocr.segment import CellSegmenter
from balanciv_ocr.triage import triage_page_image
from balanciv_ocr.workbench import apply_manual_entry

_ENGINE_VERSIONS = {
    "ocr_mode": "v1_o3_o7_dual_pass",
    "renderer": "pypdfium2",
    "prep": "o2_v1",
    "layout": "o3_rules_v1",
    "recognizer": "rapidocr_1.4.4",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class LocalOcrClient:
    """Crash-safe ``S-OCR`` client implementing ``O0-O7`` + ``O8`` workbench + ``O9``/``O10``."""

    def __init__(
        self,
        db_path: str | Path,
        storage_dir: str | Path,
        *,
        governor: ResourceGovernor | None = None,
        renderer: PageRenderer | None = None,
        rapid_engine: RapidOCREngine | None = None,
        tesseract_engine: TesseractEngine | None = None,
        enable_o3_o7: bool = False,
    ) -> None:
        self._db_path = Path(db_path)
        self._storage_dir = Path(storage_dir)
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        self._pages_dir = self._storage_dir / "pages"
        self._pages_dir.mkdir(parents=True, exist_ok=True)
        self._cache = OcrCache(self._storage_dir / "cache")
        self._governor = governor if governor is not None else ResourceGovernor()
        self._renderer: PageRenderer = renderer if renderer is not None else PypdfiumPageRenderer()
        self._detector = TableDetector()
        self._segmenter = CellSegmenter()
        self._rapid = rapid_engine
        self._tesseract = tesseract_engine
        self._enable_o3_o7 = enable_o3_o7

    def _run_o3_to_o6(
        self,
        *,
        con: sqlite3.Connection,
        job_id: str,
        page_no: int,
        doc_sha: str,
        prepared_bytes: bytes,
        now: str,
    ) -> tuple[int, int]:
        """Run rule-based O3 layout, O4 segment, O5 RapidOCR full-page & O6 lattice.

        Returns ``(table_count, open_flag_count)``.
        """
        regions, layout_flags = self._detector.detect(prepared_bytes, page_no=page_no)
        if not regions:
            return 0, 0

        if self._rapid is None:
            self._rapid = RapidOCREngine()
        try:
            import numpy as np
            from PIL import Image

            with Image.open(BytesIO(prepared_bytes)) as src:
                arr = np.asarray(src.convert("RGB"))
            infer_fn = self._rapid._ensure_loaded()
            raw_ocr, _elapsed = infer_fn(arr)
        except Exception:
            return 0, 0

        # Normalize RapidOCR boxes to (cx, cy, x0, y0, x1, y1, text, conf).
        ocr_items: list[tuple[float, float, int, int, int, int, str, float]] = []
        for entry in raw_ocr or []:
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                continue
            pts, txt, conf = entry[0], str(entry[1]).strip(), float(entry[2])
            if not txt:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            x0, x1 = int(round(min(xs))), int(round(max(xs)))
            y0, y1 = int(round(min(ys))), int(round(max(ys)))
            ocr_items.append(((x0 + x1) / 2.0, (y0 + y1) / 2.0, x0, y0, x1, y1, txt, conf))

        if not ocr_items:
            return 0, 0

        tess_present = self._tesseract is not None and self._tesseract.selftest().present
        _ = tess_present

        table_count = 0
        flags_opened = 0
        for lf in layout_flags:
            code = str(lf.get("code", "STRUCTURE_FAILED"))
            con.execute(
                "INSERT INTO ocr_flag ("
                "id, job_id, scope, target_id, code, severity, detail_json, created_at, state"
                ") VALUES (?, ?, 'PAGE', ?, ?, 'WARNING', ?, ?, 'OPEN')",
                (
                    f"flg_{uuid.uuid4().hex[:20]}",
                    job_id,
                    str(page_no),
                    code,
                    canonical_json(lf),
                    now,
                ),
            )
            flags_opened += 1

        lat_cfg = LatticeConfig()
        for t_idx, region in enumerate(regions):
            seg = self._segmenter.segment(
                region,
                doc_sha256=doc_sha,
                page_no=page_no,
                table_index=t_idx,
            )
            # Group OCR tokens into cell skeletons by center-point containment.
            cell_tokens: dict[str, list[tuple[int, int, int, int, str, float]]] = {}
            for cx, cy, x0, y0, x1, y1, txt, conf in ocr_items:
                best_cid: str | None = None
                for sk in seg.cells:
                    sx0, sy0, sx1, sy1 = sk.bbox
                    if (sx0 - 4) <= cx <= (sx1 + 4) and (sy0 - 3) <= cy <= (sy1 + 3):
                        best_cid = sk.cell_id
                        break
                if best_cid is not None:
                    cell_tokens.setdefault(best_cid, []).append((x0, y0, x1, y1, txt, conf))

            if not cell_tokens:
                continue

            con.execute(
                "INSERT INTO ocr_table ("
                "id, job_id, page_no, bbox_json, structure_confidence, round, version"
                ") VALUES (?, ?, ?, ?, ?, 0, 1)",
                (
                    seg.table_id,
                    job_id,
                    page_no,
                    canonical_json(list(seg.bbox)),
                    region.confidence,
                ),
            )
            table_count += 1

            for sk in seg.cells:
                hits = sorted(cell_tokens.get(sk.cell_id, []), key=lambda h: (h[1], h[0]))
                if hits:
                    merged_txt = " ".join(h[4] for h in hits).strip()
                    min_conf = min(h[5] for h in hits)
                else:
                    merged_txt = ""
                    min_conf = 0.0

                is_numeric = parse_amount(merged_txt).value is not None if merged_txt else False
                clamped_conf = max(0.0, min(1.0, min_conf))
                read = DualPassCellRead(
                    cell_id=sk.cell_id,
                    is_numeric=is_numeric,
                    primary=EngineResult(
                        engine="rapidocr",
                        text=merged_txt,
                        confidence=clamped_conf,
                        char_confidences=tuple(clamped_conf for _ in merged_txt),
                        n_best=((merged_txt, clamped_conf),) if merged_txt else (),
                        independent=True,
                    ),
                    secondary=None,
                    second_opinion_independent=False,
                )
                decision = build_candidate_lattice(
                    read,
                    config=lat_cfg,
                    page_no=page_no,
                    table_id=seg.table_id,
                )
                # Conservative: single-engine numeric cells never auto-promote above V0/V1;
                # if conf < 0.98 force V0 so O7 arithmetic verification or human review decides.
                v_level = decision.verification_level
                if is_numeric and v_level not in {"V2", "V3", "M"} and min_conf < 0.98:
                    v_level = "V0"

                con.execute(
                    "INSERT INTO ocr_cell ("
                    "table_id, cell_id, row, col, bbox_json, text_top1, conf_top1, "
                    "candidates_json, verification_level, final_text, final_source"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        seg.table_id,
                        sk.cell_id,
                        sk.row,
                        sk.col,
                        canonical_json(list(sk.bbox)),
                        merged_txt or None,
                        round(min_conf, 4) if hits else None,
                        canonical_json([c.model_dump() for c in decision.candidates]),
                        v_level,
                        merged_txt or None,
                        "rapidocr" if hits else None,
                    ),
                )
                if merged_txt and v_level == "V0":
                    has_cell_flag = False
                    for fl in decision.flags:
                        f_code = str(fl.get("code", "LOW_CONF"))
                        if f_code not in {
                            "LOW_CONF",
                            "ENGINE_CONFLICT",
                            "MISSING",
                            "AMBIGUOUS_FIX",
                            "UNSATISFIABLE",
                            "FORMAT_AMBIGUOUS",
                            "SUBTOTAL_MISMATCH",
                            "STRUCTURE_FAILED",
                            "SCALE_UNCLEAR",
                            "COLUMN_ROLE_AMBIGUOUS",
                            "QUALITY_TOO_LOW",
                            "BUDGET_EXCEEDED",
                            "NO_TABLE_FOUND",
                            "UNREADABLE",
                            "UNRESOLVED_AT_APPROVAL",
                        }:
                            f_code = "LOW_CONF"
                        con.execute(
                            "INSERT INTO ocr_flag ("
                            "id, job_id, scope, target_id, code, severity, detail_json, "
                            "created_at, state"
                            ") VALUES (?, ?, 'CELL', ?, ?, 'ERROR', ?, ?, 'OPEN')",
                            (
                                f"flg_{uuid.uuid4().hex[:20]}",
                                job_id,
                                sk.cell_id,
                                f_code,
                                canonical_json(
                                    {
                                        "table_id": seg.table_id,
                                        "cell_id": sk.cell_id,
                                        "page_no": page_no,
                                        "row": sk.row,
                                        "col": sk.col,
                                        "text_top1": merged_txt,
                                        "conf_top1": round(min_conf, 4),
                                    }
                                ),
                                now,
                            ),
                        )
                        flags_opened += 1
                        has_cell_flag = True
                    if not has_cell_flag:
                        con.execute(
                            "INSERT INTO ocr_flag ("
                            "id, job_id, scope, target_id, code, severity, detail_json, "
                            "created_at, state"
                            ") VALUES (?, ?, 'CELL', ?, 'LOW_CONF', 'ERROR', ?, ?, 'OPEN')",
                            (
                                f"flg_{uuid.uuid4().hex[:20]}",
                                job_id,
                                sk.cell_id,
                                canonical_json(
                                    {
                                        "table_id": seg.table_id,
                                        "cell_id": sk.cell_id,
                                        "page_no": page_no,
                                        "row": sk.row,
                                        "col": sk.col,
                                        "text_top1": merged_txt,
                                        "conf_top1": round(min_conf, 4),
                                    }
                                ),
                                now,
                            ),
                        )
                        flags_opened += 1

        return table_count, flags_opened

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self._db_path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout = 10000")
        con.execute("PRAGMA foreign_keys = ON")
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _prepared_png_path(self, job_id: str, page_no: int) -> Path:
        return self._pages_dir / job_id / f"page_{page_no}.png"

    def submit(self, request: OcrRequest, data: bytes) -> OcrJobStatus:
        """Admit an OCR v0 job, triage/render/prepare/cache pages, and open ``O8`` flags."""
        _, budget = self._governor.snapshot()
        job_id = f"ocr_{uuid.uuid4().hex[:20]}"
        now = _utc_now()
        total_pages = self._renderer.page_count(data)
        target_pages = (
            list(request.page_numbers)
            if request.page_numbers
            else list(range(1, total_pages + 1))
        )

        with self._connection() as con:
            con.execute(
                "INSERT INTO ocr_job ("
                "id, document_id, state, profile, priority, created_at, cache_key, engine_set_json"
                ") VALUES (?, ?, 'QUEUED', ?, ?, ?, ?, ?)",
                (
                    job_id,
                    request.document_id,
                    budget.profile,
                    request.priority,
                    now,
                    request.blob_sha256,
                    canonical_json(_ENGINE_VERSIONS),
                ),
            )
            for p_no in target_pages:
                con.execute(
                    "INSERT INTO ocr_page (job_id, page_no, route, state, attempts) "
                    "VALUES (?, ?, 'IMAGE', 'PAGE_PENDING', 0)",
                    (job_id, int(p_no)),
                )
            append_event(
                con,
                actor="system",
                event_type="OCR_JOB_CREATED",
                entity_type="ocr_job",
                entity_id=job_id,
                payload={"document_id": request.document_id, "pages": target_pages},
                ts_utc=now,
            )

        return self._process_pending_pages(
            job_id,
            data,
            dpi=request.dpi,
            suppress_watermarks=request.suppress_watermarks,
            profile=budget.profile,
        )

    def resume(
        self,
        job_id: str,
        data: bytes,
        *,
        dpi: int = 200,
        suppress_watermarks: bool = False,
    ) -> OcrJobStatus:
        """Resume a paused or interrupted job, skipping already-prepared/resolved pages."""
        _, budget = self._governor.snapshot()
        return self._process_pending_pages(
            job_id,
            data,
            dpi=dpi,
            suppress_watermarks=suppress_watermarks,
            profile=budget.profile,
        )

    def _process_pending_pages(
        self,
        job_id: str,
        data: bytes,
        *,
        dpi: int,
        suppress_watermarks: bool,
        profile: str,
    ) -> OcrJobStatus:
        admission = self._governor.check_admission(job_id, heavy=False)
        if not admission.allowed and admission.state == "PAUSED_LOW_MEMORY":
            with self._connection() as con:
                con.execute(
                    "UPDATE ocr_job SET state = 'PAUSED_LOW_MEMORY' WHERE id = ?",
                    (job_id,),
                )
                append_event(
                    con,
                    actor="governor",
                    event_type="OCR_JOB_PAUSED_LOW_MEMORY",
                    entity_type="ocr_job",
                    entity_id=job_id,
                    payload={"reason": admission.reason},
                )
            return self.status(job_id)

        with self._connection() as con:
            con.execute(
                "UPDATE ocr_job SET state = 'RUNNING', started_at = COALESCE(started_at, ?) "
                "WHERE id = ?",
                (_utc_now(), job_id),
            )
            pending_rows = con.execute(
                "SELECT page_no FROM ocr_page WHERE job_id = ? "
                "AND state IN ('PAGE_PENDING', 'PAGE_FAILED_RETRY_LITE') ORDER BY page_no ASC",
                (job_id,),
            ).fetchall()

        for row in pending_rows:
            page_no = int(row[0])
            adm = self._governor.check_admission(job_id, heavy=False)
            if not adm.allowed and adm.state == "PAUSED_LOW_MEMORY":
                with self._connection() as con:
                    con.execute(
                        "UPDATE ocr_job SET state = 'PAUSED_LOW_MEMORY' WHERE id = ?",
                        (job_id,),
                    )
                return self.status(job_id)

            t0 = time.perf_counter()
            rendered = self._renderer.render_page(data, page_no, dpi=dpi)
            triage = triage_page_image(page_no, rendered.png_bytes)

            cache_key = compute_ocr_cache_key(
                page_bytes=rendered.png_bytes,
                engine_versions=_ENGINE_VERSIONS,
                params={"dpi": dpi, "suppress_watermarks": suppress_watermarks},
                profile_class=profile,
            )
            with self._connection() as con:
                cached = self._cache.get(con, cache_key)
                if cached is not None:
                    bundle = json.loads(cached.decode("utf-8"))
                    prepared_bytes = bytes.fromhex(str(bundle["png_hex"]))
                    img_sha = str(bundle["image_sha256"])
                    transform_json = canonical_json(bundle["transform"])
                else:
                    prepared_bytes, img_sha, transform = prepare_page_image(
                        rendered.png_bytes,
                        suppress_watermarks=suppress_watermarks,
                        downscaled=rendered.downscaled,
                    )
                    transform_json = canonical_json(transform.model_dump())
                    cache_payload = canonical_json(
                        {
                            "png_hex": prepared_bytes.hex(),
                            "image_sha256": img_sha,
                            "transform": transform.model_dump(),
                        }
                    ).encode("utf-8")
                    self._cache.put(con, cache_key, cache_payload)

                out_png = self._prepared_png_path(job_id, page_no)
                out_png.parent.mkdir(parents=True, exist_ok=True)
                out_png.write_bytes(prepared_bytes)

                elapsed_s = round(time.perf_counter() - t0, 4)
                peak_mb = int(round(sample_tree_rss_mb(os.getpid())))

                # Persist prepared page BEFORE O3-O6 / O8 flags (crash-safe progression).
                now = _utc_now()
                tables_found = 0
                flags_found = 0
                if self._enable_o3_o7 and not triage.is_blank:
                    doc_sha_row = con.execute(
                        "SELECT cache_key FROM ocr_job WHERE id = ?", (job_id,)
                    ).fetchone()
                    doc_sha = str(doc_sha_row[0]) if doc_sha_row and doc_sha_row[0] else img_sha
                    tables_found, flags_found = self._run_o3_to_o6(
                        con=con,
                        job_id=job_id,
                        page_no=page_no,
                        doc_sha=doc_sha,
                        prepared_bytes=prepared_bytes,
                        now=now,
                    )

                if tables_found == 0:
                    page_state = "PAGE_NEEDS_HUMAN"
                elif flags_found > 0:
                    page_state = "PAGE_RESOLVED_WITH_FLAGS"
                else:
                    page_state = "PAGE_RECOGNIZED"

                con.execute(
                    "UPDATE ocr_page SET page_type = ?, quality_score = ?, "
                    "state = ?, attempts = attempts + 1, "
                    "peak_rss_mb = ?, seconds = ?, image_sha256 = ?, transform_json = ? "
                    "WHERE job_id = ? AND page_no = ?",
                    (
                        triage.page_type,
                        triage.quality_score,
                        page_state,
                        peak_mb,
                        elapsed_s,
                        img_sha,
                        transform_json,
                        job_id,
                        page_no,
                    ),
                )
                if triage.quality_too_low:
                    con.execute(
                        "INSERT INTO ocr_flag ("
                        "id, job_id, scope, target_id, code, severity, detail_json, "
                        "created_at, state"
                        ") VALUES (?, ?, 'PAGE', ?, 'QUALITY_TOO_LOW', 'WARNING', ?, ?, 'OPEN')",
                        (
                            f"flg_{uuid.uuid4().hex[:20]}",
                            job_id,
                            str(page_no),
                            canonical_json(triage.model_dump()),
                            now,
                        ),
                    )
                if tables_found == 0:
                    con.execute(
                        "INSERT INTO ocr_flag ("
                        "id, job_id, scope, target_id, code, severity, detail_json, "
                        "created_at, state"
                        ") VALUES (?, ?, 'PAGE', ?, 'NO_TABLE_FOUND', 'ERROR', ?, ?, 'OPEN')",
                        (
                            f"flg_{uuid.uuid4().hex[:20]}",
                            job_id,
                            str(page_no),
                            canonical_json(
                                {"page_no": page_no, "reason": "ocr_no_tables_recognized"}
                            ),
                            now,
                        ),
                    )

        with self._connection() as con:
            states = [
                str(r[0])
                for r in con.execute(
                    "SELECT state FROM ocr_page WHERE job_id = ?", (job_id,)
                ).fetchall()
            ]
            final_state = (
                "COMPLETE"
                if (states and all(s == "PAGE_RESOLVED" for s in states))
                else "PARTIAL_NEEDS_HUMAN"
            )
            con.execute(
                "UPDATE ocr_job SET state = ?, finished_at = ? WHERE id = ?",
                (final_state, _utc_now(), job_id),
            )
        return self.status(job_id)

    def get_page_image_bytes(self, job_id: str, page_no: int) -> bytes:
        path = self._prepared_png_path(job_id, page_no)
        if not path.is_file():
            raise LookupError(f"Prepared image for job={job_id!r} page={page_no} not found.")
        return path.read_bytes()

    def status(self, job_id: str) -> OcrJobStatus:
        with self._connection() as con:
            jrow = con.execute(
                "SELECT id, document_id, state, profile, priority, created_at, "
                "started_at, finished_at FROM ocr_job WHERE id = ?",
                (job_id,),
            ).fetchone()
            if jrow is None:
                raise LookupError(f"OCR job {job_id!r} was not found.")
            p_rows = con.execute(
                "SELECT page_no, state FROM ocr_page WHERE job_id = ? ORDER BY page_no ASC",
                (job_id,),
            ).fetchall()
            open_flags = int(
                con.execute(
                    "SELECT COUNT(*) FROM ocr_flag WHERE job_id = ? AND state = 'OPEN'",
                    (job_id,),
                ).fetchone()[0]
            )
        pages: dict[int, OcrPageState] = {int(r[0]): str(r[1]) for r in p_rows}  # type: ignore[misc]
        return OcrJobStatus(
            job_id=str(jrow[0]),
            document_id=str(jrow[1]),
            state=str(jrow[2]),  # type: ignore[arg-type]
            profile=str(jrow[3]),
            priority=str(jrow[4]),
            pages=pages,
            open_flag_count=open_flags,
            created_at=str(jrow[5]),
            started_at=str(jrow[6]) if jrow[6] is not None else None,
            finished_at=str(jrow[7]) if jrow[7] is not None else None,
        )

    def result(self, job_id: str) -> OcrResult:
        with self._connection() as con:
            return package_ocr_result(con, job_id)

    def resolve(
        self,
        job_id: str,
        constraints: list[dict[str, Any]],
        *,
        round_num: int = 1,
    ) -> OcrResult:
        """Execute one ``O7`` pure-integer resolve pass over persisted ``ocr_cell`` rows."""
        if not constraints:
            return self.result(job_id)

        with self._connection() as con:
            t_rows = con.execute(
                "SELECT id, page_no FROM ocr_table WHERE job_id = ?",
                (job_id,),
            ).fetchall()
            if not t_rows:
                return package_ocr_result(con, job_id)

            cell_to_table: dict[str, tuple[str, int]] = {}
            resolver_cells: dict[str, list[ResolverCandidate]] = {}
            for tr in t_rows:
                tid = str(tr[0])
                pno = int(tr[1])
                c_rows = con.execute(
                    "SELECT cell_id, text_top1, conf_top1, candidates_json, verification_level "
                    "FROM ocr_cell WHERE table_id = ?",
                    (tid,),
                ).fetchall()
                for cr in c_rows:
                    cid = str(cr[0])
                    v_lvl = str(cr[4])
                    cell_to_table[cid] = (tid, pno)
                    if v_lvl == "M":
                        # Manual entries are locked human truth — never overwritten by O7.
                        txt = str(cr[1] or "")
                        minor = candidate_to_minor(txt)
                        if minor is not None:
                            resolver_cells[cid] = [
                                ResolverCandidate(text=txt, value_minor=minor, cost=0.0, source="M")
                            ]
                        continue
                    raw_cands = json.loads(str(cr[3] or "[]"))
                    built: list[ResolverCandidate] = []
                    seen_minors: set[int] = set()
                    for idx, cand in enumerate(raw_cands):
                        ctext = str(cand.get("text", "")).strip()
                        cconf = float(cand.get("confidence", 0.5))
                        minor = candidate_to_minor(ctext)
                        if minor is None or minor in seen_minors:
                            continue
                        seen_minors.add(minor)
                        built.append(
                            ResolverCandidate(
                                text=ctext,
                                value_minor=minor,
                                cost=max(0.0, round(1.0 - cconf + idx * 0.05, 4)),
                                source=str(cand.get("engine", "ocr")),
                                independent_second_agree=False,
                                min_digit_conf=max(0.0, min(1.0, cconf)),
                                cell_conf=max(0.0, min(1.0, cconf)),
                            )
                        )
                    if built:
                        resolver_cells[cid] = built

            parsed_cons: list[ResolverConstraint] = []
            con_meta: dict[str, tuple[str, int, list[tuple[str, int]], int, int]] = {}
            for raw_c in constraints:
                con_id = str(raw_c.get("id", f"c_{uuid.uuid4().hex[:8]}"))
                terms_raw = raw_c.get("terms", [])
                terms: list[tuple[str, int]] = []
                for pair in terms_raw:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        tcid, coeff = str(pair[0]), int(pair[1])
                        if tcid in resolver_cells:
                            terms.append((tcid, coeff))
                if len(terms) < 2:
                    continue
                exp_minor = int(raw_c.get("expected_minor", 0))
                tol_minor = max(0, int(raw_c.get("tolerance_minor", 0)))
                hyp = bool(raw_c.get("hypothesis", False))
                deferred = bool(raw_c.get("deferred", False))
                parsed_cons.append(
                    ResolverConstraint(
                        constraint_id=con_id,
                        terms=tuple(terms),
                        expected_minor=exp_minor,
                        tolerance_minor=tol_minor,
                        hypothesis=hyp,
                        deferred=deferred,
                        deferred_reason=str(raw_c.get("deferred_reason"))
                        if raw_c.get("deferred_reason")
                        else None,
                    )
                )
                first_tid = cell_to_table[terms[0][0]][0]
                con_meta[con_id] = (first_tid, int(bool(hyp)), terms, exp_minor, tol_minor)

            if not parsed_cons:
                return package_ocr_result(con, job_id)

            resolutions = resolve_cells(resolver_cells, parsed_cons)
            now = _utc_now()
            accepted_count = 0
            v3_count = 0

            for cid, res in resolutions.items():
                if res.verification_level == "V3":
                    v3_count += 1
                    con.execute(
                        "UPDATE ocr_cell SET final_text = ?, final_source = 'o7_resolver', "
                        "verification_level = 'V3' WHERE cell_id = ? AND verification_level != 'M'",
                        (res.chosen_text, cid),
                    )
                    # Close LOW_CONF / FORMAT_AMBIGUOUS flags for cells proven V3!
                    con.execute(
                        "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = 'o7_resolver' "
                        "WHERE job_id = ? AND target_id = ? AND state = 'OPEN' "
                        "AND code IN ('LOW_CONF', 'FORMAT_AMBIGUOUS', 'AMBIGUOUS_FIX')",
                        (job_id, cid),
                    )
                    if res.outcome == "ACCEPTED":
                        accepted_count += 1
                elif res.outcome in {"AMBIGUOUS", "UNSATISFIABLE", "SCALE_MISMATCH_SUSPECTED"}:
                    flag_code = (
                        "AMBIGUOUS_FIX"
                        if res.outcome == "AMBIGUOUS"
                        else (
                            "SCALE_UNCLEAR"
                            if res.outcome == "SCALE_MISMATCH_SUSPECTED"
                            else "UNSATISFIABLE"
                        )
                    )
                    con.execute(
                        "UPDATE ocr_cell SET verification_level = 'V0' "
                        "WHERE cell_id = ? AND verification_level != 'M'",
                        (cid,),
                    )
                    existing_flg = con.execute(
                        "SELECT 1 FROM ocr_flag WHERE job_id = ? AND target_id = ? "
                        "AND code = ? AND state = 'OPEN'",
                        (job_id, cid, flag_code),
                    ).fetchone()
                    if existing_flg is None:
                        tid, pno = cell_to_table[cid]
                        con.execute(
                            "INSERT INTO ocr_flag ("
                            "id, job_id, scope, target_id, code, severity, detail_json, "
                            "created_at, state"
                            ") VALUES (?, ?, 'CELL', ?, ?, 'ERROR', ?, ?, 'OPEN')",
                            (
                                f"flg_{uuid.uuid4().hex[:20]}",
                                job_id,
                                cid,
                                flag_code,
                                canonical_json(
                                    {
                                        "table_id": tid,
                                        "cell_id": cid,
                                        "page_no": pno,
                                        "outcome": res.outcome,
                                        "alternatives": list(res.alternatives),
                                        "round": round_num,
                                    }
                                ),
                                now,
                            ),
                        )

            # Persist ocr_constraint records for live workbench delta inspection.
            for con_id, (tid, is_hyp, terms, exp_minor, tol_minor) in con_meta.items():
                lhs_total = 0
                for tcid, coeff in terms:
                    chosen_minor = (
                        resolutions[tcid].chosen_minor if tcid in resolutions else None
                    )
                    if chosen_minor is not None:
                        val_minor = chosen_minor
                    else:
                        fallback_minor = resolver_cells[tcid][0].value_minor
                        val_minor = fallback_minor if fallback_minor is not None else 0
                    lhs_total += coeff * val_minor
                delta = lhs_total - exp_minor
                con.execute(
                    "DELETE FROM ocr_constraint WHERE id = ? AND table_id = ?",
                    (con_id, tid),
                )
                lhs_json_items = [{"cell_id": c, "coeff": k} for c, k in terms if k > 0]
                rhs_json_items = [{"cell_id": c, "coeff": -k} for c, k in terms if k < 0]
                if exp_minor != 0 or not rhs_json_items:
                    rhs_json_items.append({"const_minor": exp_minor})
                con.execute(
                    "INSERT INTO ocr_constraint ("
                    "id, table_id, kind, lhs_json, rhs_json, tolerance, hypothesis, round"
                    ") VALUES (?, ?, 'SUM', ?, ?, ?, ?, ?)",
                    (
                        con_id,
                        tid,
                        canonical_json(lhs_json_items),
                        canonical_json(rhs_json_items),
                        tol_minor,
                        1 if is_hyp else 0,
                        round_num,
                    ),
                )
                if abs(delta) > tol_minor:
                    ex_sub = con.execute(
                        "SELECT 1 FROM ocr_flag WHERE job_id = ? AND target_id = ? "
                        "AND code = 'SUBTOTAL_MISMATCH' AND state = 'OPEN'",
                        (job_id, con_id),
                    ).fetchone()
                    if ex_sub is None:
                        con.execute(
                            "INSERT INTO ocr_flag ("
                            "id, job_id, scope, target_id, code, severity, detail_json, "
                            "created_at, state"
                            ") VALUES (?, ?, 'CONSTRAINT', ?, 'SUBTOTAL_MISMATCH', "
                            "'ERROR', ?, ?, 'OPEN')",
                            (
                                f"flg_{uuid.uuid4().hex[:20]}",
                                job_id,
                                con_id,
                                canonical_json(
                                    {
                                        "table_id": tid,
                                        "constraint_id": con_id,
                                        "delta_minor": delta,
                                        "tolerance_minor": tol_minor,
                                    }
                                ),
                                now,
                            ),
                        )

            con.execute(
                "UPDATE ocr_table SET round = ? WHERE job_id = ?",
                (round_num, job_id),
            )
            open_total = int(
                con.execute(
                    "SELECT COUNT(*) FROM ocr_flag WHERE job_id = ? AND state = 'OPEN'",
                    (job_id,),
                ).fetchone()[0]
            )
            v0_total = int(
                con.execute(
                    "SELECT COUNT(*) FROM ocr_cell oc "
                    "JOIN ocr_table ot ON ot.id = oc.table_id "
                    "WHERE ot.job_id = ? AND oc.verification_level = 'V0'",
                    (job_id,),
                ).fetchone()[0]
            )
            new_job_state = (
                "COMPLETE" if (open_total == 0 and v0_total == 0) else "PARTIAL_NEEDS_HUMAN"
            )
            con.execute(
                "UPDATE ocr_job SET state = ? WHERE id = ?",
                (new_job_state, job_id),
            )
            append_event(
                con,
                actor="o7_resolver",
                event_type="OCR_O7_ROUND_RESOLVED",
                entity_type="ocr_job",
                entity_id=job_id,
                payload={
                    "round": round_num,
                    "constraints": len(parsed_cons),
                    "v3_count": v3_count,
                    "accepted_count": accepted_count,
                    "v0_count": v0_total,
                    "open_flag_count": open_total,
                },
                ts_utc=now,
            )
            return package_ocr_result(con, job_id)

    def apply_manual(
        self,
        flag_id: str,
        value_text: str,
        *,
        user: str,
        materiality_minor: int = 100_000_00,
    ) -> dict[str, Any]:
        with self._connection() as con:
            return apply_manual_entry(
                con,
                flag_id=flag_id,
                value_text=value_text,
                user=user,
                materiality_minor=materiality_minor,
            )

    def cancel(self, job_id: str) -> OcrJobStatus:
        with self._connection() as con:
            jrow = con.execute("SELECT state FROM ocr_job WHERE id = ?", (job_id,)).fetchone()
            if jrow is None:
                raise LookupError(f"OCR job {job_id!r} was not found.")
            con.execute(
                "UPDATE ocr_job SET state = 'FAILED_SAFE', finished_at = ? WHERE id = ?",
                (_utc_now(), job_id),
            )
            append_event(
                con,
                actor="user",
                event_type="OCR_JOB_CANCELLED",
                entity_type="ocr_job",
                entity_id=job_id,
                payload={"previous_state": str(jrow[0])},
            )
        return self.status(job_id)
