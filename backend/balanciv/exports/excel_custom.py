"""Wall Street / Big-4 grade configurable Excel (.xlsx) exporter."""

from __future__ import annotations

import html
import math
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.properties import Outline, PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from balanciv.catalog_v2.rollup import (
    V2_ALL_DEBT_CODES,
    v2_report_order,
)
from balanciv.engine.mapping import AccountingFrameworkMaps, map_account_to_line
from balanciv.engine.model import (
    ComputationTrace,
    Figure,
    LedgerRow,
    Statement,
    StatementLine,
    StatementType,
)
from balanciv.engine.money import Scale
from balanciv.engine.ratios import RatioResult
from balanciv.exports.config import (
    DISPLAY_SCALE_DIVISORS,
    DISPLAY_SCALE_LABELS,
    STATEMENT_KEY_TO_TYPE,
    DisplayScale,
    ExportConfig,
    ExportContext,
    NumberFormatStyle,
    StatementKey,
    validate_periods,
)

# Pure pitch-black neutral executive palette (zero blue/slate tint).
_HEADER_FILL = "111111"
_SUBHEADER_FILL = "262626"
_SUBTOTAL_FILL = "F2F2F2"
_ROW_ALT_FILL = "FAFAFA"
_BORDER_COLOR = "D4D4D4"
_TEXT_DARK = "111111"
_TEXT_MUTED = "525252"
_TEXT_WHITE = "FFFFFF"

# Institutional Wall Street font color coding.
_WS_BLUE_INPUT = "1D4ED8"
_WS_BLACK_FORMULA = "111827"
_WS_GREEN_LINK = "15803D"
_POS_GREEN = "15803D"
_NEG_ROSE = "BE123C"

_PASS_FILL = "E6F4EA"
_PASS_TEXT = "137333"
_FAIL_FILL = "FCE8E6"
_FAIL_TEXT = "A50E0E"
_WARN_FILL = "FEF7E0"
_WARN_TEXT = "8A5300"

# Locale-safe Indian & International accounting number formats.
_INDIAN_UNITS_FORMAT = '[$-en-IN]#,##,##0;[Red][$-en-IN](#,##,##0);"-"'
_INTL_UNITS_FORMAT = '#,##0;[Red](#,##0);"-"'
_INDIAN_SCALED_FORMAT = '[$-en-IN]#,##,##0.00;[Red][$-en-IN](#,##,##0.00);"-"'
_INTL_SCALED_FORMAT = '#,##0.00;[Red](#,##0.00);"-"'
_PERCENT_FORMAT = "0.0%"
_MULTIPLE_FORMAT = '0.00"x"'
_DAYS_FORMAT = '0.0" d"'

# Uniform breathable row heights (points).
_BANNER_HEIGHT = 30
_SUBTITLE_HEIGHT = 18
_HEADER_HEIGHT = 26
_DATA_HEIGHT = 20
_SUBTOTAL_HEIGHT = 22

_STATEMENT_TITLES: Mapping[StatementKey, str] = {
    "pnl": "P&L",
    "balance_sheet": "Balance Sheet",
    "cash_flow": "Cash Flow",
}
_CUSTOM_SELECTION_NOTE = (
    "Custom row selection applied — official engine subtotals and totals are "
    "preserved without recalculation."
)

_PNL_ORDER: tuple[str, ...] = (
    "REVENUE",
    "OTHER_INCOME",
    "COST_OF_GOODS_SOLD",
    "GROSS_PROFIT",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "SHARE_OF_JV_ASSOCIATES",
    "EXCEPTIONAL_ITEMS",
    "PROFIT_BEFORE_TAX",
    "TAX_EXPENSE",
    "PROFIT_AFTER_TAX",
    "NET_PROFIT",
    "EBITDA",
)
_PNL_ORDER_INDEX: Mapping[str, int] = {code: idx for idx, code in enumerate(_PNL_ORDER)}
_PNL_EXPENSE_CODES = frozenset(
    {
        "COST_OF_GOODS_SOLD",
        "EMPLOYEE_BENEFITS",
        "DEPRECIATION_AMORTIZATION",
        "OPERATING_EXPENSES",
        "INTEREST_EXPENSE",
        "OTHER_OPERATING_EXPENSES",
        "EXCEPTIONAL_ITEMS",
        "TAX_EXPENSE",
    }
)
_DEBT_CODES: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            "BORROWINGS",
            "CURRENT_BORROWINGS",
            "NON_CURRENT_LEASE_LIABILITIES",
            "CURRENT_LEASE_LIABILITIES",
            *sorted(V2_ALL_DEBT_CODES),
        )
    )
)
_CF_ORDER: tuple[str, ...] = (
    "CF_NET_PROFIT",
    "CF_DEPRECIATION_ADD_BACK",
    "CF_INTEREST_ADD_BACK",
    "CF_CHANGE_RECEIVABLES",
    "CF_CHANGE_INVENTORIES",
    "CF_CHANGE_PAYABLES",
    "CASH_FROM_OPERATIONS",
    "CF_CAPEX_PPE",
    "CF_CAPEX_INTANGIBLES",
    "CASH_USED_INVESTING",
    "CF_BORROWINGS_CHANGE",
    "CF_SHARE_CAPITAL_CHANGE",
    "CF_DIVIDENDS_PAID",
    "CF_INTEREST_PAID",
    "CASH_FROM_FINANCING",
    "NET_CHANGE_IN_CASH",
    "OPENING_CASH",
    "CLOSING_CASH",
)
_CF_ORDER_INDEX: Mapping[str, int] = {code: idx for idx, code in enumerate(_CF_ORDER)}
_CF_DOUBLE_UNDERLINE_CODES = frozenset({"NET_CHANGE_IN_CASH", "CLOSING_CASH"})
_CF_SECTION_LEAVES: Mapping[str, tuple[str, ...]] = {
    "CASH_FROM_OPERATIONS": (
        "CF_NET_PROFIT",
        "CF_DEPRECIATION_ADD_BACK",
        "CF_INTEREST_ADD_BACK",
        "CF_CHANGE_RECEIVABLES",
        "CF_CHANGE_INVENTORIES",
        "CF_CHANGE_PAYABLES",
    ),
    "CASH_USED_INVESTING": (
        "CF_CAPEX_PPE",
        "CF_CAPEX_INTANGIBLES",
    ),
    "CASH_FROM_FINANCING": (
        "CF_BORROWINGS_CHANGE",
        "CF_SHARE_CAPITAL_CHANGE",
        "CF_DIVIDENDS_PAID",
        "CF_INTEREST_PAID",
    ),
}
_COMPUTED_STATEMENT_CODES = frozenset(
    {
        "GROSS_PROFIT",
        "PROFIT_BEFORE_TAX",
        "PROFIT_AFTER_TAX",
        "NET_PROFIT",
        "EBITDA",
        "CURRENT_ASSETS",
        "TOTAL_ASSETS",
        "CURRENT_LIABILITIES",
        "LONG_TERM_LIABILITIES",
        "TOTAL_LIABILITIES",
        "EQUITY_TOTAL",
        "CASH_FROM_OPERATIONS",
        "CASH_USED_INVESTING",
        "CASH_FROM_FINANCING",
        "NET_CHANGE_IN_CASH",
        "OPENING_CASH",
        "CLOSING_CASH",
    }
)


def _scale_money(value: Decimal | None, scale: DisplayScale) -> Decimal | None:
    if value is None:
        return None
    divisor = DISPLAY_SCALE_DIVISORS[scale]
    return value if divisor == Decimal("1") else value / divisor


def _resolve_source_scale(context: ExportContext) -> Scale:
    if context.detected_scale is not Scale.UNITS:
        return context.detected_scale
    if context.statements and context.statements[0].scale is not Scale.UNITS:
        return context.statements[0].scale
    for row in context.ledger_rows:
        if row.debit.value is not None and row.debit.value.scale is not Scale.UNITS:
            return row.debit.value.scale
        if row.credit.value is not None and row.credit.value.scale is not Scale.UNITS:
            return row.credit.value.scale
    return context.detected_scale


def _effective_scale_label(source_scale: Scale, scale: DisplayScale) -> str:
    if scale == "units" and source_scale is not Scale.UNITS:
        return source_scale.label
    return DISPLAY_SCALE_LABELS[scale]


def _scale_subtitle(
    currency: str,
    scale: DisplayScale,
    source_scale: Scale = Scale.UNITS,
) -> str:
    return f"All monetary figures in {currency} {_effective_scale_label(source_scale, scale)}"


def _money_format(style: NumberFormatStyle, scale: DisplayScale) -> str:
    if scale == "units":
        return _INDIAN_UNITS_FORMAT if style == "INDIAN" else _INTL_UNITS_FORMAT
    return _INDIAN_SCALED_FORMAT if style == "INDIAN" else _INTL_SCALED_FORMAT


def _quoted_sheet(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _thin_border() -> Border:
    return Border(bottom=Side(style="thin", color=_BORDER_COLOR))


_INTERMEDIATE_SUBTOTAL_CODES = frozenset(
    {
        "GROSS_PROFIT",
        "PROFIT_BEFORE_TAX",
        "CURRENT_ASSETS",
        "CURRENT_LIABILITIES",
        "LONG_TERM_LIABILITIES",
        "CASH_FROM_OPERATIONS",
        "CASH_USED_INVESTING",
        "CASH_FROM_FINANCING",
    }
)
_GRAND_TOTAL_CODES = frozenset(
    {
        "NET_PROFIT",
        "EBITDA",
        "TOTAL_ASSETS",
        "TOTAL_LIABILITIES",
        "EQUITY_TOTAL",
        "NET_CHANGE_IN_CASH",
        "CLOSING_CASH",
    }
)


def _intermediate_subtotal_border() -> Border:
    side = Side(style="thin", color="525252")
    return Border(top=side, bottom=side)


def _subtotal_border() -> Border:
    return Border(
        top=Side(style="thin", color="525252"),
        bottom=Side(style="double", color="111111"),
    )


def _numeric_font_color(value: object, *, enabled: bool, default: str = _TEXT_DARK) -> str:
    if not enabled:
        return default
    if isinstance(value, str) and value.startswith("="):
        return _WS_GREEN_LINK if "!" in value else _WS_BLACK_FORMULA
    if isinstance(value, (Decimal, int)):
        return _WS_BLUE_INPUT
    return default


def _add_banner(sheet: Worksheet, title: str, subtitle: str, last_column: int) -> None:
    span = max(2, last_column)
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
    title_cell = sheet.cell(1, 1, title)
    title_cell.fill = PatternFill("solid", fgColor=_HEADER_FILL)
    title_cell.font = Font(name="Calibri", size=14, bold=True, color=_TEXT_WHITE)
    title_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    sheet.row_dimensions[1].height = _BANNER_HEIGHT

    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=span)
    subtitle_cell = sheet.cell(2, 1, subtitle)
    subtitle_cell.font = Font(name="Calibri", size=9, italic=True, color=_TEXT_MUTED)
    subtitle_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    sheet.row_dimensions[2].height = _SUBTITLE_HEIGHT


def _style_header_row(sheet: Worksheet, row: int, last_column: int) -> None:
    for column in range(1, last_column + 1):
        cell = sheet.cell(row, column)
        cell.fill = PatternFill("solid", fgColor=_SUBHEADER_FILL)
        cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_WHITE)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[row].height = _HEADER_HEIGHT


def _fit_columns(
    sheet: Worksheet,
    *,
    minimum: int = 12,
    maximum: int = 56,
    max_by_column: Mapping[int, int] | None = None,
) -> None:
    merged_top_lefts = {
        (rng.min_row, rng.min_col) for rng in sheet.merged_cells.ranges
    }
    for index, column_cells in enumerate(sheet.columns, start=1):
        longest = minimum
        for cell in column_cells:
            if (
                isinstance(cell, MergedCell)
                or cell.row <= 2
                or (cell.row, cell.column) in merged_top_lefts
            ):
                continue
            value = cell.value
            if value is not None:
                text = str(value)
                longest = max(longest, 16 if text.startswith("=") else len(text) + 3)
        cap = max_by_column.get(index, maximum) if max_by_column is not None else maximum
        sheet.column_dimensions[get_column_letter(index)].width = min(longest, cap)


def _apply_wrapped_row_heights(sheet: Worksheet, columns: Sequence[int]) -> None:
    """Grow row height for wrapped text cells so content never clips vertically."""
    for row_cells in sheet.iter_rows(min_row=5):
        for cell in row_cells:
            if isinstance(cell, MergedCell) or cell.column not in columns:
                continue
            value = cell.value
            if not isinstance(value, str) or not value or value.startswith("="):
                continue
            col_width = sheet.column_dimensions[get_column_letter(cell.column)].width or 12
            chars_per_line = max(int(col_width) - 2, 1)
            wrapped_lines = sum(
                max(1, math.ceil(len(part) / chars_per_line))
                for part in value.splitlines()
            )
            needed = wrapped_lines * 15 + 6
            current = sheet.row_dimensions[cell.row].height or _DATA_HEIGHT
            if needed > current:
                sheet.row_dimensions[cell.row].height = needed


def _statements_by_period(
    statements: Sequence[Statement], statement_type: StatementType
) -> dict[str, Statement]:
    return {
        statement.period: statement
        for statement in statements
        if statement.statement_type is statement_type
    }


def _line_amount(statement: Statement | None, code: str) -> Decimal | None:
    if statement is None:
        return None
    try:
        fig_val = statement[code].figure.value
    except KeyError:
        return None
    return None if fig_val is None else fig_val.amount


def _compute_ebitda(statement: Statement | None) -> Decimal | None:
    pbt = _line_amount(statement, "PROFIT_BEFORE_TAX")
    interest = _line_amount(statement, "INTEREST_EXPENSE")
    da = _line_amount(statement, "DEPRECIATION_AMORTIZATION")
    if pbt is None:
        return None
    return pbt + (interest or Decimal("0")) + (da or Decimal("0"))


def _ordered_lines(
    by_period: Mapping[str, Statement], periods: tuple[str, ...]
) -> list[StatementLine]:
    ordered: list[StatementLine] = []
    seen: set[str] = set()
    for period in periods:
        statement = by_period.get(period)
        if statement is None:
            continue
        for line in statement.lines:
            if line.code not in seen:
                ordered.append(line)
                seen.add(line.code)
    return ordered


def _is_all_zero(
    code: str, by_period: Mapping[str, Statement], periods: tuple[str, ...]
) -> bool:
    saw_value = False
    for period in periods:
        statement = by_period.get(period)
        if statement is None:
            continue
        try:
            line = statement[code]
        except KeyError:
            continue
        if line.figure.value is None:
            return False
        saw_value = True
        if line.figure.value.amount != Decimal(0):
            return False
    return saw_value


def _make_ebitda_line() -> StatementLine:
    return StatementLine(
        code="EBITDA",
        label="EBITDA (Memo: PBT + Interest + D&A)",
        figure=Figure(
            value=None,
            trace=ComputationTrace(
                formula_label="PBT + Interest Expense + Depreciation & Amortization",
                input_refs=(
                    "PROFIT_BEFORE_TAX",
                    "INTEREST_EXPENSE",
                    "DEPRECIATION_AMORTIZATION",
                ),
            ),
        ),
        is_subtotal=True,
        input_codes=("PROFIT_BEFORE_TAX", "INTEREST_EXPENSE", "DEPRECIATION_AMORTIZATION"),
    )


