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
from pathlib import Path
from typing import Any

from balanciv.db.audit import append_event
from balanciv.governor import ResourceGovernor, sample_tree_rss_mb
from balanciv.kernel.ids import canonical_json
from balanciv_ocr.cache import OcrCache, compute_ocr_cache_key
from balanciv_ocr.contracts import (
    OcrJobStatus,
    OcrPageState,
    OcrRequest,
    OcrResult,
)
from balanciv_ocr.packager import package_ocr_result
from balanciv_ocr.prepare import prepare_page_image
from balanciv_ocr.renderer import PageRenderer, PypdfiumPageRenderer
from balanciv_ocr.triage import triage_page_image
from balanciv_ocr.workbench import apply_manual_entry

_ENGINE_VERSIONS = {"ocr_mode": "v0_manual_workbench", "renderer": "pypdfium2", "prep": "o2_v1"}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class LocalOcrClient:
    """Crash-safe OCR v0 client implementing ``OcrClient`` without running O3-O6 models."""

    def __init__(
        self,
        db_path: str | Path,
        storage_dir: str | Path,
        *,
        governor: ResourceGovernor | None = None,
        renderer: PageRenderer | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._storage_dir = Path(storage_dir)
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        self._pages_dir = self._storage_dir / "pages"
        self._pages_dir.mkdir(parents=True, exist_ok=True)
        self._cache = OcrCache(self._storage_dir / "cache")
        self._governor = governor if governor is not None else ResourceGovernor()
        self._renderer: PageRenderer = renderer if renderer is not None else PypdfiumPageRenderer()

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

                # Persist prepared page BEFORE opening O8 flags (crash-safe progression).
                con.execute(
                    "UPDATE ocr_page SET page_type = ?, quality_score = ?, "
                    "state = 'PAGE_NEEDS_HUMAN', attempts = attempts + 1, "
                    "peak_rss_mb = ?, seconds = ?, image_sha256 = ?, transform_json = ? "
                    "WHERE job_id = ? AND page_no = ?",
                    (
                        triage.page_type,
                        triage.quality_score,
                        peak_mb,
                        elapsed_s,
                        img_sha,
                        transform_json,
                        job_id,
                        page_no,
                    ),
                )
                now = _utc_now()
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
                con.execute(
                    "INSERT INTO ocr_flag ("
                    "id, job_id, scope, target_id, code, severity, detail_json, created_at, state"
                    ") VALUES (?, ?, 'PAGE', ?, 'NO_TABLE_FOUND', 'ERROR', ?, ?, 'OPEN')",
                    (
                        f"flg_{uuid.uuid4().hex[:20]}",
                        job_id,
                        str(page_no),
                        canonical_json(
                            {"page_no": page_no, "reason": "ocr_v0_manual_review_required"}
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
        _ = constraints, round_num
        return self.result(job_id)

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
