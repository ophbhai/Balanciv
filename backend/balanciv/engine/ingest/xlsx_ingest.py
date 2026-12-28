"""Parse Trial Balance & Published Statement ``.xlsx`` / ``.xls`` workbooks.

Uses ``openpyxl`` (``data_only=True``) for ``.xlsx`` and ``xlrd`` for legacy ``.xls``.
Supports multi-sheet workbooks, strips binary float noise, preserves alphanumeric and
leading-zero account codes, skips blank separator and summary rows, assigns
deterministic ``AUTO_<hash8>`` codes when blank, and auto-detects comparative
Published Statement layouts without Debit/Credit columns.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import xlrd  # type: ignore[import-untyped]
from openpyxl import load_workbook

from balanciv.engine.ingest.common import (
    ACCOUNT_CODE_ALIASES,
    ACCOUNT_GROUP_ALIASES,
    ACCOUNT_NAME_ALIASES,
    CREDIT_ALIASES,
    CURRENCY_ALIASES,
    DEBIT_ALIASES,
    PERIOD_ALIASES,
    IngestResult,
    SourceFormat,
    build_ledger_row_from_texts,
    build_published_statement_row,
    canonicalize_period_label,
    detect_currency_from_text,
    detect_scale_from_text,
    extract_header_scale,
    extract_period_columns,
    extract_period_from_text_or_filename,
    extract_period_year_suffix,
    is_memo_row,
    is_statement_subtotal_label,
    is_summary_row,
    normalize_account_code,
    normalize_excel_cell_value,
    parse_currency,
    parse_messy_amount_text,
    resolve_dr_cr_amount,
    resolve_published_statement_columns,
    synthetic_account_code,
)
from balanciv.engine.model import AuditException, LedgerRow, Scale, Severity, SourceRef

_NUMERIC_PLAIN_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_NON_FINANCIAL_SHEET_RE = re.compile(
    r"\b(?:cover|contents|index|toc|overview|ratios?|kpis?|notes?|metadata|readme|instructions?)\b",
    re.IGNORECASE,
)
_FINANCIAL_SHEET_ALLOW_RE = re.compile(
    r"(?:profit|loss|p&l|income|balance\s*sheet|cash\s*flow|cashflow|trial\s*balance|ledger|statement)",
    re.IGNORECASE,
)


def _is_non_financial_sheet_name(sheet_name: str) -> bool:
    return bool(
        _NON_FINANCIAL_SHEET_RE.search(sheet_name)
        and not _FINANCIAL_SHEET_ALLOW_RE.search(sheet_name)
    )


def _has_header_label_text(text_row: Sequence[str], period_col_indices: set[int]) -> bool:
    for idx, cell in enumerate(text_row):
        if idx in period_col_indices:
            continue
        cleaned = cell.strip()
        if cleaned and re.search(r"[A-Za-z]{2,}", cleaned):
            return True
    return False


def _norm_key(header: str) -> str:
    return " ".join(header.strip().lower().split())


def _lookup_alias(row: dict[str, str], aliases: tuple[str, ...]) -> str:
    for alias in aliases:
        if alias in row:
            return row[alias].strip()
    return ""


def _read_xlsx_sheets(path: Path) -> list[tuple[str, list[list[object]]]]:
    wb = load_workbook(filename=str(path), data_only=True)
    try:
        sheets: list[tuple[str, list[list[object]]]] = []
        for name in wb.sheetnames:
            ws = wb[name]
            rows: list[list[object]] = [
                list(row) for row in ws.iter_rows(values_only=True)
            ]
            if any(cell is not None and str(cell).strip() for row in rows for cell in row):
                sheets.append((name, rows))
        return sheets
    finally:
        wb.close()


def _read_xls_sheets(path: Path) -> list[tuple[str, list[list[object]]]]:
    try:
        book = xlrd.open_workbook(filename=str(path))
    except xlrd.biffh.XLRDError as exc:
        raise ValueError(f"Invalid legacy .xls workbook {path.name!r}: {exc}") from exc
    sheets: list[tuple[str, list[list[object]]]] = []
    for sheet in book.sheets():
        rows: list[list[object]] = []
        for r_idx in range(sheet.nrows):
            row_vals: list[object] = []
            for c_idx in range(sheet.ncols):
                cell = sheet.cell(r_idx, c_idx)
                if cell.ctype == xlrd.XL_CELL_EMPTY:
                    row_vals.append(None)
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    yr, mo, dy, _hr, _mi, _sc = xlrd.xldate_as_tuple(
                        cell.value, book.datemode
                    )
                    row_vals.append(date(yr, mo, dy).isoformat())
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    row_vals.append(bool(cell.value))
                else:
                    row_vals.append(cell.value)
            rows.append(row_vals)
        if any(cell is not None and str(cell).strip() for row in rows for cell in row):
            sheets.append((sheet.name, rows))
    return sheets


def _extract_debit_credit(row: dict[str, str], fiscal_year_raw: str) -> tuple[str, str]:
    year_suffix = extract_period_year_suffix(fiscal_year_raw)
    debit_col = f"debit_fy{year_suffix}"
    credit_col = f"credit_fy{year_suffix}"
    if debit_col in row or credit_col in row:
        return row.get(debit_col, "").strip(), row.get(credit_col, "").strip()
    debit_val = _lookup_alias(row, DEBIT_ALIASES)
    credit_val = _lookup_alias(row, CREDIT_ALIASES)
    has_dr_cr_col = any(k in DEBIT_ALIASES or k in CREDIT_ALIASES for k in row)
    if has_dr_cr_col:
        return debit_val, credit_val
    for single_col in ("amount", "balance", "closing balance", "closing_balance"):
        if single_col in row:
            return resolve_dr_cr_amount(row[single_col])
    return "", ""


def _is_tb_header_row(headers: Sequence[str]) -> bool:
    low = [_norm_key(extract_header_scale(h)[0]) for h in headers if h.strip()]
    if any(h.startswith("debit_fy") or h.startswith("credit_fy") for h in low):
        return True
    has_dr = any(h in DEBIT_ALIASES or "debit" in h for h in low)
    has_cr = any(h in CREDIT_ALIASES or "credit" in h for h in low)
    if has_dr and has_cr:
        return True
    return any(h in ACCOUNT_NAME_ALIASES or h in ACCOUNT_CODE_ALIASES for h in low) and (
        has_dr or has_cr or "amount" in low or "balance" in low
    )


def _parse_sheet_matrix(
    sheet_name: str,
    raw_rows: list[list[object]],
    *,
    file_name: str,
) -> tuple[list[LedgerRow], list[AuditException], str | None, Scale]:
    if not raw_rows:
        return [], [], None, Scale.UNITS

    header_idx: int | None = None
    mode: str | None = None
    period_cols: list[tuple[int, str]] = []
    for idx, raw_row in enumerate(raw_rows[:15]):
        text_row = [normalize_excel_cell_value(cell) for cell in raw_row]
        if not any(cell.strip() for cell in text_row):
            continue
        if _is_tb_header_row(text_row):
            header_idx = idx
            mode = "TRIAL_BALANCE"
            break
    if header_idx is None:
        if _is_non_financial_sheet_name(sheet_name):
            return [], [], None, Scale.UNITS
        for idx, raw_row in enumerate(raw_rows[:15]):
            text_row = [normalize_excel_cell_value(cell) for cell in raw_row]
            if len([cell for cell in text_row if cell.strip()]) < 2:
                continue
            found_periods = extract_period_columns(text_row)
            if not found_periods:
                continue
            p_indices = {p_idx for p_idx, _label in found_periods}
            # Require a real header row (text label column header or 2+ valid periods).
            if len(found_periods) >= 2 or _has_header_label_text(text_row, p_indices):
                header_idx = idx
                mode = "PUBLISHED_STATEMENT"
                period_cols = found_periods
                break

    if header_idx is None or mode is None:
        return [], [], None, Scale.UNITS

    banner_text = " ".join(
        normalize_excel_cell_value(cell)
        for row in raw_rows[: header_idx + 1]
        for cell in row
        if cell is not None
    )
    detected_scale = detect_scale_from_text(banner_text)
    detected_currency = detect_currency_from_text(banner_text)
    banner_period = extract_period_from_text_or_filename(banner_text, file_name)
    raw_headers = [normalize_excel_cell_value(cell) for cell in raw_rows[header_idx]]
    headers: list[str] = []
    source_scale = detected_scale
    for raw_h in raw_headers:
        base_h, h_scale = extract_header_scale(raw_h)
        headers.append(base_h)
        if h_scale is not None and h_scale is not Scale.UNITS and source_scale is Scale.UNITS:
            source_scale = h_scale
    norm_headers = [_norm_key(h) for h in headers]
    has_period_col = bool(set(norm_headers) & set(PERIOD_ALIASES))
    is_standard_fixture_schema = header_idx == 0 and "data_classification" in norm_headers

    result_rows: list[LedgerRow] = []
    all_exceptions: list[AuditException] = []

    if mode == "PUBLISHED_STATEMENT":
        first_period_idx = period_cols[0][0]
        data_text_rows = [
            [normalize_excel_cell_value(cell) for cell in raw_row]
            for raw_row in raw_rows[header_idx + 1 :]
        ]
        label_idx, code_idx, _note_idx = resolve_published_statement_columns(
            raw_headers, data_text_rows, first_period_idx
        )
        for row_num, (raw_row, text_cells) in enumerate(
            zip(raw_rows[header_idx + 1 :], data_text_rows, strict=False),
            start=header_idx + 2,
        ):
            if not any(c.strip() for c in text_cells):
                continue
            label = text_cells[label_idx].strip() if label_idx < len(text_cells) else ""
            if not label:
                continue
            if is_memo_row(label):
                all_exceptions.append(
                    AuditException(
                        code="MEMO_ROW_SKIPPED",
                        severity=Severity.INFO,
                        message=(
                            f"Skipped informational memo row {label!r} at "
                            f"{file_name}!{sheet_name}:{row_num}."
                        ),
                        source_ref=SourceRef(file_name=file_name, sheet=sheet_name, row=row_num),
                    )
                )
                continue
            if is_statement_subtotal_label(label) or is_summary_row("", label):
                continue
            code_override = (
                normalize_excel_cell_value(raw_row[code_idx], is_code=True)
                if code_idx is not None and code_idx < len(raw_row)
                else ""
            ) or None
            source_ref = SourceRef(file_name=file_name, sheet=sheet_name, row=row_num)
            for p_col, period_label in period_cols:
                if p_col >= len(raw_row):
                    continue
                raw_val = normalize_excel_cell_value(raw_row[p_col]).strip()
                if not raw_val:
                    continue
                normalized = parse_messy_amount_text(raw_val)
                if normalized == raw_val and not _NUMERIC_PLAIN_RE.match(normalized):
                    continue
                ledger_row = build_published_statement_row(
                    account_name=label,
                    period=period_label,
                    raw_amount_text=raw_val,
                    source_ref=source_ref,
                    currency=detected_currency,
                    scale=source_scale,
                    account_code_override=code_override,
                )
                result_rows.append(ledger_row)
                all_exceptions.extend(ledger_row.exceptions)
        return result_rows, all_exceptions, "PUBLISHED_STATEMENT", source_scale

    code_col_indices = {
        idx for idx, header in enumerate(norm_headers) if header in ACCOUNT_CODE_ALIASES
    }
    for row_num, raw_row in enumerate(raw_rows[header_idx + 1 :], start=header_idx + 2):
        row: dict[str, str] = {}
        for col_idx, value in enumerate(raw_row):
            if col_idx >= len(norm_headers):
                break
            row[norm_headers[col_idx]] = normalize_excel_cell_value(
                value, is_code=(col_idx in code_col_indices)
            )
        if not any(value.strip() for value in row.values()):
            continue

        fiscal_year_raw = _lookup_alias(row, PERIOD_ALIASES)
        if not fiscal_year_raw and not has_period_col:
            fiscal_year_raw = banner_period
        account_code = normalize_account_code(_lookup_alias(row, ACCOUNT_CODE_ALIASES))
        account_name = _lookup_alias(row, ACCOUNT_NAME_ALIASES)
        account_group = _lookup_alias(row, ACCOUNT_GROUP_ALIASES)
        currency_str = _lookup_alias(row, CURRENCY_ALIASES)
        source_ref = SourceRef(file_name=file_name, sheet=sheet_name, row=row_num)

        if is_summary_row(account_code, account_name):
            all_exceptions.append(
                AuditException(
                    code="SUMMARY_ROW_SKIPPED",
                    severity=Severity.INFO,
                    message=(
                        f"Skipped summary row {account_name!r} at {source_ref.location} "
                        "to prevent double-counting the trial balance."
                    ),
                    source_ref=source_ref,
                )
            )
            continue

        if not account_name and not account_code:
            continue

        currency = parse_currency(currency_str, source_ref=source_ref)
        period = canonicalize_period_label(fiscal_year_raw) if fiscal_year_raw else ""
        debit_text, credit_text = _extract_debit_credit(row, fiscal_year_raw)

        # Skip section-header rows (label present, no numeric values at all).
        non_label_values = [
            v.strip()
            for k, v in row.items()
            if k not in ACCOUNT_NAME_ALIASES
            and k not in ACCOUNT_CODE_ALIASES
            and k not in PERIOD_ALIASES
            and k not in CURRENCY_ALIASES
            and k not in ACCOUNT_GROUP_ALIASES
        ]
        if not any(non_label_values):
            continue

        if not is_standard_fixture_schema:
            if not debit_text.strip() and credit_text.strip():
                debit_text = "0"
            elif not credit_text.strip() and debit_text.strip():
                credit_text = "0"

        if not account_code and account_name:
            account_code = synthetic_account_code(account_name)
            all_exceptions.append(
                AuditException(
                    code="SYNTHETIC_ACCOUNT_CODE",
                    severity=Severity.INFO,
                    message=(
                        f"Assigned deterministic synthetic code {account_code} "
                        f"for {account_name!r} at {source_ref.location}."
                    ),
                    source_ref=source_ref,
                )
            )

        ledger_row = build_ledger_row_from_texts(
            account_code=account_code,
            account_name=account_name or account_code,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=source_ref,
            currency=currency,
            scale=source_scale,
            account_group=account_group,
        )
        result_rows.append(ledger_row)
        all_exceptions.extend(ledger_row.exceptions)

    return result_rows, all_exceptions, "TRIAL_BALANCE", source_scale


def ingest_spreadsheet_document(path: Path) -> IngestResult:
    """Ingest a ``.xlsx`` or legacy ``.xls`` workbook across all relevant sheets."""
    ext = path.suffix.casefold()
    source_format: SourceFormat = "XLS" if ext == ".xls" else "XLSX"
    sheets = _read_xls_sheets(path) if ext == ".xls" else _read_xlsx_sheets(path)
    file_name = path.name

    tb_rows: list[LedgerRow] = []
    tb_exc: list[AuditException] = []
    pub_rows: list[LedgerRow] = []
    pub_exc: list[AuditException] = []
    pub_scale = Scale.UNITS

    tb_scale = Scale.UNITS
    for sheet_name, raw_rows in sheets:
        s_rows, s_exc, s_mode, s_scale = _parse_sheet_matrix(
            sheet_name, raw_rows, file_name=file_name
        )
        if s_mode == "TRIAL_BALANCE" and s_rows:
            tb_rows.extend(s_rows)
            tb_exc.extend(s_exc)
            if s_scale is not Scale.UNITS:
                tb_scale = s_scale
        elif s_mode == "PUBLISHED_STATEMENT" and s_rows:
            pub_rows.extend(s_rows)
            pub_exc.extend(s_exc)
            if s_scale is not Scale.UNITS:
                pub_scale = s_scale

    if tb_rows:
        return IngestResult(
            rows=tuple(tb_rows),
            exceptions=tuple(tb_exc),
            source_format=source_format,
            document_mode="TRIAL_BALANCE",
            detected_scale=tb_scale,
        )
    if pub_rows:
        return IngestResult(
            rows=tuple(pub_rows),
            exceptions=tuple(pub_exc),
            source_format=source_format,
            document_mode="PUBLISHED_STATEMENT",
            detected_scale=pub_scale,
        )
    return IngestResult(
        rows=(),
        exceptions=(),
        source_format=source_format,
        document_mode="TRIAL_BALANCE",
        detected_scale=Scale.UNITS,
    )


def ingest_xlsx(path: Path) -> tuple[list[LedgerRow], list[AuditException]]:
    """Ingest a ``.xlsx`` or ``.xls`` file returning ``(ledger_rows, exceptions)``."""
    res = ingest_spreadsheet_document(path)
    return list(res.rows), list(res.exceptions)