def _filter_statement_lines(
    *,
    key: StatementKey,
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    config: ExportConfig,
) -> tuple[list[StatementLine], bool]:
    all_lines = _ordered_lines(by_period, periods)
    requested_codes = config.selected_line_items.get(key)
    custom_filtered = False

    if requested_codes:
        allowed = set(requested_codes)
        filtered = [line for line in all_lines if line.code in allowed]
        if len(filtered) < len(all_lines):
            custom_filtered = True
    else:
        filtered = list(all_lines)

    if config.hide_zero_rows:
        non_zero = [
            line for line in filtered if not _is_all_zero(line.code, by_period, periods)
        ]
        if len(non_zero) < len(filtered):
            custom_filtered = True
        filtered = non_zero

    if key == "pnl":
        present_codes = {line.code for line in filtered}
        # Remove redundant duplicate PAT line when NET_PROFIT is present.
        if "PROFIT_AFTER_TAX" in present_codes and "NET_PROFIT" in present_codes:
            filtered = [line for line in filtered if line.code != "PROFIT_AFTER_TAX"]
        filtered = [
            StatementLine(
                code=line.code,
                label=(
                    "Net Profit / Profit for the Year"
                    if line.code == "NET_PROFIT"
                    else line.label
                ),
                figure=line.figure,
                is_subtotal=line.is_subtotal,
                input_codes=line.input_codes,
            )
            for line in filtered
        ]
        if (
            not custom_filtered
            and "PROFIT_BEFORE_TAX" in present_codes
            and "EBITDA" not in present_codes
        ):
            filtered.append(_make_ebitda_line())
        filtered.sort(
            key=lambda item: (
                0 if item.code in _PNL_ORDER_INDEX else 1,
                _PNL_ORDER_INDEX.get(item.code, v2_report_order(item.code) or 9999),
                item.code,
            )
        )
    elif key == "cash_flow":
        filtered.sort(
            key=lambda item: (
                0 if item.code in _CF_ORDER_INDEX else 1,
                _CF_ORDER_INDEX.get(item.code, v2_report_order(item.code) or 9999),
                item.code,
            )
        )

    return filtered, custom_filtered


def _find_statement_line_row(
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    config: ExportConfig,
    key: StatementKey,
    target_code: str,
) -> int | None:
    if not config.include_sections.statement_enabled(key):
        return None
    lines, _filtered = _filter_statement_lines(
        key=key, by_period=by_period, periods=periods, config=config
    )
    for row_number, line in enumerate(lines, start=5):
        if line.code == target_code:
            return row_number
        if (
            key == "pnl"
            and target_code == "PROFIT_AFTER_TAX"
            and line.code == "NET_PROFIT"
        ):
            return row_number
    return None


def _statement_sheet_title(key: StatementKey, config: ExportConfig) -> str:
    if key == "pnl" and config.excel_options.professional_sheet_names:
        return "Profit & Loss"
    return _STATEMENT_TITLES[key]


def _add_yoy_cf_rule(sheet: Worksheet, cell_ref: str, *, invert: bool) -> None:
    """Use ISNUMBER FormulaRule so blank "" cells never trigger green/rose coloring."""
    pos_color = _NEG_ROSE if invert else _POS_GREEN
    neg_color = _POS_GREEN if invert else _NEG_ROSE
    sheet.conditional_formatting.add(
        cell_ref,
        FormulaRule(
            formula=[f"AND(ISNUMBER({cell_ref}),{cell_ref}>0)"],
            stopIfTrue=True,
            font=Font(name="Calibri", size=10, bold=True, color=pos_color),
        ),
    )
    sheet.conditional_formatting.add(
        cell_ref,
        FormulaRule(
            formula=[f"AND(ISNUMBER({cell_ref}),{cell_ref}<0)"],
            stopIfTrue=True,
            font=Font(name="Calibri", size=10, bold=True, color=neg_color),
        ),
    )


def _custom_ratio_formula(
    ratio_code: str,
    *,
    period: str,
    periods: tuple[str, ...],
    pnl_title: str | None,
    bs_title: str | None,
    cf_title: str | None,
    pnl_rows: Mapping[str, int],
    bs_rows: Mapping[str, int],
    cf_rows: Mapping[str, int],
    bs_by_period: Mapping[str, Statement],
    denominator_ref: str,
) -> str | None:
    """Return a clean cross-sheet Excel formula, or None when a required tab/row is missing."""
    p_idx = periods.index(period)
    col = get_column_letter(p_idx + 3)

    def ref(sheet_title: str | None, rows: Mapping[str, int], code: str) -> str | None:
        if sheet_title is None or code not in rows:
            return None
        return f"{_quoted_sheet(sheet_title)}!${col}${rows[code]}"

    prior = periods[p_idx - 1] if p_idx > 0 else None
    use_average = denominator_ref.startswith("Average ")

    def avg_bs_ref(code: str) -> tuple[str | None, tuple[str, ...]]:
        current = ref(bs_title, bs_rows, code)
        if current is None or bs_title is None:
            return None, ()
        if not use_average or prior is None or prior not in bs_by_period:
            return current, (current,)
        if _line_amount(bs_by_period.get(prior), code) is None:
            return current, (current,)
        prior_col = get_column_letter(p_idx - 1 + 3)
        prior_ref = f"{_quoted_sheet(bs_title)}!${prior_col}${bs_rows[code]}"
        return f"(({current}+{prior_ref})/2)", (prior_ref, current)

    def guard(refs: Sequence[str | None], num_expr: str, den_expr: str) -> str | None:
        if any(item is None for item in refs):
            return None
        present = [item for item in refs if item is not None]
        joined = ",".join(present)
        return f'=IF(COUNT({joined})<{len(present)},"",IFERROR({num_expr}/{den_expr},""))'

    revenue = ref(pnl_title, pnl_rows, "REVENUE")
    cogs = ref(pnl_title, pnl_rows, "COST_OF_GOODS_SOLD")
    gross_profit = ref(pnl_title, pnl_rows, "GROSS_PROFIT")
    pbt = ref(pnl_title, pnl_rows, "PROFIT_BEFORE_TAX")
    pat = ref(pnl_title, pnl_rows, "NET_PROFIT") or ref(pnl_title, pnl_rows, "PROFIT_AFTER_TAX")
    ebitda = ref(pnl_title, pnl_rows, "EBITDA")
    interest = ref(pnl_title, pnl_rows, "INTEREST_EXPENSE")
    depreciation = ref(pnl_title, pnl_rows, "DEPRECIATION_AMORTIZATION")
    ca = ref(bs_title, bs_rows, "CURRENT_ASSETS")
    cl = ref(bs_title, bs_rows, "CURRENT_LIABILITIES")
    cash = ref(bs_title, bs_rows, "CASH_AND_CASH_EQUIVALENTS")
    inv = ref(bs_title, bs_rows, "INVENTORIES")
    debt_refs = [
        r
        for code in _DEBT_CODES
        if (r := ref(bs_title, bs_rows, code)) is not None
    ]
    debt: str | None = (
        None
        if not debt_refs
        else (debt_refs[0] if len(debt_refs) == 1 else f"SUM({','.join(debt_refs)})")
    )
    closing_assets = ref(bs_title, bs_rows, "TOTAL_ASSETS")
    closing_equity = ref(bs_title, bs_rows, "EQUITY_TOTAL")
    avg_assets, avg_assets_refs = avg_bs_ref("TOTAL_ASSETS")
    avg_equity, avg_equity_refs = avg_bs_ref("EQUITY_TOTAL")
    avg_inv, avg_inv_refs = avg_bs_ref("INVENTORIES")
    avg_ar, avg_ar_refs = avg_bs_ref("TRADE_RECEIVABLES")
    cfo = ref(cf_title, cf_rows, "CASH_FROM_OPERATIONS")

    if ratio_code == "GROSS_MARGIN":
        if cogs is None or gross_profit is None or revenue is None:
            return None
        return (
            f'=IF(COUNT({cogs},{gross_profit},{revenue})<3,"",'
            f'IF({cogs}=0,"",IFERROR({gross_profit}/{revenue},"")))'
        )
    if ratio_code == "EBITDA_MARGIN":
        if ebitda is not None and revenue is not None:
            return guard((ebitda, revenue), ebitda, revenue)
        if pbt is None or interest is None or depreciation is None or revenue is None:
            return None
        return guard(
            (pbt, interest, depreciation, revenue),
            f"({pbt}+{interest}+{depreciation})",
            revenue,
        )
    if ratio_code == "NET_PROFIT_MARGIN":
        return guard((pat, revenue), pat or "0", revenue or "0")
    if ratio_code == "ROA":
        if avg_assets is None:
            return None
        return guard((pat, *avg_assets_refs), pat or "0", avg_assets)
    if ratio_code == "ROE":
        if avg_equity is None or pat is None:
            return None
        present = [item for item in (pat, *avg_equity_refs) if item is not None]
        joined = ",".join(present)
        return (
            f'=IF(COUNT({joined})<{len(present)},"",'
            f'IF({avg_equity}<=0,"NM",IFERROR({pat}/{avg_equity},"")))'
        )
    if ratio_code == "CURRENT_RATIO":
        return guard((ca, cl), ca or "0", cl or "0")
    if ratio_code == "QUICK_RATIO":
        if ca is None or inv is None or cl is None:
            return None
        return guard((ca, inv, cl), f"({ca}-{inv})", cl)
    if ratio_code == "CASH_RATIO":
        return guard((cash, cl), cash or "0", cl or "0")
    if ratio_code == "DEBT_TO_EQUITY":
        if not debt_refs or debt is None or closing_equity is None:
            return None
        joined = ",".join((*debt_refs, closing_equity))
        return (
            f'=IF(COUNT({joined})<{len(debt_refs) + 1},"",'
            f'IF({closing_equity}<=0,"NM",IFERROR({debt}/{closing_equity},"")))'
        )
    if ratio_code == "DEBT_TO_ASSETS":
        if not debt_refs or debt is None or closing_assets is None:
            return None
        return guard((*debt_refs, closing_assets), debt, closing_assets)
    if ratio_code == "INTEREST_COVERAGE":
        if pbt is None or interest is None:
            return None
        return guard((pbt, interest), f"({pbt}+{interest})", interest)
    if ratio_code == "ASSET_TURNOVER":
        if avg_assets is None:
            return None
        return guard((revenue, *avg_assets_refs), revenue or "0", avg_assets)
    if ratio_code == "INVENTORY_TURNOVER":
        if avg_inv is None:
            return None
        return guard((cogs, *avg_inv_refs), cogs or "0", avg_inv)
    if ratio_code == "RECEIVABLES_TURNOVER":
        if avg_ar is None:
            return None
        return guard((revenue, *avg_ar_refs), revenue or "0", avg_ar)
    if ratio_code == "OPERATING_CASH_FLOW_MARGIN":
        return guard((cfo, revenue), cfo or "0", revenue or "0")
    return None


def _polish_chart(chart: BarChart | LineChart) -> None:
    chart.x_axis.axPos = "b"
    chart.x_axis.delete = False
    chart.y_axis.delete = False
    chart.x_axis.tickLblPos = "low"
    chart.y_axis.tickLblPos = "nextTo"
    if chart.title is not None:
        chart.title.overlay = False
    if chart.legend is not None:
        chart.legend.position = "b"
        chart.legend.overlay = False


CachedValueMap = dict[tuple[str, str], Decimal | str]

_CELL_BLOCK_RE = re.compile(
    r'<c\b([^>]*\br="([A-Z]+[0-9]+)"[^>/]*)>(.*?)</c>',
    re.DOTALL,
)
_TYPE_ATTR_RE = re.compile(r'\s+t="[^"]*"')
_V_TAG_RE = re.compile(r"<v(?:\s[^>]*)?>.*?</v>|<v(?:\s[^>]*)?/>", re.DOTALL)
_NUMREF_BLOCK_RE = re.compile(r"<(?:c:)?numRef>(.*?)</(?:c:)?numRef>", re.DOTALL)
_CHART_F_RE = re.compile(r"<(?:c:)?f>(.*?)</(?:c:)?f>", re.DOTALL)
_NUMCACHE_RE = re.compile(r"<(?:c:)?numCache>.*?</(?:c:)?numCache>", re.DOTALL)
_RANGE_REF_RE = re.compile(
    r"^(?:'((?:[^']|'')+)'|([^'!]+))!\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?$"
)


def _decimal_xml_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _record_cache(
    cache: CachedValueMap,
    sheet_title: str,
    row: int,
    col: int,
    cell_value: object,
    exact: Decimal | str | None,
) -> None:
    if not (isinstance(cell_value, str) and cell_value.startswith("=")):
        return
    if exact is None:
        return
    coord = f"{get_column_letter(col)}{row}"
    cache[(sheet_title, coord)] = exact


def _resolve_sheet_xml_paths(zf: ZipFile) -> dict[str, str]:
    workbook_xml = zf.read("xl/workbook.xml")
    rels_xml = zf.read("xl/_rels/workbook.xml.rels")
    wb_root = ET.fromstring(workbook_xml)
    rels_root = ET.fromstring(rels_xml)

    rid_to_target: dict[str, str] = {}
    for rel in rels_root:
        if not rel.tag.endswith("Relationship"):
            continue
        rid = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        if not rid or not target:
            continue
        normalized = target.lstrip("/")
        if not normalized.startswith("xl/"):
            normalized = f"xl/{normalized}"
        rid_to_target[rid] = normalized

    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    sheet_map: dict[str, str] = {}
    for elem in wb_root.iter():
        if not elem.tag.endswith("}sheet") and elem.tag != "sheet":
            continue
        name = elem.attrib.get("name")
        rid = elem.attrib.get(f"{{{rel_ns}}}id")
        if name and rid and rid in rid_to_target:
            sheet_map[name] = rid_to_target[rid]
    return sheet_map


def _inject_sheet_xml_cache(
    xml_text: str,
    sheet_cache: Mapping[str, Decimal | str],
) -> str:
    if not sheet_cache:
        return xml_text

    def _replace_cell(match: re.Match[str]) -> str:
        attrs, coord, inner = match.group(1), match.group(2), match.group(3)
        if coord not in sheet_cache or "</f>" not in inner:
            return match.group(0)
        cached = sheet_cache[coord]
        clean_inner = _V_TAG_RE.sub("", inner)
        if isinstance(cached, Decimal):
            clean_attrs = _TYPE_ATTR_RE.sub("", attrs)
            v_elem = f"<v>{_decimal_xml_text(cached)}</v>"
        else:
            clean_attrs = _TYPE_ATTR_RE.sub("", attrs) + ' t="str"'
            v_elem = f"<v>{xml_escape(cached)}</v>"
        f_end = clean_inner.index("</f>") + len("</f>")
        updated_inner = clean_inner[:f_end] + v_elem + clean_inner[f_end:]
        return f"<c{clean_attrs}>{updated_inner}</c>"

    return _CELL_BLOCK_RE.sub(_replace_cell, xml_text)


def _inject_chart_xml_cache(
    xml_text: str,
    combined_cache: Mapping[tuple[str, str], Decimal | str],
) -> str:
    def _replace_numref(match: re.Match[str]) -> str:
        inner = match.group(1)
        f_match = _CHART_F_RE.search(inner)
        if f_match is None:
            return match.group(0)
        formula = html.unescape(f_match.group(1)).strip()
        ref_match = _RANGE_REF_RE.match(formula)
        if ref_match is None:
            return match.group(0)
        raw_sheet = ref_match.group(1) or ref_match.group(2)
        sheet_name = raw_sheet.replace("''", "'")
        col1 = column_index_from_string(ref_match.group(3))
        row1 = int(ref_match.group(4))
        col2 = column_index_from_string(ref_match.group(5)) if ref_match.group(5) else col1
        row2 = int(ref_match.group(6)) if ref_match.group(6) else row1

        points: list[str] = []
        idx = 0
        has_numeric = False
        for c_idx in range(min(col1, col2), max(col1, col2) + 1):
            c_letter = get_column_letter(c_idx)
            for r_idx in range(min(row1, row2), max(row1, row2) + 1):
                val = combined_cache.get((sheet_name, f"{c_letter}{r_idx}"))
                if isinstance(val, Decimal):
                    points.append(f'<c:pt idx="{idx}"><c:v>{_decimal_xml_text(val)}</c:v></c:pt>')
                    has_numeric = True
                idx += 1
        if not has_numeric:
            return match.group(0)
        p = "c:" if match.group(0).startswith("<c:") else ""
        pts = "".join(points)
        if not p:
            pts = pts.replace("<c:", "<").replace("</c:", "</")
        cache_xml = (
            f"<{p}numCache><{p}formatCode>General</{p}formatCode>"
            f'<{p}ptCount val="{idx}"/>{pts}</{p}numCache>'
        )
        if _NUMCACHE_RE.search(inner):
            updated_inner = _NUMCACHE_RE.sub(cache_xml, inner, count=1)
        else:
            f_end = f_match.end()
            updated_inner = inner[:f_end] + cache_xml + inner[f_end:]
        return f"<{p}numRef>{updated_inner}</{p}numRef>"

    return _NUMREF_BLOCK_RE.sub(_replace_numref, xml_text)


