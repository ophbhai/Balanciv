"""Profit and loss statement construction from mapped trial-balance lines."""

from __future__ import annotations

from collections.abc import Sequence

from balanciv.catalog_v2.rollup import (
    v2_report_order,
    v2_rollup_bucket,
    v2_statement_of,
)
from balanciv.engine.mapping import AccountingFrameworkMaps, MappingAllocation, map_ledger_rows
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    Figure,
    LedgerRow,
    Statement,
    StatementLine,
    StatementType,
)
from balanciv.engine.money import Currency, Scale
from balanciv.engine.statements._shared import (
    add_figures,
    line,
    missing_figure,
    period_rows,
    sum_code,
)

_INPUT_CODES = (
    "REVENUE",
    "OTHER_INCOME",
    "COST_OF_GOODS_SOLD",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "OPERATING_EXPENSES",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "SHARE_OF_JV_ASSOCIATES",
    "EXCEPTIONAL_ITEMS",
    "TAX_EXPENSE",
    "MINORITY_INTEREST",
)
_EXPENSE_CODES = (
    "COST_OF_GOODS_SOLD",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "OPERATING_EXPENSES",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "EXCEPTIONAL_ITEMS",
)
_LEGACY_BUCKET_MAP: dict[str, str] = {
    "REVENUE": "revenue",
    "OTHER_INCOME": "other_income",
    "COST_OF_GOODS_SOLD": "cogs",
    "EMPLOYEE_BENEFITS": "employee_benefits",
    "DEPRECIATION_AMORTIZATION": "depreciation_amortisation",
    "OPERATING_EXPENSES": "operating_expenses",
    "INTEREST_EXPENSE": "finance_costs",
    "OTHER_OPERATING_EXPENSES": "operating_expenses",
    "SHARE_OF_JV_ASSOCIATES": "jv_share",
    "EXCEPTIONAL_ITEMS": "exceptional",
    "TAX_EXPENSE": "tax",
}
_ORDER = {
    "REVENUE": 0,
    "OTHER_INCOME": 1,
    "COST_OF_GOODS_SOLD": 2,
    "GROSS_PROFIT": 3,
    "EMPLOYEE_BENEFITS": 4,
    "DEPRECIATION_AMORTIZATION": 5,
    "OPERATING_EXPENSES": 6,
    "INTEREST_EXPENSE": 7,
    "OTHER_OPERATING_EXPENSES": 8,
    "SHARE_OF_JV_ASSOCIATES": 9,
    "EXCEPTIONAL_ITEMS": 10,
    "EBITDA": 10.5,
    "PROFIT_BEFORE_TAX": 11,
    "TAX_EXPENSE": 12,
    "PROFIT_AFTER_TAX": 13,
    "PROFIT_FOR_PERIOD": 13.5,
    "TOTAL_COMPREHENSIVE_INCOME": 13.8,
    "MINORITY_INTEREST": 14,
    "NET_PROFIT": 15,
}


def _pnl_bucket(code: str) -> str | None:
    if code in _LEGACY_BUCKET_MAP:
        return _LEGACY_BUCKET_MAP[code]
    return v2_rollup_bucket(code)


def _line_sort_key(code: str) -> tuple[float, int, str]:
    if code in _ORDER:
        return (_ORDER[code], 0, code)
    v2_ord = v2_report_order(code)
    if v2_ord is not None:
        return (5.5, v2_ord, code)
    return (99.0, 0, code)


