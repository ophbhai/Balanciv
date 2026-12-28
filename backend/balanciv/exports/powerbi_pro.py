"""Deterministic Power BI Studio Pro TMDL/DAX semantic model generators."""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from balanciv.catalog_v2.data import ALL_CATALOG_V2
from balanciv.engine.ingest.common import parse_period_label

TABLES_SUBDIR = Path("semantic_model") / "definition" / "tables"
APPLY_SCRIPT_RELPATH = Path("semantic_model") / "apply_in_tmdl_view.tmdl"

_DEFAULT_START_YEAR = 2020
_DEFAULT_END_YEAR = 2030

_CURRENCY_FORMATS: Mapping[str, str] = {
    "INR": "₹#,##0.00",
    "USD": "$#,##0.00",
    "EUR": "€#,##0.00",
    "GBP": "£#,##0.00",
}


@dataclass(frozen=True, slots=True)
class StatementLayoutRow:
    """Single canonical row definition shared across TMDL layout and CSV exports."""

    line_key: str
    display_label: str
    statement_type: str
    section: str
    display_order: int
    sign_multiplier: int
    is_subtotal: bool = False


@dataclass(frozen=True, slots=True)
class MeasureDefinition:
    """Canonical DAX measure shared between _measures.tmdl and dax_measures.dax."""

    name: str
    expression_lines: tuple[str, ...]
    format_string: str
    display_folder: str
    format_string_definition: str | None = None