def _inject_cached_formula_values(
    xlsx_bytes: bytes,
    formula_cache: CachedValueMap,
    chart_value_cache: CachedValueMap,
) -> bytes:
    """Inject OOXML cached <v> values and chart <c:numCache> without altering <f> formulas."""
    if not formula_cache and not chart_value_cache:
        return xlsx_bytes

    by_sheet: dict[str, dict[str, Decimal | str]] = {}
    for (sheet_name, coord), val in formula_cache.items():
        by_sheet.setdefault(sheet_name, {})[coord] = val
    combined_chart_cache: dict[tuple[str, str], Decimal | str] = {
        **chart_value_cache,
        **formula_cache,
    }

    out = BytesIO()
    with (
        ZipFile(BytesIO(xlsx_bytes), "r") as zin,
        ZipFile(out, "w", compression=ZIP_DEFLATED) as zout,
    ):
        sheet_paths = _resolve_sheet_xml_paths(zin)
        path_to_cache = {
            path: by_sheet[name]
            for name, path in sheet_paths.items()
            if name in by_sheet
        }
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename in path_to_cache:
                text = data.decode("utf-8")
                data = _inject_sheet_xml_cache(text, path_to_cache[info.filename]).encode("utf-8")
            elif info.filename.startswith("xl/charts/chart") and info.filename.endswith(".xml"):
                text = data.decode("utf-8")
                data = _inject_chart_xml_cache(text, combined_chart_cache).encode("utf-8")
            zout.writestr(info, data)
    return out.getvalue()


def _add_cover_charts(
    sheet: Worksheet,
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    *,
    scale: DisplayScale,
    currency: str,
    money_fmt: str,
    start_row: int,
    ws_colors: bool,
    pnl_sheet_title: str | None,
    pnl_rows: Mapping[str, int],
    ratios_title: str | None,
    ratios_rows: Mapping[str, int],
    formula_cache: CachedValueMap,
    chart_value_cache: CachedValueMap,
) -> None:
    opts = config.excel_options
    pnl_by_period = _statements_by_period(context.statements, StatementType.PROFIT_AND_LOSS)
    bs_by_period = _statements_by_period(context.statements, StatementType.BALANCE_SHEET)
    scale_label = _effective_scale_label(_resolve_source_scale(context), scale)

    data_hdr_row = start_row
    sheet.cell(data_hdr_row, 1, "Chart Data Series")
    sheet.cell(data_hdr_row, 2, f"Revenue ({scale_label})")
    sheet.cell(data_hdr_row, 3, f"EBITDA ({scale_label})")
    sheet.cell(data_hdr_row, 4, f"Net Profit ({scale_label})")
    sheet.cell(data_hdr_row, 5, "Gross Margin %")
    sheet.cell(data_hdr_row, 6, "EBITDA Margin %")
    sheet.cell(data_hdr_row, 7, "Net Margin %")
    _style_header_row(sheet, data_hdr_row, 7)

    for offset, period in enumerate(periods, start=1):
        r = data_hdr_row + offset
        sheet.row_dimensions[r].height = _DATA_HEIGHT
        stmt_col = get_column_letter(2 + offset)
        ratio_col = get_column_letter(5 + offset)
        pnl = pnl_by_period.get(period)
        rev_raw = _line_amount(pnl, "REVENUE")
        gp_raw = _line_amount(pnl, "GROSS_PROFIT")
        ebitda_raw = _compute_ebitda(pnl)
        np_raw = _line_amount(pnl, "NET_PROFIT")

        rev_exact = _scale_money(rev_raw, scale)
        ebitda_exact = _scale_money(ebitda_raw, scale)
        np_exact = _scale_money(np_raw, scale)
        rev_cell: str | Decimal | None = rev_exact
        ebitda_cell: str | Decimal | None = ebitda_exact
        np_cell: str | Decimal | None = np_exact
        if opts.include_formulas and pnl_sheet_title is not None:
            qpnl = _quoted_sheet(pnl_sheet_title)
            if "REVENUE" in pnl_rows and rev_raw is not None:
                rev_cell = f"={qpnl}!{stmt_col}{pnl_rows['REVENUE']}"
            if "EBITDA" in pnl_rows and ebitda_raw is not None:
                ebitda_cell = f"={qpnl}!{stmt_col}{pnl_rows['EBITDA']}"
            else:
                ebitda_refs = [
                    f"{qpnl}!{stmt_col}{pnl_rows[c]}"
                    for c in (
                        "PROFIT_BEFORE_TAX",
                        "INTEREST_EXPENSE",
                        "DEPRECIATION_AMORTIZATION",
                    )
                    if c in pnl_rows
                ]
                if ebitda_refs and "PROFIT_BEFORE_TAX" in pnl_rows and ebitda_raw is not None:
                    ebitda_cell = "=" + "+".join(ebitda_refs)
            np_code = "NET_PROFIT" if "NET_PROFIT" in pnl_rows else "PROFIT_AFTER_TAX"
            if np_code in pnl_rows and np_raw is not None:
                np_cell = f"={qpnl}!{stmt_col}{pnl_rows[np_code]}"

        sheet.cell(r, 1, period).font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)
        for col, val, exact_val in (
            (2, rev_cell, rev_exact),
            (3, ebitda_cell, ebitda_exact),
            (4, np_cell, np_exact),
        ):
            c = sheet.cell(r, col, val)
            c.number_format = money_fmt
            c.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(val, enabled=ws_colors)
            )
            c.alignment = Alignment(horizontal="right", vertical="center")
            _record_cache(formula_cache, sheet.title, r, col, val, exact_val)
            if isinstance(exact_val, Decimal):
                chart_value_cache[(sheet.title, f"{get_column_letter(col)}{r}")] = exact_val

        gm_exact: Decimal | None = (
            gp_raw / rev_raw
            if gp_raw is not None and rev_raw not in (None, Decimal("0"))
            else None
        )
        em_exact: Decimal | None = (
            ebitda_raw / rev_raw
            if ebitda_raw is not None and rev_raw not in (None, Decimal("0"))
            else None
        )
        nm_exact: Decimal | None = (
            np_raw / rev_raw
            if np_raw is not None and rev_raw not in (None, Decimal("0"))
            else None
        )
        gm: str | Decimal | None = gm_exact
        em: str | Decimal | None = em_exact
        nm: str | Decimal | None = nm_exact
        if opts.include_formulas and ratios_title is not None:
            qr = _quoted_sheet(ratios_title)
            if "GROSS_MARGIN" in ratios_rows:
                gm = f"={qr}!{ratio_col}{ratios_rows['GROSS_MARGIN']}"
            if "EBITDA_MARGIN" in ratios_rows:
                em = f"={qr}!{ratio_col}{ratios_rows['EBITDA_MARGIN']}"
            if "NET_PROFIT_MARGIN" in ratios_rows:
                nm = f"={qr}!{ratio_col}{ratios_rows['NET_PROFIT_MARGIN']}"
        for col, pct, exact_pct in (
            (5, gm, gm_exact),
            (6, em, em_exact),
            (7, nm, nm_exact),
        ):
            c = sheet.cell(r, col, pct)
            c.number_format = _PERCENT_FORMAT
            c.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(pct, enabled=ws_colors)
            )
            c.alignment = Alignment(horizontal="right", vertical="center")
            _record_cache(formula_cache, sheet.title, r, col, pct, exact_pct)
            if isinstance(exact_pct, Decimal):
                chart_value_cache[(sheet.title, f"{get_column_letter(col)}{r}")] = exact_pct

        for col in range(1, 8):
            sheet.cell(r, col).border = _thin_border()

    last_data_row = data_hdr_row + len(periods)
    chart_anchor_row = last_data_row + 2

    perf_chart = BarChart()
    perf_chart.type = "col"
    perf_chart.grouping = "clustered"
    perf_chart.title = f"Financial Performance ({currency} {scale_label})"
    perf_chart.y_axis.title = None
    perf_chart.y_axis.numFmt = money_fmt
    perf_chart.width = 16
    perf_chart.height = 9.5
    data_ref = Reference(sheet, min_col=2, max_col=4, min_row=data_hdr_row, max_row=last_data_row)
    cats_ref = Reference(sheet, min_col=1, min_row=data_hdr_row + 1, max_row=last_data_row)
    perf_chart.add_data(data_ref, titles_from_data=True)
    perf_chart.set_categories(cats_ref)
    perf_colors = ("111827", "525252", "15803D")
    for idx, series in enumerate(perf_chart.series):
        series.graphicalProperties.solidFill = perf_colors[idx % len(perf_colors)]
    _polish_chart(perf_chart)
    sheet.add_chart(perf_chart, f"A{chart_anchor_row}")

    if len(periods) >= 2:
        margin_chart: BarChart | LineChart = LineChart()
        margin_chart.title = "Margin Profile (% of Revenue)"
        margin_chart.y_axis.numFmt = _PERCENT_FORMAT
        m_ref = Reference(
            sheet, min_col=5, max_col=7, min_row=data_hdr_row, max_row=last_data_row
        )
        margin_chart.add_data(m_ref, titles_from_data=True)
        margin_chart.set_categories(cats_ref)
        line_colors = ("111827", "1D4ED8", "15803D")
        for idx, series in enumerate(margin_chart.series):
            series.graphicalProperties.line.solidFill = line_colors[idx % len(line_colors)]
            series.graphicalProperties.line.width = 24000
            series.marker.symbol = "circle"
            series.marker.size = 6
    else:
        mix_hdr = last_data_row + 19
        latest_bs = bs_by_period.get(periods[-1])
        sheet.cell(mix_hdr, 1, "Balance Sheet Mix")
        sheet.cell(mix_hdr, 2, f"{periods[-1]} ({currency} {scale_label})")
        _style_header_row(sheet, mix_hdr, 2)
        mix_items = (
            ("Total Assets", _scale_money(_line_amount(latest_bs, "TOTAL_ASSETS"), scale)),
            (
                "Total Liabilities",
                _scale_money(_line_amount(latest_bs, "TOTAL_LIABILITIES"), scale),
            ),
            ("Total Equity", _scale_money(_line_amount(latest_bs, "EQUITY_TOTAL"), scale)),
        )
        for off, (lbl, val) in enumerate(mix_items, start=1):
            sheet.row_dimensions[mix_hdr + off].height = _DATA_HEIGHT
            sheet.cell(mix_hdr + off, 1, lbl)
            vc = sheet.cell(mix_hdr + off, 2, val)
            vc.number_format = money_fmt
            vc.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(val, enabled=ws_colors)
            )
            if isinstance(val, Decimal):
                chart_value_cache[(sheet.title, f"B{mix_hdr + off}")] = val
        margin_chart = BarChart()
        margin_chart.type = "col"
        margin_chart.title = f"Capital Structure Mix ({periods[-1]})"
        margin_chart.y_axis.numFmt = money_fmt
        mix_ref = Reference(sheet, min_col=2, max_col=2, min_row=mix_hdr, max_row=mix_hdr + 3)
        mix_cats = Reference(sheet, min_col=1, min_row=mix_hdr + 1, max_row=mix_hdr + 3)
        margin_chart.add_data(mix_ref, titles_from_data=True)
        margin_chart.set_categories(mix_cats)
        if margin_chart.series:
            margin_chart.series[0].graphicalProperties.solidFill = "262626"

    margin_chart.width = 16
    margin_chart.height = 9.5
    _polish_chart(margin_chart)
    sheet.add_chart(margin_chart, f"E{chart_anchor_row}")


