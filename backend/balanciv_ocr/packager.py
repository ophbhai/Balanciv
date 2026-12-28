"""``O9`` packager converting persisted ``ocr_*`` rows into ``OcrResult`` & ``TableBlock[]``."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

from balanciv.kernel.ids import evidence_id, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv_ocr.contracts import (
    OcrFlag,
    OcrReport,
    OcrResult,
)

PARSER_NAME = "balanciv_ocr"
PARSER_VERSION = "0.1"


def package_ocr_result(
    con: sqlite3.Connection,
    job_id: str,
    *,
    blob_sha256: str | None = None,
    cache_hits: int = 0,
) -> OcrResult:
    """Package persisted OCR tables, flags, and verification counts into ``OcrResult``."""
    job_row = con.execute(
        "SELECT id, document_id, state FROM ocr_job WHERE id = ?",
        (job_id,),
    ).fetchone()
    if job_row is None:
        raise LookupError(f"OCR job {job_id!r} was not found.")

    document_id = str(job_row[1])
    state = str(job_row[2])
    digest = blob_sha256 or sha256_text(document_id)

    page_rows = con.execute(
        "SELECT page_no, state FROM ocr_page WHERE job_id = ? ORDER BY page_no ASC",
        (job_id,),
    ).fetchall()
    total_pages = len(page_rows)
    resolved_pages = sum(1 for r in page_rows if str(r[1]) == "PAGE_RESOLVED")
    needs_human_pages = sum(1 for r in page_rows if str(r[1]) == "PAGE_NEEDS_HUMAN")

    table_rows = con.execute(
        "SELECT id, page_no, bbox_json, structure_confidence FROM ocr_table "
        "WHERE job_id = ? ORDER BY page_no ASC, id ASC",
        (job_id,),
    ).fetchall()

    counts = {"V0": 0, "V1": 0, "V2": 0, "V3": 0, "M": 0}
    blocks: list[TableBlock] = []
    for tr in table_rows:
        tid = str(tr[0])
        page_no = int(tr[1])
        bbox_raw = json.loads(str(tr[2])) if tr[2] else None
        bbox = (
            (int(bbox_raw[0]), int(bbox_raw[1]), int(bbox_raw[2]), int(bbox_raw[3]))
            if isinstance(bbox_raw, list) and len(bbox_raw) == 4
            else None
        )
        conf = Decimal(str(tr[3] if tr[3] is not None else "1.0"))
        cell_rows = con.execute(
            "SELECT cell_id, row, col, bbox_json, text_top1, final_text, final_source, "
            "verification_level FROM ocr_cell WHERE table_id = ? ORDER BY row ASC, col ASC",
            (tid,),
        ).fetchall()
        k_cells: list[Cell] = []
        row1_headers: dict[int, str] = {}
        for cr in cell_rows:
            cid = str(cr[0])
            r_num = int(cr[1])
            c_num = int(cr[2])
            c_bbox_raw = json.loads(str(cr[3])) if cr[3] else None
            c_bbox = (
                (int(c_bbox_raw[0]), int(c_bbox_raw[1]), int(c_bbox_raw[2]), int(c_bbox_raw[3]))
                if isinstance(c_bbox_raw, list) and len(c_bbox_raw) == 4
                else None
            )
            raw_text = (
                str(cr[5])
                if cr[5] is not None
                else (str(cr[4]) if cr[4] is not None else "")
            )
            source = str(cr[6]) if cr[6] is not None else "ocr"
            v_level = str(cr[7])
            if v_level in counts:
                counts[v_level] += 1
            if r_num == 1:
                row1_headers[c_num] = raw_text
            k_cells.append(
                Cell(
                    cell_id=cid,
                    evidence_id=evidence_id(
                        digest, f"page_{page_no}:{tid}:R{r_num}C{c_num}", raw_text
                    ),
                    row=r_num,
                    col=c_num,
                    raw_text=raw_text,
                    bbox=c_bbox,
                    metadata=(("verification_level", v_level), ("final_source", source)),
                )
            )
        max_col = max((c.col for c in k_cells), default=0)
        headers = tuple(row1_headers.get(c, "") for c in range(1, max_col + 1))
        blocks.append(
            TableBlock(
                table_id=tid,
                blob_sha256=digest,
                sheet_or_page=f"page_{page_no}",
                headers=headers,
                cells=tuple(k_cells),
                confidence=conf,
                parser_name=PARSER_NAME,
                parser_version=PARSER_VERSION,
                page=page_no,
                bbox=bbox,
                source=f"ocr_job:{job_id}",
            )
        )

    flag_rows = con.execute(
        "SELECT id, job_id, scope, target_id, code, severity, detail_json, created_at, "
        "state, resolved_by, resolution_json FROM ocr_flag "
        "WHERE job_id = ? ORDER BY created_at ASC",
        (job_id,),
    ).fetchall()
    flags = tuple(
        OcrFlag(
            id=str(fr[0]),
            job_id=str(fr[1]),
            scope=str(fr[2]),  # type: ignore[arg-type]
            target_id=str(fr[3]),
            code=str(fr[4]),  # type: ignore[arg-type]
            severity=str(fr[5]),  # type: ignore[arg-type]
            detail=json.loads(str(fr[6])) if fr[6] else {},
            created_at=str(fr[7]),
            state=str(fr[8]),  # type: ignore[arg-type]
            resolved_by=str(fr[9]) if fr[9] is not None else None,
            resolution=json.loads(str(fr[10])) if fr[10] else None,
        )
        for fr in flag_rows
    )
    open_flags = sum(1 for f in flags if f.state == "OPEN")

    report = OcrReport(
        job_id=job_id,
        total_pages=total_pages,
        resolved_pages=resolved_pages,
        needs_human_pages=needs_human_pages,
        v0_count=counts["V0"],
        v1_count=counts["V1"],
        v2_count=counts["V2"],
        v3_count=counts["V3"],
        m_count=counts["M"],
        open_flags=open_flags,
        cache_hits=cache_hits,
    )
    return OcrResult(
        job_id=job_id,
        document_id=document_id,
        state=state,  # type: ignore[arg-type]
        tables=tuple(blocks),
        text_lines=(),
        flags=flags,
        report=report,
    )
