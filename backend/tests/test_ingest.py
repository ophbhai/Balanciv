"""Ingest tests for Phase 1, Module 2: Deterministic Trial Balance Ingest.

Verifies CSV, XLSX, and TallyPrime XML ingestion with exact SourceRef provenance,
balanced totals, MISSING_VALUE handling, and rejection of unsupported extensions.

All tests stay within the engine boundary: no ``anthropic``, ``fastapi``,
``sqlite3``, network, or env imports in ``engine/``.
"""

from __future__ import annotations

import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from balanciv.engine.ingest import ingest_file
from balanciv.engine.model import exception_codes

FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "backend" / "tests" / "fixtures"


def _get_fixture(name: str) -> Path:
    return FIXTURES_DIR / name


def _row_totals(rows: list) -> dict[str, tuple[Decimal, Decimal]]:
    """Return {period: (total_debit, total_credit)} from a list of LedgerRows."""
    totals: dict[str, tuple[Decimal, Decimal]] = {}
    for r in rows:
        period = r.period
        d_raw = r.debit.value
        c_raw = r.credit.value
        d = d_raw.amount if d_raw is not None else Decimal("0")
        c = c_raw.amount if c_raw is not None else Decimal("0")
        if period not in totals:
            totals[period] = (Decimal("0"), Decimal("0"))
        td, tc = totals[period]
        totals[period] = (td + d, tc + c)
    return totals


def test_ingest_valid_csv():
    """Valid CSV parses with zero exceptions and balanced FY25/FY26 totals."""
    path = _get_fixture("indian_sme_tb_valid.csv")
    rows, exceptions = ingest_file(path)
    assert len(exceptions) == 0, f"Expected 0 exceptions, got {len(exceptions)}"
    assert len(rows) > 0, "Expected at least one LedgerRow"
    totals = _row_totals(rows)
    assert "FY2024-25" in totals
    assert "FY2025-26" in totals
    fy25_debit, fy25_credit = totals["FY2024-25"]
    fy26_debit, fy26_credit = totals["FY2025-26"]
    assert fy25_debit == fy25_credit, f"FY25 imbalance: {fy25_debit} vs {fy25_credit}"
    assert fy26_debit == fy26_credit, f"FY26 imbalance: {fy26_debit} vs {fy26_credit}"


def test_ingest_valid_xlsx():
    """Valid XLSX parses with zero exceptions and balanced FY25/FY26 totals."""
    path = _get_fixture("indian_sme_tb_valid.xlsx")
    rows, exceptions = ingest_file(path)
    assert len(exceptions) == 0, f"Expected 0 exceptions, got {len(exceptions)}"
    assert len(rows) > 0, "Expected at least one LedgerRow"
    assert rows[0].source_ref.row == 2
    totals = _row_totals(rows)
    assert "FY2024-25" in totals
    assert "FY2025-26" in totals
    fy25_debit, fy25_credit = totals["FY2024-25"]
    fy26_debit, fy26_credit = totals["FY2025-26"]
    assert fy25_debit == fy25_credit, f"FY25 imbalance: {fy25_debit} vs {fy25_credit}"
    assert fy26_debit == fy26_credit, f"FY26 imbalance: {fy26_debit} vs {fy26_credit}"


def test_ingest_edge_cases():
    """Edge-case CSV preserves None on Repairs FY26 debit, credits exceed debits by 2500."""
    path = _get_fixture("indian_sme_tb_edge_cases.csv")
    rows, exceptions = ingest_file(path)
    repairs_rows = [r for r in rows if "Repairs and Maintenance" in r.account_name]
    assert len(repairs_rows) == 1
    repairs = repairs_rows[0]
    assert repairs.debit.value is None
    debit_exceptions = [e for e in repairs.debit.exceptions if e.code == "MISSING_VALUE"]
    assert len(debit_exceptions) == 1
    src = debit_exceptions[0].source_ref
    assert src is not None
    assert src.file_name == "indian_sme_tb_edge_cases.csv"
    assert src.row == 31
    totals = _row_totals(rows)
    assert "FY2025-26" in totals
    fy26_debit, fy26_credit = totals["FY2025-26"]
    difference = fy26_credit - fy26_debit
    assert difference == Decimal("2500"), f"Expected 2500 diff, got {difference}"