def _write_cover_sheet(
    sheet: Worksheet,
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    included_sheets: Sequence[str],
    filtered_statements: Sequence[str],
    money_fmt: str,
    *,
    pnl_sheet_title: str | None,
    pnl_rows: Mapping[str, int],
    ratios_title: str | None,
    ratios_rows: Mapping[str, int],
    formula_cache: CachedValueMap,
    chart_value_cache: CachedValueMap,
) -> None:
    opts = config.excel_options
    scale = opts.display_scale
    source_scale = _resolve_source_scale(context)
    scale_label = _effective_scale_label(source_scale, scale)
    ws_colors = opts.wall_street_color_coding
    currency = context.statements[0].currency.value if context.statements else "INR"
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    _add_banner(
        sheet,
        f"{context.entity_name} — Executive Export Summary",
        f"{_scale_subtitle(currency, scale, source_scale)} · Generated {generated_at}.",
        7 if opts.include_charts else 3,
    )
    passed_checks = sum(1 for chk in context.checks if chk.passed)
    total_checks = len(context.checks)
    if context.run_status == "INGESTION_FAILED":
        overall_status = (
            f"INGESTION_FAILED ({len(context.audit_exceptions)} error(s)/exception(s))"
        )
    elif total_checks > 0 and passed_checks == total_checks:
        overall_status = "PASS"
    else:
        overall_status = f"{total_checks - passed_checks} check(s) require review"
    rows: list[tuple[str, str | int]] = [
        ("Project", context.project_name),
        ("Entity", context.entity_name),
        ("Source file", context.source_filename),
        ("Reporting framework", context.framework.value),
        ("Source scale", source_scale.label),
        ("Currency & display scale", f"{currency} · {scale_label}"),
        ("Selected periods", ", ".join(periods)),
        ("Overall audit status", overall_status),
        ("Generated at", generated_at),
        ("Included sheets", ", ".join(included_sheets)),
        (
            "Number format",
            "Indian (##,##,##0)" if opts.number_format == "INDIAN" else "International (#,##0)",
        ),
        ("Live Excel formulas", "Enabled" if opts.include_formulas else "Exact values"),
        (
            "Wall Street color coding",
            "Blue inputs · Black formulas · Green links" if ws_colors else "Off",
        ),
        ("YoY variance columns", "Enabled" if opts.include_yoy_variance else "Disabled"),
        ("Common-size columns", "Enabled" if opts.include_common_size else "Disabled"),
        ("Formula sheet protection", "Enabled" if opts.protect_formulas else "Disabled"),
        ("Audit exceptions count", len(context.audit_exceptions)),
    ]
    if filtered_statements:
        rows.append(
            (
                "Row selection note",
                f"Custom row filter applied to: {', '.join(filtered_statements)}. "
                "Official engine subtotals and totals are preserved without recalculation.",
            )
        )

    sheet.cell(4, 1, "Field")
    sheet.cell(4, 2, "Value")
    sheet.cell(4, 3, "Notes")
    _style_header_row(sheet, 4, 3)
    for row_number, (label, value) in enumerate(rows, start=5):
        sheet.row_dimensions[row_number].height = _DATA_HEIGHT
        key_cell = sheet.cell(row_number, 1, label)
        val_cell = sheet.cell(row_number, 2, value)
        note_cell = sheet.cell(row_number, 3, "")
        key_cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)
        val_cell.font = Font(name="Calibri", size=10, color=_TEXT_DARK)
        val_cell.alignment = Alignment(vertical="center", wrap_text=True)
        if row_number % 2 == 0:
            fill = PatternFill("solid", fgColor=_ROW_ALT_FILL)
            key_cell.fill = fill
            val_cell.fill = fill
            note_cell.fill = fill
        key_cell.border = _thin_border()
        val_cell.border = _thin_border()
        note_cell.border = _thin_border()

    latest_period = periods[-1]
    latest_col_letter = get_column_letter(2 + len(periods))
    pnl_by_period = _statements_by_period(context.statements, StatementType.PROFIT_AND_LOSS)
    bs_by_period = _statements_by_period(context.statements, StatementType.BALANCE_SHEET)
    pnl_title = _statement_sheet_title("pnl", config)
    bs_title = _statement_sheet_title("balance_sheet", config)
    kpi_specs: tuple[tuple[str, StatementKey, Mapping[str, Statement], str, str], ...] = (
        ("Revenue", "pnl", pnl_by_period, pnl_title, "REVENUE"),
        ("Gross Profit", "pnl", pnl_by_period, pnl_title, "GROSS_PROFIT"),
        ("Net Profit", "pnl", pnl_by_period, pnl_title, "NET_PROFIT"),
        ("Total Assets", "balance_sheet", bs_by_period, bs_title, "TOTAL_ASSETS"),
        ("Total Liabilities", "balance_sheet", bs_by_period, bs_title, "TOTAL_LIABILITIES"),
        ("Total Equity", "balance_sheet", bs_by_period, bs_title, "EQUITY_TOTAL"),
    )
    kpi_start = len(rows) + 7
    sheet.cell(kpi_start - 1, 1, f"Key KPI Summary ({latest_period})")
    sheet.cell(kpi_start - 1, 2, f"{latest_period} ({currency} {scale_label})")
    sheet.cell(kpi_start - 1, 3, "Source")
    _style_header_row(sheet, kpi_start - 1, 3)
    for offset, (kpi_label, stmt_key, by_period, sheet_title, code) in enumerate(kpi_specs):
        r = kpi_start + offset
        sheet.row_dimensions[r].height = _SUBTOTAL_HEIGHT if kpi_label in {
            "Net Profit",
            "Total Assets",
            "Total Equity",
        } else _DATA_HEIGHT
        exact_val = _scale_money(_line_amount(by_period.get(latest_period), code), scale)
        linked_row = _find_statement_line_row(by_period, periods, config, stmt_key, code)
        if opts.include_formulas and linked_row is not None and exact_val is not None:
            kpi_val: str | Decimal | None = (
                f"={_quoted_sheet(sheet_title)}!{latest_col_letter}{linked_row}"
            )
            source_note = f"Linked to {sheet_title}"
        else:
            kpi_val = exact_val
            source_note = "Exact engine value" if exact_val is not None else "Not available"
        label_cell = sheet.cell(r, 1, kpi_label)
        value_cell = sheet.cell(r, 2, kpi_val)
        _record_cache(formula_cache, sheet.title, r, 2, kpi_val, exact_val)
        src_cell = sheet.cell(r, 3, source_note)
        label_cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)
        value_cell.font = Font(
            name="Calibri",
            size=10,
            bold=True,
            color=_numeric_font_color(kpi_val, enabled=ws_colors),
        )
        value_cell.number_format = money_fmt
        value_cell.alignment = Alignment(horizontal="right", vertical="center")
        src_cell.font = Font(name="Calibri", size=9, color=_TEXT_MUTED)
        if r % 2 == 0:
            alt = PatternFill("solid", fgColor=_ROW_ALT_FILL)
            label_cell.fill = alt
            value_cell.fill = alt
            src_cell.fill = alt
        label_cell.border = _thin_border()
        value_cell.border = _thin_border()
        src_cell.border = _thin_border()

    if opts.include_charts:
        _add_cover_charts(
            sheet,
            context,
            config,
            periods,
            scale=scale,
            currency=currency,
            money_fmt=money_fmt,
            start_row=kpi_start + len(kpi_specs) + 2,
            ws_colors=ws_colors,
            pnl_sheet_title=pnl_sheet_title,
            pnl_rows=pnl_rows,
            ratios_title=ratios_title,
            ratios_rows=ratios_rows,
            formula_cache=formula_cache,
            chart_value_cache=chart_value_cache,
        )

    sheet.freeze_panes = None
    _fit_columns(sheet, minimum=16, maximum=34, max_by_column={1: 28, 2: 36, 3: 24})
    _apply_wrapped_row_heights(sheet, (2,))


def _mapping_lookup(
    mappings: Sequence[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    lookup: dict[tuple[str, str], dict[str, Any]] = {}
    for item in mappings:
        name = item.get("source_account_name")
        code = item.get("source_account_code")
        if isinstance(name, str) and isinstance(code, str):
            lookup[(name, code)] = item
    return lookup


def _write_audit_trail_sheet(
    sheet: Worksheet,
    ledger_rows: Sequence[LedgerRow],
    *,
    mappings: Sequence[dict[str, Any]],
    periods: tuple[str, ...],
    config: ExportConfig,
    currency: str,
    money_fmt: str,
    formula_cache: CachedValueMap,
    source_scale: Scale = Scale.UNITS,
    run_status: str = "COMPLETED",
    error_count: int = 0,
) -> int:
    opts = config.excel_options
    scale = opts.display_scale
    ws_colors = opts.wall_street_color_coding
    selected_periods = set(periods)
    filtered_rows = [row for row in ledger_rows if row.period in selected_periods]
    subtitle_prefix = (
        f"INGESTION_FAILED ({error_count} error(s)) — totals suppressed · "
        if run_status == "INGESTION_FAILED"
        else "Source ledger provenance · "
    )
    _add_banner(
        sheet,
        "Audit Trail & Trial Balance",
        f"{subtitle_prefix}{_scale_subtitle(currency, scale, source_scale)}.",
        14,
    )
    headers = (
        "Period",
        "Account code",
        "Account name",
        "Mapped key",
        "Allocation %",
        "Normal balance",
        "Debit",
        "Credit",
        "Signed balance",
        "Source file",
        "Source sheet",
        "Source row",
        "Exceptions",
        "Confidence",
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    framework = config.resolved_framework()
    effective_mappings = _mapping_lookup(mappings)
    row_number = 5
    hundred = Decimal("100")
    running_debit_total = Decimal("0")
    running_credit_total = Decimal("0")
    for row in filtered_rows:
        mapped = effective_mappings.get((row.account_name, row.account_code))
        raw_allocs = mapped.get("allocations") if mapped is not None else None
        alloc_entries: list[tuple[str | None, Decimal]] = []
        if isinstance(raw_allocs, list) and len(raw_allocs) > 0:
            for entry in raw_allocs:
                if isinstance(entry, dict):
                    code_val = entry.get("canonical_code")
                    pct_val = str(entry.get("percentage", "100"))
                    alloc_entries.append(
                        (code_val if isinstance(code_val, str) else None, Decimal(pct_val))
                    )
        elif mapped is not None:
            canonical_raw = mapped.get("canonical_code")
            canonical_opt: str | None = canonical_raw if isinstance(canonical_raw, str) else None
            alloc_entries.append((canonical_opt, Decimal("100") if canonical_opt else Decimal("0")))
        else:
            auto_code, _conf, _nb = map_account_to_line(
                row.account_name, row.account_code, framework=framework
            )
            alloc_entries.append((auto_code, Decimal("100") if auto_code else Decimal("0")))

        base_debit = None if row.debit.value is None else row.debit.value.amount
        base_credit = None if row.credit.value is None else row.credit.value.amount
        if mapped is not None:
            nb_raw = mapped.get("normal_balance")
            normal_balance_text = nb_raw if isinstance(nb_raw, str) else ""
            confidence_text = str(mapped.get("confidence", ""))
        else:
            _c, confidence, normal_balance = map_account_to_line(
                row.account_name, row.account_code, framework=framework
            )
            normal_balance_text = normal_balance.value if normal_balance is not None else ""
            confidence_text = str(confidence)

        for canonical, pct_dec in alloc_entries:
            sheet.row_dimensions[row_number].height = _DATA_HEIGHT
            debit_val = (
                None
                if base_debit is None
                else _scale_money(base_debit * (pct_dec / hundred), scale)
            )
            credit_val = (
                None
                if base_credit is None
                else _scale_money(base_credit * (pct_dec / hundred), scale)
            )
            sheet.cell(row_number, 1, row.period)
            sheet.cell(row_number, 2, row.account_code)
            sheet.cell(row_number, 3, row.account_name)
            sheet.cell(row_number, 4, canonical or "UNMAPPED")
            pct_cell = sheet.cell(row_number, 5, pct_dec / hundred)
            pct_cell.number_format = _PERCENT_FORMAT
            pct_cell.alignment = Alignment(horizontal="right", vertical="center")
            sheet.cell(row_number, 6, normal_balance_text)
            d_cell = sheet.cell(row_number, 7, debit_val)
            c_cell = sheet.cell(row_number, 8, credit_val)
            d_cell.number_format = money_fmt
            c_cell.number_format = money_fmt
            d_cell.alignment = Alignment(horizontal="right", vertical="center")
            c_cell.alignment = Alignment(horizontal="right", vertical="center")
            d_cell.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(debit_val, enabled=ws_colors)
            )
            c_cell.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(credit_val, enabled=ws_colors)
            )

            if opts.include_formulas:
                bal_value: str | Decimal | None = (
                    f'=IF(OR(G{row_number}="",H{row_number}="",F{row_number}=""),0,'
                    f'IF(F{row_number}="DEBIT",G{row_number}-H{row_number},'
                    f"H{row_number}-G{row_number}))"
                )
            elif debit_val is None or credit_val is None or not normal_balance_text:
                bal_value = Decimal("0")
            elif normal_balance_text == "DEBIT":
                bal_value = debit_val - credit_val
            else:
                bal_value = credit_val - debit_val
            if debit_val is None or credit_val is None or not normal_balance_text:
                exact_bal = Decimal("0")
            elif normal_balance_text == "DEBIT":
                exact_bal = debit_val - credit_val
            else:
                exact_bal = credit_val - debit_val
            if debit_val is not None:
                running_debit_total += debit_val
            if credit_val is not None:
                running_credit_total += credit_val
            b_cell = sheet.cell(row_number, 9, bal_value)
            _record_cache(formula_cache, sheet.title, row_number, 9, bal_value, exact_bal)
            b_cell.number_format = money_fmt
            b_cell.alignment = Alignment(horizontal="right", vertical="center")
            b_cell.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(bal_value, enabled=ws_colors)
            )

            sheet.cell(row_number, 10, row.source_ref.file_name)
            sheet.cell(row_number, 11, row.source_ref.sheet or "")
            sheet.cell(row_number, 12, row.source_ref.row)
            sheet.cell(
                row_number,
                13,
                "; ".join(f"{exc.code}: {exc.message}" for exc in row.exceptions),
            )
            try:
                conf_val: Decimal | str = Decimal(confidence_text) if confidence_text else ""
            except ArithmeticError:
                conf_val = confidence_text
            conf_cell = sheet.cell(row_number, 14, conf_val)
            if isinstance(conf_val, Decimal):
                conf_cell.number_format = "0.00"
                conf_cell.alignment = Alignment(horizontal="right", vertical="center")
            for col in range(1, len(headers) + 1):
                sheet.cell(row_number, col).border = _thin_border()
            if opts.enable_row_grouping:
                sheet.row_dimensions[row_number].outlineLevel = 1
            row_number += 1

    data_last_row = max(4, row_number - 1)
    # Never render a misleading "0 = 0 / Balanced" footer on INGESTION_FAILED runs.
    if run_status == "INGESTION_FAILED":
        fail_row = data_last_row + 1
        sheet.row_dimensions[fail_row].height = _SUBTOTAL_HEIGHT
        msg_cell = sheet.cell(
            fail_row,
            1,
            f"INGESTION_FAILED — {error_count} critical error(s); "
            "trial balance totals suppressed (not balanced).",
        )
        sheet.merge_cells(start_row=fail_row, start_column=1, end_row=fail_row, end_column=14)
        msg_cell.fill = PatternFill("solid", fgColor=_FAIL_FILL)
        msg_cell.font = Font(name="Calibri", size=10, bold=True, color=_FAIL_TEXT)
        msg_cell.alignment = Alignment(horizontal="left", vertical="center")
    elif data_last_row >= 5:
        total_row = data_last_row + 1
        sheet.row_dimensions[total_row].height = _SUBTOTAL_HEIGHT
        sheet.cell(total_row, 1, "Total").font = Font(
            name="Calibri", size=10, bold=True, color=_TEXT_DARK
        )
        debit_total: str | Decimal = (
            f"=SUM(G5:G{data_last_row})"
            if opts.include_formulas
            else sum(
                (
                    _scale_money(r.debit.value.amount, scale) or Decimal("0")
                    for r in filtered_rows
                    if r.debit.value is not None
                ),
                Decimal("0"),
            )
        )
        credit_total: str | Decimal = (
            f"=SUM(H5:H{data_last_row})"
            if opts.include_formulas
            else sum(
                (
                    _scale_money(r.credit.value.amount, scale) or Decimal("0")
                    for r in filtered_rows
                    if r.credit.value is not None
                ),
                Decimal("0"),
            )
        )
        td = sheet.cell(total_row, 7, debit_total)
        tc = sheet.cell(total_row, 8, credit_total)
        _record_cache(formula_cache, sheet.title, total_row, 7, debit_total, running_debit_total)
        _record_cache(formula_cache, sheet.title, total_row, 8, credit_total, running_credit_total)
        td.number_format = money_fmt
        tc.number_format = money_fmt
        td.alignment = Alignment(horizontal="right", vertical="center")
        tc.alignment = Alignment(horizontal="right", vertical="center")
        td.font = Font(
            name="Calibri",
            size=10,
            bold=True,
            color=_numeric_font_color(debit_total, enabled=ws_colors),
        )
        tc.font = Font(
            name="Calibri",
            size=10,
            bold=True,
            color=_numeric_font_color(credit_total, enabled=ws_colors),
        )
        for col in range(1, len(headers) + 1):
            c = sheet.cell(total_row, col)
            c.fill = PatternFill("solid", fgColor=_SUBTOTAL_FILL)
            c.border = _subtotal_border()

    if opts.enable_row_grouping:
        sheet.sheet_properties.outlinePr = Outline(summaryBelow=True)
    if opts.freeze_panes:
        sheet.freeze_panes = "A5"
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{data_last_row}"
    _fit_columns(sheet)
    return data_last_row