STATEMENT_LAYOUT_ROWS: tuple[StatementLayoutRow, ...] = (
    # Profit & Loss (10–120)
    StatementLayoutRow("REVENUE", "Revenue from Operations", "PROFIT_AND_LOSS", "Revenue", 10, 1),
    StatementLayoutRow(
        "COST_OF_GOODS_SOLD", "Cost of Goods Sold", "PROFIT_AND_LOSS", "Direct Costs", 20, -1
    ),
    StatementLayoutRow(
        "GROSS_PROFIT", "Gross Profit", "PROFIT_AND_LOSS", "Gross Profit", 30, 1, True
    ),
    StatementLayoutRow(
        "OTHER_INCOME",
        "Other Income",
        "PROFIT_AND_LOSS",
        "Revenue",
        15,
        1,
    ),
    StatementLayoutRow(
        "EMPLOYEE_BENEFITS",
        "Employee Benefits Expense",
        "PROFIT_AND_LOSS",
        "Operating Expenses",
        40,
        -1,
    ),
    StatementLayoutRow(
        "DEPRECIATION_AMORTIZATION",
        "Depreciation and Amortization",
        "PROFIT_AND_LOSS",
        "Operating Expenses",
        50,
        -1,
    ),
    StatementLayoutRow(
        "OTHER_OPERATING_EXPENSES",
        "Other Operating Expenses",
        "PROFIT_AND_LOSS",
        "Operating Expenses",
        60,
        -1,
    ),
    StatementLayoutRow(
        "EBITDA", "EBITDA", "PROFIT_AND_LOSS", "Operating Profit", 70, 1, True
    ),
    StatementLayoutRow(
        "INTEREST_EXPENSE", "Interest Expense", "PROFIT_AND_LOSS", "Finance Costs", 80, -1
    ),
    StatementLayoutRow(
        "SHARE_OF_JV_ASSOCIATES",
        "Share of Profit/(Loss) of JV and Associates",
        "PROFIT_AND_LOSS",
        "Other / Exceptional",
        85,
        1,
    ),
    StatementLayoutRow(
        "EXCEPTIONAL_ITEMS",
        "Exceptional Items",
        "PROFIT_AND_LOSS",
        "Other / Exceptional",
        88,
        -1,
    ),
    StatementLayoutRow(
        "PROFIT_BEFORE_TAX",
        "Profit Before Tax",
        "PROFIT_AND_LOSS",
        "Profit Before Tax",
        90,
        1,
        True,
    ),
    StatementLayoutRow("TAX_EXPENSE", "Tax Expense", "PROFIT_AND_LOSS", "Tax Expense", 100, -1),
    StatementLayoutRow(
        "PROFIT_AFTER_TAX",
        "Profit After Tax",
        "PROFIT_AND_LOSS",
        "Profit After Tax",
        110,
        1,
        True,
    ),
    StatementLayoutRow("NET_PROFIT", "Net Income", "PROFIT_AND_LOSS", "Net Income", 120, 1, True),
    # Balance Sheet — Assets (210–270)
    StatementLayoutRow(
        "CASH_AND_CASH_EQUIVALENTS",
        "Cash and Cash Equivalents",
        "BALANCE_SHEET",
        "Current Assets",
        210,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_INVESTMENTS",
        "Current Investments",
        "BALANCE_SHEET",
        "Current Assets",
        215,
        1,
    ),
    StatementLayoutRow(
        "TRADE_RECEIVABLES", "Trade Receivables", "BALANCE_SHEET", "Current Assets", 220, 1
    ),
    StatementLayoutRow(
        "OTHER_RECEIVABLES", "Other Receivables", "BALANCE_SHEET", "Current Assets", 225, 1
    ),
    StatementLayoutRow("INVENTORIES", "Inventories", "BALANCE_SHEET", "Current Assets", 230, 1),
    StatementLayoutRow(
        "PREPAID_EXPENSES", "Prepaid Expenses", "BALANCE_SHEET", "Current Assets", 234, 1
    ),
    StatementLayoutRow(
        "OTHER_CURRENT_ASSETS",
        "Other Current Assets",
        "BALANCE_SHEET",
        "Current Assets",
        236,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_ASSETS", "Total Current Assets", "BALANCE_SHEET", "Current Assets", 240, 1, True
    ),
    StatementLayoutRow(
        "FIXED_ASSETS_PPE",
        "Property, Plant and Equipment",
        "BALANCE_SHEET",
        "Non-Current Assets",
        250,
        1,
    ),
    StatementLayoutRow(
        "INTANGIBLE_ASSETS", "Intangible Assets", "BALANCE_SHEET", "Non-Current Assets", 260, 1
    ),
    StatementLayoutRow(
        "NON_CURRENT_INVESTMENTS",
        "Non-current Investments",
        "BALANCE_SHEET",
        "Non-Current Assets",
        262,
        1,
    ),
    StatementLayoutRow(
        "DEFERRED_TAX_ASSETS",
        "Deferred Tax Assets",
        "BALANCE_SHEET",
        "Non-Current Assets",
        264,
        1,
    ),
    StatementLayoutRow(
        "OTHER_NON_CURRENT_ASSETS",
        "Other Non-current Assets",
        "BALANCE_SHEET",
        "Non-Current Assets",
        266,
        1,
    ),
    StatementLayoutRow(
        "TOTAL_ASSETS", "Total Assets", "BALANCE_SHEET", "Total Assets", 270, 1, True
    ),
    # Balance Sheet — Liabilities & Equity (310–390)
    StatementLayoutRow(
        "TRADE_PAYABLES", "Trade Payables", "BALANCE_SHEET", "Current Liabilities", 310, 1
    ),
    StatementLayoutRow(
        "ACCRUED_EXPENSES", "Accrued Expenses", "BALANCE_SHEET", "Current Liabilities", 312, 1
    ),
    StatementLayoutRow(
        "CURRENT_BORROWINGS",
        "Current Maturities of Long-term Debt",
        "BALANCE_SHEET",
        "Current Liabilities",
        314,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_LEASE_LIABILITIES",
        "Current Lease Liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        316,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_TAX_LIABILITIES",
        "Current Tax Liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        317,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_UNEARNED_REVENUE",
        "Unearned Revenue (Current)",
        "BALANCE_SHEET",
        "Current Liabilities",
        318,
        1,
    ),
    StatementLayoutRow(
        "OTHER_CURRENT_LIABILITIES",
        "Other Current Liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        319,
        1,
    ),
    StatementLayoutRow(
        "CURRENT_LIABILITIES",
        "Total Current Liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        320,
        1,
        True,
    ),
    StatementLayoutRow(
        "BORROWINGS", "Borrowings", "BALANCE_SHEET", "Non-Current Liabilities", 330, 1
    ),
    StatementLayoutRow(
        "NON_CURRENT_LEASE_LIABILITIES",
        "Non-current Lease Liabilities",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        332,
        1,
    ),
    StatementLayoutRow(
        "NON_CURRENT_UNEARNED_REVENUE",
        "Unearned Revenue (Non-current)",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        334,
        1,
    ),
    StatementLayoutRow(
        "EMPLOYEE_BENEFIT_OBLIGATIONS",
        "Employee Benefit Obligations",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        335,
        1,
    ),
    StatementLayoutRow(
        "DEFERRED_TAX_LIABILITIES",
        "Deferred Tax Liabilities",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        336,
        1,
    ),
    StatementLayoutRow(
        "OTHER_NON_CURRENT_LIABILITIES",
        "Other Non-current Liabilities",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        338,
        1,
    ),
    StatementLayoutRow(
        "LONG_TERM_LIABILITIES",
        "Total Non-Current Liabilities",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        340,
        1,
        True,
    ),
    StatementLayoutRow(
        "TOTAL_LIABILITIES",
        "Total Liabilities",
        "BALANCE_SHEET",
        "Total Liabilities",
        350,
        1,
        True,
    ),
    StatementLayoutRow("SHARE_CAPITAL", "Share Capital", "BALANCE_SHEET", "Equity", 360, 1),
    StatementLayoutRow(
        "RETAINED_EARNINGS", "Retained Earnings", "BALANCE_SHEET", "Equity", 370, 1
    ),
    StatementLayoutRow(
        "CURRENT_PERIOD_PROFIT",
        "Current Period Profit (from P&L)",
        "BALANCE_SHEET",
        "Equity",
        380,
        1,
    ),
    StatementLayoutRow(
        "EQUITY_TOTAL", "Total Equity", "BALANCE_SHEET", "Total Equity", 390, 1, True
    ),
    # Cash Flow Statement (401–462)
    StatementLayoutRow(
        "CF_NET_PROFIT",
        "Net Profit for the Period",
        "CASH_FLOW",
        "Operating Activities",
        401,
        1,
    ),
    StatementLayoutRow(
        "CF_DEPRECIATION_ADD_BACK",
        "Depreciation and Amortization",
        "CASH_FLOW",
        "Operating Activities",
        402,
        1,
    ),
    StatementLayoutRow(
        "CF_INTEREST_ADD_BACK",
        "Finance Costs Added Back",
        "CASH_FLOW",
        "Operating Activities",
        403,
        1,
    ),
    StatementLayoutRow(
        "CF_CHANGE_RECEIVABLES",
        "Change in Trade Receivables",
        "CASH_FLOW",
        "Operating Activities",
        404,
        1,
    ),
    StatementLayoutRow(
        "CF_CHANGE_INVENTORIES",
        "Change in Inventories",
        "CASH_FLOW",
        "Operating Activities",
        405,
        1,
    ),
    StatementLayoutRow(
        "CF_CHANGE_PAYABLES",
        "Change in Trade Payables",
        "CASH_FLOW",
        "Operating Activities",
        406,
        1,
    ),
    StatementLayoutRow(
        "CASH_FROM_OPERATIONS",
        "Cash Flow from Operating Activities",
        "CASH_FLOW",
        "Operating Activities",
        410,
        1,
        True,
    ),
    StatementLayoutRow(
        "CF_CAPEX_PPE",
        "Purchase / Disposal of Property, Plant & Equipment",
        "CASH_FLOW",
        "Investing Activities",
        421,
        1,
    ),
    StatementLayoutRow(
        "CF_CAPEX_INTANGIBLES",
        "Purchase / Disposal of Intangible Assets",
        "CASH_FLOW",
        "Investing Activities",
        422,
        1,
    ),
    StatementLayoutRow(
        "CASH_USED_INVESTING",
        "Cash Flow from Investing Activities",
        "CASH_FLOW",
        "Investing Activities",
        430,
        1,
        True,
    ),
    StatementLayoutRow(
        "CF_BORROWINGS_CHANGE",
        "Net Proceeds / Repayment of Borrowings",
        "CASH_FLOW",
        "Financing Activities",
        441,
        1,
    ),
    StatementLayoutRow(
        "CF_SHARE_CAPITAL_CHANGE",
        "Proceeds from Issue of Share Capital",
        "CASH_FLOW",
        "Financing Activities",
        442,
        1,
    ),
    StatementLayoutRow(
        "CF_DIVIDENDS_PAID",
        "Dividends Paid",
        "CASH_FLOW",
        "Financing Activities",
        443,
        1,
    ),
    StatementLayoutRow(
        "CF_INTEREST_PAID",
        "Interest Paid",
        "CASH_FLOW",
        "Financing Activities",
        444,
        1,
    ),
    StatementLayoutRow(
        "CASH_FROM_FINANCING",
        "Cash Flow from Financing Activities",
        "CASH_FLOW",
        "Financing Activities",
        450,
        1,
        True,
    ),
    StatementLayoutRow(
        "NET_CHANGE_IN_CASH",
        "Net Change in Cash and Cash Equivalents",
        "CASH_FLOW",
        "Cash Reconciliation",
        460,
        1,
        True,
    ),
    StatementLayoutRow(
        "OPENING_CASH",
        "Opening Cash and Cash Equivalents",
        "CASH_FLOW",
        "Cash Reconciliation",
        461,
        1,
    ),
    StatementLayoutRow(
        "CLOSING_CASH",
        "Closing Cash and Cash Equivalents",
        "CASH_FLOW",
        "Cash Reconciliation",
        462,
        1,
        False,
    ),
)

