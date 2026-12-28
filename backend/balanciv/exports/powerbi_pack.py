"""Power BI star-schema ZIP pack exporter using stdlib csv/json/zipfile only."""

from __future__ import annotations

import csv
import json
import tempfile
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from balanciv.engine.ingest.common import parse_period_label
from balanciv.engine.mapping import AccountingFrameworkMaps, map_account_to_line
from balanciv.engine.model import Statement, StatementType
from balanciv.engine.money import Scale
from balanciv.exports.config import (
    STATEMENT_KEY_TO_TYPE,
    STATEMENT_TYPE_TO_KEY,
    ExportConfig,
    ExportContext,
    StatementKey,
    validate_periods,
)
from balanciv.exports.powerbi_pro import (
    STATEMENT_LAYOUT_BY_KEY,
    build_powerbi_pro_bundle,
    build_unified_dax_measures_text,
    resolve_calendar_bounds,
    write_apply_in_tmdl_view_script,
)

_RATIO_QUANT = Decimal("0.000001")
_BS_PROFIT_CODES = frozenset({"PROFIT_AFTER_TAX", "NET_PROFIT"})

_TABLE_COLUMN_TYPES: Mapping[str, tuple[tuple[str, str], ...]] = {
    "fact_statements": (
        ("period", "type text"),
        ("statement_type", "type text"),
        ("section", "type text"),
        ("canonical_code", "type text"),
        ("label", "type text"),
        ("is_subtotal", "type logical"),
        ("amount", "Currency.Type"),
        ("currency", "type text"),
        ("scale", "type text"),
    ),
    "fact_pnl": (
        ("period", "type text"),
        ("period_end_date", "type date"),
        ("section", "type text"),
        ("canonical_code", "type text"),
        ("label", "type text"),
        ("is_subtotal", "type logical"),
        ("amount", "Currency.Type"),
        ("currency", "type text"),
        ("scale", "type text"),
    ),
    "fact_balance_sheet": (
        ("period", "type text"),
        ("period_end_date", "type date"),
        ("section", "type text"),
        ("canonical_code", "type text"),
        ("label", "type text"),
        ("is_subtotal", "type logical"),
        ("amount", "Currency.Type"),
        ("currency", "type text"),
        ("scale", "type text"),
    ),
    "fact_cash_flow": (
        ("period", "type text"),
        ("period_end_date", "type date"),
        ("section", "type text"),
        ("canonical_code", "type text"),
        ("label", "type text"),
        ("is_subtotal", "type logical"),
        ("amount", "Currency.Type"),
        ("currency", "type text"),
        ("scale", "type text"),
    ),
    "fact_checks": (
        ("check_code", "type text"),
        ("status", "type text"),
        ("message", "type text"),
        ("difference", "Currency.Type"),
        ("currency", "type text"),
    ),
    "fact_ratios": (
        ("period", "type text"),
        ("ratio_code", "type text"),
        ("ratio_name", "type text"),
        ("category", "type text"),
        ("value", "type number"),
        ("unit", "type text"),
        ("formula", "type text"),
        ("numerator_amount", "Currency.Type"),
        ("denominator_amount", "Currency.Type"),
        ("denominator_basis", "type text"),
        ("period_end_date", "type date"),
        ("currency", "type text"),
        ("scale", "type text"),
    ),
    "dim_accounts": (
        ("account_code", "type text"),
        ("ledger_name", "type text"),
        ("normal_balance", "type text"),
    ),
    "dim_statement_lines": (
        ("line_code", "type text"),
        ("label", "type text"),
        ("statement_type", "type text"),
        ("section", "type text"),
        ("display_order", "Int64.Type"),
        ("sign_multiplier", "Int64.Type"),
        ("is_subtotal", "type logical"),
        ("normal_balance", "type text"),
    ),
    "dim_periods": (
        ("period", "type text"),
        ("period_order", "Int64.Type"),
        ("period_start_date", "type date"),
        ("period_end_date", "type date"),
    ),
    "fact_audit_trail": (
        ("source_filename", "type text"),
        ("source_sheet", "type text"),
        ("source_row", "Int64.Type"),
        ("period", "type text"),
        ("period_end_date", "type date"),
        ("account_code", "type text"),
        ("ledger_name", "type text"),
        ("mapped_key", "type text"),
        ("allocation_pct", "type number"),
        ("normal_balance", "type text"),
        ("debit_amount", "Currency.Type"),
        ("credit_amount", "Currency.Type"),
        ("currency", "type text"),
        ("scale", "type text"),
        ("exceptions", "type text"),
    ),
}


def _derive_period_dates(period: str, fy_start_month: int) -> tuple[str, str]:
    """Derive deterministic ISO start/end dates from any supported period label."""
    parsed = parse_period_label(period, fy_start_month=fy_start_month)
    if parsed is None:
        return "", ""
    return parsed[0], parsed[1]


def _denominator_basis(denominator_ref: str) -> str:
    lowered = denominator_ref.casefold()
    if lowered.startswith("average "):
        return "AVERAGE"
    if "opening balance unavailable" in lowered:
        return "CLOSING_FALLBACK"
    return ""