def _write_statement_sheet(
    sheet: Worksheet,
    *,
    key: StatementKey,
    title: str,
    lines: Sequence[StatementLine],
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    custom_filtered: bool,
    config: ExportConfig,
    audit_trail_last_row: int | None,
    currency: str,
    money_fmt: str,
    pnl_sheet_title: str | None = None,
    pnl_row_by_code: Mapping[str, int] | None = None,
    bs_sheet_title: str | None = None,
    bs_row_by_code: Mapping[str, int] | None = None,
    bs_by_period: Mapping[str, Statement] | None = None,
    formula_cache: CachedValueMap,
    source_scale: Scale = Scale.UNITS,
) -> dict[str, int]:
    opts = config.excel_options
    scale = opts.display_scale
    ws_colors = opts.wall_street_color_coding
    show_yoy = opts.include_yoy_variance and len(periods) >= 2
    show_cs = opts.include_common_size and key in {"pnl", "balance_sheet"}
    base_code = "REVENUE" if key == "pnl" else "TOTAL_ASSETS"

    subtitle_parts = [_scale_subtitle(currency, scale, source_scale)]
    if key == "cash_flow" and len(periods) == 1:
        subtitle_parts.append(
            "Summary / Unavailable (single-period TB requires opening and closing balances)."
        )
    subtitle_parts.append(
        _CUSTOM_SELECTION_NOTE
        if custom_filtered
        else "Exact engine Decimal figures (zero balancing plugs)."
    )
    headers: list[str] = ["Code", "Statement line", *periods]
    yoy_diff_col: int | None = None
    yoy_pct_col: int | None = None
    if show_yoy:
        yoy_diff_col = len(headers) + 1
        yoy_pct_col = len(headers) + 2
        headers.extend(("YoY Change", "YoY %"))
    cs_cols: dict[str, int] = {}
    if show_cs:
        base_label = "% of Rev" if key == "pnl" else "% of Assets"
        for p in periods:
            cs_cols[p] = len(headers) + 1
            headers.append(f"{p} {base_label}")

    _add_banner(sheet, title, " · ".join(subtitle_parts), len(headers))
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    row_by_code = {line.code: index for index, line in enumerate(lines, start=5)}
    can_link_audit = (
        opts.include_formulas
        and not custom_filtered
        and audit_trail_last_row is not None
        and audit_trail_last_row >= 5
    )

    for row_number, line in enumerate(lines, start=5):
        is_grand_total = line.code in _GRAND_TOTAL_CODES
        is_intermediate = (
            not is_grand_total
            and (
                line.code in _INTERMEDIATE_SUBTOTAL_CODES
                or (key != "cash_flow" and line.is_subtotal)
            )
        )
        use_subtotal_style = is_grand_total or is_intermediate
        sheet.row_dimensions[row_number].height = (
            _SUBTOTAL_HEIGHT if use_subtotal_style else _DATA_HEIGHT
        )
        code_cell = sheet.cell(row_number, 1, line.code)
        label_cell = sheet.cell(row_number, 2, line.label)
        code_cell.font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        label_cell.font = Font(
            name="Calibri", size=10, bold=use_subtotal_style, color=_TEXT_DARK
        )
        if use_subtotal_style:
            border_style = _subtotal_border() if is_grand_total else _intermediate_subtotal_border()
            for col in range(1, len(headers) + 1):
                cell_item = sheet.cell(row_number, col)
                cell_item.fill = PatternFill("solid", fgColor=_SUBTOTAL_FILL)
                cell_item.border = border_style
        else:
            for col in range(1, len(headers) + 1):
                cell_item = sheet.cell(row_number, col)
                if row_number % 2 == 0:
                    cell_item.fill = PatternFill("solid", fgColor=_ROW_ALT_FILL)
                cell_item.border = _thin_border()
            if opts.enable_row_grouping:
                sheet.row_dimensions[row_number].outlineLevel = 1

        raw_amounts_by_period: dict[str, Decimal | None] = {}
        for col_idx, period in enumerate(periods, start=3):
            statement = by_period.get(period)
            raw_val = (
                _compute_ebitda(statement)
                if line.code == "EBITDA"
                else _line_amount(statement, line.code)
            )
            raw_amounts_by_period[period] = raw_val
            scaled_val = _scale_money(raw_val, scale)
            cell_value: str | Decimal | None = scaled_val
            p_idx = col_idx - 3

            if (
                statement is not None
                and opts.include_formulas
                and not custom_filtered
                and scaled_val is not None
            ):
                col_letter = get_column_letter(col_idx)
                try:
                    period_line: StatementLine | None = statement[line.code]
                except KeyError:
                    period_line = None

                if (
                    key == "balance_sheet"
                    and line.code in {"PROFIT_AFTER_TAX", "NET_PROFIT"}
                    and pnl_sheet_title is not None
                    and pnl_row_by_code is not None
                ):
                    target_code = (
                        "NET_PROFIT"
                        if "NET_PROFIT" in pnl_row_by_code
                        else (
                            "PROFIT_AFTER_TAX"
                            if "PROFIT_AFTER_TAX" in pnl_row_by_code
                            else ""
                        )
                    )
                    if target_code:
                        cell_value = (
                            f"={_quoted_sheet(pnl_sheet_title)}!"
                            f"{col_letter}{pnl_row_by_code[target_code]}"
                        )
                elif key == "cash_flow" and line.code == "OPENING_CASH":
                    if (
                        p_idx > 0
                        and bs_sheet_title is not None
                        and bs_row_by_code is not None
                        and "CASH_AND_CASH_EQUIVALENTS" in bs_row_by_code
                    ):
                        prev_col = get_column_letter(col_idx - 1)
                        bs_cash_row = bs_row_by_code["CASH_AND_CASH_EQUIVALENTS"]
                        cell_value = f"={_quoted_sheet(bs_sheet_title)}!{prev_col}{bs_cash_row}"
                elif key == "cash_flow" and line.code == "CLOSING_CASH":
                    if "OPENING_CASH" in row_by_code and "NET_CHANGE_IN_CASH" in row_by_code:
                        open_ref = f"{col_letter}{row_by_code['OPENING_CASH']}"
                        net_ref = f"{col_letter}{row_by_code['NET_CHANGE_IN_CASH']}"
                        if (
                            bs_sheet_title is not None
                            and bs_row_by_code is not None
                            and "CASH_AND_CASH_EQUIVALENTS" in bs_row_by_code
                        ):
                            bs_cash_ref = (
                                f"{_quoted_sheet(bs_sheet_title)}!"
                                f"{col_letter}{bs_row_by_code['CASH_AND_CASH_EQUIVALENTS']}"
                            )
                            cell_value = (
                                f"=IF(COUNT({net_ref},{open_ref})=2,"
                                f"{open_ref}+{net_ref},{bs_cash_ref})"
                            )
                        else:
                            cell_value = (
                                f'=IF(COUNT({net_ref},{open_ref})=2,'
                                f'{open_ref}+{net_ref},"")'
                            )
                elif key == "cash_flow" and line.code in _CF_SECTION_LEAVES:
                    leaf_refs = [
                        f"${col_letter}${row_by_code[leaf_code]}"
                        for leaf_code in _CF_SECTION_LEAVES[line.code]
                        if leaf_code in row_by_code
                    ]
                    if leaf_refs:
                        joined = ",".join(leaf_refs)
                        cell_value = f'=IF(COUNT({joined})=0,"",SUM({joined}))'
                elif key == "cash_flow" and line.code == "NET_CHANGE_IN_CASH":
                    cf_codes = (
                        "CASH_FROM_OPERATIONS",
                        "CASH_USED_INVESTING",
                        "CASH_FROM_FINANCING",
                    )
                    if all(code in row_by_code for code in cf_codes):
                        cf_refs = [f"${col_letter}${row_by_code[code]}" for code in cf_codes]
                        joined = ",".join(cf_refs)
                        cell_value = f'=IF(COUNT({joined})=3,SUM({joined}),"")'
                elif (
                    period_line is not None
                    and period_line.input_codes == (line.code,)
                    and line.code not in _COMPUTED_STATEMENT_CODES
                    and can_link_audit
                ):
                    tb = _quoted_sheet("Audit Trail")
                    p_range = f"{tb}!$A$5:$A${audit_trail_last_row}"
                    m_range = f"{tb}!$D$5:$D${audit_trail_last_row}"
                    b_range = f"{tb}!$I$5:$I${audit_trail_last_row}"
                    cell_value = (
                        f'=IF(COUNTIFS({p_range},{col_letter}$4,'
                        f'{m_range},$A{row_number})=0,"",'
                        f"SUMIFS({b_range},{p_range},{col_letter}$4,"
                        f"{m_range},$A{row_number}))"
                    )
                elif key == "pnl" and line.code == "GROSS_PROFIT":
                    if "REVENUE" in row_by_code and "COST_OF_GOODS_SOLD" in row_by_code:
                        rev = f"${col_letter}${row_by_code['REVENUE']}"
                        cogs = f"${col_letter}${row_by_code['COST_OF_GOODS_SOLD']}"
                        cell_value = f'=IF(COUNT({rev},{cogs})=2,{rev}-{cogs},"")'
                elif key == "pnl" and line.code == "PROFIT_BEFORE_TAX":
                    add_refs = [
                        f"${col_letter}${row_by_code[c]}"
                        for c in ("OTHER_INCOME", "SHARE_OF_JV_ASSOCIATES")
                        if c in row_by_code
                    ]
                    opex_refs = [
                        f"${col_letter}${row_by_code[c]}"
                        for c in (
                            "EMPLOYEE_BENEFITS",
                            "DEPRECIATION_AMORTIZATION",
                            "OPERATING_EXPENSES",
                            "INTEREST_EXPENSE",
                            "OTHER_OPERATING_EXPENSES",
                            "EXCEPTIONAL_ITEMS",
                        )
                        if c in row_by_code
                    ]
                    top_code = (
                        "GROSS_PROFIT"
                        if "GROSS_PROFIT" in row_by_code
                        else ("REVENUE" if "REVENUE" in row_by_code else "")
                    )
                    if top_code:
                        top_ref = f"${col_letter}${row_by_code[top_code]}"
                        all_r = [top_ref, *add_refs, *opex_refs]
                        pos_expr = (
                            f"{top_ref}+SUM({','.join(add_refs)})" if add_refs else top_ref
                        )
                        expr = f"{pos_expr}-SUM({','.join(opex_refs)})" if opex_refs else pos_expr
                        cell_value = (
                            f'=IF(COUNT({",".join(all_r)})={len(all_r)},{expr},"")'
                            if add_refs or opex_refs
                            else f"={top_ref}"
                        )
                elif key == "pnl" and line.code == "PROFIT_AFTER_TAX":
                    if "PROFIT_BEFORE_TAX" in row_by_code:
                        pbt = f"${col_letter}${row_by_code['PROFIT_BEFORE_TAX']}"
                        if "TAX_EXPENSE" in row_by_code:
                            tax = f"${col_letter}${row_by_code['TAX_EXPENSE']}"
                            cell_value = f"=IF(COUNT({pbt},{tax})=2,{pbt}-{tax},{pbt})"
                        else:
                            cell_value = f"={pbt}"
                elif key == "pnl" and line.code == "NET_PROFIT":
                    if "PROFIT_AFTER_TAX" in row_by_code:
                        cell_value = f"=${col_letter}${row_by_code['PROFIT_AFTER_TAX']}"
                    elif "PROFIT_BEFORE_TAX" in row_by_code:
                        pbt = f"${col_letter}${row_by_code['PROFIT_BEFORE_TAX']}"
                        if "TAX_EXPENSE" in row_by_code:
                            tax = f"${col_letter}${row_by_code['TAX_EXPENSE']}"
                            cell_value = f"=IF(COUNT({pbt},{tax})=2,{pbt}-{tax},{pbt})"
                        else:
                            cell_value = f"={pbt}"
                elif key == "pnl" and line.code == "EBITDA":
                    if "PROFIT_BEFORE_TAX" in row_by_code:
                        eb_refs = [
                            f"${col_letter}${row_by_code[c]}"
                            for c in (
                                "PROFIT_BEFORE_TAX",
                                "INTEREST_EXPENSE",
                                "DEPRECIATION_AMORTIZATION",
                            )
                            if c in row_by_code
                        ]
                        cell_value = (
                            f'=IF(COUNT({",".join(eb_refs)})={len(eb_refs)},'
                            f'SUM({",".join(eb_refs)}),"")'
                        )
                elif (
                    period_line is not None
                    and period_line.is_subtotal
                    and key == "balance_sheet"
                    and line.code
                    in {
                        "CURRENT_ASSETS",
                        "TOTAL_ASSETS",
                        "CURRENT_LIABILITIES",
                        "LONG_TERM_LIABILITIES",
                        "TOTAL_LIABILITIES",
                        "EQUITY_TOTAL",
                    }
                    and period_line.input_codes
                    and all(code in row_by_code for code in period_line.input_codes)
                ):
                    refs = [
                        f"${col_letter}${row_by_code[code]}"
                        for code in period_line.input_codes
                    ]
                    refs_str = ",".join(refs)
                    expr_str = "+".join(refs)
                    cell_value = f'=IF(COUNT({refs_str})={len(refs)},{expr_str},"")'

            cell = sheet.cell(row_number, col_idx, cell_value)
            _record_cache(formula_cache, sheet.title, row_number, col_idx, cell_value, scaled_val)
            cell.number_format = money_fmt
            cell.alignment = Alignment(horizontal="right", vertical="center")
            cell.font = Font(
                name="Calibri",
                size=10,
                bold=use_subtotal_style,
                color=_numeric_font_color(cell_value, enabled=ws_colors),
            )

        if show_yoy and yoy_diff_col is not None and yoy_pct_col is not None:
            prev_p = periods[-2]
            curr_p = periods[-1]
            prev_col = get_column_letter(2 + len(periods) - 1)
            curr_col = get_column_letter(2 + len(periods))
            prev_raw = raw_amounts_by_period.get(prev_p)
            curr_raw = raw_amounts_by_period.get(curr_p)
            if opts.include_formulas:
                diff_val: str | Decimal | None = (
                    f'=IF(COUNT({prev_col}{row_number},{curr_col}{row_number})<2,"",'
                    f"{curr_col}{row_number}-{prev_col}{row_number})"
                )
                pct_val: str | Decimal | None = (
                    f'=IF(COUNT({prev_col}{row_number},{curr_col}{row_number})<2,"",'
                    f'IF({prev_col}{row_number}=0,"",'
                    f'IFERROR(({curr_col}{row_number}-{prev_col}{row_number})'
                    f'/ABS({prev_col}{row_number}),"")))'
                )
            elif prev_raw is not None and curr_raw is not None:
                diff_val = _scale_money(curr_raw - prev_raw, scale)
                pct_val = (
                    (curr_raw - prev_raw) / abs(prev_raw) if prev_raw != Decimal("0") else None
                )
            else:
                diff_val = None
                pct_val = None
            exact_yoy_diff: Decimal | str = (
                _scale_money(curr_raw - prev_raw, scale) or Decimal("0")
                if prev_raw is not None and curr_raw is not None
                else ""
            )
            exact_yoy_pct: Decimal | str = (
                (curr_raw - prev_raw) / abs(prev_raw)
                if prev_raw is not None and curr_raw is not None and prev_raw != Decimal("0")
                else ""
            )
            dc = sheet.cell(row_number, yoy_diff_col, diff_val)
            pc = sheet.cell(row_number, yoy_pct_col, pct_val)
            _record_cache(
                formula_cache, sheet.title, row_number, yoy_diff_col, diff_val, exact_yoy_diff
            )
            _record_cache(
                formula_cache, sheet.title, row_number, yoy_pct_col, pct_val, exact_yoy_pct
            )
            dc.number_format = money_fmt
            pc.number_format = _PERCENT_FORMAT
            dc.alignment = Alignment(horizontal="right", vertical="center")
            pc.alignment = Alignment(horizontal="right", vertical="center")
            dc.font = Font(
                name="Calibri",
                size=10,
                bold=use_subtotal_style,
                color=_numeric_font_color(diff_val, enabled=ws_colors),
            )
            pc.font = Font(
                name="Calibri",
                size=10,
                bold=use_subtotal_style,
                color=_numeric_font_color(pct_val, enabled=ws_colors),
            )
            if opts.enable_conditional_formatting:
                pct_ref = f"{get_column_letter(yoy_pct_col)}{row_number}"
                _add_yoy_cf_rule(
                    sheet,
                    pct_ref,
                    invert=(key == "pnl" and line.code in _PNL_EXPENSE_CODES),
                )

        if show_cs:
            base_row = row_by_code.get(base_code)
            for p_idx, period in enumerate(periods, start=3):
                p_col_letter = get_column_letter(p_idx)
                cs_col = cs_cols[period]
                if opts.include_formulas and base_row is not None:
                    cs_val: str | Decimal | None = (
                        f'=IFERROR({p_col_letter}{row_number}/${p_col_letter}${base_row},"")'
                    )
                else:
                    numerator = raw_amounts_by_period.get(period)
                    denominator = _line_amount(by_period.get(period), base_code)
                    cs_val = (
                        numerator / denominator
                        if numerator is not None and denominator not in (None, Decimal("0"))
                        else None
                    )
                numerator_cs = raw_amounts_by_period.get(period)
                denominator_cs = _line_amount(by_period.get(period), base_code)
                exact_cs: Decimal | str = (
                    numerator_cs / denominator_cs
                    if numerator_cs is not None and denominator_cs not in (None, Decimal("0"))
                    else ""
                )
                cc = sheet.cell(row_number, cs_col, cs_val)
                _record_cache(formula_cache, sheet.title, row_number, cs_col, cs_val, exact_cs)
                cc.number_format = _PERCENT_FORMAT
                cc.alignment = Alignment(horizontal="right", vertical="center")
                cc.font = Font(
                    name="Calibri",
                    size=10,
                    bold=use_subtotal_style,
                    color=_numeric_font_color(cs_val, enabled=ws_colors),
                )

    next_row = len(lines) + 5
    # Append muted reconciliation check rows on Balance Sheet and Cash Flow.
    if (
        key == "balance_sheet"
        and all(c in row_by_code for c in ("TOTAL_ASSETS", "TOTAL_LIABILITIES", "EQUITY_TOTAL"))
    ):
        r = next_row
        sheet.row_dimensions[r].height = _DATA_HEIGHT
        sheet.cell(r, 1, "BS_CHECK").font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        sheet.cell(r, 2, "Balance Sheet Check (Assets − L&E)").font = Font(
            name="Calibri", size=9, italic=True, color=_TEXT_MUTED
        )
        for col_idx, period in enumerate(periods, start=3):
            col_l = get_column_letter(col_idx)
            ta_ref = f"{col_l}{row_by_code['TOTAL_ASSETS']}"
            tl_ref = f"{col_l}{row_by_code['TOTAL_LIABILITIES']}"
            te_ref = f"{col_l}{row_by_code['EQUITY_TOTAL']}"
            if opts.include_formulas:
                chk_val: str | Decimal | None = (
                    f'=IF(COUNT({ta_ref},{tl_ref},{te_ref})=3,{ta_ref}-({tl_ref}+{te_ref}),"")'
                )
            else:
                st = by_period.get(period)
                ta = _line_amount(st, "TOTAL_ASSETS")
                tl = _line_amount(st, "TOTAL_LIABILITIES")
                te = _line_amount(st, "EQUITY_TOTAL")
                chk_val = (
                    _scale_money(ta - (tl + te), scale)
                    if ta is not None and tl is not None and te is not None
                    else None
                )
            st_chk = by_period.get(period)
            ta_chk = _line_amount(st_chk, "TOTAL_ASSETS")
            tl_chk = _line_amount(st_chk, "TOTAL_LIABILITIES")
            te_chk = _line_amount(st_chk, "EQUITY_TOTAL")
            exact_bs_chk: Decimal | str = (
                _scale_money(ta_chk - (tl_chk + te_chk), scale) or Decimal("0")
                if ta_chk is not None and tl_chk is not None and te_chk is not None
                else ""
            )
            cc = sheet.cell(r, col_idx, chk_val)
            _record_cache(formula_cache, sheet.title, r, col_idx, chk_val, exact_bs_chk)
            cc.number_format = money_fmt
            cc.alignment = Alignment(horizontal="right", vertical="center")
            cc.font = Font(
                name="Calibri",
                size=9,
                italic=True,
                color=_numeric_font_color(chk_val, enabled=ws_colors, default=_TEXT_MUTED),
            )
        for col in range(1, len(headers) + 1):
            sheet.cell(r, col).border = _thin_border()

    if (
        key == "cash_flow"
        and "CLOSING_CASH" in row_by_code
        and bs_sheet_title is not None
        and bs_row_by_code is not None
        and "CASH_AND_CASH_EQUIVALENTS" in bs_row_by_code
    ):
        r = next_row
        sheet.row_dimensions[r].height = _DATA_HEIGHT
        sheet.cell(r, 1, "CASH_TIEOUT_CHECK").font = Font(
            name="Consolas", size=9, color=_TEXT_MUTED
        )
        sheet.cell(r, 2, "Cash Tie-Out Check (CF Closing − BS Cash)").font = Font(
            name="Calibri", size=9, italic=True, color=_TEXT_MUTED
        )
        bs_cash_row = bs_row_by_code["CASH_AND_CASH_EQUIVALENTS"]
        qbs = _quoted_sheet(bs_sheet_title)
        for col_idx, period in enumerate(periods, start=3):
            col_l = get_column_letter(col_idx)
            close_ref = f"{col_l}{row_by_code['CLOSING_CASH']}"
            bs_ref = f"{qbs}!{col_l}{bs_cash_row}"
            chk_formula = f'=IF(COUNT({close_ref},{bs_ref})=2,{close_ref}-{bs_ref},"")'
            cf_close = _line_amount(by_period.get(period), "CLOSING_CASH")
            bs_close = _line_amount((bs_by_period or {}).get(period), "CASH_AND_CASH_EQUIVALENTS")
            exact_tie: Decimal | str = (
                _scale_money(cf_close - bs_close, scale) or Decimal("0")
                if cf_close is not None and bs_close is not None
                else ""
            )
            cc = sheet.cell(r, col_idx, chk_formula)
            _record_cache(formula_cache, sheet.title, r, col_idx, chk_formula, exact_tie)
            cc.number_format = money_fmt
            cc.alignment = Alignment(horizontal="right", vertical="center")
            cc.font = Font(
                name="Calibri",
                size=9,
                italic=True,
                color=_numeric_font_color(chk_formula, enabled=ws_colors, default=_TEXT_MUTED),
            )
        for col in range(1, len(headers) + 1):
            sheet.cell(r, col).border = _thin_border()

    if opts.enable_row_grouping:
        sheet.sheet_properties.outlinePr = Outline(summaryBelow=True)
    if opts.freeze_panes:
        sheet.freeze_panes = "C5"
    # Structured financial statements deliberately omit auto_filter to prevent accidental sorting.
    _fit_columns(sheet)
    return row_by_code