_EXISTING_LAYOUT_KEYS = {row.line_key for row in STATEMENT_LAYOUT_ROWS}
_STMT_TYPE_MAP: Mapping[str, str] = {
    "PL": "PROFIT_AND_LOSS",
    "BS": "BALANCE_SHEET",
    "CF": "CASH_FLOW",
}
_V2_EXTRA_LAYOUT_ROWS: tuple[StatementLayoutRow, ...] = tuple(
    StatementLayoutRow(
        entry.code,
        entry.label,
        _STMT_TYPE_MAP.get(entry.statement, "BALANCE_SHEET"),
        entry.schedule_iii.get("div2") or entry.section.replace("_", " ").title(),
        1000 + entry.report_order,
        entry.sign_multiplier,
        entry.derived,
    )
    for entry in ALL_CATALOG_V2
    if entry.code not in _EXISTING_LAYOUT_KEYS
)
STATEMENT_LAYOUT_ROWS = (*STATEMENT_LAYOUT_ROWS, *_V2_EXTRA_LAYOUT_ROWS)

STATEMENT_LAYOUT_BY_KEY: Mapping[str, StatementLayoutRow] = {
    row.line_key: row for row in STATEMENT_LAYOUT_ROWS
}


def currency_format_string(currency: str | None) -> str:
    """Return a clean Excel/DAX monetary format string for the given ISO currency."""
    if not currency:
        return "#,##0.00"
    return _CURRENCY_FORMATS.get(currency.upper(), "#,##0.00")


def resolve_calendar_bounds(
    periods: Sequence[str] | None,
    fy_start_month: int = 4,
) -> tuple[int, int]:
    """Derive dynamic dim_calendar FY start/end year bounds from exported period labels."""
    if not periods:
        return _DEFAULT_START_YEAR, _DEFAULT_END_YEAR
    years: list[int] = []
    for period in periods:
        parsed = parse_period_label(period, fy_start_month=fy_start_month)
        if parsed is not None:
            years.append(parsed[2])
    if not years:
        return _DEFAULT_START_YEAR, _DEFAULT_END_YEAR
    return min(years) - 1, max(years) + 2


