"""Power BI star-schema ZIP pack exporter using stdlib csv/json/zipfile only."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from decimal import Decimal
from io import BytesIO, StringIO
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from balanciv.engine.mapping import AccountingFrameworkMaps, map_account_to_line
from balanciv.engine.model import Statement, StatementType
from balanciv.exports.config import (
    STATEMENT_KEY_TO_TYPE,
    STATEMENT_TYPE_TO_KEY,
    ExportConfig,
    ExportContext,
    StatementKey,
    validate_periods,
)


def _format_decimal(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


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
                _format_decimal(ratio.value),
                ratio.unit,
                ratio.formula,
                _format_decimal(num),
                _format_decimal(den),
                currency,
                scale,
            )
        )
    return rows


def _dim_account_rows(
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
            if line.code in seen:
                continue
            seen.add(line.code)
            section = AccountingFrameworkMaps.section_for_code(line.code, statement.framework)
            label = AccountingFrameworkMaps.get_label(statement.framework, line.code)
            normal_balance = normal_by_code.get(line.code, "")
            rows.append(
                (
                    line.code,
                    label,
                    statement.statement_type.value,
                    section,
                    "true" if line.is_subtotal else "false",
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


def _build_dax_guide(context: ExportContext, periods: tuple[str, ...]) -> str:
    return f"""Balanciv Power BI DAX Measures Guide
====================================
Entity: {context.entity_name}
Project: {context.project_name}
Framework: {context.framework.value}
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

Gross Margin % =
    DIVIDE([Gross Profit], [Revenue])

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
    rows: list[tuple[object, ...]] = []
    for period in periods:
        statement = by_period.get(period)
        if statement is None:
            continue
        for line in statement.lines:
            if line.code not in kept_set:
                continue
            section = AccountingFrameworkMaps.section_for_code(line.code, statement.framework)
            amount = None if line.figure.value is None else line.figure.value.amount
            rows.append(
                (
                    statement.period,
                    section,
                    line.code,
                    line.label,
                    "true" if line.is_subtotal else "false",
                    _format_decimal(amount),
                    statement.currency.value,
                    statement.scale.value,
                )
            )
    return rows


def _build_dax_measures(context: ExportContext) -> str:
    return f"""// Balanciv Power BI DAX Measures
// Entity: {context.entity_name} | Framework: {context.framework.value}

Revenue =
CALCULATE(
    SUM(fact_pnl[amount]),
    fact_pnl[canonical_code] = "REVENUE"
)

Cost of Goods Sold =
CALCULATE(
    SUM(fact_pnl[amount]),
    fact_pnl[canonical_code] = "COST_OF_GOODS_SOLD"
)

Gross Profit =
CALCULATE(
    SUM(fact_pnl[amount]),
    fact_pnl[canonical_code] = "GROSS_PROFIT"
)

Gross Margin % =
DIVIDE([Gross Profit], [Revenue])

EBITDA =
CALCULATE(
    SUM(fact_pnl[amount]),
    fact_pnl[canonical_code] IN {{
        "PROFIT_BEFORE_TAX",
        "INTEREST_EXPENSE",
        "DEPRECIATION_AMORTIZATION"
    }}
)

EBITDA Margin % =
DIVIDE([EBITDA], [Revenue])

Net Profit =
CALCULATE(
    SUM(fact_pnl[amount]),
    fact_pnl[canonical_code] = "NET_PROFIT"
)

Net Margin % =
DIVIDE([Net Profit], [Revenue])

Total Assets =
CALCULATE(
    SUM(fact_balance_sheet[amount]),
    fact_balance_sheet[canonical_code] = "TOTAL_ASSETS"
)

Current Assets =
CALCULATE(
    SUM(fact_balance_sheet[amount]),
    fact_balance_sheet[canonical_code] = "CURRENT_ASSETS"
)

Current Liabilities =
CALCULATE(
    SUM(fact_balance_sheet[amount]),
    fact_balance_sheet[canonical_code] = "CURRENT_LIABILITIES"
)

Current Ratio =
DIVIDE([Current Assets], [Current Liabilities])

Debt to Equity =
CALCULATE(
    MAX(fact_ratios[value]),
    fact_ratios[ratio_code] = "DEBT_TO_EQUITY"
)

ROE =
CALCULATE(
    MAX(fact_ratios[value]),
    fact_ratios[ratio_code] = "ROE"
)

ROA =
CALCULATE(
    MAX(fact_ratios[value]),
    fact_ratios[ratio_code] = "ROA"
)

Revenue Prior Period =
VAR CurrentOrder = SELECTEDVALUE(dim_periods[period_order])
RETURN
CALCULATE(
    [Revenue],
    FILTER(ALL(dim_periods), dim_periods[period_order] = CurrentOrder - 1)
)

Revenue YoY Variance % =
DIVIDE([Revenue] - [Revenue Prior Period], [Revenue Prior Period])
"""