def _write_dupont_sheet(
    sheet: Worksheet,
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    *,
    currency: str,
    money_fmt: str,
    formula_cache: CachedValueMap,
) -> None:
    opts = config.excel_options
    scale = opts.display_scale
    ws_colors = opts.wall_street_color_coding
    pnl_by_period = _statements_by_period(context.statements, StatementType.PROFIT_AND_LOSS)
    bs_by_period = _statements_by_period(context.statements, StatementType.BALANCE_SHEET)
    pnl_title = _statement_sheet_title("pnl", config)
    bs_title = _statement_sheet_title("balance_sheet", config)

    headers = ("Code", "DuPont ROE Component", "Formula / Basis", *periods)
    _add_banner(
        sheet,
        "DuPont ROE Analysis",
        "3-step ROE decomposition · "
        f"{_scale_subtitle(currency, scale, _resolve_source_scale(context))}.",
        len(headers),
    )
    for col, label in enumerate(headers, start=1):
        sheet.cell(4, col, label)
    _style_header_row(sheet, 4, len(headers))

    is_single_period = len(periods) == 1
    rows_meta: tuple[tuple[str, str, str, str, bool], ...] = (
        ("NET_PROFIT", "Net Profit", f"From {pnl_title}", money_fmt, False),
        ("REVENUE", "Revenue", f"From {pnl_title}", money_fmt, False),
        (
            "AVG_ASSETS",
            "Closing Total Assets" if is_single_period else "Average Total Assets",
            "Closing Total Assets" if is_single_period else "Avg(Ending, Prior) Total Assets",
            money_fmt,
            False,
        ),
        (
            "AVG_EQUITY",
            "Closing Total Equity" if is_single_period else "Average Total Equity",
            "Closing Total Equity" if is_single_period else "Avg(Ending, Prior) Total Equity",
            money_fmt,
            False,
        ),
        ("NPM", "Net Profit Margin", "Net Profit ÷ Revenue", _PERCENT_FORMAT, False),
        (
            "AT",
            "Asset Turnover",
            "Revenue ÷ Closing Total Assets"
            if is_single_period
            else "Revenue ÷ Average Total Assets",
            _MULTIPLE_FORMAT,
            False,
        ),
        (
            "EM",
            "Equity Multiplier",
            "Closing Assets ÷ Closing Equity"
            if is_single_period
            else "Average Assets ÷ Average Equity",
            _MULTIPLE_FORMAT,
            False,
        ),
        ("DUPONT_ROE", "DuPont ROE", "Margin × Turnover × Multiplier", _PERCENT_FORMAT, True),
    )

    np_row = _find_statement_line_row(pnl_by_period, periods, config, "pnl", "NET_PROFIT")
    rev_row = _find_statement_line_row(pnl_by_period, periods, config, "pnl", "REVENUE")
    ta_row = _find_statement_line_row(
        bs_by_period, periods, config, "balance_sheet", "TOTAL_ASSETS"
    )
    eq_row = _find_statement_line_row(
        bs_by_period, periods, config, "balance_sheet", "EQUITY_TOTAL"
    )

    for offset, (code, label, basis, fmt, is_total) in enumerate(rows_meta):
        r = 5 + offset
        sheet.row_dimensions[r].height = _SUBTOTAL_HEIGHT if is_total else _DATA_HEIGHT
        sheet.cell(r, 1, code).font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        sheet.cell(r, 2, label).font = Font(
            name="Calibri", size=10, bold=is_total, color=_TEXT_DARK
        )
        basis_cell = sheet.cell(r, 3, basis)
        basis_cell.font = Font(name="Calibri", size=9, color=_TEXT_MUTED)
        basis_cell.alignment = Alignment(vertical="center", wrap_text=True)
        for col in range(1, len(headers) + 1):
            c = sheet.cell(r, col)
            if is_total:
                c.fill = PatternFill("solid", fgColor=_SUBTOTAL_FILL)
                c.border = _subtotal_border()
            else:
                if r % 2 == 0:
                    c.fill = PatternFill("solid", fgColor=_ROW_ALT_FILL)
                c.border = _thin_border()

        for p_idx, period in enumerate(periods):
            col = 4 + p_idx
            col_letter = get_column_letter(col)
            stmt_col = get_column_letter(3 + p_idx)
            pnl = pnl_by_period.get(period)
            bs = bs_by_period.get(period)
            prior_bs = bs_by_period.get(periods[p_idx - 1]) if p_idx > 0 else None

            net_profit = _line_amount(pnl, "NET_PROFIT")
            revenue = _line_amount(pnl, "REVENUE")
            ta_curr = _line_amount(bs, "TOTAL_ASSETS")
            ta_prior = _line_amount(prior_bs, "TOTAL_ASSETS")
            eq_curr = _line_amount(bs, "EQUITY_TOTAL")
            eq_prior = _line_amount(prior_bs, "EQUITY_TOTAL")
            avg_ta = (
                (ta_curr + ta_prior) / Decimal("2")
                if ta_curr is not None and ta_prior is not None
                else ta_curr
            )
            avg_eq = (
                (eq_curr + eq_prior) / Decimal("2")
                if eq_curr is not None and eq_prior is not None
                else eq_curr
            )

            exact_dp: Decimal | str | None = None
            cell_val: str | Decimal | None = None
            if code == "NET_PROFIT":
                exact_dp = _scale_money(net_profit, scale)
                if opts.include_formulas and np_row is not None and net_profit is not None:
                    cell_val = f"={_quoted_sheet(pnl_title)}!{stmt_col}{np_row}"
                else:
                    cell_val = exact_dp
            elif code == "REVENUE":
                exact_dp = _scale_money(revenue, scale)
                if opts.include_formulas and rev_row is not None and revenue is not None:
                    cell_val = f"={_quoted_sheet(pnl_title)}!{stmt_col}{rev_row}"
                else:
                    cell_val = exact_dp
            elif code == "AVG_ASSETS":
                exact_dp = _scale_money(avg_ta, scale)
                if opts.include_formulas and ta_row is not None and ta_curr is not None:
                    qbs = _quoted_sheet(bs_title)
                    if p_idx > 0 and ta_prior is not None:
                        prev_col = get_column_letter(3 + p_idx - 1)
                        cell_val = f"=AVERAGE({qbs}!{prev_col}{ta_row},{qbs}!{stmt_col}{ta_row})"
                    else:
                        cell_val = f"={qbs}!{stmt_col}{ta_row}"
                else:
                    cell_val = exact_dp
            elif code == "AVG_EQUITY":
                exact_dp = _scale_money(avg_eq, scale)
                if opts.include_formulas and eq_row is not None and eq_curr is not None:
                    qbs = _quoted_sheet(bs_title)
                    if p_idx > 0 and eq_prior is not None:
                        prev_col = get_column_letter(3 + p_idx - 1)
                        cell_val = f"=AVERAGE({qbs}!{prev_col}{eq_row},{qbs}!{stmt_col}{eq_row})"
                    else:
                        cell_val = f"={qbs}!{stmt_col}{eq_row}"
                else:
                    cell_val = exact_dp
            elif code == "NPM":
                exact_dp = (
                    net_profit / revenue
                    if net_profit is not None and revenue not in (None, Decimal("0"))
                    else ""
                )
                if opts.include_formulas:
                    cell_val = f'=IFERROR({col_letter}5/{col_letter}6,"")'
                elif isinstance(exact_dp, Decimal):
                    cell_val = exact_dp
            elif code == "AT":
                exact_dp = (
                    revenue / avg_ta
                    if revenue is not None and avg_ta not in (None, Decimal("0"))
                    else ""
                )
                if opts.include_formulas:
                    cell_val = f'=IFERROR({col_letter}6/{col_letter}7,"")'
                elif isinstance(exact_dp, Decimal):
                    cell_val = exact_dp
            elif code == "EM":
                exact_dp = (
                    avg_ta / avg_eq
                    if avg_ta is not None and avg_eq not in (None, Decimal("0"))
                    else ""
                )
                if opts.include_formulas:
                    cell_val = f'=IFERROR({col_letter}7/{col_letter}8,"")'
                elif isinstance(exact_dp, Decimal):
                    cell_val = exact_dp
            elif code == "DUPONT_ROE":
                exact_dp = (
                    (net_profit / revenue) * (revenue / avg_ta) * (avg_ta / avg_eq)
                    if (
                        net_profit is not None
                        and revenue not in (None, Decimal("0"))
                        and avg_ta not in (None, Decimal("0"))
                        and avg_eq not in (None, Decimal("0"))
                    )
                    else ""
                )
                if opts.include_formulas:
                    cell_val = (
                        f'=IF(COUNT({col_letter}9:{col_letter}11)<3,"",'
                        f"{col_letter}9*{col_letter}10*{col_letter}11)"
                    )
                elif isinstance(exact_dp, Decimal):
                    cell_val = exact_dp

            c = sheet.cell(r, col, cell_val)
            _record_cache(formula_cache, sheet.title, r, col, cell_val, exact_dp)
            c.number_format = fmt
            c.alignment = Alignment(horizontal="right", vertical="center")
            c.font = Font(
                name="Calibri",
                size=10,
                bold=is_total,
                color=_numeric_font_color(cell_val, enabled=ws_colors),
            )

    if opts.freeze_panes:
        sheet.freeze_panes = "D5"
    _fit_columns(sheet, minimum=14, maximum=46)


