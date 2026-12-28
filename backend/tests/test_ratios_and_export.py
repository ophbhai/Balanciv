"""Golden coverage for deterministic ratios and live-formula Excel export."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path

from openpyxl import load_workbook

from balanciv.engine.export import export_xlsx
from balanciv.engine.ingest import ingest_file
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    Severity,
    Statement,
)
from balanciv.engine.money import Money
from balanciv.engine.ratios import RatioResult, compute_ratios
from balanciv.engine.statements import build_statements

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _divide(numerator: str, denominator: str) -> Decimal:
    with localcontext() as context:
        context.prec = 60
        return Decimal(numerator) / Decimal(denominator)


def _ratio_values(results: tuple[RatioResult, ...]) -> dict[str, Decimal | None]:
    return {result.code: result.value for result in results}


def _build_periods() -> tuple[list, dict[str, tuple], dict[str, tuple[RatioResult, ...]]]:
    rows, ingest_exceptions = ingest_file(FIXTURES_DIR / "indian_sme_tb_valid.csv")
    assert ingest_exceptions == []
    periods = sorted({row.period for row in rows})
    statements: dict[str, tuple] = {}
    ratios: dict[str, tuple[RatioResult, ...]] = {}
    prior_bs: Statement | None = None
    for period in periods:
        pnl, bs, cf, checks, exceptions = build_statements(
            rows,
            framework=AccountingFramework.IND_AS_SCH_III,
            period=period,
        )
        statements[period] = (pnl, bs, cf, checks, exceptions)
        ratios[period] = compute_ratios(pnl, bs, cf, prior_bs)
        prior_bs = bs
    return rows, statements, ratios


def test_valid_fixture_has_exact_decimal_outputs_for_all_15_ratios() -> None:
    _rows, _statements, ratios = _build_periods()
    first = _ratio_values(ratios["FY2024-25"])
    second = _ratio_values(ratios["FY2025-26"])

    expected_first = {
        "GROSS_MARGIN": _divide("5500000", "11500000"),
        "EBITDA_MARGIN": _divide("2575000", "11500000"),
        "NET_PROFIT_MARGIN": _divide("1500000", "11500000"),
        "ROA": _divide("1500000", "10000000"),
        "ROE": _divide("1500000", "6000000"),
        "CURRENT_RATIO": _divide("5500000", "1400000"),
        "QUICK_RATIO": _divide("3700000", "1400000"),
        "CASH_RATIO": _divide("1500000", "1400000"),
        "DEBT_TO_EQUITY": _divide("2600000", "6000000"),
        "DEBT_TO_ASSETS": _divide("2600000", "10000000"),
        "INTEREST_COVERAGE": _divide("2125000", "250000"),
        "ASSET_TURNOVER": _divide("11500000", "10000000"),
        "INVENTORY_TURNOVER": _divide("6000000", "1800000"),
        "RECEIVABLES_TURNOVER": _divide("11500000", "2200000"),
        "OPERATING_CASH_FLOW_MARGIN": None,
    }
    expected_second = {
        "GROSS_MARGIN": _divide("6500000", "13500000"),
        "EBITDA_MARGIN": _divide("3220000", "13500000"),
        "NET_PROFIT_MARGIN": _divide("2000000", "13500000"),
        "ROA": _divide("2000000", "10925000"),
        "ROE": _divide("2000000", "7000000"),
        "CURRENT_RATIO": _divide("7050000", "1650000"),
        "QUICK_RATIO": _divide("5050000", "1650000"),
        "CASH_RATIO": _divide("2450000", "1650000"),
        "DEBT_TO_EQUITY": _divide("2200000", "8000000"),
        "DEBT_TO_ASSETS": _divide("2200000", "11850000"),
        "INTEREST_COVERAGE": _divide("2720000", "220000"),
        "ASSET_TURNOVER": _divide("13500000", "10925000"),
        "INVENTORY_TURNOVER": _divide("7000000", "1900000"),
        "RECEIVABLES_TURNOVER": _divide("13500000", "2400000"),
        "OPERATING_CASH_FLOW_MARGIN": _divide("2370000", "13500000"),
    }

    assert len(first) == 15
    assert len(second) == 15
    assert first == expected_first
    assert second == expected_second
    for period_results in ratios.values():
        for result in period_results:
            assert result.trace.formula_label == result.formula
            assert result.numerator_ref
            assert result.denominator_ref
            if result.value is not None:
                assert result.trace.input_values
                assert result.source_refs
            else:
                assert any(exc.code == "RATIO_MISSING_INPUT" for exc in result.exceptions)


def _replace_line_value(statement: Statement, code: str, value: Money | None) -> Statement:
    lines = []
    for line in statement.lines:
        if line.code == code:
            exception = (
                (
                    AuditException(
                        code="MISSING_VALUE",
                        severity=Severity.ERROR,
                        message=f"Missing test input for {code}.",
                        source_ref=line.figure.source_refs[0] if line.figure.source_refs else None,
                    ),
                )
                if value is None
                else ()
            )
            figure = replace(line.figure, value=value, exceptions=exception)
            line = replace(line, figure=figure)
        lines.append(line)
    return replace(statement, lines=tuple(lines))


def test_zero_denominator_and_missing_inputs_return_none_with_audit_exceptions() -> None:
    rows, _ = ingest_file(FIXTURES_DIR / "indian_sme_tb_valid.csv")
    pnl, bs, cf, _checks, _exceptions = build_statements(
        rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
    )

    zero_bs = _replace_line_value(
        bs,
        "CURRENT_LIABILITIES",
        Money(Decimal("0"), bs.currency, bs.scale),
    )
    zero_results = compute_ratios(pnl, zero_bs, cf)
    zero_by_code = {result.code: result for result in zero_results}
    for code in ("CURRENT_RATIO", "QUICK_RATIO", "CASH_RATIO"):
        assert zero_by_code[code].value is None
        assert any(exc.code == "RATIO_ZERO_DENOMINATOR" for exc in zero_by_code[code].exceptions)

    missing_bs = _replace_line_value(bs, "CURRENT_LIABILITIES", None)
    missing_results = compute_ratios(pnl, missing_bs, cf)
    missing_by_code = {result.code: result for result in missing_results}
    for code in ("CURRENT_RATIO", "QUICK_RATIO", "CASH_RATIO"):
        assert missing_by_code[code].value is None
        assert any(exc.code == "RATIO_MISSING_INPUT" for exc in missing_by_code[code].exceptions)


def _row_for_code(sheet, code: str) -> int:
    for row in range(5, sheet.max_row + 1):
        if sheet.cell(row, 1).value == code:
            return row
    raise AssertionError(f"Could not find {code!r} in {sheet.title!r}.")


def test_xlsx_export_has_expected_sheets_live_formulas_and_audit_provenance(
    tmp_path: Path,
) -> None:
    rows, statements_by_period, ratios_by_period = _build_periods()
    statements = [
        statement
        for period in sorted(statements_by_period)
        for statement in statements_by_period[period][:3]
    ]
    ratios = [result for period in sorted(ratios_by_period) for result in ratios_by_period[period]]
    checks = statements_by_period["FY2025-26"][3]
    destination = tmp_path / "balanciv_export.xlsx"

    exported = export_xlsx(
        destination,
        ledger_rows=rows,
        statements=statements,
        ratios=ratios,
        checks=checks,
    )

    workbook = load_workbook(exported, data_only=False)
    assert workbook.sheetnames == [
        "Summary & Checks",
        "P&L",
        "Balance Sheet",
        "Cash Flow",
        "Ratios",
        "Trial Balance & Audit Trail",
    ]
    pnl = workbook["P&L"]
    bs = workbook["Balance Sheet"]
    cash_flow = workbook["Cash Flow"]
    ratios_sheet = workbook["Ratios"]
    for sheet in (pnl, bs, cash_flow):
        for row in range(5, sheet.max_row + 1):
            for column in (3, 4):
                assert str(sheet.cell(row, column).value).startswith("=")
    for row in range(5, ratios_sheet.max_row + 1):
        for column in (10, 11):
            formula = str(ratios_sheet.cell(row, column).value)
            assert formula.startswith("=")
            assert "!" in formula
    roa_row = _row_for_code(ratios_sheet, "ROA")
    second_period_roa_formula = str(ratios_sheet.cell(roa_row, 11).value)
    assert "'Balance Sheet'!$C$" in second_period_roa_formula
    assert "'Balance Sheet'!$D$" in second_period_roa_formula

    # Regression check: no StatementLine repr leaks into any average-balance formula.
    for ws in workbook.worksheets:
        for sheet_row in ws.iter_rows():
            for cell in sheet_row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    assert "StatementLine(" not in cell.value, (
                        f"Broken formula reference in {ws.title}!{cell.coordinate}: {cell.value}"
                    )
    for avg_code in (
        "ROA",
        "ROE",
        "INVENTORY_TURNOVER",
        "RECEIVABLES_TURNOVER",
        "ASSET_TURNOVER",
    ):
        avg_row = _row_for_code(ratios_sheet, avg_code)
        formula = str(ratios_sheet.cell(avg_row, 11).value)
        assert "StatementLine(" not in formula
        assert "'Balance Sheet'!$C$" in formula
        assert "'Balance Sheet'!$D$" in formula

    summary = workbook["Summary & Checks"]
    summary_text = [cell.value for row in summary.iter_rows() for cell in row if cell.value]
    assert "TB_BALANCE" in summary_text
    assert "BS_TALLY" in summary_text
    assert "CF_TIEOUT" in summary_text
    assert "PASS" in summary_text
    assert "EXCEPTION" in summary_text
    audit = workbook["Trial Balance & Audit Trail"]
    assert audit["I5"].value == "indian_sme_tb_valid.csv"
    assert audit["K5"].value == 1
    assert audit["D5"].value == "CASH_AND_CASH_EQUIVALENTS"
    assert str(audit["H5"].value).startswith("=")
    workbook.close()