def get_core_measure_definitions(currency: str | None = None) -> tuple[MeasureDefinition, ...]:
    """Return canonical CFO-grade DAX measures shared between _measures.tmdl and .dax."""
    money_fmt = currency_format_string(currency)
    return (
        # Helper & presentation measures
        MeasureDefinition(
            name="Latest Period",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "RETURN",
                "\tCALCULATE(",
                "\t\tMAX(dim_periods[period]),",
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
            ),
            format_string="@",
            display_folder="Helpers",
        ),
        MeasureDefinition(
            name="Statement Amount",
            expression_lines=(
                "IF(",
                "\tNOT ISINSCOPE(dim_statement_layout[display_label]),",
                "\tBLANK(),",
                "\tVAR StmtType = SELECTEDVALUE(dim_statement_layout[statement_type])",
                "\tVAR LatestOrder = MAX(dim_periods[period_order])",
                "\tRETURN",
                "\t\tSWITCH(",
                "\t\t\tStmtType,",
                '\t\t\t"PROFIT_AND_LOSS", SUM(fact_pnl[amount]),',
                '\t\t\t"CASH_FLOW", SUM(fact_cash_flow[amount]),',
                '\t\t\t"BALANCE_SHEET", CALCULATE(',
                "\t\t\t\tSUM(fact_balance_sheet[amount]),",
                "\t\t\t\tdim_periods[period_order] = LatestOrder",
                "\t\t\t),",
                "\t\t\tBLANK()",
                "\t\t)",
                ")",
            ),
            format_string=money_fmt,
            display_folder="Statements",
        ),
        MeasureDefinition(
            name="Formatted Ratio Value",
            expression_lines=(
                "IF(",
                "\tHASONEVALUE(fact_ratios[ratio_code]),",
                "\tSELECTEDVALUE(fact_ratios[value]),",
                "\tBLANK()",
                ")",
            ),
            format_string='0.00',
            display_folder="Ratios",
            format_string_definition=(
                'IF(SELECTEDVALUE(fact_ratios[unit]) = "%", "0.0%", "0.00""x""")'
            ),
        ),
        # Flow measures (Profit & Loss)
        MeasureDefinition(
            name="Revenue",
            expression_lines=(
                "CALCULATE(",
                "\tSUM(fact_pnl[amount]),",
                '\tfact_pnl[canonical_code] = "REVENUE"',
                ")",
            ),
            format_string=money_fmt,
            display_folder="Profit & Loss",
        ),
        MeasureDefinition(
            name="COGS",
            expression_lines=(
                "CALCULATE(",
                "\tSUM(fact_pnl[amount]),",
                '\tfact_pnl[canonical_code] = "COST_OF_GOODS_SOLD"',
                ")",
            ),
            format_string=money_fmt,
            display_folder="Profit & Loss",
        ),
        MeasureDefinition(
            name="Gross Profit",
            expression_lines=("[Revenue] - [COGS]",),
            format_string=money_fmt,
            display_folder="Profit & Loss",
        ),
        MeasureDefinition(
            name="Gross Margin %",
            expression_lines=(
                "// Guard: returns BLANK() for service/telecom runs with unmapped or zero COGS.",
                "IF(ISBLANK([COGS]) || [COGS] = 0, BLANK(), DIVIDE([Gross Profit], [Revenue]))",
            ),
            format_string="0.0%",
            display_folder="Profitability",
        ),
        MeasureDefinition(
            name="EBITDA",
            expression_lines=(
                "CALCULATE(",
                "\tSUM(fact_pnl[amount]),",
                "\tfact_pnl[canonical_code] IN {",
                '\t\t"PROFIT_BEFORE_TAX",',
                '\t\t"INTEREST_EXPENSE",',
                '\t\t"DEPRECIATION_AMORTIZATION"',
                "\t}",
                ")",
            ),
            format_string=money_fmt,
            display_folder="Profitability",
        ),
        MeasureDefinition(
            name="EBITDA Margin %",
            expression_lines=("DIVIDE([EBITDA], [Revenue])",),
            format_string="0.0%",
            display_folder="Profitability",
        ),
        MeasureDefinition(
            name="Net Income",
            expression_lines=(
                "CALCULATE(",
                "\tSUM(fact_pnl[amount]),",
                '\tfact_pnl[canonical_code] = "NET_PROFIT"',
                ")",
            ),
            format_string=money_fmt,
            display_folder="Profit & Loss",
        ),
        MeasureDefinition(
            name="Net Margin %",
            expression_lines=("DIVIDE([Net Income], [Revenue])",),
            format_string="0.0%",
            display_folder="Profitability",
        ),
        MeasureDefinition(
            name="YoY Revenue Growth %",
            expression_lines=(
                "VAR CurrentOrder = MAX(dim_periods[period_order])",
                "VAR CurrentRev =",
                "\tCALCULATE([Revenue], dim_periods[period_order] = CurrentOrder)",
                "VAR PriorRev =",
                "\tCALCULATE(",
                "\t\t[Revenue],",
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = CurrentOrder - 1)",
                "\t)",
                "RETURN",
                "\tIF(ISBLANK(PriorRev) || PriorRev = 0, BLANK(), "
                "DIVIDE(CurrentRev - PriorRev, ABS(PriorRev)))",
            ),
            format_string="0.0%",
            display_folder="Growth",
        ),
        # Semi-additive Balance Sheet measures (locked to LatestPeriodOrder)
        MeasureDefinition(
            name="Total Assets",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "RETURN",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TOTAL_ASSETS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
            ),
            format_string=money_fmt,
            display_folder="Balance Sheet",
        ),
        MeasureDefinition(
            name="Current Assets",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "RETURN",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "CURRENT_ASSETS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
            ),
            format_string=money_fmt,
            display_folder="Balance Sheet",
        ),
        MeasureDefinition(
            name="Current Liabilities",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "RETURN",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "CURRENT_LIABILITIES",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
            ),
            format_string=money_fmt,
            display_folder="Balance Sheet",
        ),
        MeasureDefinition(
            name="Net Working Capital",
            expression_lines=("[Current Assets] - [Current Liabilities]",),
            format_string=money_fmt,
            display_folder="Working Capital",
        ),
        MeasureDefinition(
            name="Current Ratio",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR CurrentAssetsVal =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "CURRENT_ASSETS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR CurrentLiabilitiesVal =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "CURRENT_LIABILITIES",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "RETURN",
                "\tDIVIDE(CurrentAssetsVal, CurrentLiabilitiesVal)",
            ),
            format_string='0.00"x"',
            display_folder="Liquidity",
        ),
        MeasureDefinition(
            name="Debt to Equity",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LtBorrowings =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "BORROWINGS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR OtherDebt =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] IN '
                '{"CURRENT_BORROWINGS", "NON_CURRENT_LEASE_LIABILITIES", '
                '"CURRENT_LEASE_LIABILITIES"},',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR TotalDebt = IF(ISBLANK(LtBorrowings) && ISBLANK(OtherDebt), "
                "BLANK(), COALESCE(LtBorrowings, 0) + COALESCE(OtherDebt, 0))",
                "VAR TotalEquity =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "EQUITY_TOTAL",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "RETURN",
                "\tIF(TotalEquity <= 0, BLANK(), DIVIDE(TotalDebt, TotalEquity))",
            ),
            format_string='0.00"x"',
            display_folder="Leverage",
        ),
        MeasureDefinition(
            name="Net Debt",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR BorrowingsVal =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "BORROWINGS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR OtherDebtVal =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] IN '
                '{"CURRENT_BORROWINGS", "NON_CURRENT_LEASE_LIABILITIES", '
                '"CURRENT_LEASE_LIABILITIES"},',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR TotalDebtVal = IF(ISBLANK(BorrowingsVal) && ISBLANK(OtherDebtVal), "
                "BLANK(), COALESCE(BorrowingsVal, 0) + COALESCE(OtherDebtVal, 0))",
                "VAR CashVal =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "CASH_AND_CASH_EQUIVALENTS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "RETURN",
                "\tTotalDebtVal - CashVal",
            ),
            format_string=money_fmt,
            display_folder="Leverage",
        ),
        MeasureDefinition(
            name="Net Debt to EBITDA",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestEBITDA =",
                "\tCALCULATE([EBITDA], dim_periods[period_order] = LatestPeriodOrder)",
                "RETURN",
                "\tIF(LatestEBITDA <= 0, BLANK(), DIVIDE([Net Debt], LatestEBITDA))",
            ),
            format_string='0.00"x"',
            display_folder="Leverage",
        ),
        MeasureDefinition(
            name="ROE",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestNetIncome =",
                "\tCALCULATE([Net Income], dim_periods[period_order] = LatestPeriodOrder)",
                "VAR ClosingEquity =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "EQUITY_TOTAL",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR PriorEquity =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "EQUITY_TOTAL",',
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = LatestPeriodOrder - 1)",
                "\t)",
                "VAR AvgEquity =",
                "\tIF(ISBLANK(PriorEquity), ClosingEquity, DIVIDE(ClosingEquity + PriorEquity, 2))",
                "RETURN",
                "\tIF(AvgEquity <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgEquity))",
            ),
            format_string="0.0%",
            display_folder="Profitability",
        ),
        MeasureDefinition(
            name="ROA",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestNetIncome =",
                "\tCALCULATE([Net Income], dim_periods[period_order] = LatestPeriodOrder)",
                "VAR ClosingAssets =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TOTAL_ASSETS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR PriorAssets =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TOTAL_ASSETS",',
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = LatestPeriodOrder - 1)",
                "\t)",
                "VAR AvgAssets =",
                "\tIF(ISBLANK(PriorAssets), ClosingAssets, DIVIDE(ClosingAssets + PriorAssets, 2))",
                "RETURN",
                "\tIF(AvgAssets <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgAssets))",
            ),
            format_string="0.0%",
            display_folder="Profitability",
        ),
        # Cash Flow measures
        MeasureDefinition(
            name="Operating Cash Flow",
            expression_lines=(
                "CALCULATE(",
                "\tSUM(fact_cash_flow[amount]),",
                '\tfact_cash_flow[canonical_code] = "CASH_FROM_OPERATIONS"',
                ")",
            ),
            format_string=money_fmt,
            display_folder="Cash Flow",
        ),
        MeasureDefinition(
            name="Free Cash Flow",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR CFO =",
                "\tCALCULATE(",
                "\t\tSUM(fact_cash_flow[amount]),",
                '\t\tfact_cash_flow[canonical_code] = "CASH_FROM_OPERATIONS",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR CapExOutflow =",
                "\tCALCULATE(",
                "\t\tSUM(fact_cash_flow[amount]),",
                '\t\tfact_cash_flow[canonical_code] IN {"CF_CAPEX_PPE", "CF_CAPEX_INTANGIBLES"},',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR CapEx = -COALESCE(CapExOutflow, 0)",
                "RETURN",
                "\tIF(ISBLANK(CFO), BLANK(), CFO - CapEx)",
            ),
            format_string=money_fmt,
            display_folder="Cash Flow",
        ),
        # Working Capital Efficiency (Days)
        MeasureDefinition(
            name="DSO (Days)",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestRev =",
                "\tCALCULATE([Revenue], dim_periods[period_order] = LatestPeriodOrder)",
                "VAR ClosingAR =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TRADE_RECEIVABLES",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR PriorAR =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TRADE_RECEIVABLES",',
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = LatestPeriodOrder - 1)",
                "\t)",
                "VAR AvgAR = IF(ISBLANK(PriorAR), ClosingAR, DIVIDE(ClosingAR + PriorAR, 2))",
                "RETURN",
                "\tDIVIDE(AvgAR, LatestRev) * 365",
            ),
            format_string='0.0" d"',
            display_folder="Working Capital",
        ),
        MeasureDefinition(
            name="DIO (Days)",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestCOGS =",
                "\tCALCULATE([COGS], dim_periods[period_order] = LatestPeriodOrder)",
                "VAR ClosingInv =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "INVENTORIES",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR PriorInv =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "INVENTORIES",',
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = LatestPeriodOrder - 1)",
                "\t)",
                "VAR AvgInv = IF(ISBLANK(PriorInv), ClosingInv, DIVIDE(ClosingInv + PriorInv, 2))",
                "RETURN",
                "\tDIVIDE(AvgInv, LatestCOGS) * 365",
            ),
            format_string='0.0" d"',
            display_folder="Working Capital",
        ),
        MeasureDefinition(
            name="DPO (Days)",
            expression_lines=(
                "VAR LatestPeriodOrder = MAX(dim_periods[period_order])",
                "VAR LatestCOGS =",
                "\tCALCULATE([COGS], dim_periods[period_order] = LatestPeriodOrder)",
                "VAR ClosingAP =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TRADE_PAYABLES",',
                "\t\tdim_periods[period_order] = LatestPeriodOrder",
                "\t)",
                "VAR PriorAP =",
                "\tCALCULATE(",
                "\t\tSUM(fact_balance_sheet[amount]),",
                '\t\tfact_balance_sheet[canonical_code] = "TRADE_PAYABLES",',
                "\t\tFILTER(ALL(dim_periods), dim_periods[period_order] = LatestPeriodOrder - 1)",
                "\t)",
                "VAR AvgAP = IF(ISBLANK(PriorAP), ClosingAP, DIVIDE(ClosingAP + PriorAP, 2))",
                "RETURN",
                "\tDIVIDE(AvgAP, LatestCOGS) * 365",
            ),
            format_string='0.0" d"',
            display_folder="Working Capital",
        ),
        MeasureDefinition(
            name="Cash Conversion Cycle (Days)",
            expression_lines=("[DSO (Days)] + [DIO (Days)] - [DPO (Days)]",),
            format_string='0.0" d"',
            display_folder="Working Capital",
        ),
    )