def _pbi_line_metadata(
    statement_type: StatementType,
    code: str,
    framework: Any,
    fallback_label: str,
) -> tuple[str, str, str, int, int, bool]:
    """Return canonical (code, label, section, display_order, sign_multiplier, is_subtotal).

    Backed by STATEMENT_LAYOUT_BY_KEY so dim_statement_layout.tmdl, dim_statement_lines.csv,
    and fact CSVs share ONE single source of truth with zero drift.
    """
    export_code = (
        "CURRENT_PERIOD_PROFIT"
        if statement_type is StatementType.BALANCE_SHEET and code in _BS_PROFIT_CODES
        else code
    )
    layout = STATEMENT_LAYOUT_BY_KEY.get(export_code)
    if layout is not None:
        return (
            layout.line_key,
            layout.display_label,
            layout.section,
            layout.display_order,
            layout.sign_multiplier,
            layout.is_subtotal,
        )
    section = AccountingFrameworkMaps.section_for_code(code, framework)
    return export_code, fallback_label, section, 999, 1, False


def _strip_decimal_zeros(text: str) -> str:
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _format_decimal(value: Decimal | None) -> str:
    return "" if value is None else _strip_decimal_zeros(format(value, "f"))


def _format_ratio_value(value: Decimal | None) -> str:
    if value is None:
        return ""
    quantized = value.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
    return _strip_decimal_zeros(format(quantized, "f"))