def build_pnl(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build P&L lines for one period covering legacy + all Catalog v2.0 PL codes."""
    current_rows = period_rows(rows, period)
    mapped, exceptions = map_ledger_rows(
        current_rows, framework=framework, allocations=allocations
    )
    currency = next(
        (figure.value.currency for item in mapped if (figure := item.figure).value is not None),
        Currency.INR,
    )
    scale = next(
        (figure.value.scale for item in mapped if (figure := item.figure).value is not None),
        Scale.UNITS,
    )

    present_codes: list[str] = []
    seen: set[str] = set()
    for item in mapped:
        if item.code in seen:
            continue
        if item.code in _INPUT_CODES or v2_statement_of(item.code) == "PL":
            present_codes.append(item.code)
            seen.add(item.code)

    figures = {
        code: sum_code(mapped, code=code, label=f"Reported {code.replace('_', ' ').title()}")
        for code in present_codes
    }
    lines: list[StatementLine] = [
        line(
            code,
            AccountingFrameworkMaps.get_label(framework, code),
            figure,
            input_codes=(code,),
        )
        for code, figure in figures.items()
    ]

    # Collect bucketed terms deterministically across legacy + all 232 v2.0 codes.
    rev_terms = [(fig, 1) for c, fig in figures.items() if _pnl_bucket(c) == "revenue"]
    rev_refs = tuple(c for c in figures if _pnl_bucket(c) == "revenue")
    cogs_terms = [(fig, 1) for c, fig in figures.items() if _pnl_bucket(c) == "cogs"]
    cogs_refs = tuple(c for c in figures if _pnl_bucket(c) == "cogs")
    other_inc_terms = [(fig, 1) for c, fig in figures.items() if _pnl_bucket(c) == "other_income"]
    other_inc_refs = tuple(c for c in figures if _pnl_bucket(c) == "other_income")
    jv_terms = [(fig, 1) for c, fig in figures.items() if _pnl_bucket(c) == "jv_share"]
    jv_refs = tuple(c for c in figures if _pnl_bucket(c) == "jv_share")
    tax_terms = [(fig, 1) for c, fig in figures.items() if _pnl_bucket(c) == "tax"]
    tax_refs = tuple(c for c in figures if _pnl_bucket(c) == "tax")
    da_imp_codes = tuple(
        c for c in figures if _pnl_bucket(c) in {"depreciation_amortisation", "impairment"}
    )
    fin_codes = tuple(c for c in figures if _pnl_bucket(c) == "finance_costs")
    all_expense_codes = tuple(
        c
        for c in figures
        if _pnl_bucket(c)
        in {
            "cogs",
            "employee_benefits",
            "depreciation_amortisation",
            "impairment",
            "finance_costs",
            "operating_expenses",
            "exceptional",
        }
    )

    if rev_terms and cogs_terms:
        gross_profit = add_figures(
            (*rev_terms, *((fig, -1) for fig, _ in cogs_terms)),
            label="Gross profit = revenue - cost of goods sold",
            input_refs=(*rev_refs, *cogs_refs),
        )
        lines.append(
            line(
                "GROSS_PROFIT",
                AccountingFrameworkMaps.get_label(framework, "GROSS_PROFIT"),
                gross_profit,
                subtotal=True,
                input_codes=(*rev_refs, *cogs_refs),
            )
        )
    else:
        lines.append(
            line(
                "GROSS_PROFIT",
                AccountingFrameworkMaps.get_label(framework, "GROSS_PROFIT"),
                missing_figure("Gross profit requires both revenue and cost of goods sold inputs."),
                subtotal=True,
                input_codes=(*rev_refs, *cogs_refs) or ("REVENUE", "COST_OF_GOODS_SOLD"),
            )
        )

    pbt_codes: list[str] = []
    pbt_terms: list[tuple[Figure, int]] = []
    if rev_terms or other_inc_terms or all_expense_codes:
        pbt_terms.extend(rev_terms)
        pbt_codes.extend(rev_refs)
        pbt_terms.extend(other_inc_terms)
        pbt_codes.extend(other_inc_refs)
        pbt_terms.extend(jv_terms)
        pbt_codes.extend(jv_refs)
        for exp_code in all_expense_codes:
            pbt_terms.append((figures[exp_code], -1))
            pbt_codes.append(exp_code)
        pbt = add_figures(
            pbt_terms,
            label=(
                "Profit before tax = revenue + other income + share of JV/associates "
                "- operating, finance, and exceptional expenses"
            ),
            input_refs=tuple(pbt_codes),
        )
    else:
        pbt = add_figures((), label="Profit before tax", input_refs=("REVENUE",))
        pbt_codes = ["REVENUE"]
    lines.append(
        line(
            "PROFIT_BEFORE_TAX",
            AccountingFrameworkMaps.get_label(framework, "PROFIT_BEFORE_TAX"),
            pbt,
            subtotal=True,
            input_codes=tuple(pbt_codes),
        )
    )

    if pbt.value is not None:
        ebitda_terms: list[tuple[Figure, int]] = [(pbt, 1)]
        ebitda_refs: list[str] = ["PROFIT_BEFORE_TAX"]
        for c in (*fin_codes, *da_imp_codes):
            ebitda_terms.append((figures[c], 1))
            ebitda_refs.append(c)
        ebitda = add_figures(
            ebitda_terms,
            label="EBITDA = PBT + finance costs + depreciation, amortisation, and impairment",
            input_refs=tuple(ebitda_refs),
        )
    else:
        ebitda = missing_figure("EBITDA requires PROFIT_BEFORE_TAX.")
        ebitda_refs = ["PROFIT_BEFORE_TAX", *fin_codes, *da_imp_codes]
    lines.append(
        line(
            "EBITDA",
            AccountingFrameworkMaps.get_label(framework, "EBITDA"),
            ebitda,
            subtotal=True,
            input_codes=tuple(ebitda_refs),
        )
    )

    tax_total = (
        add_figures(tax_terms, label="Total tax expense", input_refs=tax_refs)
        if tax_terms
        else None
    )
    pat = (
        add_figures(
            ((pbt, 1), (tax_total, -1)),
            label="Profit after tax = profit before tax - tax expense",
            input_refs=("PROFIT_BEFORE_TAX", *tax_refs),
        )
        if tax_total is not None
        else pbt
    )

    oci_codes = tuple(item.code for item in mapped if v2_rollup_bucket(item.code) == "oci")
    unique_oci_codes = tuple(dict.fromkeys(oci_codes))
    if unique_oci_codes:
        oci_figs = [
            (
                sum_code(mapped, code=c, label=f"Reported {c.replace('_', ' ').title()}"),
                1,
            )
            for c in unique_oci_codes
        ]
        tci = add_figures(
            ((pat, 1), *oci_figs),
            label="Total comprehensive income = profit for period + OCI",
            input_refs=("PROFIT_FOR_PERIOD", *unique_oci_codes),
        )
        tci_refs: tuple[str, ...] = ("PROFIT_FOR_PERIOD", *unique_oci_codes)
    else:
        tci = pat
        tci_refs = ("PROFIT_FOR_PERIOD",)

    lines.extend(
        (
            line(
                "PROFIT_AFTER_TAX",
                AccountingFrameworkMaps.get_label(framework, "PROFIT_AFTER_TAX"),
                pat,
                subtotal=True,
                input_codes=("PROFIT_BEFORE_TAX", *tax_refs)
                if tax_total is not None
                else ("PROFIT_BEFORE_TAX",),
            ),
            line(
                "PROFIT_FOR_PERIOD",
                AccountingFrameworkMaps.get_label(framework, "PROFIT_FOR_PERIOD"),
                pat,
                subtotal=True,
                input_codes=("PROFIT_AFTER_TAX",),
            ),
            line(
                "TOTAL_COMPREHENSIVE_INCOME",
                AccountingFrameworkMaps.get_label(framework, "TOTAL_COMPREHENSIVE_INCOME"),
                tci,
                subtotal=True,
                input_codes=tci_refs,
            ),
            line(
                "NET_PROFIT",
                AccountingFrameworkMaps.get_label(framework, "NET_PROFIT"),
                pat,
                subtotal=True,
                input_codes=("PROFIT_AFTER_TAX",),
            ),
        )
    )
    lines.sort(key=lambda item: _line_sort_key(item.code))
    statement = Statement(
        statement_type=StatementType.PROFIT_AND_LOSS,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=tuple(lines),
    )
    return statement, exceptions
