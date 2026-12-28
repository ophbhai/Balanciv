"""Build an auditable, live-formula Excel workbook from engine outputs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from balanciv.engine.mapping import map_account_to_line
from balanciv.engine.model import CheckResult, LedgerRow, Statement, StatementLine, StatementType
from balanciv.engine.ratios import RatioResult

_SHEET_NAMES = (
    "Summary & Checks",
    "P&L",
    "Balance Sheet",
    "Cash Flow",
    "Ratios",
    "Trial Balance & Audit Trail",
)
_MONEY_FORMAT = "#,##0;[Red](#,##0);-"
_PERCENT_FORMAT = "0.0%"
_MULTIPLE_FORMAT = '0.00"x"'
_NAVY = "17365D"
_PALE_BLUE = "EEF4FA"
_GREEN = "E2F0D9"
_RED = "FCE4D6"
_AMBER = "FFF2CC"
_WHITE = "FFFFFF"
_DARK = "1F2937"


def _quoted_sheet(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _unique_periods(statements: Sequence[Statement]) -> tuple[str, ...]:
    return tuple(sorted({statement.period for statement in statements}))


def _line_index(statement: Statement) -> dict[str, StatementLine]:
    return {line.code: line for line in statement.lines}


def _money_cell(sheet: Worksheet, row: int, column: int, value: Decimal | int | None) -> None:
    cell = sheet.cell(row=row, column=column, value=value)
    cell.number_format = _MONEY_FORMAT
    cell.alignment = Alignment(horizontal="right")


def _add_title(sheet: Worksheet, title: str, last_column: int) -> None:
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    cell = sheet.cell(1, 1, title)
    cell.fill = PatternFill("solid", fgColor=_NAVY)
    cell.font = Font(name="Aptos Display", size=16, bold=True, color=_WHITE)
    cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 28


def _style_header(sheet: Worksheet, row: int, first_column: int, last_column: int) -> None:
    for column in range(first_column, last_column + 1):
        cell = sheet.cell(row, column)
        cell.fill = PatternFill("solid", fgColor=_NAVY)
        cell.font = Font(name="Aptos", bold=True, color=_WHITE)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(bottom=Side(style="thin", color="FFFFFF"))
    sheet.row_dimensions[row].height = 30


def _fit_columns(sheet: Worksheet, *, minimum: int = 10, maximum: int = 58) -> None:
    for column, column_cells in enumerate(sheet.columns, start=1):
        longest = minimum
        for cell in column_cells:
            value = cell.value
            if value is not None:
                longest = max(longest, len(str(value)) + 2)
        sheet.column_dimensions[get_column_letter(column)].width = min(longest, maximum)


def _statements_by_period(
    statements: Sequence[Statement], statement_type: StatementType
) -> dict[str, Statement]:
    return {
        statement.period: statement
        for statement in statements
        if statement.statement_type is statement_type
    }


def _formula_guard(references: Sequence[str], expression: str) -> str:
    refs = ",".join(references)
    return f"=IF(COUNT({refs})={len(references)},{expression},NA())"


def _sum_formula(references: Sequence[str]) -> str:
    if not references:
        return "=NA()"
    return _formula_guard(references, "+".join(references))


def _statement_formula(
    *,
    statement_type: StatementType,
    line: StatementLine,
    current_period: str,
    period_column: int,
    row_by_code: Mapping[str, int],
    periods: tuple[str, ...],
    pnl_by_period: Mapping[str, Statement],
    bs_by_period: Mapping[str, Statement],
    ledger_last_row: int,
) -> str:
    current_col = get_column_letter(period_column)

    def current_ref(code: str) -> str:
        return f"${current_col}${row_by_code[code]}"

    if line.input_codes == (line.code,):
        tb = _quoted_sheet("Trial Balance & Audit Trail")
        period_range = f"{tb}!$A$5:$A${ledger_last_row}"
        mapped_range = f"{tb}!$D$5:$D${ledger_last_row}"
        balance_range = f"{tb}!$H$5:$H${ledger_last_row}"
        return (
            f"=IF(COUNTIFS({period_range},{current_col}$4,"
            f"{mapped_range},$A{row_by_code[line.code]})=0,NA(),"
            f"SUMIFS({balance_range},{period_range},{current_col}$4,"
            f"{mapped_range},$A{row_by_code[line.code]}))"
        )

    references = [current_ref(code) for code in line.input_codes if code in row_by_code]
    if statement_type is StatementType.PROFIT_AND_LOSS:
        if line.code == "GROSS_PROFIT" and len(references) == 2:
            return _formula_guard(references, f"{references[0]}-{references[1]}")
        if line.code == "PROFIT_BEFORE_TAX" and references:
            revenue_ref = current_ref("REVENUE") if "REVENUE" in row_by_code else None
            if revenue_ref is None:
                return "=NA()"
            expense_refs = [reference for reference in references if reference != revenue_ref]
            expression = revenue_ref
            if expense_refs:
                expression += "-" + "-".join(expense_refs)
            return _formula_guard(references, expression)
        if line.code == "PROFIT_AFTER_TAX" and references:
            if len(references) == 1:
                return _formula_guard(references, references[0])
            return _formula_guard(references, f"{references[0]}-{references[1]}")
        if line.code == "NET_PROFIT" and references:
            return _formula_guard(references, references[0])
    if statement_type is StatementType.BALANCE_SHEET:
        if line.code in {"CURRENT_ASSETS", "TOTAL_ASSETS", "TOTAL_LIABILITIES", "EQUITY_TOTAL"}:
            return _sum_formula(references)
        if line.code in {"CURRENT_LIABILITIES", "LONG_TERM_LIABILITIES"} and references:
            return _sum_formula(references)
    if statement_type is StatementType.CASH_FLOW:
        pnl_rows = _rows_for_statements(pnl_by_period, periods)
        bs_rows = _rows_for_statements(bs_by_period, periods)

        def statement_ref(name: str, rows: Mapping[str, int], code: str, period: str) -> str:
            column = get_column_letter(periods.index(period) + 3)
            return f"{_quoted_sheet(name)}!${column}${rows[code]}"

        def bs_value(code: str, period: str) -> str | None:
            statement = bs_by_period.get(period)
            if statement is None or code not in _line_index(statement):
                return None
            return statement_ref("Balance Sheet", bs_rows, code, period)

        def pnl_value(code: str) -> str | None:
            if code not in pnl_rows:
                return None
            return statement_ref("P&L", pnl_rows, code, current_period)

        idx = periods.index(current_period)
        prior_period = periods[idx - 1] if idx > 0 else None
        if line.code in {"CASH_FROM_OPERATIONS", "CASH_USED_INVESTING", "CASH_FROM_FINANCING"}:
            needed_codes = (
                ("NET_PROFIT", "DEPRECIATION_AMORTIZATION")
                if line.code == "CASH_FROM_OPERATIONS"
                else (
                    ("FIXED_ASSETS_PPE", "DEPRECIATION_AMORTIZATION")
                    if line.code == "CASH_USED_INVESTING"
                    else ("BORROWINGS", "SHARE_CAPITAL")
                )
            )
            if prior_period is None:
                tb = _quoted_sheet("Trial Balance & Audit Trail")
                return f"=IF(COUNT({tb}!$A$5:$A${ledger_last_row})=0,NA(),NA())"
            pairs: list[str] = []
            if line.code == "CASH_FROM_OPERATIONS":
                pat_ref = pnl_value("NET_PROFIT")
                dep_ref = pnl_value("DEPRECIATION_AMORTIZATION")
                ar_current, ar_prior = (
                    bs_value("TRADE_RECEIVABLES", current_period),
                    bs_value("TRADE_RECEIVABLES", prior_period),
                )
                inventory_current, inventory_prior = (
                    bs_value("INVENTORIES", current_period),
                    bs_value("INVENTORIES", prior_period),
                )
                payable_current, payable_prior = (
                    bs_value("TRADE_PAYABLES", current_period),
                    bs_value("TRADE_PAYABLES", prior_period),
                )
                components = (
                    pat_ref,
                    dep_ref,
                    ar_current,
                    ar_prior,
                    inventory_current,
                    inventory_prior,
                    payable_current,
                    payable_prior,
                )
                if any(reference is None for reference in components):
                    return "=NA()"
                assert pat_ref and dep_ref and ar_current and ar_prior and inventory_current
                assert inventory_prior and payable_current and payable_prior
                pairs = [
                    pat_ref,
                    dep_ref,
                    ar_prior,
                    f"-{ar_current}",
                    inventory_prior,
                    f"-{inventory_current}",
                    payable_current,
                    f"-{payable_prior}",
                ]
            elif line.code == "CASH_USED_INVESTING":
                ppe_current, ppe_prior = (
                    bs_value("FIXED_ASSETS_PPE", current_period),
                    bs_value("FIXED_ASSETS_PPE", prior_period),
                )
                dep_ref = pnl_value("DEPRECIATION_AMORTIZATION")
                if ppe_current is None or ppe_prior is None or dep_ref is None:
                    return "=NA()"
                pairs = [ppe_prior, f"-{ppe_current}", f"-{dep_ref}"]
            else:
                for code in needed_codes:
                    current = bs_value(code, current_period)
                    prior = bs_value(code, prior_period)
                    if current is None or prior is None:
                        return "=NA()"
                    pairs.extend((current, f"-{prior}"))
            refs = [item[1:] if item.startswith("-") else item for item in pairs]
            return _formula_guard(refs, "+".join(pairs))
        if line.code == "NET_CHANGE_IN_CASH":
            component_refs = [
                f"${get_column_letter(period_column)}${row_by_code[code]}"
                for code in ("CASH_FROM_OPERATIONS", "CASH_USED_INVESTING", "CASH_FROM_FINANCING")
                if code in row_by_code
            ]
            return _sum_formula(component_refs)
        if line.code == "OPENING_CASH" and prior_period is not None:
            reference = bs_value("CASH_AND_CASH_EQUIVALENTS", prior_period)
            return f"={reference}" if reference else "=NA()"
        if line.code == "CLOSING_CASH":
            reference = bs_value("CASH_AND_CASH_EQUIVALENTS", current_period)
            return f"={reference}" if reference else "=NA()"
    return _sum_formula(references)


def _write_statement_sheet(
    workbook: Workbook,
    *,
    name: str,
    statement_type: StatementType,
    statements: Sequence[Statement],
    periods: tuple[str, ...],
    pnl_by_period: Mapping[str, Statement],
    bs_by_period: Mapping[str, Statement],
    ledger_last_row: int,
) -> dict[str, dict[str, int]]:
    sheet = workbook[name]
    by_period = _statements_by_period(statements, statement_type)
    ordered_lines: list[StatementLine] = []
    seen: set[str] = set()
    for period in periods:
        statement = by_period.get(period)
        if statement is None:
            continue
        for line in statement.lines:
            if line.code not in seen:
                ordered_lines.append(line)
                seen.add(line.code)
    _add_title(sheet, name, max(3, len(periods) + 2))
    sheet.cell(2, 1, "Period balances are linked to the Trial Balance & Audit Trail sheet.")
    sheet.cell(2, 1).font = Font(italic=True, color="526579")
    headers = ("Code", "Statement line", *periods)
    for column, value in enumerate(headers, start=1):
        sheet.cell(4, column, value)
    _style_header(sheet, 4, 1, len(headers))
    row_by_code = {line.code: index for index, line in enumerate(ordered_lines, start=5)}
    for row_number, line in enumerate(ordered_lines, start=5):
        sheet.cell(row_number, 1, line.code)
        sheet.cell(row_number, 2, line.label)
        if line.is_subtotal:
            for cell in sheet[row_number][: len(headers)]:
                cell.font = Font(bold=True, color=_DARK)
                cell.fill = PatternFill("solid", fgColor=_PALE_BLUE)
        for period_column, period in enumerate(periods, start=3):
            if period not in by_period or line.code not in _line_index(by_period[period]):
                sheet.cell(row_number, period_column, "=NA()")
            else:
                formula = _statement_formula(
                    statement_type=statement_type,
                    line=line,
                    current_period=period,
                    period_column=period_column,
                    row_by_code=row_by_code,
                    periods=periods,
                    pnl_by_period=pnl_by_period,
                    bs_by_period=bs_by_period,
                    ledger_last_row=ledger_last_row,
                )
                cell = sheet.cell(row_number, period_column, formula)
                cell.number_format = _MONEY_FORMAT
    sheet.freeze_panes = "C5"
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{max(4, len(ordered_lines) + 4)}"
    _fit_columns(sheet)
    return {period: row_by_code for period in periods}


def _rows_for_statements(
    statements_by_period: Mapping[str, Statement], periods: tuple[str, ...]
) -> dict[str, int]:
    """Recreate the stable exported row order for one statement family."""
    codes: list[str] = []
    for period in periods:
        statement = statements_by_period.get(period)
        if statement is not None:
            for line in statement.lines:
                if line.code not in codes:
                    codes.append(line.code)
    return {code: row for row, code in enumerate(codes, start=5)}


def _write_trial_balance(sheet: Worksheet, ledger_rows: Sequence[LedgerRow]) -> None:
    _add_title(sheet, "Trial Balance & Audit Trail", 13)
    sheet.cell(2, 1, "Raw inputs, deterministic account mapping, and source provenance.")
    sheet.cell(2, 1).font = Font(italic=True, color="526579")
    headers = (
        "Period",
        "Account code",
        "Account name",
        "Mapped line",
        "Normal balance",
        "Debit",
        "Credit",
        "Signed balance",
        "Source file",
        "Source sheet",
        "Source row",
        "Audit exceptions",
        "Mapping confidence",
    )
    for column, value in enumerate(headers, start=1):
        sheet.cell(4, column, value)
    _style_header(sheet, 4, 1, len(headers))
    for row_number, row in enumerate(ledger_rows, start=5):
        canonical, confidence, normal_balance = map_account_to_line(
            row.account_name, row.account_code
        )
        sheet.cell(row_number, 1, row.period)
        sheet.cell(row_number, 2, row.account_code)
        sheet.cell(row_number, 3, row.account_name)
        sheet.cell(row_number, 4, canonical or "UNMAPPED")
        sheet.cell(row_number, 5, normal_balance.value if normal_balance is not None else "")
        _money_cell(
            sheet, row_number, 6, None if row.debit.value is None else row.debit.value.amount
        )
        _money_cell(
            sheet, row_number, 7, None if row.credit.value is None else row.credit.value.amount
        )
        sheet.cell(
            row_number,
            8,
            f'=IF(OR(F{row_number}="",G{row_number}="",E{row_number}=""),NA(),'
            f'IF(E{row_number}="DEBIT",F{row_number}-G{row_number},G{row_number}-F{row_number}))',
        )
        sheet.cell(row_number, 8).number_format = _MONEY_FORMAT
        sheet.cell(row_number, 9, row.source_ref.file_name)
        sheet.cell(row_number, 10, row.source_ref.sheet or "")
        sheet.cell(row_number, 11, row.source_ref.row)
        sheet.cell(
            row_number,
            12,
            "; ".join(f"{exception.code}: {exception.message}" for exception in row.exceptions),
        )
        sheet.cell(row_number, 13, str(confidence))
    sheet.freeze_panes = "A5"
    sheet.auto_filter.ref = f"A4:M{max(4, len(ledger_rows) + 4)}"
    _fit_columns(sheet)


def _ratio_formula(
    result: RatioResult,
    *,
    period: str,
    periods: tuple[str, ...],
    pnl_by_period: Mapping[str, Statement],
    bs_by_period: Mapping[str, Statement],
    cf_by_period: Mapping[str, Statement],
    pnl_rows: Mapping[str, int],
    bs_rows: Mapping[str, int],
    cf_rows: Mapping[str, int],
) -> str:
    col = get_column_letter(periods.index(period) + 3)

    def ref(sheet: str, rows: Mapping[str, int], code: str) -> str | None:
        if code not in rows:
            return None
        return f"{_quoted_sheet(sheet)}!${col}${rows[code]}"

    prior = periods[periods.index(period) - 1] if periods.index(period) > 0 else None
    use_average = result.denominator_ref.startswith("Average ")

    def average_ref(code: str) -> str | None:
        current = ref("Balance Sheet", bs_rows, code)
        if current is None:
            return None
        if not use_average or prior is None or prior not in bs_by_period:
            return current
        prior_line_index = _line_index(bs_by_period[prior])
        if code not in prior_line_index or code not in bs_rows:
            return None
        prior_col = get_column_letter(periods.index(prior) + 3)
        prior_ref = f"{_quoted_sheet('Balance Sheet')}!${prior_col}${bs_rows[code]}"
        return f"(({current}+{prior_ref})/2)"

    def required(
        refs: Sequence[str | None], numerator_expression: str, denominator_expression: str
    ) -> str:
        if any(reference is None for reference in refs):
            return "=NA()"
        present = [reference for reference in refs if reference is not None]
        count_expression = ",".join(present)
        return (
            f"=IF(COUNT({count_expression})={len(present)},"
            f"IF({denominator_expression}=0,NA(),"
            f"{numerator_expression}/{denominator_expression}),NA())"
        )

    revenue = ref("P&L", pnl_rows, "REVENUE")
    gross_profit = ref("P&L", pnl_rows, "GROSS_PROFIT")
    pbt = ref("P&L", pnl_rows, "PROFIT_BEFORE_TAX")
    pat = ref("P&L", pnl_rows, "NET_PROFIT")
    interest = ref("P&L", pnl_rows, "INTEREST_EXPENSE")
    depreciation = ref("P&L", pnl_rows, "DEPRECIATION_AMORTIZATION")
    current_assets = ref("Balance Sheet", bs_rows, "CURRENT_ASSETS")
    current_liabilities = ref("Balance Sheet", bs_rows, "CURRENT_LIABILITIES")
    cash = ref("Balance Sheet", bs_rows, "CASH_AND_CASH_EQUIVALENTS")
    inventory = ref("Balance Sheet", bs_rows, "INVENTORIES")
    _debt_codes = (
        "BORROWINGS",
        "CURRENT_BORROWINGS",
        "NON_CURRENT_LEASE_LIABILITIES",
        "CURRENT_LEASE_LIABILITIES",
    )
    debt_refs = [
        r for code in _debt_codes if (r := ref("Balance Sheet", bs_rows, code)) is not None
    ]
    debt: str | None = (
        None
        if not debt_refs
        else (debt_refs[0] if len(debt_refs) == 1 else f"SUM({','.join(debt_refs)})")
    )
    assets = average_ref("TOTAL_ASSETS")
    equity = average_ref("EQUITY_TOTAL")
    avg_inventory = average_ref("INVENTORIES")
    avg_receivables = average_ref("TRADE_RECEIVABLES")
    cfo = ref("Cash Flow", cf_rows, "CASH_FROM_OPERATIONS")

    if result.code == "GROSS_MARGIN":
        return required((gross_profit, revenue), gross_profit or "0", revenue or "0")
    if result.code == "EBITDA_MARGIN":
        numerator = (
            f"({pbt}+{interest}+{depreciation})" if pbt and interest and depreciation else "0"
        )
        return required((pbt, interest, depreciation, revenue), numerator, revenue or "0")
    if result.code == "NET_PROFIT_MARGIN":
        return required((pat, revenue), pat or "0", revenue or "0")
    if result.code == "ROA":
        return required((pat, assets), pat or "0", assets or "0")
    if result.code == "ROE":
        if pat is None or equity is None:
            return "=NA()"
        return (
            f"=IF(COUNT({pat},{equity})=2,"
            f'IF({equity}<=0,"NM",{pat}/{equity}),NA())'
        )
    if result.code == "CURRENT_RATIO":
        return required(
            (current_assets, current_liabilities), current_assets or "0", current_liabilities or "0"
        )
    if result.code == "QUICK_RATIO":
        numerator = f"({current_assets}-{inventory})" if current_assets and inventory else "0"
        return required(
            (current_assets, inventory, current_liabilities), numerator, current_liabilities or "0"
        )
    if result.code == "CASH_RATIO":
        return required((cash, current_liabilities), cash or "0", current_liabilities or "0")
    if result.code == "DEBT_TO_EQUITY":
        closing_equity = ref("Balance Sheet", bs_rows, "EQUITY_TOTAL")
        if not debt_refs or debt is None or closing_equity is None:
            return "=NA()"
        joined = ",".join((*debt_refs, closing_equity))
        return (
            f"=IF(COUNT({joined})={len(debt_refs) + 1},"
            f'IF({closing_equity}<=0,"NM",{debt}/{closing_equity}),NA())'
        )
    if result.code == "DEBT_TO_ASSETS":
        closing_assets = ref("Balance Sheet", bs_rows, "TOTAL_ASSETS")
        if not debt_refs or debt is None or closing_assets is None:
            return "=NA()"
        return required((*debt_refs, closing_assets), debt, closing_assets)
    if result.code == "INTEREST_COVERAGE":
        numerator = f"({pbt}+{interest})" if pbt and interest else "0"
        return required((pbt, interest), numerator, interest or "0")
    if result.code == "ASSET_TURNOVER":
        return required((revenue, assets), revenue or "0", assets or "0")
    if result.code == "INVENTORY_TURNOVER":
        cogs = ref("P&L", pnl_rows, "COST_OF_GOODS_SOLD")
        return required((cogs, avg_inventory), cogs or "0", avg_inventory or "0")
    if result.code == "RECEIVABLES_TURNOVER":
        return required((revenue, avg_receivables), revenue or "0", avg_receivables or "0")
    if result.code == "OPERATING_CASH_FLOW_MARGIN":
        return required((cfo, revenue), cfo or "0", revenue or "0")
    return "=NA()"


def _write_ratios(
    workbook: Workbook,
    ratios: Sequence[RatioResult],
    *,
    periods: tuple[str, ...],
    pnl_by_period: Mapping[str, Statement],
    bs_by_period: Mapping[str, Statement],
    cf_by_period: Mapping[str, Statement],
    pnl_rows: Mapping[str, int],
    bs_rows: Mapping[str, int],
    cf_rows: Mapping[str, int],
) -> None:
    sheet = workbook["Ratios"]
    _add_title(sheet, "Deterministic Financial Ratios", max(9, len(periods) + 9))
    sheet.cell(
        2, 1, "Every value is a live Excel formula; percentage values are stored as fractions."
    )
    sheet.cell(2, 1).font = Font(italic=True, color="526579")
    headers = (
        "Code",
        "Category",
        "Ratio",
        "Unit",
        "Formula",
        "Numerator reference",
        "Denominator reference",
        "Source references",
        "Audit exceptions",
        *periods,
    )
    for column, value in enumerate(headers, start=1):
        sheet.cell(4, column, value)
    _style_header(sheet, 4, 1, len(headers))
    by_key = {(item.code, item.period): item for item in ratios}
    codes: list[str] = []
    for item in ratios:
        if item.code not in codes:
            codes.append(item.code)
    for row_number, code in enumerate(codes, start=5):
        first = next(item for item in ratios if item.code == code)
        results = [by_key[(code, period)] for period in periods if (code, period) in by_key]
        sources = tuple(
            dict.fromkeys(source for result in results for source in result.source_refs)
        )
        exceptions = tuple(
            dict.fromkeys(exception for result in results for exception in result.exceptions)
        )
        sheet.cell(row_number, 1, code)
        sheet.cell(row_number, 2, first.category.value)
        sheet.cell(row_number, 3, first.name)
        sheet.cell(row_number, 4, first.unit)
        formula_text = (
            first.formula.replace("Average ", "Closing ")
            if len(periods) == 1
            and code
            in {
                "ROA",
                "ROE",
                "ASSET_TURNOVER",
                "INVENTORY_TURNOVER",
                "RECEIVABLES_TURNOVER",
            }
            else first.formula
        )
        sheet.cell(row_number, 5, formula_text)
        sheet.cell(row_number, 6, first.numerator_ref)
        sheet.cell(row_number, 7, first.denominator_ref)
        sheet.cell(row_number, 8, "; ".join(source.location for source in sources))
        sheet.cell(row_number, 9, "; ".join(f"{exc.code}: {exc.message}" for exc in exceptions))
        for column, period in enumerate(periods, start=10):
            result = by_key.get((code, period))
            if result is None:
                sheet.cell(row_number, column, "=NA()")
                continue
            cell = sheet.cell(
                row_number,
                column,
                _ratio_formula(
                    result,
                    period=period,
                    periods=periods,
                    pnl_by_period=pnl_by_period,
                    bs_by_period=bs_by_period,
                    cf_by_period=cf_by_period,
                    pnl_rows=pnl_rows,
                    bs_rows=bs_rows,
                    cf_rows=cf_rows,
                ),
            )
            cell.number_format = _PERCENT_FORMAT if result.unit == "%" else _MULTIPLE_FORMAT
    sheet.freeze_panes = "J5"
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{max(4, len(codes) + 4)}"
    _fit_columns(sheet)


def _write_summary(
    workbook: Workbook,
    *,
    periods: tuple[str, ...],
    statements: Sequence[Statement],
    checks: Sequence[CheckResult],
    ratios: Sequence[RatioResult],
    pnl_rows: Mapping[str, int],
    bs_rows: Mapping[str, int],
) -> None:
    sheet = workbook["Summary & Checks"]
    _add_title(sheet, "Financial Summary & Sanity Checks", max(5, len(periods) + 2))
    framework = statements[0].framework.value if statements else ""
    currency = statements[0].currency.value if statements else ""
    scale = statements[0].scale.label if statements else ""
    cf_note = (
        " | Cash Flow: Summary / Unavailable "
        "(single-period TB requires opening and closing balances)"
        if len(periods) == 1
        else ""
    )
    sheet.cell(2, 1, f"Framework: {framework} | Currency: {currency} | Scale: {scale}{cf_note}")
    sheet.cell(2, 1).font = Font(italic=True, color="526579")
    summary_headers = ("Period", "Revenue", "Net profit", "Total assets", "Formula links")
    for column, value in enumerate(summary_headers, start=1):
        sheet.cell(4, column, value)
    _style_header(sheet, 4, 1, len(summary_headers))
    for row_number, period in enumerate(periods, start=5):
        sheet.cell(row_number, 1, period)
        col = get_column_letter(periods.index(period) + 3)
        pnl = _quoted_sheet("P&L")
        bs = _quoted_sheet("Balance Sheet")
        for column, sheet_name, row_map, line_codes in (
            (2, pnl, pnl_rows, ("REVENUE", "REVENUE_FROM_OPERATIONS")),
            (3, pnl, pnl_rows, ("NET_PROFIT", "PROFIT_FOR_PERIOD")),
            (4, bs, bs_rows, ("TOTAL_ASSETS",)),
        ):
            target_row = next(
                (row_map[code] for code in line_codes if code in row_map),
                None,
            )
            if target_row is None:
                sheet.cell(row_number, column, None)
            else:
                cell = sheet.cell(row_number, column, f"={sheet_name}!${col}${target_row}")
                cell.number_format = _MONEY_FORMAT
        sheet.cell(row_number, 5, "Live links to statement sheets")

    check_header_row = 7 + len(periods)
    sheet.cell(check_header_row - 1, 1, "Sanity checks")
    sheet.cell(check_header_row - 1, 1).font = Font(size=12, bold=True, color=_NAVY)
    check_headers = ("Status", "Check code", "Result", "Difference", "Source references")
    for column, value in enumerate(check_headers, start=1):
        sheet.cell(check_header_row, column, value)
    _style_header(sheet, check_header_row, 1, len(check_headers))
    status_rows: list[tuple[str, str, str, Decimal | None, str]] = [
        (
            check.status or ("PASS" if check.passed else "FAIL"),
            check.code,
            check.message,
            None if check.difference is None else check.difference.amount,
            "; ".join(source.location for source in check.source_refs),
        )
        for check in checks
    ]
    status_rows.extend(
        (
            "EXCEPTION",
            f"{ratio.code}:{exception.code}",
            exception.message,
            None,
            exception.source_ref.location if exception.source_ref is not None else "",
        )
        for ratio in ratios
        for exception in ratio.exceptions
        if exception.code.startswith("RATIO_")
    )
    for row_number, (status, code, message, difference, source_refs) in enumerate(
        status_rows, start=check_header_row + 1
    ):
        sheet.cell(row_number, 1, status)
        fill = _GREEN if status == "PASS" else (_RED if status == "FAIL" else _AMBER)
        color = "006100" if status == "PASS" else ("9C0006" if status == "FAIL" else "7F6000")
        sheet.cell(row_number, 1).fill = PatternFill("solid", fgColor=fill)
        sheet.cell(row_number, 1).font = Font(bold=True, color=color)
        sheet.cell(row_number, 2, code)
        sheet.cell(row_number, 3, message)
        _money_cell(sheet, row_number, 4, difference)
        sheet.cell(row_number, 5, source_refs)
    sheet.freeze_panes = "A5"
    last_check_row = max(check_header_row, check_header_row + len(status_rows))
    sheet.auto_filter.ref = (
        f"A{check_header_row}:{get_column_letter(len(check_headers))}{last_check_row}"
    )
    _fit_columns(sheet)


def export_xlsx(
    path: Path,
    *,
    ledger_rows: Sequence[LedgerRow],
    statements: Sequence[Statement],
    ratios: Sequence[RatioResult],
    checks: Sequence[CheckResult],
) -> Path:
    """Write six styled worksheets containing live formulas and audit links.

    The caller supplies one P&L, Balance Sheet, and Cash Flow statement per
    period, plus matching ratios and the check results generated by the engine.
    Input ledger values are stored as source data; every derived statement and
    ratio value is an Excel formula linked to those cells.
    """
    if not isinstance(path, Path):
        raise TypeError("path must be a pathlib.Path.")
    periods = _unique_periods(statements)
    if not periods:
        raise ValueError("At least one statement period is required for export.")
    pnl_by_period = _statements_by_period(statements, StatementType.PROFIT_AND_LOSS)
    bs_by_period = _statements_by_period(statements, StatementType.BALANCE_SHEET)
    cf_by_period = _statements_by_period(statements, StatementType.CASH_FLOW)
    if (
        set(pnl_by_period) != set(periods)
        or set(bs_by_period) != set(periods)
        or set(cf_by_period) != set(periods)
    ):
        raise ValueError("Each period must include P&L, Balance Sheet, and Cash Flow statements.")
    ratio_keys = {(ratio.code, ratio.period) for ratio in ratios}
    ratio_codes_by_period = {
        period: {ratio.code for ratio in ratios if ratio.period == period} for period in periods
    }
    if (
        len(ratio_keys) != len(ratios)
        or {ratio.period for ratio in ratios} != set(periods)
        or any(len(codes) != 15 for codes in ratio_codes_by_period.values())
        or len({frozenset(codes) for codes in ratio_codes_by_period.values()}) != 1
    ):
        raise ValueError("Each statement period must have the same 15 unique ratio results.")

    workbook = Workbook()
    default_sheet = workbook.active
    if default_sheet is not None:
        workbook.remove(default_sheet)
    for name in _SHEET_NAMES:
        workbook.create_sheet(name)
    _write_trial_balance(workbook["Trial Balance & Audit Trail"], ledger_rows)

    pnl_rows = _write_statement_sheet(
        workbook,
        name="P&L",
        statement_type=StatementType.PROFIT_AND_LOSS,
        statements=statements,
        periods=periods,
        pnl_by_period=pnl_by_period,
        bs_by_period=bs_by_period,
        ledger_last_row=max(4, len(ledger_rows) + 4),
    )
    bs_rows = _write_statement_sheet(
        workbook,
        name="Balance Sheet",
        statement_type=StatementType.BALANCE_SHEET,
        statements=statements,
        periods=periods,
        pnl_by_period=pnl_by_period,
        bs_by_period=bs_by_period,
        ledger_last_row=max(4, len(ledger_rows) + 4),
    )
    cf_rows = _write_statement_sheet(
        workbook,
        name="Cash Flow",
        statement_type=StatementType.CASH_FLOW,
        statements=statements,
        periods=periods,
        pnl_by_period=pnl_by_period,
        bs_by_period=bs_by_period,
        ledger_last_row=max(4, len(ledger_rows) + 4),
    )
    _write_ratios(
        workbook,
        ratios,
        periods=periods,
        pnl_by_period=pnl_by_period,
        bs_by_period=bs_by_period,
        cf_by_period=cf_by_period,
        pnl_rows=pnl_rows[periods[0]],
        bs_rows=bs_rows[periods[0]],
        cf_rows=cf_rows[periods[0]],
    )
    _write_summary(
        workbook,
        periods=periods,
        statements=statements,
        checks=checks,
        ratios=ratios,
        pnl_rows=pnl_rows[periods[0]],
        bs_rows=bs_rows[periods[0]],
    )
    for sheet in workbook.worksheets:
        sheet.sheet_view.showGridLines = False
        if sheet.sheet_properties.pageSetUpPr is None:
            sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        else:
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


__all__ = ["export_xlsx"]
