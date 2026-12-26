"""Parse Trial Balance ``.csv`` files into ``list[LedgerRow]`` with exact ``SourceRef``.

Uses pure ``csv`` stdlib + model.py primitives. No ``float`` ever touches an amount;
blanks become ``None`` with ``MISSING_VALUE``.
"""

from __future__ import annotations

import csv
from pathlib import Path

from balanciv.engine.ingest.common import build_ledger_row_from_texts
from balanciv.engine.model import LedgerRow, Scale, SourceRef
from balanciv.engine.money import Currency


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    """Read a CSV trial balance and return a list of row dicts keyed by header names."""
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    return rows


def ingest_csv(path: Path) -> tuple[list[LedgerRow], list]:
    """Ingest a ``.csv`` trial balance file.

    Returns ``(ledger_rows, exceptions)``.  The returned ``LedgerRow`` objects carry
    ``Figure`` values (possibly ``None`` with ``AuditException``) and exact
    ``SourceRef(file_name, row=...)`` provenance (1-indexed row numbers).

    Rules enforced:
    - Blank cells become ``None`` with a ``MISSING_VALUE`` exception.
    - Unparseable cells become ``None`` with an ``INVALID_VALUE`` exception.
    - No ``float`` ever touches an amount; ``Decimal`` is used directly from text.
    - Each row's ``period`` is set from the ``fiscal_year`` column value.
    """
    rows_data = _read_csv_rows(path)
    file_name = path.name
    result_rows: list[LedgerRow] = []
    all_exceptions: list = []

    for idx, row in enumerate(rows_data, start=1):  # 1-indexed row numbers
        # Get core fields
        data_classification = row.get("data_classification", "").strip()
        fiscal_year_raw = row.get("fiscal_year", "").strip()
        account_code = row.get("account_code", "").strip()
        account_name = row.get("account_name", "").strip()
        currency_str = row.get("currency", "INR").strip()

        # Map currency string to enum
        try:
            currency = Currency[currency_str]
        except KeyError:
            currency = Currency.INR

        # Period is the fiscal_year value (e.g. "FY2024-25", "FY2025-26")
        period = fiscal_year_raw if fiscal_year_raw else data_classification

        # Determine which debit/credit columns to use based on fiscal_year.
        # fiscal_year values look like "FY2024-25" or "FY2025-26": the ending year
        # ("25", "26") selects the matching debit_FYxx/credit_FYxx columns.
        year_suffix = fiscal_year_raw[-2:]
        if "debit_FY" + year_suffix in row:
            debit_text = row.get("debit_FY" + year_suffix, "").strip()
            credit_text = row.get("credit_FY" + year_suffix, "").strip()
        else:
            # Fallback: check column presence (shouldn't happen for valid TB files)
            debit_text = ""
            credit_text = ""

        # Build source ref: file_name + row number (1-indexed)
        source_ref = SourceRef(file_name=file_name, row=idx)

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