def _csv_bytes(headers: tuple[str, ...], rows: list[tuple[object, ...]]) -> bytes:
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def _is_all_zero_in_periods(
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


def _selected_statement_rows(
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
) -> tuple[list[tuple[object, ...]], list[str]]:
    selected_periods = set(periods)
    rows: list[tuple[object, ...]] = []
    filtered_statements: list[str] = []

    for key in ("pnl", "balance_sheet", "cash_flow"):
        typed_key: StatementKey = key
        if not config.include_sections.statement_enabled(typed_key):
            continue
        statement_type: StatementType = STATEMENT_KEY_TO_TYPE[typed_key]
        by_period = {
            statement.period: statement
            for statement in context.statements
            if statement.statement_type is statement_type and statement.period in selected_periods
        }
        all_codes = list(
            dict.fromkeys(
                line.code
                for period in periods
                if period in by_period
                for line in by_period[period].lines
            )
        )
        requested_codes = config.selected_line_items.get(typed_key)
        allowed_codes = set(requested_codes) if requested_codes else set(all_codes)
        kept_codes = [code for code in all_codes if code in allowed_codes]
        if config.hide_zero_rows:
            kept_codes = [
                code
                for code in kept_codes
                if not _is_all_zero_in_periods(code, by_period, periods)
            ]
        custom_note = ""
        if len(kept_codes) < len(all_codes):
            filtered_statements.append(typed_key)
            custom_note = (
                "Custom row selection applied; official engine subtotals preserved."
            )
        kept_set = set(kept_codes)

        for period in periods:
            statement = by_period.get(period)
            if statement is None:
                continue
            for line in statement.lines:
                if line.code not in kept_set:
                    continue
                section = AccountingFrameworkMaps.section_for_code(
                    line.code, statement.framework
                )
                amount = None if line.figure.value is None else line.figure.value.amount
                rows.append(
                    (
                        statement.period,
                        statement.statement_type.value,
                        section,
                        line.code,
                        line.label,
                        "true" if line.is_subtotal else "false",
                        _format_decimal(amount),
                        statement.currency.value,
                        statement.scale.value,
                        "; ".join(ref.location for ref in line.figure.source_refs),
                        custom_note,
                    )
                )
    return rows, filtered_statements


def _selected_ratio_rows(
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
) -> list[tuple[object, ...]]:
    if not config.include_sections.ratios:
        return []
    selected_periods = set(periods)
    allowed_ratios = set(config.selected_ratios) if config.selected_ratios else None
    fy_month = config.powerbi_options.fy_start_month
    period_end_by_label = {p: _derive_period_dates(p, fy_month)[1] for p in periods}
    rows: list[tuple[object, ...]] = []
    for ratio in context.ratios:
        if ratio.period not in selected_periods:
            continue
        if allowed_ratios is not None and ratio.code not in allowed_ratios:
            continue
        num = None if ratio.numerator is None else ratio.numerator.amount
        den = None if ratio.denominator is None else ratio.denominator.amount
        currency = ratio.numerator.currency.value if ratio.numerator else (
            ratio.denominator.currency.value if ratio.denominator else ""
        )
        scale = ratio.numerator.scale.value if ratio.numerator else (
            ratio.denominator.scale.value if ratio.denominator else ""
        )
        rows.append(
            (
                ratio.period,
                ratio.code,
                ratio.name,
                ratio.category.value,
                _format_ratio_value(ratio.value),
                ratio.unit,
                ratio.formula,
                _format_decimal(num),
                _format_decimal(den),
                _denominator_basis(ratio.denominator_ref),
                period_end_by_label.get(ratio.period, ""),
                currency,
                scale,
            )
        )
    return rows


def _dim_statement_line_rows(
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
) -> list[tuple[object, ...]]:
    selected_periods = set(periods)
    seen: set[str] = set()
    rows: list[tuple[object, ...]] = []
    normal_by_code: dict[str, str] = {}
    for mapping in context.mappings:
        code = mapping.get("canonical_code")
        balance = mapping.get("normal_balance")
        if isinstance(code, str) and isinstance(balance, str) and code not in normal_by_code:
            normal_by_code[code] = balance
    for statement in context.statements:
        if statement.period not in selected_periods:
            continue
        key = STATEMENT_TYPE_TO_KEY[statement.statement_type]
        if not config.include_sections.statement_enabled(key):
            continue
        requested = config.selected_line_items.get(key)
        allowed = set(requested) if requested else None
        for line in statement.lines:
            if allowed is not None and line.code not in allowed:
                continue
            raw_label = AccountingFrameworkMaps.get_label(statement.framework, line.code)
            export_code, label, section, display_order, sign_mult, is_sub = _pbi_line_metadata(
                statement.statement_type, line.code, statement.framework, raw_label
            )
            if export_code in seen:
                continue
            seen.add(export_code)
            normal_balance = normal_by_code.get(line.code, "")
            rows.append(
                (
                    export_code,
                    label,
                    statement.statement_type.value,
                    section,
                    display_order,
                    sign_mult,
                    "true" if is_sub else "false",
                    normal_balance,
                )
            )
    rows.sort(key=lambda r: (int(str(r[4])), str(r[0])))
    return rows


def _dim_account_ledger_rows(
    context: ExportContext,
    periods: tuple[str, ...],
) -> list[tuple[object, ...]]:
    """Build dim_accounts.csv strictly unique on account_code (split-safe for 1:* joins)."""
    selected_periods = set(periods)
    effective_mappings: dict[tuple[str, str], dict[str, Any]] = {}
    for mapping in context.mappings:
        name = mapping.get("source_account_name")
        code = mapping.get("source_account_code")
        if isinstance(name, str) and isinstance(code, str):
            effective_mappings[(name, code)] = mapping

    seen_codes: set[str] = set()
    rows: list[tuple[object, ...]] = []
    for ledger in context.ledger_rows:
        if ledger.period not in selected_periods:
            continue
        if ledger.account_code in seen_codes:
            continue
        seen_codes.add(ledger.account_code)
        mapped = effective_mappings.get((ledger.account_name, ledger.account_code))
        if mapped is not None:
            nb_raw = mapped.get("normal_balance")
            normal_balance = nb_raw if isinstance(nb_raw, str) else ""
        else:
            _c, _conf, nb = map_account_to_line(
                ledger.account_name, ledger.account_code, framework=context.framework
            )
            normal_balance = nb.value if nb is not None else ""
        rows.append(
            (
                ledger.account_code,
                ledger.account_name,
                normal_balance,
            )
        )
    return rows


def _audit_trail_rows(
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
) -> list[tuple[object, ...]]:
    selected_periods = set(periods)
    fy_month = config.powerbi_options.fy_start_month
    period_end_by_label = {p: _derive_period_dates(p, fy_month)[1] for p in periods}
    effective_mappings: dict[tuple[str, str], dict[str, Any]] = {}
    for mapping in context.mappings:
        name = mapping.get("source_account_name")
        code = mapping.get("source_account_code")
        if isinstance(name, str) and isinstance(code, str):
            effective_mappings[(name, code)] = mapping
    rows: list[tuple[object, ...]] = []
    for ledger in context.ledger_rows:
        if ledger.period not in selected_periods:
            continue
        mapped = effective_mappings.get((ledger.account_name, ledger.account_code))
        raw_allocs = mapped.get("allocations") if mapped is not None else None
        alloc_entries: list[tuple[str | None, str, Decimal]] = []
        if isinstance(raw_allocs, list) and len(raw_allocs) > 0:
            for entry in raw_allocs:
                if isinstance(entry, dict):
                    code_val = entry.get("canonical_code")
                    pct_text = str(entry.get("percentage", "100"))
                    alloc_entries.append(
                        (
                            code_val if isinstance(code_val, str) else None,
                            pct_text,
                            Decimal(pct_text),
                        )
                    )
        elif mapped is not None:
            canonical_raw = mapped.get("canonical_code")
            canonical_opt: str | None = canonical_raw if isinstance(canonical_raw, str) else None
            pct_str = "100" if canonical_opt else "0"
            alloc_entries.append((canonical_opt, pct_str, Decimal(pct_str)))
        else:
            auto_code, _confidence, _nb = map_account_to_line(
                ledger.account_name, ledger.account_code, framework=context.framework
            )
            pct_str = "100" if auto_code else "0"
            alloc_entries.append((auto_code, pct_str, Decimal(pct_str)))
        if mapped is not None:
            nb_raw = mapped.get("normal_balance")
            normal_balance_text = nb_raw if isinstance(nb_raw, str) else ""
        else:
            _c, _confidence, normal_balance = map_account_to_line(
                ledger.account_name, ledger.account_code, framework=context.framework
            )
            normal_balance_text = normal_balance.value if normal_balance is not None else ""
        base_debit = None if ledger.debit.value is None else ledger.debit.value.amount
        base_credit = None if ledger.credit.value is None else ledger.credit.value.amount
        currency = ledger.debit.value.currency.value if ledger.debit.value else (
            ledger.credit.value.currency.value if ledger.credit.value else ""
        )
        scale = ledger.debit.value.scale.value if ledger.debit.value else (
            ledger.credit.value.scale.value if ledger.credit.value else ""
        )
        hundred = Decimal("100")
        for canonical, pct_text, pct_dec in alloc_entries:
            debit_val = None if base_debit is None else (base_debit * (pct_dec / hundred))
            credit_val = None if base_credit is None else (base_credit * (pct_dec / hundred))
            rows.append(
                (
                    ledger.source_ref.file_name,
                    ledger.source_ref.sheet or "",
                    "" if ledger.source_ref.row is None else ledger.source_ref.row,
                    ledger.period,
                    period_end_by_label.get(ledger.period, ""),
                    ledger.account_code,
                    ledger.account_name,
                    canonical or "UNMAPPED",
                    pct_text,
                    normal_balance_text,
                    _format_decimal(debit_val),
                    _format_decimal(credit_val),
                    currency,
                    scale,
                    "; ".join(f"{exc.code}: {exc.message}" for exc in ledger.exceptions),
                )
            )
    return rows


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


def _build_dax_guide(context: ExportContext, periods: tuple[str, ...]) -> str:
    currency = context.statements[0].currency.value if context.statements else "INR"
    source_scale = _resolve_source_scale(context)
    return f"""Balanciv Power BI DAX Measures Guide
====================================
Entity: {context.entity_name}
Project: {context.project_name}
Framework: {context.framework.value}
Scale: {currency} {source_scale.label}
Periods: {", ".join(periods)}

Recommended Star-Schema Relationships
-------------------------------------
- dim_accounts[canonical_code] (1) -> (*) fact_statements[canonical_code]
- dim_periods[period]          (1) -> (*) fact_statements[period]
- dim_periods[period]          (1) -> (*) fact_ratios[period]
- dim_periods[period]          (1) -> (*) fact_audit_trail[period]
- dim_accounts[canonical_code] (1) -> (*) fact_audit_trail[mapped_key]

Core Statement Measures
-----------------------
Revenue =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "REVENUE"
    )

Cost of Goods Sold =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "COST_OF_GOODS_SOLD"
    )

Gross Profit =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "GROSS_PROFIT"
    )

// Guard: returns BLANK() for service/telecom entities where COGS is unmapped or zero
// (prevents a misleading 100% Gross Margin card).
Gross Margin % =
    IF(
        ISBLANK([Cost of Goods Sold]) || [Cost of Goods Sold] = 0,
        BLANK(),
        DIVIDE([Gross Profit], [Revenue])
    )

Total Debt =
    CALCULATE(
        SUM(fact_balance_sheet[amount]),
        fact_balance_sheet[canonical_code] IN {{
            "BORROWINGS",
            "CURRENT_BORROWINGS",
            "NON_CURRENT_LEASE_LIABILITIES",
            "CURRENT_LEASE_LIABILITIES"
        }}
    )

Free Cash Flow =
    VAR LatestPeriodOrder = MAX(dim_periods[period_order])
    VAR CFO =
        CALCULATE(
            SUM(fact_cash_flow[amount]),
            fact_cash_flow[canonical_code] = "CASH_FROM_OPERATIONS",
            dim_periods[period_order] = LatestPeriodOrder
        )
    VAR CapExOutflow =
        CALCULATE(
            SUM(fact_cash_flow[amount]),
            fact_cash_flow[canonical_code] IN {{"CF_CAPEX_PPE", "CF_CAPEX_INTANGIBLES"}},
            dim_periods[period_order] = LatestPeriodOrder
        )
    VAR CapEx = -COALESCE(CapExOutflow, 0)
    RETURN
        IF(ISBLANK(CFO), BLANK(), CFO - CapEx)

EBITDA =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] IN {{
            "PROFIT_BEFORE_TAX",
            "INTEREST_EXPENSE",
            "DEPRECIATION_AMORTIZATION"
        }}
    )

EBITDA Margin % =
    DIVIDE([EBITDA], [Revenue])

Net Profit =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "NET_PROFIT"
    )

Net Profit Margin % =
    DIVIDE([Net Profit], [Revenue])

Total Assets =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "TOTAL_ASSETS"
    )

Current Assets =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "CURRENT_ASSETS"
    )

Current Liabilities =
    CALCULATE(
        SUM(fact_statements[amount]),
        fact_statements[canonical_code] = "CURRENT_LIABILITIES"
    )

Current Ratio =
    DIVIDE([Current Assets], [Current Liabilities])

ROE (Engine Verified) =
    CALCULATE(
        MAX(fact_ratios[value]),
        fact_ratios[ratio_code] = "ROE"
    )

ROA (Engine Verified) =
    CALCULATE(
        MAX(fact_ratios[value]),
        fact_ratios[ratio_code] = "ROA"
    )

Note: Ensure numeric columns (amount, value, debit_amount, credit_amount) are typed as
Decimal Number (Fixed Decimal) in Power Query to preserve exact arithmetic.
"""


def _single_statement_rows(
    context: ExportContext,
    config: ExportConfig,
    periods: tuple[str, ...],
    key: StatementKey,
) -> list[tuple[object, ...]]:
    selected_periods = set(periods)
    statement_type = STATEMENT_KEY_TO_TYPE[key]
    by_period = {
        statement.period: statement
        for statement in context.statements
        if statement.statement_type is statement_type and statement.period in selected_periods
    }
    all_codes = list(
        dict.fromkeys(
            line.code
            for period in periods
            if period in by_period
            for line in by_period[period].lines
        )
    )
    requested_codes = config.selected_line_items.get(key)
    allowed_codes = set(requested_codes) if requested_codes else set(all_codes)
    kept_codes = [code for code in all_codes if code in allowed_codes]
    if config.hide_zero_rows:
        kept_codes = [
            code
            for code in kept_codes
            if not _is_all_zero_in_periods(code, by_period, periods)
        ]
    kept_set = set(kept_codes)
    fy_month = config.powerbi_options.fy_start_month
    period_end_by_label = {p: _derive_period_dates(p, fy_month)[1] for p in periods}
    rows: list[tuple[object, ...]] = []
    for period in periods:
        statement = by_period.get(period)
        if statement is None:
            continue
        for line in statement.lines:
            if line.code not in kept_set:
                continue
            export_code, label, section, _order, _sign, is_sub = _pbi_line_metadata(
                statement.statement_type, line.code, statement.framework, line.label
            )
            amount = None if line.figure.value is None else line.figure.value.amount
            rows.append(
                (
                    statement.period,
                    period_end_by_label.get(statement.period, ""),
                    section,
                    export_code,
                    label,
                    "true" if is_sub else "false",
                    _format_decimal(amount),
                    statement.currency.value,
                    statement.scale.value,
                )
            )
    return rows


def _build_dax_measures(context: ExportContext) -> str:
    currency = context.statements[0].currency.value if context.statements else None
    return build_unified_dax_measures_text(
        context.entity_name,
        context.framework.value,
        currency=currency,
    )


def _build_single_table_pq(name: str) -> str:
    col_types = _TABLE_COLUMN_TYPES.get(name, ())
    lines = [
        f"// Standalone Power Query (M) script for {name}.csv",
        "// Update FolderPath to your extracted ZIP directory.",
        "let",
        '    FolderPath = "C:\\path\\to\\extracted\\powerbi",',
        f'    Source = Csv.Document(File.Contents(FolderPath & "\\{name}.csv"), '
        '[Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
        "    Headers = Table.PromoteHeaders(Source, [PromoteAllScalars=false]),",
    ]
    if col_types:
        type_pairs = ", ".join(f'{{"{col}", {m_type}}}' for col, m_type in col_types)
        lines.append(
            f'    Typed = Table.TransformColumnTypes(Headers, {{{type_pairs}}}, "en-US")'
        )
        lines.extend(("in", "    Typed"))
    else:
        lines.extend(("in", "    Headers"))
    return "\n".join(lines) + "\n"


def _build_power_query_script(tables: list[str]) -> str:
    if not tables:
        return (
            "// No CSV tables selected in this export.\n"
            "let\n"
            "    Tables = []\n"
            "in\n"
            "    Tables\n"
        )
    step_blocks: list[str] = []
    record_fields: list[str] = []
    for name in tables:
        col_types = _TABLE_COLUMN_TYPES.get(name, ())
        source_var = f"{name}_Source"
        headers_var = f"{name}_Headers"
        final_var = f"{name}_Typed" if col_types else headers_var
        block = [
            f"    // Query: {name}",
            f'    {source_var} = Csv.Document(File.Contents(FolderPath & "\\{name}.csv"), '
            '[Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
            f"    {headers_var} = Table.PromoteHeaders({source_var}, [PromoteAllScalars=false]),",
        ]
        if col_types:
            type_pairs = ", ".join(f'{{"{col}", {m_type}}}' for col, m_type in col_types)
            block.append(
                f'    {final_var} = Table.TransformColumnTypes({headers_var}, '
                f'{{{type_pairs}}}, "en-US"),'
            )
        step_blocks.append("\n".join(block))
        record_fields.append(f"        {name} = {final_var}")

    steps_sql = "\n\n".join(step_blocks)
    fields_sql = ",\n".join(record_fields)
    return (
        "// Balanciv Power Query (M) Script — returns a record of typed tables.\n"
        "// Update FolderPath to your extracted ZIP directory, or use the standalone\n"
        "// per-table scripts in pq_queries/ for individual Power BI Desktop queries.\n"
        "let\n"
        '    FolderPath = "C:\\path\\to\\extracted\\powerbi",\n\n'
        f"{steps_sql}\n\n"
        "    Result = [\n"
        f"{fields_sql}\n"
        "    ]\n"
        "in\n"
        "    Result\n"
    )


def _build_readme(
    context: ExportContext,
    tables: list[str],
    *,
    include_tmdl: bool = False,
    include_report: bool = False,
    fy_start_month: int = 4,
) -> str:
    listed = "\n".join(f"  - {name}.csv" for name in tables)
    fy_desc = (
        "January–December (Calendar Year)"
        if fy_start_month == 1
        else f"Month {fy_start_month} start"
    )
    report_step = (
        "\nQuick Start — Pre-Built Executive Dashboard (PBIP + PBIR):\n"
        "1. Extract this ZIP to a short local path (e.g., C:\\Balanciv\\Report).\n"
        "2. Open pbip\\Balanciv.pbip in Power BI Desktop.\n"
        "3. Open Transform Data -> Edit Parameters, set FolderPath to your extracted\n"
        "   folder path, click OK, and click Refresh to populate all 3 report pages.\n"
        if include_report
        else ""
    )
    tmdl_step = (
        "6. (Power BI Studio Pro — One-Click TMDL View)\n"
        "   a) Open TMDL View in Power BI Desktop (built in on current releases).\n"
        "   b) Paste semantic_model/apply_in_tmdl_view.tmdl (already wrapped in\n"
        "      createOrReplace) directly into TMDL View and click Apply.\n"
        "      (For PBIP projects, copy the pure files in semantic_model/definition/tables/\n"
        "       directly into <Model>.SemanticModel/definition/tables/ without createOrReplace.)\n"
        "   c) Click Refresh to calculate dim_calendar, dim_statement_layout, and _measures.\n"
        if include_tmdl
        else ""
    )
    currency = context.statements[0].currency.value if context.statements else "INR"
    source_scale = _resolve_source_scale(context)
    return (
        f"Balanciv Power BI Star-Schema Pack\n"
        f"==================================\n"
        f"Entity: {context.entity_name}\n"
        f"Project: {context.project_name}\n"
        f"Framework: {context.framework.value}\n"
        f"Scale: {currency} {source_scale.label} ({source_scale.value})\n"
        f"Financial Year: {fy_desc} (fy_start_month={fy_start_month})\n"
        f"{report_step}\n"
        f"Included CSV Tables:\n{listed}\n\n"
        "Setup Steps:\n"
        "1. Extract this ZIP archive to a local folder.\n"
        "2. Import CSVs using pq_queries/<table_name>.pq (one blank query per table)\n"
        "   or load_balanciv.pq (combined record of typed tables). Update FolderPath first.\n"
        "   All scripts set PromoteAllScalars=false and explicit en-US types to avoid\n"
        "   locale date-parsing issues.\n"
        "3. Confirm monetary columns use Fixed Decimal (Currency.Type), ratio values use\n"
        "   Decimal Number (type number, rounded to 6 dp), is_subtotal uses Logical, and\n"
        "   period dates use Date (type date).\n"
        "4. Connect relationships per relationships.json (clean single-path star/snowflake:\n"
        "   dim_calendar[date] 1:* dim_periods[period_end_date] 1:* fact tables;\n"
        "   dim_statement_layout[line_key] 1:* statement fact tables;\n"
        "   dim_accounts[account_code] 1:* fact_audit_trail[account_code]).\n"
        "5. Load DAX measures from dax_measures.dax or via TMDL View below.\n"
        f"{tmdl_step}\n"
        "Accounting Policy Disclosure Note:\n"
        "- Cash Flow interest classification follows the selected framework policy\n"
        "  (e.g., Ind AS 7 typically classifies interest paid under Financing Activities,\n"
        "   whereas IFRS IAS 7 allows Operating or Financing policy election). Verify\n"
        "  comparability when switching frameworks across multi-period datasets.\n"
        "- Single-period Trial Balance Cash Flow: Summary / Unavailable "
        "(single-period TB requires opening and closing balances).\n"
        "- Gross Margin % returns BLANK() when COGS is unmapped or zero (prevents\n"
        "  misleading 100% Gross Margin cards on service/telecom entities).\n"
    )


def build_powerbi_zip_bytes(context: ExportContext, config: ExportConfig) -> bytes:
    """Build a UTF-8 star-schema Power BI .zip pack strictly honoring ExportConfig."""
    from balanciv.exports.pbip_report import CSV_TABLE_ORDER, build_pbip_project_files

    periods = validate_periods(context, config)
    include_report = config.powerbi_options.include_report
    requested_tables = list(dict.fromkeys(config.powerbi_options.tables))
    if include_report:
        for required_table in CSV_TABLE_ORDER:
            if required_table not in requested_tables:
                requested_tables.append(required_table)
    if (
        not requested_tables
        and not config.powerbi_options.include_dax_guide
        and not config.powerbi_options.include_schema_json
        and not config.powerbi_options.include_dax_measures
        and not config.powerbi_options.include_power_query_script
        and not config.powerbi_options.include_relationships_manifest
        and not config.powerbi_options.include_semantic_model_tmdl
        and not include_report
    ):
        raise ValueError("Select at least one Power BI table or companion artifact to export.")

    csv_tables_meta: dict[str, int] = {}
    asset_meta: dict[str, int] = {}
    csv_tables_written: list[str] = []
    filtered_statements: list[str] = []
    fy_month = config.powerbi_options.fy_start_month
    zip_buffer = BytesIO()
    with ZipFile(zip_buffer, mode="w", compression=ZIP_DEFLATED) as archive:
        if "fact_statements" in requested_tables:
            stmt_rows, filtered_statements = _selected_statement_rows(context, config, periods)
            archive.writestr(
                "fact_statements.csv",
                _csv_bytes(
                    (
                        "period",
                        "statement_type",
                        "section",
                        "canonical_code",
                        "label",
                        "is_subtotal",
                        "amount",
                        "currency",
                        "scale",
                        "source_locations",
                        "custom_selection_note",
                    ),
                    stmt_rows,
                ),
            )
            csv_tables_meta["fact_statements.csv"] = len(stmt_rows)
            csv_tables_written.append("fact_statements")

        single_statement_tables: tuple[tuple[str, StatementKey], ...] = (
            ("fact_pnl", "pnl"),
            ("fact_balance_sheet", "balance_sheet"),
            ("fact_cash_flow", "cash_flow"),
        )
        for table_name, typed_key in single_statement_tables:
            if table_name in requested_tables:
                rows = _single_statement_rows(context, config, periods, typed_key)
                archive.writestr(
                    f"{table_name}.csv",
                    _csv_bytes(
                        (
                            "period",
                            "period_end_date",
                            "section",
                            "canonical_code",
                            "label",
                            "is_subtotal",
                            "amount",
                            "currency",
                            "scale",
                        ),
                        rows,
                    ),
                )
                csv_tables_meta[f"{table_name}.csv"] = len(rows)
                csv_tables_written.append(table_name)

        if "fact_checks" in requested_tables:
            check_rows: list[tuple[object, ...]] = [
                (
                    check.code,
                    check.status or ("PASS" if check.passed else "FAIL"),
                    check.message,
                    "" if check.difference is None else _format_decimal(check.difference.amount),
                    "" if check.difference is None else check.difference.currency.value,
                )
                for check in context.checks
            ]
            archive.writestr(
                "fact_checks.csv",
                _csv_bytes(
                    ("check_code", "status", "message", "difference", "currency"),
                    check_rows,
                ),
            )
            csv_tables_meta["fact_checks.csv"] = len(check_rows)
            csv_tables_written.append("fact_checks")

        if "fact_ratios" in requested_tables:
            ratio_rows = _selected_ratio_rows(context, config, periods)
            archive.writestr(
                "fact_ratios.csv",
                _csv_bytes(
                    (
                        "period",
                        "ratio_code",
                        "ratio_name",
                        "category",
                        "value",
                        "unit",
                        "formula",
                        "numerator_amount",
                        "denominator_amount",
                        "denominator_basis",
                        "period_end_date",
                        "currency",
                        "scale",
                    ),
                    ratio_rows,
                ),
            )
            csv_tables_meta["fact_ratios.csv"] = len(ratio_rows)
            csv_tables_written.append("fact_ratios")

        if "dim_accounts" in requested_tables:
            ledger_acct_rows = _dim_account_ledger_rows(context, periods)
            archive.writestr(
                "dim_accounts.csv",
                _csv_bytes(
                    ("account_code", "ledger_name", "normal_balance"),
                    ledger_acct_rows,
                ),
            )
            csv_tables_meta["dim_accounts.csv"] = len(ledger_acct_rows)
            csv_tables_written.append("dim_accounts")

        if "dim_statement_lines" in requested_tables:
            stmt_line_rows = _dim_statement_line_rows(context, config, periods)
            archive.writestr(
                "dim_statement_lines.csv",
                _csv_bytes(
                    (
                        "line_code",
                        "label",
                        "statement_type",
                        "section",
                        "display_order",
                        "sign_multiplier",
                        "is_subtotal",
                        "normal_balance",
                    ),
                    stmt_line_rows,
                ),
            )
            csv_tables_meta["dim_statement_lines.csv"] = len(stmt_line_rows)
            csv_tables_written.append("dim_statement_lines")

        if "dim_periods" in requested_tables:
            period_rows: list[tuple[object, ...]] = []
            for idx, period in enumerate(periods, start=1):
                p_start, p_end = _derive_period_dates(period, fy_month)
                period_rows.append((period, idx, p_start, p_end))
            archive.writestr(
                "dim_periods.csv",
                _csv_bytes(
                    ("period", "period_order", "period_start_date", "period_end_date"),
                    period_rows,
                ),
            )
            csv_tables_meta["dim_periods.csv"] = len(period_rows)
            csv_tables_written.append("dim_periods")

        if "fact_audit_trail" in requested_tables:
            audit_rows = _audit_trail_rows(context, config, periods)
            archive.writestr(
                "fact_audit_trail.csv",
                _csv_bytes(
                    (
                        "source_filename",
                        "source_sheet",
                        "source_row",
                        "period",
                        "period_end_date",
                        "account_code",
                        "ledger_name",
                        "mapped_key",
                        "allocation_pct",
                        "normal_balance",
                        "debit_amount",
                        "credit_amount",
                        "currency",
                        "scale",
                        "exceptions",
                    ),
                    audit_rows,
                ),
            )
            csv_tables_meta["fact_audit_trail.csv"] = len(audit_rows)
            csv_tables_written.append("fact_audit_trail")

        if config.powerbi_options.include_dax_guide:
            guide = _build_dax_guide(context, periods)
            archive.writestr("dax_measures_guide.txt", guide.encode("utf-8"))
            asset_meta["dax_measures_guide.txt"] = len(guide.splitlines())

        if config.powerbi_options.include_dax_measures:
            dax = _build_dax_measures(context)
            archive.writestr("dax_measures.dax", dax.encode("utf-8"))
            asset_meta["dax_measures.dax"] = len(dax.splitlines())

        if config.powerbi_options.include_power_query_script:
            pq = _build_power_query_script(csv_tables_written)
            archive.writestr("load_balanciv.pq", pq.encode("utf-8"))
            asset_meta["load_balanciv.pq"] = len(pq.splitlines())
            for table_name in csv_tables_written:
                single_pq = _build_single_table_pq(table_name)
                arcname = f"pq_queries/{table_name}.pq"
                archive.writestr(arcname, single_pq.encode("utf-8"))
                asset_meta[arcname] = len(single_pq.splitlines())

        if config.powerbi_options.include_semantic_model_tmdl:
            cal_start_year, cal_end_year = resolve_calendar_bounds(periods, fy_month)
            currency = context.statements[0].currency.value if context.statements else None
            with tempfile.TemporaryDirectory(prefix="balanciv-pbi-pro-") as tmp_dir:
                tmp_path = Path(tmp_dir)
                tmdl_manifest = build_powerbi_pro_bundle(
                    tmp_path,
                    fy_start_month=fy_month,
                    start_year=cal_start_year,
                    end_year=cal_end_year,
                    currency=currency,
                )
                for key in sorted(tmdl_manifest.keys()):
                    file_path = tmdl_manifest[key]
                    arcname = file_path.relative_to(tmp_path).as_posix()
                    archive.writestr(arcname, file_path.read_bytes())
                    asset_meta[arcname] = len(
                        file_path.read_text(encoding="utf-8").splitlines()
                    )
                apply_path = write_apply_in_tmdl_view_script(
                    tmp_path,
                    fy_start_month=fy_month,
                    start_year=cal_start_year,
                    end_year=cal_end_year,
                    currency=currency,
                )
                apply_arcname = apply_path.relative_to(tmp_path).as_posix()
                archive.writestr(apply_arcname, apply_path.read_bytes())
                asset_meta[apply_arcname] = len(
                    apply_path.read_text(encoding="utf-8").splitlines()
                )

        if include_report:
            cal_start_year, cal_end_year = resolve_calendar_bounds(periods, fy_month)
            currency = context.statements[0].currency.value if context.statements else None
            pbip_files = build_pbip_project_files(
                entity_name=context.entity_name,
                framework_value=context.framework.value,
                table_column_types=_TABLE_COLUMN_TYPES,
                fy_start_month=fy_month,
                start_year=cal_start_year,
                end_year=cal_end_year,
                currency=currency,
            )
            for arcname in sorted(pbip_files.keys()):
                payload_bytes = pbip_files[arcname]
                archive.writestr(arcname, payload_bytes)
                asset_meta[arcname] = len(payload_bytes.decode("utf-8").splitlines())

        source_scale = _resolve_source_scale(context)
        if config.powerbi_options.include_relationships_manifest:
            relationships_payload: dict[str, Any] = {
                "schema_version": "3.0",
                "framework": context.framework.value,
                "source_scale": source_scale.value,
                "source_scale_label": source_scale.label,
                "fy_start_month": fy_month,
                "include_report": include_report,
                "periods": list(periods),
                "tables": csv_tables_meta,
                "assets": asset_meta,
                "relationships": [
                    {
                        "from": "dim_calendar.date",
                        "to": "dim_periods.period_end_date",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_pnl.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_balance_sheet.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_cash_flow.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_ratios.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_audit_trail.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_statement_layout.line_key",
                        "to": "fact_pnl.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_statement_layout.line_key",
                        "to": "fact_balance_sheet.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_statement_layout.line_key",
                        "to": "fact_cash_flow.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_accounts.account_code",
                        "to": "fact_audit_trail.account_code",
                        "cardinality": "1:*",
                    },
                ],
                "notes": (
                    "Single clean snowflake/star path: dim_calendar[date] -> "
                    "dim_periods[period_end_date] -> all 5 fact tables. "
                    "dim_statement_layout is the authoritative sorted presentation "
                    "dimension replacing unsorted duplicate joins on dim_statement_lines."
                ),
            }
            archive.writestr(
                "relationships.json",
                json.dumps(relationships_payload, indent=2, ensure_ascii=False).encode("utf-8"),
            )
            archive.writestr(
                "README_POWERBI.txt",
                _build_readme(
                    context,
                    csv_tables_written,
                    include_tmdl=config.powerbi_options.include_semantic_model_tmdl,
                    include_report=include_report,
                    fy_start_month=fy_month,
                ).encode("utf-8"),
            )

        if config.powerbi_options.include_schema_json:
            manifest: dict[str, Any] = {
                "schema_version": "2.0",
                "target": "powerbi",
                "project_name": context.project_name,
                "entity_name": context.entity_name,
                "source_filename": context.source_filename,
                "framework": context.framework.value,
                "source_scale": source_scale.value,
                "source_scale_label": source_scale.label,
                "fy_start_month": fy_month,
                "include_report": include_report,
                "periods": list(periods),
                "hide_zero_rows": config.hide_zero_rows,
                "custom_filtered_statements": filtered_statements,
                "note": (
                    "Exact Decimal string values; official engine subtotals and totals "
                    "are never recalculated when filtering statement rows."
                ),
                "tables": csv_tables_meta,
                "assets": asset_meta,
                "relationships": [
                    {
                        "from": "dim_statement_lines.line_code",
                        "to": "fact_statements.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_statements.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_ratios.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_periods.period",
                        "to": "fact_audit_trail.period",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_accounts.account_code",
                        "to": "fact_audit_trail.account_code",
                        "cardinality": "1:*",
                    },
                ],
            }
            archive.writestr(
                "schema_manifest.json",
                json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
            )

    return zip_buffer.getvalue()