def test_ingest_tally_xml():
    """Tally XML parses cleanly with balanced totals."""
    path = _get_fixture("tally_tb_sample.xml")
    rows, exceptions = ingest_file(path)
    codes_map = exception_codes()
    error_exceptions = [e for e in exceptions if codes_map.get(e.code) == "ERROR"]
    assert len(error_exceptions) == 0
    assert len(rows) > 0
    totals = _row_totals(rows)
    for period, (d, c) in totals.items():
        assert d == c, f"Tally XML period {period} imbalance: {d} vs {c}"


def test_ingest_unsupported_extension():
    """ingest_file rejects unsupported file extensions cleanly."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as tmp:
        tmp.write("not a trial balance")
        tmp_path = Path(tmp.name)
    try:
        with pytest.raises(ValueError, match="Unsupported file extension"):
            ingest_file(tmp_path)
    finally:
        os.unlink(tmp_path)


def test_ingest_xlsx_boolean_cell_surfaces_invalid_value(tmp_path: Path) -> None:
    """Boolean cells in XLSX debit/credit columns must raise INVALID_VALUE, never 1/blank."""
    from openpyxl import Workbook

    xlsx_path = tmp_path / "bool_cells.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Trial Balance"
    ws.append(
        [
            "data_classification",
            "fiscal_year",
            "account_code",
            "account_name",
            "currency",
            "debit_FY26",
            "credit_FY26",
        ]
    )
    ws.append(["SYNTHETIC", "FY2025-26", "1001", "Cash", "INR", True, False])
    wb.save(xlsx_path)
    wb.close()

    rows, exceptions = ingest_file(xlsx_path)
    assert len(rows) == 1
    assert rows[0].source_ref.sheet == "Trial Balance"
    assert rows[0].debit.value is None
    assert rows[0].credit.value is None
    assert [exc.code for exc in exceptions] == ["INVALID_VALUE", "INVALID_VALUE"]


def test_ingest_rejects_unrecognized_currency_across_formats(tmp_path: Path) -> None:
    """Explicit unrecognized currency codes must raise ValueError instead of defaulting to INR."""
    from openpyxl import Workbook

    csv_path = tmp_path / "bad_currency.csv"
    csv_path.write_text(
        "data_classification,fiscal_year,account_code,account_name,currency,debit_FY26,credit_FY26\n"
        "SYNTHETIC,FY2025-26,1001,Cash,XYZ,100,0\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unrecognized currency code 'XYZ'"):
        ingest_file(csv_path)

    xlsx_path = tmp_path / "bad_currency.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(
        [
            "data_classification",
            "fiscal_year",
            "account_code",
            "account_name",
            "currency",
            "debit_FY26",
            "credit_FY26",
        ]
    )
    ws.append(["SYNTHETIC", "FY2025-26", "1001", "Cash", "XYZ", "100", "0"])
    wb.save(xlsx_path)
    wb.close()
    with pytest.raises(ValueError, match="Unrecognized currency code 'XYZ'"):
        ingest_file(xlsx_path)

    xml_path = tmp_path / "bad_currency.xml"
    xml_path.write_text(
        "<TrialBalance><LedgerEntries><LedgerEntry>"
        "<Code>1001</Code><Name>Cash</Name><Currency>XYZ</Currency>"
        "<Debit_FY25>100</Debit_FY25><Credit_FY25>0</Credit_FY25>"
        "<Debit_FY26>100</Debit_FY26><Credit_FY26>0</Credit_FY26>"
        "</LedgerEntry></LedgerEntries></TrialBalance>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unrecognized currency code 'XYZ'"):
        ingest_file(xml_path)
