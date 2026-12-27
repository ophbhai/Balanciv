"""End-to-end coverage for Phase 1 Module 3 statement generation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from balanciv.engine.checks import run_checks
from balanciv.engine.ingest import ingest_file
from balanciv.engine.mapping import AccountingFrameworkMaps, map_ledger_rows
from balanciv.engine.model import AccountingFramework, SourceRef, Statement, ledger_row_from_text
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
    assert _value(cf, "CASH_FROM_OPERATIONS") == Decimal("2150000")
    assert _value(cf, "CASH_USED_INVESTING") == Decimal("-800000")
    assert _value(cf, "CASH_FROM_FINANCING") == Decimal("-400000")
    assert _value(cf, "NET_CHANGE_IN_CASH") == Decimal("950000")
    assert _value(cf, "CLOSING_CASH") - _value(cf, "OPENING_CASH") == Decimal("950000")

    assert all(check.passed for check in checks), checks
    assert exceptions == []
    for statement in (pnl, bs, cf):
        for statement_line in statement.lines:
            assert statement_line.figure.trace is not None, statement_line.code
            assert statement_line.figure.source_refs, statement_line.code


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
        credit_text="0",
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
        assert check.difference is not None
        assert check.difference.currency is Currency.USD