CORE_MEASURE_DEFINITIONS: tuple[MeasureDefinition, ...] = get_core_measure_definitions()


def _validate_fy_start_month(fy_start_month: int) -> int:
    if isinstance(fy_start_month, bool) or not isinstance(fy_start_month, int):
        raise ValueError("fy_start_month must be an integer between 1 and 12.")
    if fy_start_month < 1 or fy_start_month > 12:
        raise ValueError(f"fy_start_month must be between 1 and 12, got {fy_start_month}.")
    return fy_start_month


def _tables_dir(out_dir: Path) -> Path:
    target = Path(out_dir) / TABLES_SUBDIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def _dax_escape(text: str) -> str:
    return text.replace('"', '""')


def _format_tmdl_measure_name(name: str) -> str:
    if any(ch in name for ch in (" ", "%", "(", ")")):
        return f"'{name}'"
    return name


def build_unified_dax_measures_text(
    entity_name: str,
    framework_value: str,
    *,
    currency: str | None = None,
) -> str:
    """Render standalone dax_measures.dax from the exact same definitions as _measures.tmdl."""
    header = [
        "// Balanciv Power BI DAX Measures (Single Source of Truth with _measures.tmdl)",
        f"// Entity: {entity_name} | Framework: {framework_value}",
        "",
    ]
    blocks: list[str] = []
    for measure in get_core_measure_definitions(currency):
        body = "\n".join(measure.expression_lines).replace("\t", "    ")
        blocks.append(f"{measure.name} =\n{body}")
    return "\n".join(header) + "\n\n".join(blocks) + "\n"