def _build_power_query_script(tables: list[str]) -> str:
    entries = "\n".join(
        f'    // Load {name}\n'
        f'    {name}_Source = Csv.Document(File.Contents(FolderPath & "\\{name}.csv"), '
        f'[Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),\n'
        f'    {name}_Headers = Table.PromoteHeaders({name}_Source, [PromoteAllScalars=true]),'
        for name in tables
    )
    return (
        "let\n"
        '    FolderPath = "C:\\path\\to\\extracted\\powerbi",\n'
        f"{entries}\n"
        "    Result = FolderPath\n"
        "in\n"
        "    Result\n"
    )


def _build_readme(context: ExportContext, tables: list[str]) -> str:
    listed = "\n".join(f"  - {name}.csv" for name in tables)
    return (
        f"Balanciv Power BI Star-Schema Pack\n"
        f"==================================\n"
        f"Entity: {context.entity_name}\n"
        f"Project: {context.project_name}\n"
        f"Framework: {context.framework.value}\n\n"
        f"Included CSV Tables:\n{listed}\n\n"
        "Setup Steps:\n"
        "1. Extract this ZIP archive to a local folder.\n"
        "2. Open Power BI Desktop -> Get Data -> Text/CSV (or paste load_balanciv.pq).\n"
        "3. Set numeric columns (amount, value, debit_amount, credit_amount) to Fixed Decimal.\n"
        "4. Connect relationships per relationships.json (1:* single-direction).\n"
        "5. Paste measures from dax_measures.dax into a Measures table.\n"
    )


