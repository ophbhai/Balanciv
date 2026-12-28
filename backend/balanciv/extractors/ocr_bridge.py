"""Bridge connecting Block ``B2``'s ``OcrClient`` stub protocol to ``S-OCR`` ``OcrClient``.

Also hosts the bounded 2-round ``B4 <-> S-OCR O7`` resolve driver and live SQLite
verification-gate counter helper used by the API upload & export routes.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from balanciv.compiler.cross_ties import run_two_round_resolve
from balanciv.compiler.models import CompiledConstraint
from balanciv.engine.model import (
    AuditException,
    Currency,
    LedgerRow,
    Severity,
    SourceRef,
    figure_from_input,
)
from balanciv.engine.money import Money, Scale
from balanciv.kernel.money import to_base_minor
from balanciv.kernel.numeric import parse_amount
from balanciv.kernel.schemas import TableBlock
from balanciv_ocr.contracts import OcrClient as SocrClient
from balanciv_ocr.contracts import OcrRequest, OcrResult

_TOTAL_LABEL_RE = re.compile(
    r"\b(total|profit\s+before\s+tax|profit\s+for\s+the\s+(?:year|period)|"
    r"loss\s+before\s+tax|loss\s+for\s+the\s+(?:year|period)|"
    r"net\s+cash\s+(?:from|used\s+in)|closing\s+cash|"
    r"cash\s+and\s+cash\s+equivalents\s+at\s+end)\b",
    re.IGNORECASE,
)
_PERIOD_HINT_RE = re.compile(
    r"(\d{1,2}[-/\s][A-Za-z]{3,9}[-/\s]\d{2,4}|FY\s*\d{2,4}(?:[-/]\d{2,4})?|\b20\d{2}\b)",
    re.IGNORECASE,
)
_GARBLED_WORD_RE = re.compile(r"\b(operaling|amortisalion|equily|liabilily|profii|lotal)\b", re.I)


class SocrClientBridge:
    """Routes ``B2`` deferred image pages cleanly through ``S-OCR`` ``submit/status/result``."""

    def __init__(self, client: SocrClient, *, filename: str = "document.pdf") -> None:
        self._client = client
        self._filename = filename
        self.job_ids: list[str] = []

    def submit_page(
        self,
        *,
        blob_sha256: str,
        page: int,
        data: bytes,
        reason: str,
    ) -> list[TableBlock]:
        _ = reason
        req = OcrRequest(
            document_id=f"b2_{blob_sha256[:16]}",
            filename=self._filename,
            blob_sha256=blob_sha256,
            page_numbers=(page,),
        )
        status = self._client.submit(req, data)
        self.job_ids.append(status.job_id)
        _ = self._client.status(status.job_id)
        result = self._client.result(status.job_id)
        return list(result.tables)


def build_ocr_table_constraints(tables: Sequence[TableBlock]) -> list[dict[str, Any]]:
    """Derive pure-integer vertical sum constraints for ``O7`` from detected OCR tables."""
    constraints: list[dict[str, Any]] = []
    for table in tables:
        by_row: dict[int, dict[int, tuple[str, str]]] = {}
        for cell in table.cells:
            by_row.setdefault(cell.row, {})[cell.col] = (cell.cell_id, cell.raw_text.strip())
        if len(by_row) < 3:
            continue
        ordered_rows = sorted(by_row)
        # Identify numeric columns present on >=2 rows.
        col_numeric_counts: dict[int, int] = {}
        for r_num in ordered_rows:
            for c_num, (_cid, txt) in by_row[r_num].items():
                if c_num <= 1 or not txt:
                    continue
                if parse_amount(txt).value is not None:
                    col_numeric_counts[c_num] = col_numeric_counts.get(c_num, 0) + 1
        numeric_cols = [c for c, cnt in sorted(col_numeric_counts.items()) if cnt >= 2]
        if not numeric_cols:
            continue

        # Build subtotal sum constraints over contiguous detail rows leading into a total row.
        segment_rows: list[int] = []
        for r_num in ordered_rows:
            label = by_row[r_num].get(1, ("", ""))[1]
            if _TOTAL_LABEL_RE.search(label) and len(segment_rows) >= 2:
                for col in numeric_cols:
                    tot_entry = by_row[r_num].get(col)
                    if tot_entry is None or parse_amount(tot_entry[1]).value is None:
                        continue
                    terms: list[tuple[str, int]] = []
                    for s_row in segment_rows:
                        s_entry = by_row[s_row].get(col)
                        if s_entry is not None and parse_amount(s_entry[1]).value is not None:
                            terms.append((s_entry[0], 1))
                    if len(terms) >= 2:
                        terms.append((tot_entry[0], -1))
                        constraints.append(
                            {
                                "id": f"sum_{table.table_id}_r{r_num}_c{col}",
                                "terms": terms,
                                "expected_minor": 0,
                                "tolerance_minor": 0,
                                "hypothesis": False,
                            }
                        )
                segment_rows = []
            elif label and any(
                parse_amount(by_row[r_num].get(c, ("", ""))[1]).value is not None
                for c in numeric_cols
            ):
                segment_rows.append(r_num)
    return constraints


def run_ocr_with_two_round_o7(
    ocr_client: SocrClient,
    *,
    filename: str,
    data: bytes,
    blob_sha256: str,
    page_numbers: tuple[int, ...] = (),
    max_rounds: int = 2,
    existing_job_id: str | None = None,
) -> tuple[OcrResult, dict[str, Any], int]:
    """Submit scanned PDF through ``S-OCR`` (or reuse an existing job) and run 2-round ``O7``."""
    reused_existing = False
    job_id = ""
    initial_result: OcrResult | None = None
    job_state = ""

    if existing_job_id:
        try:
            initial_result = ocr_client.result(existing_job_id)
            job_id = existing_job_id
            job_state = initial_result.state
            reused_existing = True
        except LookupError:
            initial_result = None

    if initial_result is None:
        req = OcrRequest(
            document_id=f"upload_{blob_sha256[:16]}",
            filename=filename,
            blob_sha256=blob_sha256,
            page_numbers=page_numbers,
        )
        status = ocr_client.submit(req, data)
        job_id = status.job_id
        job_state = status.state
        initial_result = ocr_client.result(job_id)

    if job_state == "PAUSED_LOW_MEMORY" or not initial_result.tables:
        open_flags = sum(1 for f in initial_result.flags if f.state == "OPEN")
        v0_count = initial_result.report.v0_count
        return (
            initial_result,
            {
                "ocr_job_id": job_id,
                "ocr_state": job_state,
                "v0_count": v0_count,
                "v1_count": initial_result.report.v1_count,
                "v2_count": initial_result.report.v2_count,
                "v3_count": initial_result.report.v3_count,
                "m_count": initial_result.report.m_count,
                "open_flag_count": open_flags,
                "export_blocked": True,
                "rounds_executed": 0,
                "workbench_url": f"/api/ocr/jobs/{job_id}/workbench",
            },
            0,
        )

    existing_open_flags = sum(1 for f in initial_result.flags if f.state == "OPEN")
    existing_v0 = initial_result.report.v0_count
    if reused_existing and existing_open_flags == 0 and existing_v0 == 0:
        return (
            initial_result,
            {
                "ocr_job_id": job_id,
                "ocr_state": initial_result.state,
                "v0_count": 0,
                "v1_count": initial_result.report.v1_count,
                "v2_count": initial_result.report.v2_count,
                "v3_count": initial_result.report.v3_count,
                "m_count": initial_result.report.m_count,
                "open_flag_count": 0,
                "export_blocked": False,
                "rounds_executed": 0,
                "workbench_url": f"/api/ocr/jobs/{job_id}/workbench",
            },
            0,
        )

    raw_constraints = build_ocr_table_constraints(initial_result.tables)
    latest_result_holder: list[OcrResult] = [initial_result]

    def _round_fn(_tid: str, _cs: Sequence[CompiledConstraint], rnd: int) -> list[dict[str, Any]]:
        if not raw_constraints:
            return []
        res = ocr_client.resolve(job_id, raw_constraints, round_num=rnd)
        prev_v3 = latest_result_holder[0].report.v3_count
        latest_result_holder[0] = res
        if res.report.v3_count > prev_v3:
            return [{"cell_id": f"round{rnd}_v3", "outcome": "ACCEPTED"}]
        return []

    loop_meta = run_two_round_resolve(
        table_id=job_id,
        constraints=(),
        resolve_fn=_round_fn,
        max_rounds=max_rounds,
    )
    final_result = latest_result_holder[0]
    open_flags = sum(1 for f in final_result.flags if f.state == "OPEN")
    v0_count = final_result.report.v0_count
    blocked = open_flags > 0 or v0_count > 0
    rounds_run = int(loop_meta["rounds_executed"])
    verification: dict[str, Any] = {
        "ocr_job_id": job_id,
        "ocr_state": final_result.state,
        "v0_count": v0_count,
        "v1_count": final_result.report.v1_count,
        "v2_count": final_result.report.v2_count,
        "v3_count": final_result.report.v3_count,
        "m_count": final_result.report.m_count,
        "open_flag_count": open_flags,
        "export_blocked": blocked,
        "rounds_executed": rounds_run,
        "workbench_url": f"/api/ocr/jobs/{job_id}/workbench",
    }
    return final_result, verification, rounds_run


def ocr_result_to_ledger_rows(
    result: OcrResult,
    *,
    source_filename: str,
) -> tuple[list[LedgerRow], list[AuditException], Scale]:
    """Convert resolved ``OcrResult`` tables into honest ``LedgerRow[]`` + ``AuditException[]``."""
    rows: list[LedgerRow] = []
    exceptions: list[AuditException] = []
    detected_scale = Scale.UNITS

    for table in result.tables:
        by_row: dict[int, dict[int, str]] = {}
        for cell in table.cells:
            by_row.setdefault(cell.row, {})[cell.col] = cell.raw_text.strip()
        if not by_row:
            continue
        ordered_rows = sorted(by_row)
        # Detect period labels from header rows (top 3 rows).
        period_cols: dict[int, str] = {}
        for r_num in ordered_rows[:3]:
            for c_num, txt in by_row[r_num].items():
                if c_num <= 1 or not txt:
                    continue
                low = txt.casefold()
                if "crore" in low:
                    detected_scale = Scale.CRORES
                elif "lakh" in low:
                    detected_scale = Scale.LAKHS
                m = _PERIOD_HINT_RE.search(txt)
                if m is not None:
                    period_cols[c_num] = m.group(1)

        if not period_cols:
            # Infer rightmost numeric columns if period labels were garbled.
            for r_num in ordered_rows:
                for c_num, txt in by_row[r_num].items():
                    if c_num >= 2 and parse_amount(txt).value is not None:
                        period_cols.setdefault(c_num, f"Col-{c_num}")

        for r_num in ordered_rows:
            label = by_row[r_num].get(1, "").strip()
            if not label:
                continue
            if "crore" in label.casefold():
                detected_scale = Scale.CRORES
            elif "lakh" in label.casefold():
                detected_scale = Scale.LAKHS
            if _GARBLED_WORD_RE.search(label):
                exceptions.append(
                    AuditException(
                        code="OCR_GARBLED_LABEL",
                        severity=Severity.WARNING,
                        message=(
                            f"Possible OCR label distortion detected: {label!r}. "
                            "Verify in OCR Workbench."
                        ),
                        source_ref=SourceRef(
                            file_name=source_filename,
                            page=table.page,
                            row=r_num,
                        ),
                    )
                )
            for c_num, p_label in sorted(period_cols.items()):
                raw_val = by_row[r_num].get(c_num, "").strip()
                parsed = parse_amount(raw_val)
                if parsed.value is None:
                    continue
                dec_val = parsed.value
                # Keep sign honest: negative -> credit slot, positive -> debit slot.
                money_val = Money(
                    amount=abs(dec_val),
                    currency=Currency.INR,
                    scale=detected_scale,
                )
                zero_val = Money(amount=Decimal("0"), currency=Currency.INR, scale=detected_scale)
                _minor, _sub = to_base_minor(dec_val, 0)
                src_ref = SourceRef(
                    file_name=source_filename,
                    page=table.page,
                    row=r_num,
                    cell=f"R{r_num}C{c_num}",
                )
                rows.append(
                    LedgerRow(
                        account_code=f"OCR_P{table.page or 1}_R{r_num}",
                        account_name=label,
                        debit=figure_from_input(
                            money_val if dec_val >= 0 else zero_val, src_ref
                        ),
                        credit=figure_from_input(
                            zero_val if dec_val >= 0 else money_val, src_ref
                        ),
                        period=p_label,
                        source_ref=src_ref,
                    )
                )

    open_flags = [f for f in result.flags if f.state == "OPEN"]
    if open_flags or result.report.v0_count > 0:
        exceptions.append(
            AuditException(
                code="UNRESOLVED_AT_APPROVAL",
                severity=Severity.ERROR,
                message=(
                    f"{len(open_flags)} open OCR flag(s) and {result.report.v0_count} "
                    f"V0 cell(s) require review in OCR Workbench before final export."
                ),
            )
        )
    return rows, exceptions, detected_scale


def compute_live_ocr_verification(db_path: str, job_id: str) -> dict[str, Any] | None:
    """Query live SQLite ``ocr_job`` / ``ocr_cell`` / ``ocr_flag`` counts for export gating."""
    con = sqlite3.connect(db_path, timeout=10)
    try:
        jrow = con.execute("SELECT state FROM ocr_job WHERE id = ?", (job_id,)).fetchone()
        if jrow is None:
            return None
        open_flags = int(
            con.execute(
                "SELECT COUNT(*) FROM ocr_flag WHERE job_id = ? AND state = 'OPEN'",
                (job_id,),
            ).fetchone()[0]
        )
        v_rows = con.execute(
            "SELECT oc.verification_level, COUNT(*) FROM ocr_cell oc "
            "JOIN ocr_table ot ON ot.id = oc.table_id "
            "WHERE ot.job_id = ? GROUP BY oc.verification_level",
            (job_id,),
        ).fetchall()
        counts = {"V0": 0, "V1": 0, "V2": 0, "V3": 0, "M": 0}
        for lvl, cnt in v_rows:
            if str(lvl) in counts:
                counts[str(lvl)] = int(cnt)
        return {
            "ocr_job_id": job_id,
            "ocr_state": str(jrow[0]),
            "v0_count": counts["V0"],
            "v1_count": counts["V1"],
            "v2_count": counts["V2"],
            "v3_count": counts["V3"],
            "m_count": counts["M"],
            "open_flag_count": open_flags,
            "export_blocked": open_flags > 0 or counts["V0"] > 0,
            "workbench_url": f"/api/ocr/jobs/{job_id}/workbench",
        }
    finally:
        con.close()