def _render_dim_calendar_tmdl(
    fy_start_month: int,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
) -> str:
    start_month = _validate_fy_start_month(fy_start_month)
    fy_offset = start_month - 1
    cal_start_year = _DEFAULT_START_YEAR if start_year is None else start_year
    cal_end_year = _DEFAULT_END_YEAR if end_year is None else end_year

    if start_month == 1:
        fy_label_expr = '"FY" & FORMAT(FYStartYear, "0000")'
        final_year = cal_end_year
        final_month = 12
    else:
        fy_label_expr = (
            '"FY" & FORMAT(FYStartYear, "0000") & "-" & RIGHT(FORMAT(FYStartYear + 1, "0000"), 2)'
        )
        final_year = cal_end_year + 1
        final_month = start_month - 1
    final_day = calendar.monthrange(final_year, final_month)[1]

    quarter_offset_expr = f"VAR FYMonth = MOD(MONTH([Date]) - {fy_offset} + 11, 12) + 1"
    fy_start_year_expr = (
        f"VAR FYStartYear = IF(MONTH([Date]) >= {start_month}, YEAR([Date]), YEAR([Date]) - 1)"
    )

    return f"""table dim_calendar
\tdataCategory: Time

\tcolumn date
\t\tdataType: dateTime
\t\tisKey
\t\tformatString: yyyy-mm-dd
\t\tsummarizeBy: none
\t\tsourceColumn: [Date]

\tcolumn calendar_year
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [calendar_year]

\tcolumn month_num
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [month_num]

\tcolumn month_name
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsortByColumn: month_num
\t\tsourceColumn: [month_name]

\tcolumn fy_start_year
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [fy_start_year]

\tcolumn fy_label
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsortByColumn: fy_start_year
\t\tsourceColumn: [fy_label]

\tcolumn fy_month_num
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [fy_month_num]

\tcolumn fy_year_month
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsourceColumn: [fy_year_month]

\tcolumn fy_quarter_num
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [fy_quarter_num]

\tcolumn fy_quarter
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsortByColumn: fy_quarter_num
\t\tsourceColumn: [fy_quarter]

\tpartition dim_calendar = calculated
\t\tmode: import
\t\tsource =
\t\t\t\tVAR BaseDates =
\t\t\t\t\tCALENDAR(
\t\t\t\t\t\tDATE({cal_start_year}, {start_month}, 1),
\t\t\t\t\t\tDATE({final_year}, {final_month}, {final_day})
\t\t\t\t\t)
\t\t\t\tRETURN
\t\t\t\t\tADDCOLUMNS(
\t\t\t\t\t\tBaseDates,
\t\t\t\t\t\t"calendar_year", YEAR([Date]),
\t\t\t\t\t\t"month_num", MONTH([Date]),
\t\t\t\t\t\t"month_name", FORMAT([Date], "MMM"),
\t\t\t\t\t\t"fy_start_year",
\t\t\t\t\t\t\t{fy_start_year_expr}
\t\t\t\t\t\t\tRETURN FYStartYear,
\t\t\t\t\t\t"fy_label",
\t\t\t\t\t\t\t{fy_start_year_expr}
\t\t\t\t\t\t\tRETURN {fy_label_expr},
\t\t\t\t\t\t"fy_month_num",
\t\t\t\t\t\t\t{quarter_offset_expr}
\t\t\t\t\t\t\tRETURN FYMonth,
\t\t\t\t\t\t"fy_year_month",
\t\t\t\t\t\t\t{fy_start_year_expr}
\t\t\t\t\t\t\t{quarter_offset_expr}
\t\t\t\t\t\t\tRETURN FORMAT(FYStartYear, "0000") & "-M" & FORMAT(FYMonth, "00"),
\t\t\t\t\t\t"fy_quarter_num",
\t\t\t\t\t\t\t{quarter_offset_expr}
\t\t\t\t\t\t\tRETURN INT(ROUNDUP(FYMonth / 3, 0)),
\t\t\t\t\t\t"fy_quarter",
\t\t\t\t\t\t\t{quarter_offset_expr}
\t\t\t\t\t\t\tRETURN "Q" & FORMAT(INT(ROUNDUP(FYMonth / 3, 0)), "0")
\t\t\t\t\t)
"""