def _write_working_capital_sheet(
    sheet: Worksheet,
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    *,
    currency: str,
    money_fmt: str,
    formula_cache: CachedValueMap,
) -> None:
    opts = config.excel_options
    scale = opts.display_scale
    ws_colors = opts.wall_street_color_coding
    pnl_by_period = _statements_by_period(context.statements, StatementType.PROFIT_AND_LOSS)
    bs_by_period = _statements_by_period(context.statements, StatementType.BALANCE_SHEET)
    pnl_title = _statement_sheet_title("pnl", config)
    bs_title = _statement_sheet_title("balance_sheet", config)

    headers = ("Code", "Working Capital Metric", "Formula / Basis", *periods)
    _add_banner(
        sheet,
        "Working Capital & Cash Conversion Cycle",
        f"NWC & operating efficiency days · "
        f"{_scale_subtitle(currency, scale, _resolve_source_scale(context))}.",
        len(headers),
    )
    for col, label in enumerate(headers, start=1):
        sheet.cell(4, col, label)
    _style_header_row(sheet, 4, len(headers))

    rows_meta: tuple[tuple[str, str, str, str, bool], ...] = (
        ("TRADE_RECEIVABLES", "Trade Receivables", f"From {bs_title}", money_fmt, False),
        ("INVENTORIES", "Inventories", f"From {bs_title}", money_fmt, False),
        ("TRADE_PAYABLES", "Trade Payables", f"From {bs_title}", money_fmt, False),
        ("CURRENT_ASSETS", "Current Assets", f"From {bs_title}", money_fmt, False),
        ("CURRENT_LIABILITIES", "Current Liabilities", f"From {bs_title}", money_fmt, False),
        (
            "NWC",
            "Net Working Capital (CA - CL)",
            "Current Assets - Current Liabilities",
            money_fmt,
            True,
        ),
        ("REVENUE", "Revenue", f"From {pnl_title}", money_fmt, False),
        ("COGS", "Cost of Goods Sold", f"From {pnl_title}", money_fmt, False),
        ("NWC_PCT", "NWC % of Revenue", "NWC ÷ Revenue", _PERCENT_FORMAT, False),
        (
            "DSO",
            "DSO (Days Sales Outstanding)",
            "Closing Receivables ÷ Revenue × 365"
            if len(periods) == 1
            else "Avg Receivables ÷ Revenue × 365 (Closing for opening period)",
            _DAYS_FORMAT,
            False,
        ),
        (
            "DIO",
            "DIO (Days Inventory Outstanding)",
            "Closing Inventories ÷ COGS × 365"
            if len(periods) == 1
            else "Avg Inventories ÷ COGS × 365 (Closing for opening period)",
            _DAYS_FORMAT,
            False,
        ),
        (
            "DPO",
            "DPO (Days Payables Outstanding)",
            "Avg Payables ÷ COGS × 365 (Closing for opening period)",
            _DAYS_FORMAT,
            False,
        ),
        ("CCC", "Cash Conversion Cycle (Days)", "DSO + DIO - DPO", _DAYS_FORMAT, True),
    )

    row_refs = {
        "TRADE_RECEIVABLES": (
            bs_title,
            _find_statement_line_row(
                bs_by_period, periods, config, "balance_sheet", "TRADE_RECEIVABLES"
            ),
        ),
        "INVENTORIES": (
            bs_title,
            _find_statement_line_row(bs_by_period, periods, config, "balance_sheet", "INVENTORIES"),
        ),
        "TRADE_PAYABLES": (
            bs_title,
            _find_statement_line_row(
                bs_by_period, periods, config, "balance_sheet", "TRADE_PAYABLES"
            ),
        ),
        "CURRENT_ASSETS": (
            bs_title,
            _find_statement_line_row(
                bs_by_period, periods, config, "balance_sheet", "CURRENT_ASSETS"
            ),
        ),
        "CURRENT_LIABILITIES": (
            bs_title,
            _find_statement_line_row(
                bs_by_period, periods, config, "balance_sheet", "CURRENT_LIABILITIES"
            ),
        ),
        "REVENUE": (
            pnl_title,
            _find_statement_line_row(pnl_by_period, periods, config, "pnl", "REVENUE"),
        ),
        "COGS": (
            pnl_title,
            _find_statement_line_row(pnl_by_period, periods, config, "pnl", "COST_OF_GOODS_SOLD"),
        ),
    }

    days_in_year = Decimal("365")
    for offset, (code, label, basis, fmt, is_total) in enumerate(rows_meta):
        r = 5 + offset
        sheet.row_dimensions[r].height = _SUBTOTAL_HEIGHT if is_total else _DATA_HEIGHT
        sheet.cell(r, 1, code).font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        sheet.cell(r, 2, label).font = Font(
            name="Calibri", size=10, bold=is_total, color=_TEXT_DARK
        )
        basis_cell = sheet.cell(r, 3, basis)
        basis_cell.font = Font(name="Calibri", size=9, color=_TEXT_MUTED)
        basis_cell.alignment = Alignment(vertical="center", wrap_text=True)
        for col in range(1, len(headers) + 1):
            c = sheet.cell(r, col)
            if is_total:
                c.fill = PatternFill("solid", fgColor=_SUBTOTAL_FILL)
                c.border = _subtotal_border()
            else:
                if r % 2 == 0:
                    c.fill = PatternFill("solid", fgColor=_ROW_ALT_FILL)
                c.border = _thin_border()

        for p_idx, period in enumerate(periods):
            col = 4 + p_idx
            col_letter = get_column_letter(col)
            prev_col = get_column_letter(col - 1) if p_idx > 0 else None
            stmt_col = get_column_letter(3 + p_idx)
            bs = bs_by_period.get(period)
            prior_bs = bs_by_period.get(periods[p_idx - 1]) if p_idx > 0 else None
            pnl = pnl_by_period.get(period)

            def _avg_val(c_code: str, curr_s: Statement | None, prev_s: Statement | None) -> (
                Decimal | None
            ):
                curr_v = _line_amount(curr_s, c_code)
                prev_v = _line_amount(prev_s, c_code)
                if curr_v is not None and prev_v is not None:
                    return (curr_v + prev_v) / Decimal("2")
                return curr_v

            ar = _line_amount(bs, "TRADE_RECEIVABLES")
            inv = _line_amount(bs, "INVENTORIES")
            ap = _line_amount(bs, "TRADE_PAYABLES")
            avg_ar = _avg_val("TRADE_RECEIVABLES", bs, prior_bs)
            avg_inv = _avg_val("INVENTORIES", bs, prior_bs)
            avg_ap = _avg_val("TRADE_PAYABLES", bs, prior_bs)
            ca = _line_amount(bs, "CURRENT_ASSETS")
            cl = _line_amount(bs, "CURRENT_LIABILITIES")
            rev = _line_amount(pnl, "REVENUE")
            cogs = _line_amount(pnl, "COST_OF_GOODS_SOLD")
            nwc = ca - cl if ca is not None and cl is not None else None
            dso = (
                (avg_ar / rev) * days_in_year
                if avg_ar is not None and rev not in (None, Decimal("0"))
                else None
            )
            dio = (
                (avg_inv / cogs) * days_in_year
                if avg_inv is not None and cogs not in (None, Decimal("0"))
                else None
            )
            dpo = (
                (avg_ap / cogs) * days_in_year
                if avg_ap is not None and cogs not in (None, Decimal("0"))
                else None
            )

            raw_map: dict[str, Decimal | None] = {
                "TRADE_RECEIVABLES": ar,
                "INVENTORIES": inv,
                "TRADE_PAYABLES": ap,
                "CURRENT_ASSETS": ca,
                "CURRENT_LIABILITIES": cl,
                "REVENUE": rev,
                "COGS": cogs,
            }

            exact_wc: Decimal | str | None = None
            cell_val: str | Decimal | None = None
            if code in row_refs:
                target_title, target_row = row_refs[code]
                raw_amount = raw_map[code]
                exact_wc = _scale_money(raw_amount, scale)
                if opts.include_formulas and target_row is not None and raw_amount is not None:
                    cell_val = f"={_quoted_sheet(target_title)}!{stmt_col}{target_row}"
                else:
                    cell_val = exact_wc
            elif code == "NWC":
                exact_wc = _scale_money(nwc, scale) if nwc is not None else ""
                cell_val = (
                    f'=IF(COUNT({col_letter}8,{col_letter}9)<2,"",'
                    f"{col_letter}8-{col_letter}9)"
                    if opts.include_formulas
                    else _scale_money(nwc, scale)
                )
            elif code == "NWC_PCT":
                exact_wc = (
                    nwc / rev if nwc is not None and rev not in (None, Decimal("0")) else ""
                )
                if opts.include_formulas:
                    cell_val = f'=IFERROR({col_letter}10/{col_letter}11,"")'
                elif isinstance(exact_wc, Decimal):
                    cell_val = exact_wc
            elif code == "DSO":
                exact_wc = dso if dso is not None else ""
                if opts.include_formulas:
                    bal_expr = (
                        f"AVERAGE({prev_col}5,{col_letter}5)"
                        if prev_col is not None
                        else f"{col_letter}5"
                    )
                    cell_val = f'=IFERROR({bal_expr}/{col_letter}11*365,"")'
                else:
                    cell_val = dso
            elif code == "DIO":
                exact_wc = dio if dio is not None else ""
                if opts.include_formulas:
                    bal_expr = (
                        f"AVERAGE({prev_col}6,{col_letter}6)"
                        if prev_col is not None
                        else f"{col_letter}6"
                    )
                    cell_val = f'=IFERROR({bal_expr}/{col_letter}12*365,"")'
                else:
                    cell_val = dio
            elif code == "DPO":
                exact_wc = dpo if dpo is not None else ""
                if opts.include_formulas:
                    bal_expr = (
                        f"AVERAGE({prev_col}7,{col_letter}7)"
                        if prev_col is not None
                        else f"{col_letter}7"
                    )
                    cell_val = f'=IFERROR({bal_expr}/{col_letter}12*365,"")'
                else:
                    cell_val = dpo
            elif code == "CCC":
                exact_wc = (
                    dso + dio - dpo
                    if dso is not None and dio is not None and dpo is not None
                    else ""
                )
                if opts.include_formulas:
                    cell_val = (
                        f'=IF(COUNT({col_letter}14:{col_letter}16)<3,"",'
                        f"{col_letter}14+{col_letter}15-{col_letter}16)"
                    )
                elif isinstance(exact_wc, Decimal):
                    cell_val = exact_wc

            c = sheet.cell(r, col, cell_val)
            _record_cache(formula_cache, sheet.title, r, col, cell_val, exact_wc)
            c.number_format = fmt
            c.alignment = Alignment(horizontal="right", vertical="center")
            c.font = Font(
                name="Calibri",
                size=10,
                bold=is_total,
                color=_numeric_font_color(cell_val, enabled=ws_colors),
            )

    if opts.freeze_panes:
        sheet.freeze_panes = "D5"
    _fit_columns(sheet, minimum=14, maximum=52, max_by_column={3: 44})
    _apply_wrapped_row_heights(sheet, (3,))


