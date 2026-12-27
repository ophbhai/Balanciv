"""Configurable Excel (.xlsx) exporter honoring ExportConfig strictly."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from balanciv.engine.mapping import AccountingFrameworkMaps, map_account_to_line
from balanciv.engine.model import LedgerRow, Statement, StatementLine, StatementType
from balanciv.engine.ratios import RatioResult
from balanciv.exports.config import (
    STATEMENT_KEY_TO_TYPE,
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

_PASS_FILL = "E6F4EA"
_PASS_TEXT = "137333"
_FAIL_FILL = "FCE8E6"
_FAIL_TEXT = "A50E0E"
_WARN_FILL = "FEF7E0"
_WARN_TEXT = "8A5300"

_INDIAN_MONEY_FORMAT = '#,##,##0;[Red](#,##,##0);"-"'
_INTL_MONEY_FORMAT = '#,##0;[Red](#,##0);"-"'
_PERCENT_FORMAT = "0.0%"
_MULTIPLE_FORMAT = '0.00"x"'

_STATEMENT_TITLES: Mapping[StatementKey, str] = {
    "pnl": "P&L",
    "balance_sheet": "Balance Sheet",
    "cash_flow": "Cash Flow",
}
_CUSTOM_SELECTION_NOTE = (
    "Custom row selection applied — official engine subtotals and totals are "
    "preserved without recalculation."
)


def _money_format(style: NumberFormatStyle) -> str:
    return _INDIAN_MONEY_FORMAT if style == "INDIAN" else _INTL_MONEY_FORMAT


def _quoted_sheet(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _thin_border() -> Border:
    side = Side(style="thin", color=_BORDER_COLOR)
    return Border(bottom=side)


def _add_banner(sheet: Worksheet, title: str, subtitle: str, last_column: int) -> None:
    span = max(2, last_column)
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
    title_cell = sheet.cell(1, 1, title)
    title_cell.fill = PatternFill("solid", fgColor=_HEADER_FILL)
    title_cell.font = Font(name="Calibri", size=14, bold=True, color=_TEXT_WHITE)
    title_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    sheet.row_dimensions[1].height = 28

    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=span)
    subtitle_cell = sheet.cell(2, 1, subtitle)
    subtitle_cell.font = Font(name="Calibri", size=9, italic=True, color=_TEXT_MUTED)
    subtitle_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    sheet.row_dimensions[2].height = 18


def _style_header_row(sheet: Worksheet, row: int, last_column: int) -> None:
    for column in range(1, last_column + 1):
        cell = sheet.cell(row, column)
        cell.fill = PatternFill("solid", fgColor=_SUBHEADER_FILL)
        cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_WHITE)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[row].height = 24


def _fit_columns(sheet: Worksheet, *, minimum: int = 12, maximum: int = 56) -> None:
    for index, column_cells in enumerate(sheet.columns, start=1):
        longest = minimum
        for cell in column_cells:
            value = cell.value
            if value is not None:
                text = str(value)
                if text.startswith("="):
                    longest = max(longest, 16)
                else:
                    longest = max(longest, len(text) + 3)
        sheet.column_dimensions[get_column_letter(index)].width = min(longest, maximum)


def _statements_by_period(
    statements: Sequence[Statement], statement_type: StatementType
) -> dict[str, Statement]:
    return {
        statement.period: statement
        for statement in statements
        if statement.statement_type is statement_type
    }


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
    """Return True only when every present period explicitly equals Decimal(0).

    Missing (None) values are never treated as zero.
    """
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


def _filter_statement_lines(
    *,
    key: StatementKey,
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    config: ExportConfig,
) -> tuple[list[StatementLine], bool]:
    """Filter statement rows without altering any engine subtotal/total."""
    all_lines = _ordered_lines(by_period, periods)
    requested_codes = config.selected_line_items.get(key)
    custom_filtered = False

    if requested_codes:
        allowed = set(requested_codes)
        filtered = [line for line in all_lines if line.code in allowed]
        if len(filtered) < len(all_lines):
            custom_filtered = True
    else:
        filtered = all_lines

    if config.hide_zero_rows:
        non_zero = [
            line for line in filtered if not _is_all_zero(line.code, by_period, periods)
        ]
        if len(non_zero) < len(filtered):
            custom_filtered = True
        filtered = non_zero

    return filtered, custom_filtered


def _find_statement_line_row(
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    config: ExportConfig,
    key: StatementKey,
    target_code: str,
) -> int | None:
    """Return 1-based Excel row number for target_code on its sheet, if rendered."""
    if not config.include_sections.statement_enabled(key):
        return None
    lines, _filtered = _filter_statement_lines(
        key=key, by_period=by_period, periods=periods, config=config
    )
    for row_number, line in enumerate(lines, start=5):
        if line.code == target_code:
            return row_number
    return None


def _write_cover_sheet(
    sheet: Worksheet,
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    included_sheets: Sequence[str],
    filtered_statements: Sequence[str],
    money_fmt: str,
) -> None:
    currency = context.statements[0].currency.value if context.statements else "INR"
    scale = context.statements[0].scale.label if context.statements else "Units"
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    _add_banner(
        sheet,
        f"{context.entity_name} — Executive Export Summary",
        f"Balanciv deterministic financial export · Generated {generated_at}.",
        3,
    )
    passed_checks = sum(1 for chk in context.checks if chk.passed)
    total_checks = len(context.checks)
    overall_status = (
        "PASS"
        if total_checks > 0 and passed_checks == total_checks
        else f"{total_checks - passed_checks} check(s) require review"
    )
    rows: list[tuple[str, str]] = [
        ("Project", context.project_name),
        ("Entity", context.entity_name),
        ("Source file", context.source_filename),
        ("Reporting framework", context.framework.value),
        ("Currency & scale", f"{currency} · {scale}"),
        ("Selected periods", ", ".join(periods)),
        ("Overall audit status", overall_status),
        ("Generated at", generated_at),
        ("Included sheets", ", ".join(included_sheets)),
        (
            "Number format",
            "Indian (##,##,##0)"
            if config.excel_options.number_format == "INDIAN"
            else "International (#,##0)",
        ),
        ("Live Excel formulas", "Enabled" if config.excel_options.include_formulas else "Values"),
        ("Freeze panes", "Enabled" if config.excel_options.freeze_panes else "Disabled"),
        (
            "Print headers & footers",
            "Enabled" if config.excel_options.include_print_headers_footers else "Disabled",
        ),
        ("Hide zero-value rows", "Yes" if config.hide_zero_rows else "No"),
        ("Audit exceptions count", str(len(context.audit_exceptions))),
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
    pnl_title = (
        "Profit & Loss"
        if config.excel_options.professional_sheet_names
        else _STATEMENT_TITLES["pnl"]
    )
    bs_title = _STATEMENT_TITLES["balance_sheet"]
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
    sheet.cell(kpi_start - 1, 2, f"{latest_period} ({currency})")
    sheet.cell(kpi_start - 1, 3, "Source")
    _style_header_row(sheet, kpi_start - 1, 3)
    for offset, (kpi_label, stmt_key, by_period, sheet_title, code) in enumerate(kpi_specs):
        r = kpi_start + offset
        statement = by_period.get(latest_period)
        exact_val: Decimal | None = None
        if statement is not None:
            try:
                fig_val = statement[code].figure.value
                exact_val = None if fig_val is None else fig_val.amount
            except KeyError:
                exact_val = None
        linked_row = _find_statement_line_row(by_period, periods, config, stmt_key, code)
        if (
            config.excel_options.include_formulas
            and linked_row is not None
            and exact_val is not None
        ):
            kpi_val: str | Decimal | None = (
                f"={_quoted_sheet(sheet_title)}!{latest_col_letter}{linked_row}"
            )
            source_note = f"Linked to {sheet_title}"
        else:
            kpi_val = exact_val
            source_note = "Exact engine value" if exact_val is not None else "Not available"
        label_cell = sheet.cell(r, 1, kpi_label)
        value_cell = sheet.cell(r, 2, kpi_val)
        src_cell = sheet.cell(r, 3, source_note)
        label_cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)
        value_cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)
        value_cell.number_format = money_fmt
        value_cell.alignment = Alignment(horizontal="right")
        src_cell.font = Font(name="Calibri", size=9, color=_TEXT_MUTED)
        if r % 2 == 0:
            alt = PatternFill("solid", fgColor=_ROW_ALT_FILL)
            label_cell.fill = alt
            value_cell.fill = alt
            src_cell.fill = alt
        label_cell.border = _thin_border()
        value_cell.border = _thin_border()
        src_cell.border = _thin_border()

    if config.excel_options.freeze_panes:
        sheet.freeze_panes = "A5"
    _fit_columns(sheet, minimum=22, maximum=74)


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
    money_fmt: str,
) -> int:
    selected_periods = set(periods)
    filtered_rows = [row for row in ledger_rows if row.period in selected_periods]
    _add_banner(
        sheet,
        "Audit Trail & Trial Balance",
        "Source ledger provenance filtered to selected reporting periods.",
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
    for row in filtered_rows:
        mapped = effective_mappings.get((row.account_name, row.account_code))
        raw_allocs = mapped.get("allocations") if mapped is not None else None
        alloc_entries: list[tuple[str | None, str, Decimal]] = []
        if isinstance(raw_allocs, list) and len(raw_allocs) > 0:
            for entry in raw_allocs:
                if isinstance(entry, dict):
                    code_val = entry.get("canonical_code")
                    pct_val = str(entry.get("percentage", "100"))
                    alloc_entries.append(
                        (code_val if isinstance(code_val, str) else None, pct_val, Decimal(pct_val))
                    )
        elif mapped is not None:
            canonical_raw = mapped.get("canonical_code")
            canonical_opt: str | None = canonical_raw if isinstance(canonical_raw, str) else None
            pct_str = "100" if canonical_opt else "0"
            alloc_entries.append((canonical_opt, pct_str, Decimal(pct_str)))
        else:
            auto_code, _conf, _nb = map_account_to_line(
                row.account_name, row.account_code, framework=framework
            )
            pct_str = "100" if auto_code else "0"
            alloc_entries.append((auto_code, pct_str, Decimal(pct_str)))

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

        hundred = Decimal("100")
        for canonical, pct_text, pct_dec in alloc_entries:
            debit_val = None if base_debit is None else (base_debit * (pct_dec / hundred))
            credit_val = None if base_credit is None else (base_credit * (pct_dec / hundred))
            sheet.cell(row_number, 1, row.period)
            sheet.cell(row_number, 2, row.account_code)
            sheet.cell(row_number, 3, row.account_name)
            sheet.cell(row_number, 4, canonical or "UNMAPPED")
            sheet.cell(row_number, 5, pct_text)
            sheet.cell(row_number, 6, normal_balance_text)
            d_cell = sheet.cell(row_number, 7, debit_val)
            c_cell = sheet.cell(row_number, 8, credit_val)
            d_cell.number_format = money_fmt
            c_cell.number_format = money_fmt
            d_cell.alignment = Alignment(horizontal="right")
            c_cell.alignment = Alignment(horizontal="right")

            if config.excel_options.include_formulas:
                bal_value: str | Decimal | None = (
                    f'=IF(OR(G{row_number}="",H{row_number}="",F{row_number}=""),NA(),'
                    f'IF(F{row_number}="DEBIT",G{row_number}-H{row_number},H{row_number}-G{row_number}))'
                )
            elif debit_val is None or credit_val is None or not normal_balance_text:
                bal_value = None
            elif normal_balance_text == "DEBIT":
                bal_value = debit_val - credit_val
            else:
                bal_value = credit_val - debit_val
            b_cell = sheet.cell(row_number, 9, bal_value)
            b_cell.number_format = money_fmt
            b_cell.alignment = Alignment(horizontal="right")

            sheet.cell(row_number, 10, row.source_ref.file_name)
            sheet.cell(row_number, 11, row.source_ref.sheet or "")
            sheet.cell(row_number, 12, row.source_ref.row)
            sheet.cell(
                row_number,
                13,
                "; ".join(f"{exc.code}: {exc.message}" for exc in row.exceptions),
            )
            sheet.cell(row_number, 14, confidence_text)
            for col in range(1, len(headers) + 1):
                sheet.cell(row_number, col).border = _thin_border()
            row_number += 1

    last_row = max(4, row_number - 1)
    if config.excel_options.freeze_panes:
        sheet.freeze_panes = "A5"
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)
    return last_row


def _write_statement_sheet(
    sheet: Worksheet,
    *,
    key: StatementKey,
    title: str,
    lines: Sequence[StatementLine],
    by_period: Mapping[str, Statement],
    periods: tuple[str, ...],
    custom_filtered: bool,
    include_formulas: bool,
    audit_trail_last_row: int | None,
    money_fmt: str,
    freeze_panes: bool,
) -> None:
    subtitle = (
        _CUSTOM_SELECTION_NOTE
        if custom_filtered
        else "Exact engine Decimal figures (zero balancing plugs)."
    )
    headers = ("Code", "Statement line", *periods)
    _add_banner(sheet, title, subtitle, len(headers))
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    row_by_code = {line.code: index for index, line in enumerate(lines, start=5)}
    can_link_audit = (
        include_formulas
        and not custom_filtered
        and audit_trail_last_row is not None
        and audit_trail_last_row >= 5
    )

    for row_number, line in enumerate(lines, start=5):
        code_cell = sheet.cell(row_number, 1, line.code)
        label_cell = sheet.cell(row_number, 2, line.label)
        code_cell.font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        label_cell.font = Font(
            name="Calibri", size=10, bold=line.is_subtotal, color=_TEXT_DARK
        )
        if line.is_subtotal:
            subtotal_border = Border(
                top=Side(style="thin", color="525252"),
                bottom=Side(style="double", color="111111"),
            )
            for col in range(1, len(headers) + 1):
                cell_item = sheet.cell(row_number, col)
                cell_item.fill = PatternFill("solid", fgColor=_SUBTOTAL_FILL)
                cell_item.border = subtotal_border
        else:
            for col in range(1, len(headers) + 1):
                cell_item = sheet.cell(row_number, col)
                if row_number % 2 == 0:
                    cell_item.fill = PatternFill("solid", fgColor=_ROW_ALT_FILL)
                cell_item.border = _thin_border()

        for col_idx, period in enumerate(periods, start=3):
            statement = by_period.get(period)
            if statement is None:
                continue
            try:
                period_line = statement[line.code]
            except KeyError:
                continue
            exact_value = (
                None if period_line.figure.value is None else period_line.figure.value.amount
            )
            cell_value: str | Decimal | None = exact_value
            # Only emit live formulas when no row filter was applied so engine totals never drift.
            if include_formulas and not custom_filtered and exact_value is not None:
                col_letter = get_column_letter(col_idx)
                if period_line.input_codes == (line.code,) and can_link_audit:
                    tb = _quoted_sheet("Audit Trail")
                    p_range = f"{tb}!$A$5:$A${audit_trail_last_row}"
                    m_range = f"{tb}!$D$5:$D${audit_trail_last_row}"
                    b_range = f"{tb}!$I$5:$I${audit_trail_last_row}"
                    cell_value = (
                        f"=IF(COUNTIFS({p_range},{col_letter}$4,"
                        f"{m_range},$A{row_number})=0,NA(),"
                        f"SUMIFS({b_range},{p_range},{col_letter}$4,"
                        f"{m_range},$A{row_number}))"
                    )
                elif (
                    period_line.is_subtotal
                    and key == "pnl"
                    and line.code == "GROSS_PROFIT"
                    and "REVENUE" in row_by_code
                    and "COST_OF_GOODS_SOLD" in row_by_code
                ):
                    rev = f"${col_letter}${row_by_code['REVENUE']}"
                    cogs = f"${col_letter}${row_by_code['COST_OF_GOODS_SOLD']}"
                    cell_value = f"=IF(COUNT({rev},{cogs})=2,{rev}-{cogs},NA())"
                elif (
                    period_line.is_subtotal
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
                    joined = ",".join(refs)
                    expr = "+".join(refs)
                    cell_value = f"=IF(COUNT({joined})={len(refs)},{expr},NA())"

            cell = sheet.cell(row_number, col_idx, cell_value)
            cell.number_format = money_fmt
            cell.alignment = Alignment(horizontal="right")
            if line.is_subtotal:
                cell.font = Font(name="Calibri", size=10, bold=True, color=_TEXT_DARK)

    if freeze_panes:
        sheet.freeze_panes = "C5"
    last_row = max(4, len(lines) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)


def _write_ratios_sheet(
    sheet: Worksheet,
    ratios: Sequence[RatioResult],
    *,
    periods: tuple[str, ...],
    selected_ratios: Sequence[str],
    freeze_panes: bool,
) -> int:
    selected_period_set = set(periods)
    period_ratios = [ratio for ratio in ratios if ratio.period in selected_period_set]
    if selected_ratios:
        allowed = set(selected_ratios)
        period_ratios = [ratio for ratio in period_ratios if ratio.code in allowed]

    headers = ("Code", "Category", "Ratio", "Unit", "Formula", *periods)
    _add_banner(
        sheet,
        "Financial Ratios",
        "Exact deterministic engine ratios for selected periods and keys.",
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

    for row_number, code in enumerate(codes, start=5):
        first = next(item for item in period_ratios if item.code == code)
        sheet.cell(row_number, 1, code).font = Font(name="Consolas", size=9, color=_TEXT_MUTED)
        sheet.cell(row_number, 2, first.category.value)
        sheet.cell(row_number, 3, first.name).font = Font(name="Calibri", size=10, bold=True)
        sheet.cell(row_number, 4, first.unit)
        sheet.cell(row_number, 5, first.formula)
        for col_idx, period in enumerate(periods, start=6):
            ratio = by_key.get((code, period))
            cell = sheet.cell(
                row_number,
                col_idx,
                None if ratio is None else ratio.value,
            )
            if ratio is not None:
                cell.number_format = _PERCENT_FORMAT if ratio.unit == "%" else _MULTIPLE_FORMAT
            cell.alignment = Alignment(horizontal="right")
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "F5"
    last_row = max(4, len(codes) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)
    return len(codes)


def _write_checks_sheet(
    sheet: Worksheet,
    context: ExportContext,
    *,
    money_fmt: str,
    freeze_panes: bool,
) -> None:
    headers = ("Status", "Check code", "Message", "Difference", "Source references")
    _add_banner(
        sheet,
        "Sanity Checks",
        "Automated model integrity checks (balance sheet tally, cash tie-out, TB balance).",
        len(headers),
    )
    for column, label in enumerate(headers, start=1):
        sheet.cell(4, column, label)
    _style_header_row(sheet, 4, len(headers))

    for row_number, check in enumerate(context.checks, start=5):
        status = "PASS" if check.passed else "FAIL"
        status_cell = sheet.cell(row_number, 1, status)
        status_cell.fill = PatternFill("solid", fgColor=_PASS_FILL if check.passed else _FAIL_FILL)
        status_cell.font = Font(bold=True, color=_PASS_TEXT if check.passed else _FAIL_TEXT)
        status_cell.alignment = Alignment(horizontal="center")
        sheet.cell(row_number, 2, check.code).font = Font(name="Consolas", size=9)
        sheet.cell(row_number, 3, check.message)
        diff = None if check.difference is None else check.difference.amount
        diff_cell = sheet.cell(row_number, 4, diff)
        diff_cell.number_format = money_fmt
        diff_cell.alignment = Alignment(horizontal="right")
        sheet.cell(row_number, 5, "; ".join(source.location for source in check.source_refs))
        for col in range(1, len(headers) + 1):
            sheet.cell(row_number, col).border = _thin_border()

    if freeze_panes:
        sheet.freeze_panes = "A5"
    last_row = max(4, len(context.checks) + 4)
    sheet.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{last_row}"
    _fit_columns(sheet)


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
        sev_cell = sheet.cell(row_number, 1, exc.severity.value)
        is_warn = exc.severity.value in {"INFO", "WARNING"}
        sev_cell.fill = PatternFill("solid", fgColor=_WARN_FILL if is_warn else _FAIL_FILL)
        sev_cell.font = Font(bold=True, color=_WARN_TEXT if is_warn else _FAIL_TEXT)
        sev_cell.alignment = Alignment(horizontal="center")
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


def build_custom_excel_bytes(context: ExportContext, config: ExportConfig) -> bytes:
    """Build a customized .xlsx workbook strictly honoring ExportConfig."""
    periods = validate_periods(context, config)
    sections = config.include_sections
    if not sections.any_enabled() and not config.excel_options.include_cover_sheet:
        raise ValueError("Select at least one section or enable the cover sheet to export.")

    money_fmt = _money_format(config.excel_options.number_format)
    workbook = Workbook()
    default_sheet = workbook.active
    if default_sheet is not None:
        workbook.remove(default_sheet)

    included_sheets: list[str] = []
    filtered_statements: list[str] = []
    cover_sheet = (
        workbook.create_sheet("Executive Summary")
        if config.excel_options.include_cover_sheet
        else None
    )
    if cover_sheet is not None:
        included_sheets.append("Executive Summary")

    audit_trail_last_row: int | None = None
    audit_sheet: Worksheet | None = None
    if sections.audit_trail:
        audit_sheet = workbook.create_sheet("Audit Trail")
        included_sheets.append("Audit Trail")
        audit_trail_last_row = _write_audit_trail_sheet(
            audit_sheet,
            context.ledger_rows,
            mappings=context.mappings,
            periods=periods,
            config=config,
            money_fmt=money_fmt,
        )

    for key in ("pnl", "balance_sheet", "cash_flow"):
        typed_key: StatementKey = key
        if not sections.statement_enabled(typed_key):
            continue
        title = (
            "Profit & Loss"
            if typed_key == "pnl" and config.excel_options.professional_sheet_names
            else _STATEMENT_TITLES[typed_key]
        )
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
        _write_statement_sheet(
            statement_sheet,
            key=typed_key,
            title=title,
            lines=lines,
            by_period=by_period,
            periods=periods,
            custom_filtered=custom_filtered,
            include_formulas=config.excel_options.include_formulas,
            audit_trail_last_row=audit_trail_last_row,
            money_fmt=money_fmt,
            freeze_panes=config.excel_options.freeze_panes,
        )

    if sections.ratios:
        ratios_title = (
            "Financial Ratios"
            if config.excel_options.professional_sheet_names
            else "Ratios"
        )
        ratios_sheet = workbook.create_sheet(ratios_title)
        included_sheets.append(ratios_title)
        _write_ratios_sheet(
            ratios_sheet,
            context.ratios,
            periods=periods,
            selected_ratios=config.selected_ratios,
            freeze_panes=config.excel_options.freeze_panes,
        )

    if sections.sanity_checks:
        checks_sheet = workbook.create_sheet("Sanity Checks")
        included_sheets.append("Sanity Checks")
        _write_checks_sheet(
            checks_sheet,
            context,
            money_fmt=money_fmt,
            freeze_panes=config.excel_options.freeze_panes,
        )

    if sections.exceptions and not config.excel_options.professional_sheet_names:
        exceptions_sheet = workbook.create_sheet("Audit Exceptions")
        included_sheets.append("Audit Exceptions")
        _write_exceptions_sheet(
            exceptions_sheet,
            context,
            freeze_panes=config.excel_options.freeze_panes,
        )

    if sections.ledger_mapping and not config.excel_options.professional_sheet_names:
        mapping_sheet = workbook.create_sheet("Ledger Mapping")
        included_sheets.append("Ledger Mapping")
        _write_mapping_sheet(
            mapping_sheet,
            context,
            freeze_panes=config.excel_options.freeze_panes,
        )

    if cover_sheet is not None:
        _write_cover_sheet(
            cover_sheet,
            context,
            config,
            periods,
            included_sheets,
            filtered_statements,
            money_fmt,
        )

    # Place Audit Trail after core financial sheets for executive readability.
    if audit_sheet is not None:
        current_index = workbook.sheetnames.index(audit_sheet.title)
        target_offset = len(workbook.sheetnames) - 1 - current_index
        if target_offset > 0:
            workbook.move_sheet(audit_sheet, offset=target_offset)

    # Apply institutional print headers/footers, landscape fit-to-width, and subtle tab accents.
    _tab_colors = {
        "Executive Summary": "171717",
        "P&L": "262626",
        "Profit & Loss": "262626",
        "Balance Sheet": "404040",
        "Cash Flow": "525252",
        "Ratios": "666666",
        "Financial Ratios": "666666",
        "Sanity Checks": "3F3F3F",
        "Audit Exceptions": "4A4A4A",
        "Ledger Mapping": "2E2E2E",
        "Audit Trail": "1F1F1F",
    }
    period_label = ", ".join(periods)
    for sheet in workbook.worksheets:
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.tabColor = _tab_colors.get(sheet.title, "262626")
        if sheet.sheet_properties.pageSetUpPr is None:
            sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        else:
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        if config.excel_options.include_print_headers_footers:
            if sheet.oddHeader is not None:
                sheet.oddHeader.left.text = context.entity_name
                sheet.oddHeader.center.text = sheet.title
                sheet.oddHeader.right.text = f"{context.framework.value} · {period_label}"
            if sheet.oddFooter is not None:
                sheet.oddFooter.left.text = "Confidential · Generated by Balanciv"
                sheet.oddFooter.center.text = "Page &P of &N"
                sheet.oddFooter.right.text = "&D"
            sheet.print_title_rows = "1:4"

    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()
