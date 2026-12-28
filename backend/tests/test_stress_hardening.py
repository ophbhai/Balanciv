"""Stress-hardening tests for extreme real-world ingestion and accounting edge cases."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from balanciv.engine.checks import run_checks
from balanciv.engine.ingest import ingest_file
from balanciv.engine.ingest.common import (
    normalize_account_code,
    normalize_excel_cell_value,
    parse_messy_amount_text,
    parse_period_label,
    period_sort_key,
    resolve_dr_cr_amount,
)
from balanciv.engine.mapping import MappingAllocation, map_ledger_rows
from balanciv.engine.model import (
    AccountingFramework,
    LedgerRow,
    SourceRef,
    Statement,
    ledger_row_from_text,
)
from balanciv.engine.ratios import compute_ratios
from balanciv.engine.statements import build_statements
from balanciv.exports.powerbi_pro import resolve_calendar_bounds, write_dim_calendar_tmdl


def _val(stmt: Statement, code: str) -> Decimal:
    fig = stmt[code].figure.value
    assert fig is not None, f"Expected value for {code}"
    return fig.amount


def _mk(period: str, code: str, name: str, dr: str, cr: str, *, row: int = 1) -> LedgerRow:
    return ledger_row_from_text(
        account_code=code,
        account_name=name,
        period=period,
        debit_text=dr,
        credit_text=cr,
        source_ref=SourceRef(file_name="stress.csv", row=row),
    )


def test_parse_messy_amounts_and_dr_cr_indicators() -> None:
    assert parse_messy_amount_text("₹1,25,00,000.50") == "12500000.5"
    assert parse_messy_amount_text("Rs. 12,500,000.50") == "12500000.5"
    assert parse_messy_amount_text("INR 50,000") == "50000"
    assert parse_messy_amount_text("$2,500.75") == "2500.75"
    assert parse_messy_amount_text("(50,000.00)") == "-50000"
    assert parse_messy_amount_text("50,000-") == "-50000"
    assert parse_messy_amount_text("\u221250,000") == "-50000"
    assert parse_messy_amount_text("-") == "0"
    assert parse_messy_amount_text("—") == "0"
    assert parse_messy_amount_text("NIL") == "0"
    assert parse_messy_amount_text("N/A") == "0"
    # Genuinely blank cells stay empty so MISSING_VALUE still fires.
    assert parse_messy_amount_text("") == ""
    assert parse_messy_amount_text("   ") == ""
    assert parse_messy_amount_text("TRUE") == "TRUE"

    assert resolve_dr_cr_amount("1,25,000.50 Dr") == ("125000.5", "0")
    assert resolve_dr_cr_amount("75,000 Cr.") == ("0", "75000")


def test_messy_indian_csv_bom_codes_blank_and_summary_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "messy_tb.csv"
    content = (
        "data_classification,fiscal_year,account_code,account_name,currency,debit_FY25,credit_FY25\n"
        "\n"
        'SYNTHETIC,FY 2024-25,0010,Cash and Cash Equivalents,INR,"₹1,25,000.50",NIL\n'
        'SYNTHETIC,FY 2024-25,A-101,Share Capital,INR,"—","Rs. 1,00,000.50"\n'
        'SYNTHETIC,FY 2024-25,GL_4001,Revenue from Operations,INR,N/A,"25,000.00"\n'
        'SYNTHETIC,FY 2024-25,,Grand Total,INR,"1,25,000.50","1,25,000.50"\n'
        "   ,   ,   ,   ,   ,   ,   \n"
    )
    csv_path.write_bytes(content.encode("utf-8-sig"))

    rows, exceptions = ingest_file(csv_path)
    assert len(rows) == 3
    codes = [r.account_code for r in rows]
    assert codes == ["0010", "A-101", "GL_4001"]
    assert rows[0].debit.value is not None
    assert rows[0].debit.value.amount == Decimal("125000.5")
    assert rows[0].credit.value is not None
    assert rows[0].credit.value.amount == Decimal("0")
    assert any(exc.code == "SUMMARY_ROW_SKIPPED" for exc in exceptions)
    checks = run_checks(rows)
    tb = next(c for c in checks if c.code == "TB_BALANCE")
    assert tb.passed


def test_messy_xlsx_float_noise_and_account_codes(tmp_path: Path) -> None:
    assert normalize_excel_cell_value(1234.5600000000002) == "1234.56"
    assert normalize_excel_cell_value(1234.5599999999999) == "1234.56"
    assert normalize_excel_cell_value(1001.0, is_code=True) == "1001"
    assert normalize_account_code("0010") == "0010"
    assert normalize_account_code("A-101") == "A-101"

    xlsx_path = tmp_path / "messy.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(
        ["fiscal_year", "account_code", "account_name", "currency", "debit_FY25", "credit_FY25"]
    )
    ws.append([None, None, None, None, None, None])
    ws.append(["FY25", 1001.0, "Cash", "INR", 1234.5600000000002, 0])
    ws.append(["FY25", "0010", "Share Capital", "INR", "(0)", 1234.5600000000002])
    ws.append(["FY25", "", "Total", "INR", 1234.56, 1234.56])
    wb.save(xlsx_path)
    wb.close()

    rows, exceptions = ingest_file(xlsx_path)
    assert [r.account_code for r in rows] == ["1001", "0010"]
    assert rows[0].debit.value is not None
    assert rows[0].debit.value.amount == Decimal("1234.56")
    assert any(exc.code == "SUMMARY_ROW_SKIPPED" for exc in exceptions)


def test_multi_year_period_parsing_and_five_year_run(tmp_path: Path) -> None:
    assert parse_period_label("FY2018-19", 4) == ("2018-04-01", "2019-03-31", 2018)
    assert parse_period_label("FY 2024-25", 4) == ("2024-04-01", "2025-03-31", 2024)
    assert parse_period_label("2024-25", 4) == ("2024-04-01", "2025-03-31", 2024)
    assert parse_period_label("FY25", 4) == ("2024-04-01", "2025-03-31", 2024)
    assert parse_period_label("2025-03-31", 4) == ("2024-04-01", "2025-03-31", 2024)
    assert parse_period_label("FY2032-33", 4) == ("2032-04-01", "2033-03-31", 2032)

    unsorted = ["FY2032-33", "FY25", "FY2018-19", "2025-03-31", "FY2019-20"]
    ordered = sorted(unsorted, key=period_sort_key)
    assert ordered[0] == "FY2018-19"
    assert ordered[1] == "FY2019-20"
    assert ordered[-1] == "FY2032-33"

    fy_labels = ["FY2018-19", "FY2019-20", "FY2020-21", "FY2021-22", "FY2022-23"]
    start_y, end_y = resolve_calendar_bounds(fy_labels, fy_start_month=4)
    assert (start_y, end_y) == (2017, 2024)
    cal_path = write_dim_calendar_tmdl(tmp_path, 4, start_year=start_y, end_year=end_y)
    cal_text = cal_path.read_text(encoding="utf-8")
    assert "DATE(2017, 4, 1)" in cal_text
    assert "DATE(2025, 3, 31)" in cal_text

    # 5-year balanced progression: +100 revenue -> +100 cash & +100 RE each year.
    rows: list[LedgerRow] = []
    cash = Decimal("500")
    opening_re = Decimal("0")
    for idx, label in enumerate(fy_labels):
        rev = Decimal("100")
        cash += rev
        rows.extend(
            [
                _mk(label, "1001", "Cash", str(cash), "0", row=idx + 1),
                _mk(label, "1101", "Trade Receivables", "0", "0", row=idx + 1),
                _mk(label, "1201", "Inventories", "0", "0", row=idx + 1),
                _mk(label, "1501", "Property Plant and Equipment", "0", "0", row=idx + 1),
                _mk(label, "2001", "Trade Payables", "0", "0", row=idx + 1),
                _mk(label, "2101", "Borrowings", "0", "0", row=idx + 1),
                _mk(label, "3001", "Share Capital", "0", "500", row=idx + 1),
                _mk(label, "3101", "Retained Earnings", "0", str(opening_re), row=idx + 1),
                _mk(label, "4001", "Revenue", "0", str(rev), row=idx + 1),
                _mk(label, "5201", "Depreciation and Amortization", "0", "0", row=idx + 1),
            ]
        )
        opening_re += rev

    prior_bs: Statement | None = None
    for idx, label in enumerate(fy_labels):
        pnl, bs, cf, checks, _e = build_statements(
            rows, framework=AccountingFramework.IND_AS_SCH_III, period=label
        )
        ratios = {r.code: r for r in compute_ratios(pnl, bs, cf, prior_bs=prior_bs)}
        if idx == 0:
            assert cf["CASH_FROM_OPERATIONS"].figure.value is None
            assert "opening balance unavailable" in ratios["ROE"].denominator_ref
        else:
            assert _val(cf, "CASH_FROM_OPERATIONS") == Decimal("100")
            assert _val(cf, "CLOSING_CASH") == _val(bs, "CASH_AND_CASH_EQUIVALENTS")
            assert all(chk.passed for chk in checks), checks
            assert "Average total equity" in ratios["ROE"].denominator_ref
        prior_bs = bs


def test_loss_making_negative_net_worth_guards_roe_and_debt_to_equity() -> None:
    rows = [
        # Opening RE = -300, Share Capital = 100, Current loss = -50 -> Equity = -250.
        # Cash = 50, Borrowings = 300 -> Assets (50) == Liabilities (300) + Equity (-250).
        _mk("FY2024-25", "1001", "Cash", "100", "0"),
        _mk("FY2024-25", "1101", "Trade Receivables", "0", "0"),
        _mk("FY2024-25", "1201", "Inventories", "0", "0"),
        _mk("FY2024-25", "1501", "Property Plant and Equipment", "0", "0"),
        _mk("FY2024-25", "2001", "Trade Payables", "0", "0"),
        _mk("FY2024-25", "2101", "Borrowings", "0", "300"),
        _mk("FY2024-25", "3001", "Share Capital", "0", "100"),
        _mk("FY2024-25", "3101", "Retained Earnings", "250", "0"),
        _mk("FY2024-25", "4001", "Revenue", "0", "100"),
        _mk("FY2024-25", "5501", "Other Operating Expenses", "150", "0"),
        _mk("FY2024-25", "5201", "Depreciation and Amortization", "0", "0"),
        # FY2025-26: Cash drops 100 -> 50 due to -50 loss. RE opening = -300.
        _mk("FY2025-26", "1001", "Cash", "50", "0"),
        _mk("FY2025-26", "1101", "Trade Receivables", "0", "0"),
        _mk("FY2025-26", "1201", "Inventories", "0", "0"),
        _mk("FY2025-26", "1501", "Property Plant and Equipment", "0", "0"),
        _mk("FY2025-26", "2001", "Trade Payables", "0", "0"),
        _mk("FY2025-26", "2101", "Borrowings", "0", "300"),
        _mk("FY2025-26", "3001", "Share Capital", "0", "100"),
        _mk("FY2025-26", "3101", "Retained Earnings", "300", "0"),
        _mk("FY2025-26", "4001", "Revenue", "0", "80"),
        _mk("FY2025-26", "5501", "Other Operating Expenses", "130", "0"),
        _mk("FY2025-26", "5201", "Depreciation and Amortization", "0", "0"),
    ]
    _p1, bs1, _cf1, _c1, _e1 = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2024-25"
    )
    pnl2, bs2, cf2, checks2, _e2 = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2025-26"
    )
    assert _val(pnl2, "NET_PROFIT") == Decimal("-50")
    assert _val(bs2, "PROFIT_AFTER_TAX") == Decimal("-50")
    assert _val(bs2, "EQUITY_TOTAL") == Decimal("-250")
    assert _val(bs2, "TOTAL_ASSETS") == _val(bs2, "TOTAL_LIABILITIES") + _val(bs2, "EQUITY_TOTAL")
    assert _val(cf2, "CF_NET_PROFIT") == Decimal("-50")
    assert _val(cf2, "CLOSING_CASH") == _val(bs2, "CASH_AND_CASH_EQUIVALENTS")
    assert all(chk.passed for chk in checks2), checks2

    ratios = {r.code: r for r in compute_ratios(pnl2, bs2, cf2, prior_bs=bs1)}
    assert ratios["ROE"].value is None
    assert any(e.code == "RATIO_NEGATIVE_OR_ZERO_EQUITY" for e in ratios["ROE"].exceptions)
    assert ratios["DEBT_TO_EQUITY"].value is None
    assert any(
        e.code == "RATIO_NEGATIVE_OR_ZERO_EQUITY" for e in ratios["DEBT_TO_EQUITY"].exceptions
    )


def test_zero_denominator_service_and_pre_revenue_firms() -> None:
    # Debt-free, zero-inventory, zero-revenue startup: zero crashes across all 15 ratios.
    rows = [
        _mk("FY2025-26", "1001", "Cash", "1000", "0"),
        _mk("FY2025-26", "1101", "Trade Receivables", "0", "0"),
        _mk("FY2025-26", "1201", "Inventories", "0", "0"),
        _mk("FY2025-26", "2001", "Trade Payables", "0", "0"),
        _mk("FY2025-26", "2101", "Borrowings", "0", "0"),
        _mk("FY2025-26", "3001", "Share Capital", "0", "1000"),
        _mk("FY2025-26", "4001", "Revenue", "0", "0"),
        _mk("FY2025-26", "5001", "Cost of Goods Sold", "0", "0"),
        _mk("FY2025-26", "5301", "Interest Expense", "0", "0"),
    ]
    pnl, bs, cf, _checks, _exc = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2025-26"
    )
    ratios = {r.code: r for r in compute_ratios(pnl, bs, cf)}
    assert len(ratios) == 15
    for code in (
        "GROSS_MARGIN",
        "EBITDA_MARGIN",
        "NET_PROFIT_MARGIN",
        "CURRENT_RATIO",
        "QUICK_RATIO",
        "CASH_RATIO",
        "INTEREST_COVERAGE",
        "INVENTORY_TURNOVER",
        "RECEIVABLES_TURNOVER",
    ):
        assert ratios[code].value is None


def test_odd_paisa_three_way_split_preserves_exact_total() -> None:
    row = _mk("FY2025-26", "5501", "Shared Overhead", "100.01", "0")
    allocs = {
        "Shared Overhead": (
            MappingAllocation("COST_OF_GOODS_SOLD", Decimal("33.33")),
            MappingAllocation("EMPLOYEE_BENEFITS", Decimal("33.33")),
            MappingAllocation("OTHER_OPERATING_EXPENSES", Decimal("33.34")),
        )
    }
    mapped, exceptions = map_ledger_rows([row], allocations=allocs)
    assert exceptions == []
    amounts = [ln.figure.value.amount for ln in mapped if ln.figure.value is not None]
    assert amounts == [Decimal("33.33"), Decimal("33.33"), Decimal("33.35")]
    assert sum(amounts, Decimal("0")) == Decimal("100.01")


def test_unbalanced_trial_balance_emits_structured_finding_without_plug() -> None:
    rows = [
        _mk("FY2025-26", "1001", "Cash", "1000", "0"),
        _mk("FY2025-26", "3001", "Share Capital", "0", "900"),
    ]
    checks = run_checks(rows)
    by_code = {chk.code: chk for chk in checks}
    assert "TB_BALANCE" in by_code and not by_code["TB_BALANCE"].passed
    assert "TRIAL_BALANCE_UNBALANCED" in by_code
    unbal = by_code["TRIAL_BALANCE_UNBALANCED"]
    assert not unbal.passed
    assert "period=FY2025-26" in unbal.message
    assert "debit_total=1000" in unbal.message
    assert "credit_total=900" in unbal.message
    assert "difference=-100" in unbal.message
    assert unbal.difference is not None
    assert unbal.difference.amount == Decimal("-100")