def _render_dim_statement_layout_tmdl() -> str:
    valid_signs = {Decimal("-1"), Decimal("1")}
    data_lines: list[str] = []
    for row in STATEMENT_LAYOUT_ROWS:
        if Decimal(row.sign_multiplier) not in valid_signs:
            raise ValueError(
                f"Invalid sign_multiplier {row.sign_multiplier} for line_key {row.line_key}."
            )
        line_key = _dax_escape(row.line_key)
        display_label = _dax_escape(row.display_label)
        stmt_type = _dax_escape(row.statement_type)
        section = _dax_escape(row.section)
        subtotal_literal = "TRUE" if row.is_subtotal else "FALSE"
        data_lines.append(
            f'\t\t\t\t\t\t{{ "{line_key}", "{display_label}", "{stmt_type}", "{section}", '
            f"{row.display_order}, {row.sign_multiplier}, {subtotal_literal} }}"
        )
    datatable_body = ",\n".join(data_lines)

    return f"""table dim_statement_layout

\tcolumn line_key
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsortByColumn: display_order
\t\tsourceColumn: [line_key]

\tcolumn display_label
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsortByColumn: display_order
\t\tsourceColumn: [display_label]

\tcolumn statement_type
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsourceColumn: [statement_type]

\tcolumn section
\t\tdataType: string
\t\tsummarizeBy: none
\t\tsourceColumn: [section]

\tcolumn display_order
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [display_order]

\tcolumn sign_multiplier
\t\tdataType: int64
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [sign_multiplier]

\tcolumn is_subtotal
\t\tdataType: boolean
\t\tsummarizeBy: none
\t\tsourceColumn: [is_subtotal]

\tpartition dim_statement_layout = calculated
\t\tmode: import
\t\tsource =
\t\t\t\tDATATABLE(
\t\t\t\t\t"line_key", STRING,
\t\t\t\t\t"display_label", STRING,
\t\t\t\t\t"statement_type", STRING,
\t\t\t\t\t"section", STRING,
\t\t\t\t\t"display_order", INTEGER,
\t\t\t\t\t"sign_multiplier", INTEGER,
\t\t\t\t\t"is_subtotal", BOOLEAN,
\t\t\t\t\t{{
{datatable_body}
\t\t\t\t\t}}
\t\t\t\t)
"""


