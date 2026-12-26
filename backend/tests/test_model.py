"""Tests for canonical financial models and the synthetic Indian SME fixtures."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook

from balanciv.engine.model import (
    Account,
    AccountingFramework,
    AuditException,
    CheckResult,
    ComputationTrace,
    Figure,
    LedgerRow,
    NormalBalance,
    Severity,
    SourceRef,
    Statement,
    StatementLine,
    StatementType,
    exception_codes,
    figure_from_input,
    ledger_row_from_text,
    sum_figures,
)
from balanciv.engine.money import Currency, Money, Scale

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
VALID_CSV = FIXTURES_DIR / "indian_sme_tb_valid.csv"
VALID_XLSX = FIXTURES_DIR / "indian_sme_tb_valid.xlsx"
EDGE_CASES_CSV = FIXTURES_DIR / "indian_sme_tb_edge_cases.csv"

INR = Currency.INR
FY25 = "FY25"
FY26 = "FY26"


def inr(amount: str) -> Money:
    return Money(Decimal(amount), INR)


def read_fixture_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def read_fixture_xlsx(path: Path) -> list[dict[str, str]]:
    workbook = load_workbook(path, data_only=True)
    try:
        sheet = workbook["Trial Balance"]
        rows = list(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    headers = [str(h) for h in rows[0]]
    records: list[dict[str, str]] = []
    for row in rows[1:]:
        if all(value is None for value in row):
            continue
        records.append(
            {headers[i]: ("" if row[i] is None else str(row[i])) for i in range(len(headers))}
        )
    return records


def totals(records: list[dict[str, str]]) -> dict[str, tuple[Decimal, Decimal]]:
    result: dict[str, tuple[Decimal, Decimal]] = {}
    for year in (FY25, FY26):
        debit = sum(
            (Decimal(r[f"debit_{year}"]) for r in records if r[f"debit_{year}"] != ""), Decimal("0")
        )
        credit = sum(
            (Decimal(r[f"credit_{year}"]) for r in records if r[f"credit_{year}"] != ""),
            Decimal("0"),
        )
        result[year] = (debit, credit)
    return result


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


def test_accounting_framework_enum() -> None:
    assert {f.value for f in AccountingFramework} == {"IND_AS_SCH_III", "US_GAAP", "IFRS"}
    assert AccountingFramework.IND_AS_SCH_III == "IND_AS_SCH_III"


def test_normal_balance_signs() -> None:
    assert NormalBalance.DEBIT.sign == 1
    assert NormalBalance.CREDIT.sign == -1


def test_statement_type_and_severity_enums() -> None:
    assert {t.value for t in StatementType} == {"PROFIT_AND_LOSS", "BALANCE_SHEET", "CASH_FLOW"}
    assert Severity.INFO.value == "INFO"
    assert Severity.WARNING.value == "WARNING"
    assert Severity.ERROR.value == "ERROR"
    assert Severity.CRITICAL.value == "CRITICAL"
    assert Severity.WARNING.rank > Severity.INFO.rank
    assert Severity.CRITICAL.rank > Severity.ERROR.rank > Severity.WARNING.rank


def test_exception_codes() -> None:
    assert exception_codes()["MISSING_VALUE"] is Severity.ERROR
    assert exception_codes()["TRIAL_BALANCE_UNBALANCED"] is Severity.ERROR
    assert exception_codes()["UNMAPPED_ACCOUNT"] is Severity.WARNING
    assert exception_codes()["OUT_OF_PERIOD_ROW"] is Severity.INFO


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def test_source_ref_minimal_and_identity() -> None:
    ref = SourceRef(file_name="indian_sme_tb_valid.xlsx")
    assert ref.file_name == "indian_sme_tb_valid.xlsx"
    assert ref.sheet is None and ref.cell is None and ref.row is None and ref.page is None
    assert ref.location == "indian_sme_tb_valid.xlsx"
    with pytest.raises(AttributeError):
        setattr(ref, "file_name", "other.xlsx")  # noqa: B010


def test_source_ref_location_formats() -> None:
    assert SourceRef("tb.xlsx", sheet="TB", cell="C12").location == "tb.xlsx :: TB!C12"
    assert SourceRef("tb.xlsx", sheet="TB", cell="B2:D2").location == "tb.xlsx :: TB!B2:D2"
    assert SourceRef("tb.csv", row=5).location == "tb.csv :: row 5"
    assert SourceRef("annual_report.pdf", page=42).location == "annual_report.pdf :: page 42"


def test_source_ref_validation() -> None:
    with pytest.raises(ValueError, match="file_name"):
        SourceRef("   ")
    with pytest.raises(ValueError, match="row"):
        SourceRef("tb.csv", row=0)
    with pytest.raises(ValueError, match="page"):
        SourceRef("report.pdf", page=0)
    with pytest.raises(TypeError):
        SourceRef("tb.csv", row=1.5)  # type: ignore[arg-type]


def test_computation_trace() -> None:
    trace = ComputationTrace(
        formula_label="Revenue = sum of revenue accounts",
        input_refs=("ledger:FY26:4000",),
        input_values=(inr("100"), inr("25.50")),
    )
    assert trace.formula_label == "Revenue = sum of revenue accounts"
    assert trace.input_refs == ("ledger:FY26:4000",)
    assert trace.input_values == (inr("100"), inr("25.50"))
    with pytest.raises(AttributeError):
        setattr(trace, "formula_label", "x")  # noqa: B010


def test_audit_exception() -> None:
    ref = SourceRef("tb.xlsx", sheet="TB", cell="E7")
    exc = AuditException(
        code="MISSING_VALUE", severity=Severity.ERROR, message="Blank cell", source_ref=ref
    )
    assert exc.code == "MISSING_VALUE"
    assert exc.source_ref == ref
    with pytest.raises(TypeError):
        AuditException(code="X", severity="ERROR", message="m")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="code"):
        AuditException(code="", severity=Severity.ERROR, message="m")


def test_check_result_pass_and_fail() -> None:
    passed = CheckResult(
        code="BS_TALLY",
        passed=True,
        message="Balance Sheet tallies",
        difference=inr("0"),
    )
    failed = CheckResult(
        code="TRIAL_BALANCE_UNBALANCED",
        passed=False,
        message="Out of balance",
        difference=inr("2500"),
        source_refs=(SourceRef("tb.csv", row=2),),
    )
    assert passed.passed is True
    assert failed.passed is False
    assert failed.difference == inr("2500")


def test_check_result_enforces_pass_flag_consistency() -> None:
    with pytest.raises(ValueError, match="zero difference"):
        CheckResult(code="X", passed=True, message="m", difference=inr("1"))
    with pytest.raises(ValueError, match="non-zero difference"):
        CheckResult(code="X", passed=False, message="m", difference=inr("0"))
    with pytest.raises(ValueError, match="non-zero difference"):
        CheckResult(code="X", passed=False, message="m", difference=None)


# ---------------------------------------------------------------------------
# Figure: None preservation
# ---------------------------------------------------------------------------


def test_figure_preserves_none_never_coerced_to_zero() -> None:
    ref = SourceRef("tb.xlsx", sheet="TB", cell="E7")
    exc = AuditException(
        code="MISSING_VALUE", severity=Severity.ERROR, message="Blank cell", source_ref=ref
    )
    figure = Figure(value=None, trace=None, source_refs=(ref,), exceptions=(exc,))
    assert figure.value is None
    assert figure.value != inr("0")
    assert figure.exceptions == (exc,)
    assert not figure.has_value
    assert not figure.is_clean
    assert figure.primary_source == ref
    assert figure.display_value == ""


def test_figure_zero_is_a_real_value() -> None:
    figure = Figure(value=inr("0"), trace=ComputationTrace(formula_label="sum of empty set"))
    assert figure.value is not None
    assert figure.value == inr("0")
    assert figure.has_value
    assert figure.is_clean
    assert figure.display_value == "INR 0 (Units)"


def test_figure_defaults_to_empty_collections() -> None:
    figure = Figure(value=None)
    assert figure.trace is None
    assert figure.source_refs == ()
    assert figure.exceptions == ()
    assert figure.primary_source is None
    assert figure.is_clean


def test_figure_from_input() -> None:
    ref = SourceRef("tb.xlsx", sheet="TB", cell="C12")
    figure = figure_from_input(inr("500"), ref)
    assert figure.value == inr("500")
    assert figure.source_refs == (ref,)
    assert figure.trace is not None
    assert ref.location in figure.trace.formula_label
    assert figure.is_clean
    assert figure.display_value == "INR 500 (Units)"


def test_figure_from_input_none_creates_exception() -> None:
    ref = SourceRef("tb.csv", row=4)
    figure = figure_from_input(None, ref)
    assert figure.value is None
    assert figure.trace is None
    assert len(figure.exceptions) == 1
    assert figure.exceptions[0].code == "MISSING_VALUE"
    assert figure.exceptions[0].severity is Severity.ERROR
    assert figure.exceptions[0].source_ref == ref
    assert not figure.is_clean


def test_figure_from_input_rejects_non_money() -> None:
    with pytest.raises(TypeError):
        figure_from_input(Decimal("1"), SourceRef("tb.csv", row=1))  # type: ignore[arg-type]


def test_figure_without_trace_is_not_clean() -> None:
    figure = Figure(value=inr("100"))
    assert not figure.is_clean
    assert figure.display_value == "INR 100 (Units)"


# ---------------------------------------------------------------------------
# Account and LedgerRow
# ---------------------------------------------------------------------------


def test_account_normal_balance() -> None:
    cash = Account(
        code="1000", name="Cash and Cash Equivalents", normal_balance=NormalBalance.DEBIT
    )
    assert cash.normal_balance is NormalBalance.DEBIT
    assert cash.normal_balance.sign == 1
    with pytest.raises(ValueError, match="code"):
        Account(code="", name="Cash", normal_balance=NormalBalance.DEBIT)


def test_ledger_row_preserves_missing_values_as_none() -> None:
    ref = SourceRef("tb.xlsx", sheet="TB", cell="C12")
    row = LedgerRow(
        account_code="4000",
        account_name="Revenue from Operations",
        period=FY26,
        debit=figure_from_input(inr("0"), ref),
        credit=figure_from_input(inr("125000"), ref),
        source_ref=ref,
    )
    assert row.debit.value == inr("0")
    assert row.credit.value == inr("125000")

    missing_ref = SourceRef("tb.xlsx", sheet="TB", cell="D12")
    missing = LedgerRow(
        account_code="4000",
        account_name="Revenue from Operations",
        period=FY26,
        debit=figure_from_input(None, missing_ref),
        credit=figure_from_input(inr("125000"), missing_ref),
        source_ref=missing_ref,
    )
    assert missing.debit.value is None
    assert missing.debit.value != inr("0")
    assert len(missing.exceptions) == 1
    assert missing.exceptions[0].code == "MISSING_VALUE"


def test_ledger_row_from_text_parses_decimal_never_float() -> None:
    ref = SourceRef("tb.csv", row=3)
    row = ledger_row_from_text(
        account_code="4000",
        account_name="Revenue from Operations",
        period=FY26,
        debit_text="0",
        credit_text="125000.50",
        source_ref=ref,
    )
    assert row.credit.value == inr("125000.50")
    assert isinstance(row.credit.value.amount, Decimal)
    assert row.debit.value == inr("0")
    assert row.is_complete
    assert not row.is_balanced


def test_ledger_row_from_text_blank_and_malformed_cells_become_exceptions() -> None:
    ref = SourceRef("tb.csv", row=4)
    row = ledger_row_from_text(
        account_code="5000",
        account_name="Purchases",
        period=FY26,
        debit_text="",
        credit_text="not-a-number",
        source_ref=ref,
    )
    assert row.debit.value is None
    assert row.credit.value is None
    codes = [exc.code for exc in row.exceptions]
    assert codes == ["MISSING_VALUE", "INVALID_VALUE"]
    assert all(exc.source_ref == ref for exc in row.exceptions)


def test_ledger_row_validation() -> None:
    ref = SourceRef("tb.csv", row=1)
    with pytest.raises(ValueError, match="period"):
        LedgerRow(
            "4000",
            "Revenue",
            "",
            figure_from_input(inr("0"), ref),
            figure_from_input(inr("1"), ref),
            ref,
        )


# ---------------------------------------------------------------------------
# Statement
# ---------------------------------------------------------------------------


def test_statement_line_subtotal_links_to_inputs() -> None:
    _ref = SourceRef("tb.csv", row=2)
    revenue = Figure(value=inr("1000"), trace=ComputationTrace(formula_label="Revenue"))
    cogs = Figure(value=inr("400"), trace=ComputationTrace(formula_label="COGS"))
    line = StatementLine(
        code="GROSS_PROFIT",
        label="Gross Profit",
        figure=Figure(value=inr("600"), trace=ComputationTrace(formula_label="Revenue - COGS")),
        is_subtotal=True,
        input_codes=("REVENUE", "COGS"),
    )
    assert line.is_subtotal
    assert line.input_codes == ("REVENUE", "COGS")
    assert revenue.value is not None and cogs.value is not None
    with pytest.raises(ValueError, match="code"):
        StatementLine(code="", label="x", figure=Figure(value=None))


def test_statement_structure_and_lookup() -> None:
    ref = SourceRef("tb.csv", row=2)
    lines = (
        StatementLine(
            code="REVENUE",
            label="Revenue",
            figure=Figure(
                value=inr("1000"),
                trace=ComputationTrace(formula_label="Revenue"),
                source_refs=(ref,),
            ),
        ),
        StatementLine(
            code="COGS",
            label="Cost of Goods Sold",
            figure=Figure(value=inr("400"), trace=ComputationTrace(formula_label="COGS")),
        ),
        StatementLine(
            code="GROSS_PROFIT",
            label="Gross Profit",
            figure=Figure(
                value=inr("600"),
                trace=ComputationTrace(formula_label="Revenue - COGS"),
                input_refs=("REVENUE", "COGS"),
            ),
            is_subtotal=True,
            input_codes=("REVENUE", "COGS"),
        ),
    )
    statement = Statement(
        statement_type=StatementType.PROFIT_AND_LOSS,
        framework=AccountingFramework.IND_AS_SCH_III,
        period=FY26,
        currency=INR,
        scale=Scale.LAKHS,
        lines=lines,
    )
    assert statement["REVENUE"].figure.value == inr("1000")
    assert statement["GROSS_PROFIT"].is_subtotal
    assert statement.has_exceptions is False
    assert statement.by_code("COGS").label == "Cost of Goods Sold"
    with pytest.raises(KeyError):
        _ = statement["NOPE"]
    with pytest.raises(ValueError, match="Duplicate"):
        Statement(
            statement_type=StatementType.BALANCE_SHEET,
            framework=AccountingFramework.IFRS,
            period=FY26,
            currency=INR,
            scale=Scale.UNITS,
            lines=(lines[0], lines[0]),
        )
    with pytest.raises(ValueError, match="period"):
        Statement(
            statement_type=StatementType.BALANCE_SHEET,
            framework=AccountingFramework.IFRS,
            period="",
            currency=INR,
            scale=Scale.UNITS,
            lines=(),
        )


def test_statement_reports_exceptions() -> None:
    exc = AuditException(code="MISSING_VALUE", severity=Severity.ERROR, message="Blank cell")
    statement = Statement(
        statement_type=StatementType.BALANCE_SHEET,
        framework=AccountingFramework.US_GAAP,
        period=FY26,
        currency=Currency.USD,
        scale=Scale.MILLIONS,
        lines=(
            StatementLine(code="CASH", label="Cash", figure=Figure(value=None, exceptions=(exc,))),
        ),
        checks=(
            CheckResult(
                code="BS_TALLY",
                passed=False,
                message="Does not tally",
                difference=Money(Decimal("5"), Currency.USD, Scale.MILLIONS),
            ),
        ),
    )
    assert statement.has_exceptions is True
    assert statement.has_failures is True
    assert [e.code for e in statement.exceptions] == ["MISSING_VALUE"]


def test_sum_figures_never_treats_none_as_zero() -> None:
    a = Figure(value=inr("100"), trace=ComputationTrace(formula_label="a"))
    b = Figure(value=inr("50"), trace=ComputationTrace(formula_label="b"))
    total = sum_figures((a, b), label="a + b")
    assert total.value == inr("150")
    assert total.trace is not None
    assert total.trace.formula_label == "a + b"
    assert total.is_clean

    missing = Figure(
        value=None,
        exceptions=(
            AuditException(code="MISSING_VALUE", severity=Severity.ERROR, message="Blank"),
        ),
    )
    propagated = sum_figures((a, missing), label="a + missing")
    assert propagated.value is None
    assert len(propagated.exceptions) == 1
    assert propagated.exceptions[0].code == "MISSING_VALUE"

    empty = sum_figures((), label="empty")
    assert empty.value is None
    assert empty.exceptions[0].code == "MISSING_VALUE"

    mixed = sum_figures(
        (
            a,
            Figure(
                value=Money(Decimal("1"), Currency.USD), trace=ComputationTrace(formula_label="usd")
            ),
        ),
        label="mixed",
    )
    assert mixed.value is None
    assert mixed.exceptions[0].code == "CURRENCY_MISMATCH"


# ---------------------------------------------------------------------------
# Synthetic Indian SME fixtures
# ---------------------------------------------------------------------------


def test_valid_fixture_files_exist() -> None:
    assert VALID_CSV.is_file()
    assert VALID_XLSX.is_file()
    assert EDGE_CASES_CSV.is_file()


@pytest.mark.parametrize(
    "records", [read_fixture_csv(VALID_CSV), read_fixture_xlsx(VALID_XLSX)], ids=["csv", "xlsx"]
)
def test_valid_fixture_is_strictly_balanced_for_both_years(records: list[dict[str, str]]) -> None:
    year_totals = totals(records)
    for year in (FY25, FY26):
        debit, credit = year_totals[year]
        assert debit == credit, f"{year}: debits {debit} != credits {credit}"
        assert debit > 0


def test_valid_fixture_has_no_missing_values(records: list[dict[str, str]] | None = None) -> None:
    for source in (read_fixture_csv(VALID_CSV), read_fixture_xlsx(VALID_XLSX)):
        for record in source:
            for year in (FY25, FY26):
                assert record[f"debit_{year}"] != "", record
                assert record[f"credit_{year}"] != "", record
                assert Decimal(record[f"debit_{year}"]) >= 0
                assert Decimal(record[f"credit_{year}"]) >= 0
                assert (
                    Decimal(record[f"debit_{year}"]) == 0 or Decimal(record[f"credit_{year}"]) == 0
                )


def test_valid_fixture_covers_required_account_categories() -> None:
    records = read_fixture_csv(VALID_CSV)
    names = " | ".join(record["account_name"].lower() for record in records)
    for keyword in (
        "revenue",
        "cost of goods sold",
        "employee benefits",
        "depreciation",
        "interest",
        "tax",
        "cash",
        "trade receivables",
        "inventories",
        "property, plant and equipment",
        "trade payables",
        "borrowings",
        "share capital",
        "retained earnings",
    ):
        assert keyword in names, f"missing category: {keyword}"


def test_valid_fixture_is_labeled_synthetic_and_has_two_fiscal_years() -> None:
    for source in (read_fixture_csv(VALID_CSV), read_fixture_xlsx(VALID_XLSX)):
        for record in source:
            assert "synthetic" in record["data_classification"].lower()
            assert "dummy" in record["data_classification"].lower()
    records = read_fixture_csv(VALID_CSV)
    assert {record["fiscal_year"] for record in records} == {"FY2024-25", "FY2025-26"}


def test_valid_fixture_csv_and_xlsx_match() -> None:
    csv_records = read_fixture_csv(VALID_CSV)
    xlsx_records = read_fixture_xlsx(VALID_XLSX)
    assert len(csv_records) == len(xlsx_records)
    for csv_row, xlsx_row in zip(csv_records, xlsx_records, strict=True):
        assert csv_row == xlsx_row


def test_valid_fixture_parses_through_model_with_no_exceptions() -> None:
    rows: list[LedgerRow] = []
    for index, record in enumerate(read_fixture_csv(VALID_CSV), start=2):
        ref = SourceRef(VALID_CSV.name, row=index)
        for period in (FY25, FY26):
            rows.append(
                ledger_row_from_text(
                    account_code=record["account_code"],
                    account_name=record["account_name"],
                    period=period,
                    debit_text=record[f"debit_{period}"],
                    credit_text=record[f"credit_{period}"],
                    source_ref=ref,
                )
            )
    assert all(row.is_complete for row in rows)
    assert [exc for row in rows for exc in row.exceptions] == []

    for period in (FY25, FY26):
        debit = sum(
            (
                row.debit.value
                for row in rows
                if row.period == period and row.debit.value is not None
            ),
            inr("0"),
        )
        credit = sum(
            (
                row.credit.value
                for row in rows
                if row.period == period and row.credit.value is not None
            ),
            inr("0"),
        )
        assert debit == credit


def test_edge_case_fixture_is_unbalanced_by_known_amount_and_has_missing_cell() -> None:
    records = read_fixture_csv(EDGE_CASES_CSV)
    year_totals = totals(records)

    fy25_debit, fy25_credit = year_totals[FY25]
    assert fy25_debit == fy25_credit, "FY25 should remain balanced"

    fy26_debit, fy26_credit = year_totals[FY26]
    difference = fy26_credit - fy26_debit
    assert difference == Decimal("2500"), (
        f"expected credits to exceed debits by 2500, got {difference}"
    )

    blanks = [r for r in records if r["debit_FY26"] == "" or r["credit_FY26"] == ""]
    assert len(blanks) == 1
    assert blanks[0]["account_name"] == "Repairs and Maintenance"
    assert blanks[0]["debit_FY26"] == ""
    assert blanks[0]["credit_FY26"] == "0"

    for record in records:
        assert "synthetic" in record["data_classification"].lower()


def test_edge_case_fixture_surfaces_missing_value_exception() -> None:
    records = read_fixture_csv(EDGE_CASES_CSV)
    missing_row = next(r for r in records if r["account_name"] == "Repairs and Maintenance")
    ref = SourceRef(EDGE_CASES_CSV.name, row=records.index(missing_row) + 2)
    row = ledger_row_from_text(
        account_code=missing_row["account_code"],
        account_name=missing_row["account_name"],
        period=FY26,
        debit_text=missing_row["debit_FY26"],
        credit_text=missing_row["credit_FY26"],
        source_ref=ref,
    )
    assert row.debit.value is None
    assert row.credit.value == inr("0")
    assert len(row.exceptions) == 1
    assert row.exceptions[0].code == "MISSING_VALUE"
    assert row.exceptions[0].severity is Severity.ERROR
    assert row.exceptions[0].source_ref == ref
