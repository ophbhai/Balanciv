"""End-to-end coverage for Phase 1 Module 3 statement generation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from balanciv.engine.checks import run_checks
from balanciv.engine.ingest import ingest_file
from balanciv.engine.mapping import AccountingFrameworkMaps, map_ledger_rows
from balanciv.engine.model import (
    AccountingFramework,
    LedgerRow,
    SourceRef,
    Statement,
    ledger_row_from_text,
)
from balanciv.engine.statements import build_statements

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _value(statement: Statement, code: str) -> Decimal:
    line = statement[code]
    assert line.figure.value is not None
    return line.figure.value.amount


def test_valid_fixture_builds_auditable_statements_and_passes_checks() -> None:
    rows, ingest_exceptions = ingest_file(FIXTURES_DIR / "indian_sme_tb_valid.csv")
    assert ingest_exceptions == []

    pnl_2024, bs_2024, _cf_2024, _checks_2024, _exceptions_2024 = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2024-25"
    )
    assert _value(pnl_2024, "NET_PROFIT") == Decimal("1500000")
    assert _value(bs_2024, "TOTAL_ASSETS") == Decimal("10000000")
    assert _value(bs_2024, "TOTAL_LIABILITIES") + _value(bs_2024, "EQUITY_TOTAL") == Decimal(
        "10000000"
    )

    pnl, bs, cf, checks, exceptions = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2025-26"
    )
    assert _value(pnl, "NET_PROFIT") == Decimal("2000000")
    assert _value(bs, "TOTAL_ASSETS") == Decimal("11850000")
    assert _value(bs, "TOTAL_LIABILITIES") + _value(bs, "EQUITY_TOTAL") == Decimal("11850000")
    assert _value(cf, "CASH_FROM_OPERATIONS") == Decimal("2370000")
    assert _value(cf, "CASH_USED_INVESTING") == Decimal("-800000")
    assert _value(cf, "CASH_FROM_FINANCING") == Decimal("-620000")
    assert _value(cf, "NET_CHANGE_IN_CASH") == Decimal("950000")
    assert _value(cf, "CLOSING_CASH") - _value(cf, "OPENING_CASH") == Decimal("950000")
    assert _value(cf, "CLOSING_CASH") == _value(bs, "CASH_AND_CASH_EQUIVALENTS")

    assert all(check.passed for check in checks), checks
    assert exceptions == []
    for statement in (pnl, bs, cf):
        for statement_line in statement.lines:
            assert statement_line.figure.trace is not None, statement_line.code
            assert statement_line.figure.source_refs, statement_line.code


def test_indirect_cash_flow_leaf_sums_and_ind_as_7_vs_ias_7() -> None:
    rows, ingest_exceptions = ingest_file(FIXTURES_DIR / "indian_sme_tb_valid.csv")
    assert ingest_exceptions == []

    # Year 1 has no prior BS: closing cash present, flow lines remain None (never fabricated 0).
    _p1, bs_1, cf_1, _c1, _e1 = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2024-25"
    )
    assert _value(cf_1, "CLOSING_CASH") == _value(bs_1, "CASH_AND_CASH_EQUIVALENTS")
    assert cf_1["CASH_FROM_OPERATIONS"].figure.value is None
    assert cf_1["NET_CHANGE_IN_CASH"].figure.value is None
    assert all(not ln.code.startswith("CF_") for ln in cf_1.lines)

    # Ind AS 7 (default for IND_AS_SCH_III): interest paid shifted to Financing.
    _pi, bs_ind, cf_ind, checks_ind, _ei = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2025-26"
    )
    assert all(chk.passed for chk in checks_ind), checks_ind
    cfo_ind_leaves = (
        "CF_NET_PROFIT",
        "CF_DEPRECIATION_ADD_BACK",
        "CF_INTEREST_ADD_BACK",
        "CF_CHANGE_RECEIVABLES",
        "CF_CHANGE_INVENTORIES",
        "CF_CHANGE_PAYABLES",
    )
    assert sum((_value(cf_ind, c) for c in cfo_ind_leaves), Decimal("0")) == _value(
        cf_ind, "CASH_FROM_OPERATIONS"
    )
    assert _value(cf_ind, "CF_INTEREST_ADD_BACK") == Decimal("220000")
    assert _value(cf_ind, "CF_CAPEX_PPE") == _value(cf_ind, "CASH_USED_INVESTING")
    cff_ind_leaves = ("CF_BORROWINGS_CHANGE", "CF_INTEREST_PAID")
    assert sum((_value(cf_ind, c) for c in cff_ind_leaves), Decimal("0")) == _value(
        cf_ind, "CASH_FROM_FINANCING"
    )
    assert _value(cf_ind, "CF_INTEREST_PAID") == Decimal("-220000")
    assert (
        _value(cf_ind, "CASH_FROM_OPERATIONS")
        + _value(cf_ind, "CASH_USED_INVESTING")
        + _value(cf_ind, "CASH_FROM_FINANCING")
        == _value(cf_ind, "NET_CHANGE_IN_CASH")
    )
    assert (
        _value(cf_ind, "OPENING_CASH") + _value(cf_ind, "NET_CHANGE_IN_CASH")
        == _value(cf_ind, "CLOSING_CASH")
        == _value(bs_ind, "CASH_AND_CASH_EQUIVALENTS")
    )

    # IFRS (IAS 7 default): interest stays in Operating; net cash change identical.
    _pf, bs_ifrs, cf_ifrs, checks_ifrs, _ef = build_statements(
        rows, framework=AccountingFramework.IFRS, period="FY2025-26"
    )
    assert all(chk.passed for chk in checks_ifrs), checks_ifrs
    assert "CF_INTEREST_ADD_BACK" not in {ln.code for ln in cf_ifrs.lines}
    assert "CF_INTEREST_PAID" not in {ln.code for ln in cf_ifrs.lines}
    assert _value(cf_ifrs, "CASH_FROM_OPERATIONS") == Decimal("2150000")
    assert _value(cf_ifrs, "CASH_FROM_FINANCING") == Decimal("-400000")
    assert _value(cf_ifrs, "NET_CHANGE_IN_CASH") == _value(cf_ind, "NET_CHANGE_IN_CASH")
    assert (
        _value(cf_ifrs, "OPENING_CASH") + _value(cf_ifrs, "NET_CHANGE_IN_CASH")
        == _value(cf_ifrs, "CLOSING_CASH")
        == _value(bs_ifrs, "CASH_AND_CASH_EQUIVALENTS")
    )


def test_indirect_cash_flow_includes_dividends_intangibles_and_share_capital() -> None:
    def _mk(period: str, code: str, name: str, dr: str, cr: str) -> LedgerRow:
        return ledger_row_from_text(
            account_code=code,
            account_name=name,
            period=period,
            debit_text=dr,
            credit_text=cr,
            source_ref=SourceRef(file_name="div.csv", row=1),
        )

    rows = [
        # FY2024-25: Assets = Cash 100 + Intang 50 + PPE 150 = 300; Eq = SC 100 + RE 100 + PAT 100
        _mk("FY2024-25", "1001", "Cash", "100", "0"),
        _mk("FY2024-25", "1101", "Trade Receivables", "0", "0"),
        _mk("FY2024-25", "1201", "Inventories", "0", "0"),
        _mk("FY2024-25", "1501", "Property Plant and Equipment", "150", "0"),
        _mk("FY2024-25", "1601", "Intangible Assets", "50", "0"),
        _mk("FY2024-25", "2001", "Trade Payables", "0", "0"),
        _mk("FY2024-25", "2101", "Borrowings", "0", "0"),
        _mk("FY2024-25", "3001", "Share Capital", "0", "100"),
        _mk("FY2024-25", "3101", "Retained Earnings", "0", "100"),
        _mk("FY2024-25", "4001", "Revenue", "0", "100"),
        # FY2025-26: +20 intangibles (-20 CFI), +30 share capital (+30 CFF),
        # RE roll-forward: 100 + 100 = 200 expected, 160 actual -> dividend paid = -40 CFF,
        # PAT = 50 -> Cash = 100 + 50 - 20 + 30 - 40 = 120.
        _mk("FY2025-26", "1001", "Cash", "120", "0"),
        _mk("FY2025-26", "1101", "Trade Receivables", "0", "0"),
        _mk("FY2025-26", "1201", "Inventories", "0", "0"),
        _mk("FY2025-26", "1501", "Property Plant and Equipment", "150", "0"),
        _mk("FY2025-26", "1601", "Intangible Assets", "70", "0"),
        _mk("FY2025-26", "2001", "Trade Payables", "0", "0"),
        _mk("FY2025-26", "2101", "Borrowings", "0", "0"),
        _mk("FY2025-26", "3001", "Share Capital", "0", "130"),
        _mk("FY2025-26", "3101", "Retained Earnings", "0", "160"),
        _mk("FY2025-26", "4001", "Revenue", "0", "50"),
        _mk("FY2025-26", "5201", "Depreciation and Amortization", "0", "0"),
    ]
    _p, bs, cf, checks, _e = build_statements(
        rows, framework=AccountingFramework.IND_AS_SCH_III, period="FY2025-26"
    )
    assert _value(cf, "CF_CAPEX_INTANGIBLES") == Decimal("-20")
    assert _value(cf, "CASH_USED_INVESTING") == Decimal("-20")
    assert _value(cf, "CF_SHARE_CAPITAL_CHANGE") == Decimal("30")
    assert _value(cf, "CF_DIVIDENDS_PAID") == Decimal("-40")
    assert _value(cf, "CASH_FROM_FINANCING") == Decimal("-10")
    assert _value(cf, "NET_CHANGE_IN_CASH") == Decimal("20")
    assert _value(cf, "CLOSING_CASH") == _value(bs, "CASH_AND_CASH_EQUIVALENTS") == Decimal("120")
    assert all(chk.passed for chk in checks), checks


def test_framework_switching_preserves_totals_and_switches_labels_and_sections() -> None:
    rows, _ = ingest_file(FIXTURES_DIR / "indian_sme_tb_valid.csv")
    expected_revenue_labels = {
        AccountingFramework.IND_AS_SCH_III: "Revenue from Operations",
        AccountingFramework.US_GAAP: "Revenue",
        AccountingFramework.IFRS: "Revenue",
    }

    for framework, expected_label in expected_revenue_labels.items():
        mapped, mapping_exceptions = map_ledger_rows(rows, framework=framework)
        assert mapping_exceptions == []
        assert mapped

        pnl, bs, _cf, _checks, _exceptions = build_statements(
            rows, framework=framework, period="FY2024-25"
        )
        assert _value(pnl, "NET_PROFIT") == Decimal("1500000")
        assert _value(bs, "TOTAL_ASSETS") == Decimal("10000000")
        assert pnl["REVENUE"].label == expected_label
        assert AccountingFrameworkMaps.section_for_code("TOTAL_ASSETS", framework)

    assert AccountingFrameworkMaps.section_for_code(
        "TOTAL_ASSETS", AccountingFramework.IFRS
    ) != AccountingFrameworkMaps.section_for_code("TOTAL_ASSETS", AccountingFramework.US_GAAP)


def test_edge_fixture_reports_exact_trial_balance_difference_and_missing_value() -> None:
    rows, ingest_exceptions = ingest_file(FIXTURES_DIR / "indian_sme_tb_edge_cases.csv")
    assert rows
    assert any(exception.code == "MISSING_VALUE" for exception in ingest_exceptions)

    checks = run_checks(rows)
    tb_balance = next(check for check in checks if check.code == "TB_BALANCE")
    missing_values = next(check for check in checks if check.code == "MISSING_VALUES")
    assert not tb_balance.passed
    assert tb_balance.difference is not None
    assert tb_balance.difference.amount == Decimal("2500")
    assert not missing_values.passed


def test_unmapped_account_is_retained_as_an_audit_exception() -> None:
    row = ledger_row_from_text(
        account_code="9999",
        account_name="Unknown test account",
        period="FY2025-26",
        debit_text="10",
        credit_text="0",
        source_ref=SourceRef(file_name="synthetic.csv", row=2),
    )
    mapped, exceptions = map_ledger_rows((row,))
    assert mapped == []
    assert len(exceptions) == 1
    assert exceptions[0].code == "UNMAPPED_ACCOUNT"
    assert exceptions[0].source_ref == row.source_ref


def test_checks_preserve_non_inr_currency_and_forward_framework(monkeypatch) -> None:
    from balanciv.engine import checks as checks_module
    from balanciv.engine.money import Currency

    row = ledger_row_from_text(
        account_code="1001",
        account_name="Cash and Cash Equivalents",
        period="FY2025-26",
        debit_text="",
        credit_text="100",
        source_ref=SourceRef(file_name="usd.csv", row=2),
        currency=Currency.USD,
    )
    seen_frameworks: list[AccountingFramework] = []
    original_mapper = checks_module.map_account_to_line

    def spy_mapper(name, code, *, framework=AccountingFramework.IND_AS_SCH_III):
        seen_frameworks.append(framework)
        return original_mapper(name, code, framework=framework)

    monkeypatch.setattr(checks_module, "map_account_to_line", spy_mapper)
    results = run_checks((row,), framework=AccountingFramework.US_GAAP)
    assert seen_frameworks == [AccountingFramework.US_GAAP]
    for check in results:
        if check.difference is not None:
            assert check.difference.currency is Currency.USD