def _render_measures_tmdl(currency: str | None = None) -> str:
    measure_blocks: list[str] = []
    for measure in get_core_measure_definitions(currency):
        tmdl_name = _format_tmdl_measure_name(measure.name)
        if len(measure.expression_lines) == 1:
            expr = f"\tmeasure {tmdl_name} = {measure.expression_lines[0]}"
        else:
            indented_lines = "\n".join(f"\t\t\t{line}" for line in measure.expression_lines)
            expr = f"\tmeasure {tmdl_name} =\n{indented_lines}"
        lines = [expr]
        if measure.format_string_definition is not None:
            lines.append(f"\t\tformatStringDefinition = {measure.format_string_definition}")
        else:
            lines.append(f"\t\tformatString: {measure.format_string}")
        lines.append(f"\t\tdisplayFolder: {measure.display_folder}")
        measure_blocks.append("\n".join(lines))
    measures_body = "\n\n".join(measure_blocks)

    return f"""table _measures

{measures_body}

\tcolumn MeasureAnchor
\t\tdataType: int64
\t\tisHidden
\t\tformatString: 0
\t\tsummarizeBy: none
\t\tsourceColumn: [MeasureAnchor]

\tpartition _measures = calculated
\t\tmode: import
\t\tsource = ROW("MeasureAnchor", 1)
"""


def write_dim_calendar_tmdl(
    out_dir: Path,
    fy_start_month: int = 4,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
) -> Path:
    """Generate dim_calendar.tmdl with full-FY boundaries and numeric sort columns."""
    target = _tables_dir(out_dir) / "dim_calendar.tmdl"
    target.write_text(
        _render_dim_calendar_tmdl(fy_start_month, start_year=start_year, end_year=end_year),
        encoding="utf-8",
        newline="\n",
    )
    return target


def write_dim_statement_layout_tmdl(out_dir: Path) -> Path:
    """Generate dim_statement_layout.tmdl for P&L, Balance Sheet, and Cash Flow ordering."""
    target = _tables_dir(out_dir) / "dim_statement_layout.tmdl"
    target.write_text(_render_dim_statement_layout_tmdl(), encoding="utf-8", newline="\n")
    return target


def write_measures_tmdl(out_dir: Path, *, currency: str | None = None) -> Path:
    """Generate _measures.tmdl with hidden MeasureAnchor and unified CFO DAX definitions."""
    target = _tables_dir(out_dir) / "_measures.tmdl"
    target.write_text(_render_measures_tmdl(currency), encoding="utf-8", newline="\n")
    return target


def write_apply_in_tmdl_view_script(
    out_dir: Path,
    fy_start_month: int = 4,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
    currency: str | None = None,
) -> Path:
    """Generate one-click paste-and-Apply script wrapped in createOrReplace for TMDL View."""
    _validate_fy_start_month(fy_start_month)
    tables = (
        _render_dim_calendar_tmdl(fy_start_month, start_year=start_year, end_year=end_year),
        _render_dim_statement_layout_tmdl(),
        _render_measures_tmdl(currency),
    )
    indented_blocks = [
        "\n".join(f"\t{line}" if line else "" for line in block.rstrip("\n").splitlines())
        for block in tables
    ]
    script = "createOrReplace\n\n" + "\n\n".join(indented_blocks) + "\n"
    target = Path(out_dir) / APPLY_SCRIPT_RELPATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(script, encoding="utf-8", newline="\n")
    return target


def build_powerbi_pro_bundle(
    out_dir: Path,
    fy_start_month: int = 4,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
    currency: str | None = None,
) -> dict[str, Path]:
    """Orchestrate writing all Power BI Studio Pro TMDL table files and return path manifest."""
    _validate_fy_start_month(fy_start_month)
    dim_calendar = write_dim_calendar_tmdl(
        out_dir,
        fy_start_month=fy_start_month,
        start_year=start_year,
        end_year=end_year,
    )
    dim_statement_layout = write_dim_statement_layout_tmdl(out_dir)
    measures = write_measures_tmdl(out_dir, currency=currency)
    return {
        "dim_calendar": dim_calendar,
        "dim_statement_layout": dim_statement_layout,
        "measures": measures,
    }


__all__ = [
    "APPLY_SCRIPT_RELPATH",
    "CORE_MEASURE_DEFINITIONS",
    "STATEMENT_LAYOUT_BY_KEY",
    "STATEMENT_LAYOUT_ROWS",
    "MeasureDefinition",
    "StatementLayoutRow",
    "TABLES_SUBDIR",
    "build_powerbi_pro_bundle",
    "build_unified_dax_measures_text",
    "currency_format_string",
    "get_core_measure_definitions",
    "resolve_calendar_bounds",
    "write_apply_in_tmdl_view_script",
    "write_dim_calendar_tmdl",
    "write_dim_statement_layout_tmdl",
    "write_measures_tmdl",
]