def _write_ratios_sheet(
    sheet: Worksheet,
    ratios: Sequence[RatioResult],
    *,
    periods: tuple[str, ...],
    selected_ratios: Sequence[str],
    freeze_panes: bool,
    ws_colors: bool,
    include_formulas: bool,
    pnl_title: str | None,
    bs_title: str | None,
    cf_title: str | None,
    pnl_rows: Mapping[str, int],
    bs_rows: Mapping[str, int],
    cf_rows: Mapping[str, int],
    bs_by_period: Mapping[str, Statement],
    formula_cache: CachedValueMap,
) -> dict[str, int]:
    selected_period_set = set(periods)
    period_ratios = [ratio for ratio in ratios if ratio.period in selected_period_set]
    if selected_ratios:
        allowed = set(selected_ratios)
        period_ratios = [ratio for ratio in period_ratios if ratio.code in allowed]

    headers = ("Code", "Category", "Ratio", "Unit", "Formula", *periods)
    _add_banner(
        sheet,
        "Financial Ratios",
        "Deterministic financial ratios (unaffected by monetary display scale).",
        len(headers),
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    by_key = {(item.code, item.period): item for item in period_ratios}
    codes: list[str] = []
    for item in period_ratios:
        if item.code not in codes:
            codes.append(item.code)

    avg_denominator_codes = frozenset(
        {"ROA", "ROE", "ASSET_TURNOVER", "INVENTORY_TURNOVER", "RECEIVABLES_TURNOVER"}
    )
    is_single_period = len(periods) == 1
    row_by_code: dict[str, int] = {}
    for row_number, code in enumerate(codes, start=5):
        sheet.row_dimensions[row_number].height = _DATA_HEIGHT
        row_by_code[code] = row_number
        first = next(item for item in period_ratios if item.code == code)
        formula_label = (
            first.formula.replace("Average ", "Closing ")
            if is_single_period and code in avg_denominator_codes
            else first.formula
        )
        sheet.cell(row_number, 1, code).font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        sheet.cell(row_number, 2, first.category.value)
        sheet.cell(row_number, 3, first.name).font = Font(name="Calibri", size=10, bold=True)
        sheet.cell(row_number, 4, first.unit)
        sheet.cell(row_number, 5, formula_label)
        for col_idx, period in enumerate(periods, start=6):
            ratio = by_key.get((code, period))
            is_nm = (
                ratio is not None
                and ratio.value is None
                and code in {"ROE", "DEBT_TO_EQUITY"}
                and ratio.denominator is not None
                and ratio.denominator.amount <= 0
            )
            val: str | Decimal | None = (
                None if ratio is None else ("NM" if is_nm else ratio.value)
            )
            if include_formulas and ratio is not None:
                formula = _custom_ratio_formula(
                    code,
                    period=period,
                    periods=periods,
                    pnl_title=pnl_title,
                    bs_title=bs_title,
                    cf_title=cf_title,
                    pnl_rows=pnl_rows,
                    bs_rows=bs_rows,
                    cf_rows=cf_rows,
                    bs_by_period=bs_by_period,
                    denominator_ref=ratio.denominator_ref,
                )
                if formula is not None:
                    val = formula
            cell = sheet.cell(row_number, col_idx, val)
            exact_ratio: Decimal | str = (
                "NM"
                if is_nm
                else ("" if ratio is None or ratio.value is None else ratio.value)
            )
            _record_cache(formula_cache, sheet.title, row_number, col_idx, val, exact_ratio)
            if ratio is not None:
                cell.number_format = _PERCENT_FORMAT if ratio.unit == "%" else _MULTIPLE_FORMAT
            cell.alignment = Alignment(horizontal="right", vertical="center")
            cell.font = Font(
                name="Calibri", size=10, color=_numeric_font_color(val, enabled=ws_colors)
            )
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "F5"
    last_row = max(4, len(codes) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)
    return row_by_code


def _is_non_monetary_check(code: str, message: str) -> bool:
    lowered = message.casefold()
    return (
        code == "ALLOCATION_TOTAL"
        or "cannot confirm" in lowered
        or "missing" in lowered
        or "unavailable" in lowered
    )


def _write_checks_sheet(
    sheet: Worksheet,
    context: ExportContext,
    *,
    scale: DisplayScale,
    currency: str,
    money_fmt: str,
    freeze_panes: bool,
    enable_cf: bool,
) -> None:
    headers = ("Status", "Check code", "Message", "Difference", "Source references")
    _add_banner(
        sheet,
        "Sanity Checks",
        f"Automated model integrity checks · "
        f"{_scale_subtitle(currency, scale, _resolve_source_scale(context))}.",
        len(headers),
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    for row_number, check in enumerate(context.checks, start=5):
        sheet.row_dimensions[row_number].height = _DATA_HEIGHT
        status = check.status or ("PASS" if check.passed else "FAIL")
        status_cell = sheet.cell(row_number, 1, status)
        if check.passed:
            fill_color, text_color = _PASS_FILL, _PASS_TEXT
        elif status in {"NOT_APPLICABLE", "NOT_RUN"}:
            fill_color, text_color = _WARN_FILL, _WARN_TEXT
        else:
            fill_color, text_color = _FAIL_FILL, _FAIL_TEXT
        status_cell.fill = PatternFill("solid", fgColor=fill_color)
        status_cell.font = Font(bold=True, color=text_color)
        status_cell.alignment = Alignment(horizontal="center", vertical="center")
        sheet.cell(row_number, 2, check.code).font = Font(name="Consolas", size=9)
        msg_cell = sheet.cell(row_number, 3, check.message)
        msg_cell.alignment = Alignment(vertical="center", wrap_text=True)
        diff = (
            None
            if check.difference is None or _is_non_monetary_check(check.code, check.message)
            else _scale_money(check.difference.amount, scale)
        )
        diff_cell = sheet.cell(row_number, 4, diff)
        diff_cell.number_format = money_fmt
        diff_cell.alignment = Alignment(horizontal="right", vertical="center")
        sheet.cell(row_number, 5, "; ".join(source.location for source in check.source_refs))
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    last_row = max(4, len(context.checks) + 4)
    if enable_cf and last_row >= 5:
        sheet.conditional_formatting.add(
            f"A5:A{last_row}",
            CellIsRule(
                operator="equal",
                formula=['"PASS"'],
                fill=PatternFill("solid", fgColor=_PASS_FILL),
                font=Font(name="Calibri", size=10, bold=True, color=_PASS_TEXT),
            ),
        )
        sheet.conditional_formatting.add(
            f"A5:A{last_row}",
            CellIsRule(
                operator="equal",
                formula=['"FAIL"'],
                fill=PatternFill("solid", fgColor=_FAIL_FILL),
                font=Font(name="Calibri", size=10, bold=True, color=_FAIL_TEXT),
            ),
        )

    # Append Review Notes & Audit Exceptions section separated by 2 blank rows.
    exc_title_row = last_row + 3
    exc_hdr_row = exc_title_row + 1
    sheet.merge_cells(
        start_row=exc_title_row, start_column=1, end_row=exc_title_row, end_column=5
    )
    sheet.cell(exc_title_row, 1, "Review Notes & Audit Exceptions").font = Font(
        name="Calibri", size=11, bold=True, color=_TEXT_DARK
    )
    sheet.row_dimensions[exc_title_row].height = _SUBTOTAL_HEIGHT
    exc_headers = ("Severity", "Code", "Message", "Source")
    for col, label in enumerate(exc_headers, start=1):
        sheet.cell(exc_hdr_row, col, label)
    _style_header_row(sheet, exc_hdr_row, len(exc_headers))

    if context.audit_exceptions:
        for offset, exc in enumerate(context.audit_exceptions, start=1):
            r = exc_hdr_row + offset
            sheet.row_dimensions[r].height = _DATA_HEIGHT
            sev_cell = sheet.cell(r, 1, exc.severity.value)
            is_warn = exc.severity.value in {"INFO", "WARNING"}
            sev_cell.fill = PatternFill("solid", fgColor=_WARN_FILL if is_warn else _FAIL_FILL)
            sev_cell.font = Font(bold=True, color=_WARN_TEXT if is_warn else _FAIL_TEXT)
            sev_cell.alignment = Alignment(horizontal="center", vertical="center")
            sheet.cell(r, 2, exc.code).font = Font(name="Consolas", size=9)
            exc_msg = sheet.cell(r, 3, exc.message)
            exc_msg.alignment = Alignment(vertical="center", wrap_text=True)
            sheet.cell(r, 4, exc.source_ref.location if exc.source_ref else "")
            for col in range(1, len(exc_headers) + 1):
                sheet.cell(r, col).border = _thin_border()
    else:
        r = exc_hdr_row + 1
        sheet.row_dimensions[r].height = _DATA_HEIGHT
        sheet.cell(r, 1, "CLEAR").font = Font(bold=True, color=_PASS_TEXT)
        sheet.cell(r, 3, "No audit exceptions flagged for this run.")
        for col in range(1, len(exc_headers) + 1):
            sheet.cell(r, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "A5"
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet, max_by_column={3: 56})
    _apply_wrapped_row_heights(sheet, (3,))


def _write_exceptions_sheet(
    sheet: Worksheet,
    context: ExportContext,
    *,
    freeze_panes: bool,
) -> None:
    headers = ("Severity", "Exception code", "Message", "Source reference")
    _add_banner(
        sheet,
        "Audit Exceptions",
        "Explicitly surfaced data and mapping exceptions (never silently hidden).",
        len(headers),
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    for row_number, exc in enumerate(context.audit_exceptions, start=5):
        sheet.row_dimensions[row_number].height = _DATA_HEIGHT
        sev_cell = sheet.cell(row_number, 1, exc.severity.value)
        is_warn = exc.severity.value in {"INFO", "WARNING"}
        sev_cell.fill = PatternFill("solid", fgColor=_WARN_FILL if is_warn else _FAIL_FILL)
        sev_cell.font = Font(bold=True, color=_WARN_TEXT if is_warn else _FAIL_TEXT)
        sev_cell.alignment = Alignment(horizontal="center", vertical="center")
        sheet.cell(row_number, 2, exc.code).font = Font(name="Consolas", size=9)
        sheet.cell(row_number, 3, exc.message)
        sheet.cell(row_number, 4, exc.source_ref.location if exc.source_ref else "")
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "A5"
    last_row = max(4, len(context.audit_exceptions) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)


def _write_mapping_sheet(
    sheet: Worksheet,
    context: ExportContext,
    *,
    freeze_panes: bool,
) -> None:
    headers = (
        "Source code",
        "Source account",
        "Canonical code",
        "Framework label",
        "Section",
        "Normal balance",
        "Confidence",
        "Status",
    )
    _add_banner(
        sheet,
        "Ledger Mapping",
        f"Account mappings resolved for {context.framework.value}.",
        len(headers),
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    for row_number, item in enumerate(context.mappings, start=5):
        sheet.row_dimensions[row_number].height = _DATA_HEIGHT
        canonical = item.get("canonical_code")
        label = (
            AccountingFrameworkMaps.get_label(context.framework, canonical)
            if isinstance(canonical, str)
            else ""
        )
        section = (
            AccountingFrameworkMaps.section_for_code(canonical, context.framework)
            if isinstance(canonical, str)
            else ""
        )
        sheet.cell(row_number, 1, item.get("source_account_code", ""))
        sheet.cell(row_number, 2, item.get("source_account_name", ""))
        sheet.cell(row_number, 3, canonical or "UNMAPPED").font = Font(name="Consolas", size=9)
        sheet.cell(row_number, 4, label)
        sheet.cell(row_number, 5, section)
        sheet.cell(row_number, 6, item.get("normal_balance") or "")
        sheet.cell(row_number, 7, item.get("confidence", ""))
        sheet.cell(row_number, 8, item.get("status", ""))
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "A5"
    last_row = max(4, len(context.mappings) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)


def _protect_sheet_formulas(sheet: Worksheet) -> None:
    unlocked = Protection(locked=False)
    locked = Protection(locked=True)
    for row in sheet.iter_rows():
        for cell in row:
            is_formula = isinstance(cell.value, str) and cell.value.startswith("=")
            cell.protection = locked if is_formula else unlocked
    sheet.protection.sheet = True
    sheet.protection.autoFilter = False
    sheet.protection.sort = False
    sheet.protection.formatColumns = False
    sheet.protection.formatRows = False


def build_custom_excel_bytes(context: ExportContext, config: ExportConfig) -> bytes:
    """Build a customized Wall Street / Big-4 grade .xlsx workbook honoring ExportConfig."""
    periods = validate_periods(context, config)
    sections = config.include_sections
    opts = config.excel_options
    if not sections.any_enabled() and not opts.include_cover_sheet:
        raise ValueError("Select at least one section or enable the cover sheet to export.")

    currency = context.statements[0].currency.value if context.statements else "INR"
    source_scale = _resolve_source_scale(context)
    money_fmt = _money_format(opts.number_format, opts.display_scale)
    workbook = Workbook()
    workbook.calculation.fullCalcOnLoad = True
    default_sheet = workbook.active
    if default_sheet is not None:
        workbook.remove(default_sheet)

    included_sheets: list[str] = []
    filtered_statements: list[str] = []
    formula_cache: CachedValueMap = {}
    chart_value_cache: CachedValueMap = {}
    cover_sheet = workbook.create_sheet("Executive Summary") if opts.include_cover_sheet else None
    if cover_sheet is not None:
        included_sheets.append("Executive Summary")

    audit_trail_last_row: int | None = None
    audit_sheet: Worksheet | None = None
    if sections.audit_trail:
        audit_sheet = workbook.create_sheet("Audit Trail")
        included_sheets.append("Audit Trail")
        error_count = sum(
            1
            for exc in context.audit_exceptions
            if exc.code in {"INVALID_VALUE", "INGESTION_FAILED"}
        )
        audit_trail_last_row = _write_audit_trail_sheet(
            audit_sheet,
            context.ledger_rows,
            mappings=context.mappings,
            periods=periods,
            config=config,
            currency=currency,
            money_fmt=money_fmt,
            formula_cache=formula_cache,
            source_scale=source_scale,
            run_status=context.run_status,
            error_count=error_count,
        )

    # Pre-compute Balance Sheet row map so Cash Flow can link OPENING_CASH/CLOSING_CASH
    # regardless of creation order.
    bs_by_period_all = _statements_by_period(context.statements, StatementType.BALANCE_SHEET)
    bs_title_expected = _statement_sheet_title("balance_sheet", config)
    bs_precomputed_rows: dict[str, int] = {}
    if sections.balance_sheet:
        bs_lines_pre, _ = _filter_statement_lines(
            key="balance_sheet",
            by_period=bs_by_period_all,
            periods=periods,
            config=config,
        )
        bs_precomputed_rows = {line.code: idx for idx, line in enumerate(bs_lines_pre, start=5)}

    statement_titles: dict[StatementKey, str] = {}
    statement_rows: dict[StatementKey, dict[str, int]] = {}
    for key in ("pnl", "balance_sheet", "cash_flow"):
        typed_key: StatementKey = key
        if not sections.statement_enabled(typed_key):
            continue
        title = _statement_sheet_title(typed_key, config)
        by_period = _statements_by_period(context.statements, STATEMENT_KEY_TO_TYPE[typed_key])
        lines, custom_filtered = _filter_statement_lines(
            key=typed_key,
            by_period=by_period,
            periods=periods,
            config=config,
        )
        if custom_filtered:
            filtered_statements.append(title)
        statement_sheet = workbook.create_sheet(title)
        included_sheets.append(title)
        row_map = _write_statement_sheet(
            statement_sheet,
            key=typed_key,
            title=title,
            lines=lines,
            by_period=by_period,
            periods=periods,
            custom_filtered=custom_filtered,
            config=config,
            audit_trail_last_row=audit_trail_last_row,
            currency=currency,
            money_fmt=money_fmt,
            pnl_sheet_title=statement_titles.get("pnl"),
            pnl_row_by_code=statement_rows.get("pnl"),
            bs_sheet_title=bs_title_expected if sections.balance_sheet else None,
            bs_row_by_code=bs_precomputed_rows if sections.balance_sheet else None,
            bs_by_period=bs_by_period_all,
            formula_cache=formula_cache,
            source_scale=source_scale,
        )
        statement_titles[typed_key] = title
        statement_rows[typed_key] = row_map

    ratios_title_written: str | None = None
    ratios_row_map: dict[str, int] = {}
    if sections.ratios:
        ratios_title_written = "Financial Ratios" if opts.professional_sheet_names else "Ratios"
        ratios_sheet = workbook.create_sheet(ratios_title_written)
        included_sheets.append(ratios_title_written)
        ratios_row_map = _write_ratios_sheet(
            ratios_sheet,
            context.ratios,
            periods=periods,
            selected_ratios=config.selected_ratios,
            freeze_panes=opts.freeze_panes,
            ws_colors=opts.wall_street_color_coding,
            include_formulas=opts.include_formulas,
            pnl_title=statement_titles.get("pnl"),
            bs_title=statement_titles.get("balance_sheet"),
            cf_title=statement_titles.get("cash_flow"),
            pnl_rows=statement_rows.get("pnl", {}),
            bs_rows=statement_rows.get("balance_sheet", {}),
            cf_rows=statement_rows.get("cash_flow", {}),
            bs_by_period=bs_by_period_all,
            formula_cache=formula_cache,
        )

    if sections.dupont_analysis:
        dupont_sheet = workbook.create_sheet("DuPont Analysis")
        included_sheets.append("DuPont Analysis")
        _write_dupont_sheet(
            dupont_sheet,
            context,
            config,
            periods,
            currency=currency,
            money_fmt=money_fmt,
            formula_cache=formula_cache,
        )

    if sections.working_capital:
        wc_sheet = workbook.create_sheet("Working Capital & CCC")
        included_sheets.append("Working Capital & CCC")
        _write_working_capital_sheet(
            wc_sheet,
            context,
            config,
            periods,
            currency=currency,
            money_fmt=money_fmt,
            formula_cache=formula_cache,
        )

    if sections.sanity_checks:
        checks_sheet = workbook.create_sheet("Sanity Checks")
        included_sheets.append("Sanity Checks")
        _write_checks_sheet(
            checks_sheet,
            context,
            scale=opts.display_scale,
            currency=currency,
            money_fmt=money_fmt,
            freeze_panes=opts.freeze_panes,
            enable_cf=opts.enable_conditional_formatting,
        )

    if sections.exceptions and not opts.professional_sheet_names:
        exceptions_sheet = workbook.create_sheet("Audit Exceptions")
        included_sheets.append("Audit Exceptions")
        _write_exceptions_sheet(exceptions_sheet, context, freeze_panes=opts.freeze_panes)

    if sections.ledger_mapping and not opts.professional_sheet_names:
        mapping_sheet = workbook.create_sheet("Ledger Mapping")
        included_sheets.append("Ledger Mapping")
        _write_mapping_sheet(mapping_sheet, context, freeze_panes=opts.freeze_panes)

    if cover_sheet is not None:
        _write_cover_sheet(
            cover_sheet,
            context,
            config,
            periods,
            included_sheets,
            filtered_statements,
            money_fmt,
            pnl_sheet_title=statement_titles.get("pnl"),
            pnl_rows=statement_rows.get("pnl", {}),
            ratios_title=ratios_title_written,
            ratios_rows=ratios_row_map,
            formula_cache=formula_cache,
            chart_value_cache=chart_value_cache,
        )

    if audit_sheet is not None:
        current_index = workbook.sheetnames.index(audit_sheet.title)
        target_offset = len(workbook.sheetnames) - 1 - current_index
        if target_offset > 0:
            workbook.move_sheet(audit_sheet, offset=target_offset)

    tab_colors = {
        "Executive Summary": "171717",
        "P&L": "262626",
        "Profit & Loss": "262626",
        "Balance Sheet": "404040",
        "Cash Flow": "525252",
        "Ratios": "666666",
        "Financial Ratios": "666666",
        "DuPont Analysis": "1E3A5F",
        "Working Capital & CCC": "365314",
        "Sanity Checks": "3F3F3F",
        "Audit Exceptions": "4A4A4A",
        "Ledger Mapping": "2E2E2E",
        "Audit Trail": "1F1F1F",
    }
    period_label = ", ".join(periods)
    for sheet in workbook.worksheets:
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.tabColor = tab_colors.get(sheet.title, "262626")
        if sheet.sheet_properties.pageSetUpPr is None:
            sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        else:
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        if opts.include_print_headers_footers:
            if sheet.oddHeader is not None:
                sheet.oddHeader.left.text = context.entity_name
                sheet.oddHeader.center.text = sheet.title
                sheet.oddHeader.right.text = f"{context.framework.value} · {period_label}"
            if sheet.oddFooter is not None:
                sheet.oddFooter.left.text = "Confidential · Generated by Balanciv"
                sheet.oddFooter.center.text = "Page &P of &N"
                sheet.oddFooter.right.text = "&D"
            sheet.print_title_rows = "1:4"
        if opts.protect_formulas:
            _protect_sheet_formulas(sheet)

    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return _inject_cached_formula_values(
        buffer.getvalue(),
        formula_cache,
        chart_value_cache,
    )