def build_powerbi_zip_bytes(context: ExportContext, config: ExportConfig) -> bytes:
    """Build a UTF-8 star-schema Power BI .zip pack strictly honoring ExportConfig."""
    periods = validate_periods(context, config)
    requested_tables = list(dict.fromkeys(config.powerbi_options.tables))
    if (
        not requested_tables
        and not config.powerbi_options.include_dax_guide
        and not config.powerbi_options.include_schema_json
        and not config.powerbi_options.include_dax_measures
        and not config.powerbi_options.include_power_query_script
        and not config.powerbi_options.include_relationships_manifest
    ):
        raise ValueError("Select at least one Power BI table or companion artifact to export.")

    artifacts: dict[str, int] = {}
    csv_tables_written: list[str] = []
    filtered_statements: list[str] = []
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
            artifacts["fact_statements.csv"] = len(stmt_rows)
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
                artifacts[f"{table_name}.csv"] = len(rows)
                csv_tables_written.append(table_name)

        if "fact_checks" in requested_tables:
            check_rows: list[tuple[object, ...]] = [
                (
                    check.code,
                    "PASS" if check.passed else "FAIL",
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
            artifacts["fact_checks.csv"] = len(check_rows)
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
                        "currency",
                        "scale",
                    ),
                    ratio_rows,
                ),
            )
            artifacts["fact_ratios.csv"] = len(ratio_rows)
            csv_tables_written.append("fact_ratios")

        if "dim_accounts" in requested_tables:
            acct_rows = _dim_account_rows(context, config, periods)
            archive.writestr(
                "dim_accounts.csv",
                _csv_bytes(
                    (
                        "canonical_code",
                        "label",
                        "statement_type",
                        "section",
                        "is_subtotal",
                        "normal_balance",
                    ),
                    acct_rows,
                ),
            )
            artifacts["dim_accounts.csv"] = len(acct_rows)
            csv_tables_written.append("dim_accounts")

        if "dim_statement_lines" in requested_tables:
            acct_rows = _dim_account_rows(context, config, periods)
            archive.writestr(
                "dim_statement_lines.csv",
                _csv_bytes(
                    (
                        "line_code",
                        "label",
                        "statement_type",
                        "section",
                        "is_subtotal",
                        "normal_balance",
                    ),
                    acct_rows,
                ),
            )
            artifacts["dim_statement_lines.csv"] = len(acct_rows)
            csv_tables_written.append("dim_statement_lines")

        if "dim_periods" in requested_tables:
            period_rows: list[tuple[object, ...]] = [
                (period, idx) for idx, period in enumerate(periods, start=1)
            ]
            archive.writestr(
                "dim_periods.csv",
                _csv_bytes(("period", "period_order"), period_rows),
            )
            artifacts["dim_periods.csv"] = len(period_rows)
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
            artifacts["fact_audit_trail.csv"] = len(audit_rows)
            csv_tables_written.append("fact_audit_trail")

        if config.powerbi_options.include_dax_guide:
            guide = _build_dax_guide(context, periods)
            archive.writestr("dax_measures_guide.txt", guide.encode("utf-8"))
            artifacts["dax_measures_guide.txt"] = len(guide.splitlines())

        if config.powerbi_options.include_dax_measures:
            dax = _build_dax_measures(context)
            archive.writestr("dax_measures.dax", dax.encode("utf-8"))
            artifacts["dax_measures.dax"] = len(dax.splitlines())

        if config.powerbi_options.include_power_query_script:
            pq = _build_power_query_script(csv_tables_written)
            archive.writestr("load_balanciv.pq", pq.encode("utf-8"))
            artifacts["load_balanciv.pq"] = len(pq.splitlines())

        if config.powerbi_options.include_relationships_manifest:
            relationships_payload: dict[str, Any] = {
                "schema_version": "1.0",
                "framework": context.framework.value,
                "periods": list(periods),
                "tables": artifacts,
                "relationships": [
                    {
                        "from": "dim_statement_lines.line_code",
                        "to": "fact_pnl.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_statement_lines.line_code",
                        "to": "fact_balance_sheet.canonical_code",
                        "cardinality": "1:*",
                    },
                    {
                        "from": "dim_statement_lines.line_code",
                        "to": "fact_cash_flow.canonical_code",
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
                ],
            }
            archive.writestr(
                "relationships.json",
                json.dumps(relationships_payload, indent=2, ensure_ascii=False).encode("utf-8"),
            )
            archive.writestr(
                "README_POWERBI.txt",
                _build_readme(context, csv_tables_written).encode("utf-8"),
            )

        if config.powerbi_options.include_schema_json:
            manifest: dict[str, Any] = {
                "schema_version": "1.0",
                "target": "powerbi",
                "project_name": context.project_name,
                "entity_name": context.entity_name,
                "source_filename": context.source_filename,
                "framework": context.framework.value,
                "periods": list(periods),
                "hide_zero_rows": config.hide_zero_rows,
                "custom_filtered_statements": filtered_statements,
                "note": (
                    "Exact Decimal string values; official engine subtotals and totals "
                    "are never recalculated when filtering statement rows."
                ),
                "tables": artifacts,
                "relationships": [
                    {
                        "from": "dim_accounts.canonical_code",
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
                ],
            }
            archive.writestr(
                "schema_manifest.json",
                json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
            )

    return zip_buffer.getvalue()
