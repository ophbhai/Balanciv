"""Parse Trial Balance ``.xlsx`` files into ``list[LedgerRow]`` with exact ``SourceRef``.

Uses ``openpyxl`` with ``data_only=True`` (no ``pandas``).  No ``float`` ever touches
an amount; blanks become ``None`` with ``MISSING_VALUE`` via model.py primitives.
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from balanciv.engine.ingest.common import build_ledger_row_from_texts, parse_currency
from balanciv.engine.model import LedgerRow, Scale, SourceRef


def _read_xlsx_rows(path: Path) -> tuple[str | None, list[dict[str, str]]]:
    """Read sheet title and rows from an XLSX trial balance in a single workbook load.

    Returns ``(sheet_name, rows)`` where each row dict is keyed by the normalized
    column header names (lowercased, whitespace-stripped). Boolean cell values are
    preserved as literal ``"TRUE"`` / ``"FALSE"`` text (never coerced to ``"1"`` or
    blank) so numeric fields surface an explicit ``INVALID_VALUE`` exception.
    """
    wb = load_workbook(filename=str(path), data_only=True)
    try:
        ws = wb.active
        if ws is None:
            return None, []
        sheet_name = ws.title if wb.sheetnames else None
        rows: list[dict[str, str]] = []

        # Read the header row (first row)
        header_cells = [cell.value for cell in ws[1]]
        normalized_headers = [str(h).strip().lower() if h is not None else "" for h in header_cells]

        # Read data rows
        for row in ws.iter_rows(min_row=2, values_only=True):
            row_dict: dict[str, str] = {}
            for col_idx, value in enumerate(row, start=1):
                if col_idx - 1 >= len(normalized_headers):
                    break
                h = normalized_headers[col_idx - 1]
                if value is None:
                    row_dict[h] = ""
                elif isinstance(value, bool):
                    row_dict[h] = "TRUE" if value else "FALSE"
                else:
                    row_dict[h] = str(value).strip()
            rows.append(row_dict)

        return sheet_name, rows
    finally:
        wb.close()


def ingest_xlsx(path: Path) -> tuple[list[LedgerRow], list]:
    """Ingest a ``.xlsx`` trial balance file.

    Returns ``(ledger_rows, exceptions)``.  The returned ``LedgerRow`` objects carry
    ``Figure`` values (possibly ``None`` with ``AuditException``) and exact
    ``SourceRef(file_name, sheet=..., row=..., cell=...)`` provenance
    (1-indexed row numbers, sheet name from the workbook).

    Rules enforced:
    - Blank cells become ``None`` with a ``MISSING_VALUE`` exception.
    - Unparseable cells (including booleans) become ``None`` with an ``INVALID_VALUE`` exception.
    - Unrecognized non-empty currency codes raise ``ValueError`` (never defaulted to ``INR``).
    - No ``float`` ever touches an amount; ``Decimal`` is used directly from text.
    - Each row's ``period`` is set from the ``fiscal_year`` column value.
    """
    sheet_name, rows_data = _read_xlsx_rows(path)
    file_name = path.name

    result_rows: list[LedgerRow] = []
    all_exceptions: list = []

    for idx, row in enumerate(rows_data, start=2):  # header occupies Excel row 1
        # Get core fields (row keys are lowercased headers)
        data_classification = row.get("data_classification", "").strip()
        fiscal_year_raw = row.get("fiscal_year", "").strip()
        account_code = row.get("account_code", "").strip()
        account_name = row.get("account_name", "").strip()
        currency_str = row.get("currency", "").strip()

        # Build source ref: file_name + sheet + row number (1-indexed)
        source_ref = SourceRef(
            file_name=file_name,
            sheet=sheet_name,
            row=idx,
        )
        currency = parse_currency(currency_str, source_ref=source_ref)

        # Period is the fiscal_year value
        period = fiscal_year_raw if fiscal_year_raw else data_classification

        # Determine which debit/credit columns to use based on fiscal_year
        year_suffix = fiscal_year_raw[-2:]
        debit_col = "debit_fy" + year_suffix
        credit_col = "credit_fy" + year_suffix
        debit_text = row.get(debit_col, "").strip() if debit_col in row else ""
        credit_text = row.get(credit_col, "").strip() if credit_col in row else ""

        # Build the LedgerRow using the model primitive
        ledger_row = build_ledger_row_from_texts(
            account_code=account_code,
            account_name=account_name,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=source_ref,
            currency=currency,
            scale=Scale.UNITS,
        )
        result_rows.append(ledger_row)

        # Collect any exceptions from the row's figures
        all_exceptions.extend(ledger_row.exceptions)

    return result_rows, all_exceptions
