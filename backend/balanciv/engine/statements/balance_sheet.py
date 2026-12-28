"""Balance sheet construction, including pre-closing current-period profit."""

from __future__ import annotations

from collections.abc import Sequence

from balanciv.catalog_v2.rollup import (
    V2_ALL_DEBT_CODES,
    V2_CASH_CODES,
    V2_SHORT_TERM_DEBT_CODES,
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

_CURRENT_ASSET_DETAIL = (
    "CASH_AND_CASH_EQUIVALENTS",
    "CURRENT_INVESTMENTS",
    "TRADE_RECEIVABLES",
    "OTHER_RECEIVABLES",
    "INVENTORIES",
    "PREPAID_EXPENSES",
    "OTHER_CURRENT_ASSETS",
)
_NON_CURRENT_ASSET_DETAIL = (
    "FIXED_ASSETS_PPE",
    "INTANGIBLE_ASSETS",
    "NON_CURRENT_INVESTMENTS",
    "DEFERRED_TAX_ASSETS",
    "OTHER_NON_CURRENT_ASSETS",
)
_ASSET_DETAIL = (*_CURRENT_ASSET_DETAIL, *_NON_CURRENT_ASSET_DETAIL)

_CURRENT_LIABILITY_DETAIL = (
    "TRADE_PAYABLES",
    "ACCRUED_EXPENSES",
    "CURRENT_BORROWINGS",
    "CURRENT_LEASE_LIABILITIES",
    "CURRENT_TAX_LIABILITIES",
    "CURRENT_UNEARNED_REVENUE",
    "OTHER_CURRENT_LIABILITIES",
)
_NON_CURRENT_LIABILITY_DETAIL = (
    "BORROWINGS",
    "NON_CURRENT_LEASE_LIABILITIES",
    "NON_CURRENT_UNEARNED_REVENUE",
    "EMPLOYEE_BENEFIT_OBLIGATIONS",
    "DEFERRED_TAX_LIABILITIES",
    "OTHER_NON_CURRENT_LIABILITIES",
)
_LIABILITY_DETAIL = (*_CURRENT_LIABILITY_DETAIL, *_NON_CURRENT_LIABILITY_DETAIL)
_LEGACY_BS_CODES = (
    *_ASSET_DETAIL,
    *_LIABILITY_DETAIL,
    "SHARE_CAPITAL",
    "RETAINED_EARNINGS",
    "CURRENT_ASSETS",
    "CURRENT_LIABILITIES",
    "LONG_TERM_LIABILITIES",
    "TOTAL_ASSETS",
    "TOTAL_LIABILITIES",
)


def build_balance_sheet(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    current_period_pat: StatementLine,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build the balance sheet covering legacy + all Catalog v2.0 BS codes and derived lines."""
    current_rows = period_rows(rows, period)
    mapped, exceptions = map_ledger_rows(
        current_rows, framework=framework, allocations=allocations
    )
    currency = next(
        (item.figure.value.currency for item in mapped if item.figure.value is not None),
        Currency.INR,
    )
    scale = next(
        (item.figure.value.scale for item in mapped if item.figure.value is not None),
        Scale.UNITS,
    )

    present_codes: list[str] = []
    seen: set[str] = set()
    for item in mapped:
        if item.code in seen:
            continue
        if item.code in _LEGACY_BS_CODES or v2_statement_of(item.code) == "BS":
            present_codes.append(item.code)
            seen.add(item.code)

    figures = {
        code: sum_code(mapped, code=code, label=f"Reported {code.replace('_', ' ').title()}")
        for code in present_codes
    }
    lines: dict[str, StatementLine] = {}
    for code, figure in figures.items():
        lines[code] = line(
            code,
            AccountingFrameworkMaps.get_label(framework, code),
            figure,
            input_codes=(code,),
        )

    extra_ca = tuple(
        c
        for c in present_codes
        if c not in _CURRENT_ASSET_DETAIL and v2_rollup_bucket(c) == "current_asset"
    )
    extra_nca = tuple(
        c
        for c in present_codes
        if c not in _NON_CURRENT_ASSET_DETAIL and v2_rollup_bucket(c) == "non_current_asset"
    )
    extra_cl = tuple(
        c
        for c in present_codes
        if c not in _CURRENT_LIABILITY_DETAIL and v2_rollup_bucket(c) == "current_liability"
    )
    extra_ncl = tuple(
        c
        for c in present_codes
        if c not in _NON_CURRENT_LIABILITY_DETAIL and v2_rollup_bucket(c) == "non_current_liability"
    )
    extra_eq_cap = tuple(
        c
        for c in present_codes
        if c != "SHARE_CAPITAL" and v2_rollup_bucket(c) == "equity_capital"
    )
    extra_eq_other = tuple(
        c
        for c in present_codes
        if v2_rollup_bucket(c) in {"equity_other", "oci"}
    )

    present_ca_codes = (*tuple(c for c in _CURRENT_ASSET_DETAIL if c in figures), *extra_ca)
    ca_total: Figure | None = figures.get("CURRENT_ASSETS")
    if ca_total is None and present_ca_codes:
        ca_total = add_figures(
            tuple((figures[code], 1) for code in present_ca_codes),
            label="Current assets = sum of current asset components",
            input_refs=present_ca_codes,
        )
        lines["CURRENT_ASSETS"] = line(
            "CURRENT_ASSETS",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_ASSETS"),
            ca_total,
            subtotal=True,
            input_codes=present_ca_codes,
        )
    lines["TOTAL_CURRENT_ASSETS"] = line(
        "TOTAL_CURRENT_ASSETS",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_CURRENT_ASSETS"),
        ca_total if ca_total is not None else missing_figure("No current assets reported."),
        subtotal=True,
        input_codes=present_ca_codes or ("CURRENT_ASSETS",),
    )

    present_nca_codes = (*tuple(c for c in _NON_CURRENT_ASSET_DETAIL if c in figures), *extra_nca)
    nca_total: Figure | None = (
        add_figures(
            tuple((figures[code], 1) for code in present_nca_codes),
            label="Non-current assets = sum of non-current asset components",
            input_refs=present_nca_codes,
        )
        if present_nca_codes
        else None
    )
    lines["TOTAL_NONCURRENT_ASSETS"] = line(
        "TOTAL_NONCURRENT_ASSETS",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_NONCURRENT_ASSETS"),
        nca_total if nca_total is not None else missing_figure("No non-current assets reported."),
        subtotal=True,
        input_codes=present_nca_codes or ("TOTAL_NONCURRENT_ASSETS",),
    )

    asset_total = figures.get("TOTAL_ASSETS")
    if asset_total is None:
        asset_terms: list[tuple[Figure, int]] = []
        asset_codes: list[str] = []
        if "CURRENT_ASSETS" in figures:
            asset_terms.append((figures["CURRENT_ASSETS"], 1))
            asset_codes.append("CURRENT_ASSETS")
        else:
            asset_terms.extend((figures[code], 1) for code in present_ca_codes)
            asset_codes.extend(present_ca_codes)
        asset_terms.extend((figures[code], 1) for code in present_nca_codes)
        asset_codes.extend(present_nca_codes)
        asset_total = add_figures(
            asset_terms,
            label="Total assets = current and non-current asset components",
            input_refs=tuple(asset_codes),
        )
    lines["TOTAL_ASSETS"] = line(
        "TOTAL_ASSETS",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_ASSETS"),
        asset_total,
        subtotal=True,
        input_codes=tuple(
            code for code in (*present_ca_codes, *present_nca_codes, "CURRENT_ASSETS") if code
        ),
    )

    present_cl_codes = (*tuple(c for c in _CURRENT_LIABILITY_DETAIL if c in figures), *extra_cl)
    cl_total: Figure | None = figures.get("CURRENT_LIABILITIES")
    if cl_total is None and present_cl_codes:
        if len(present_cl_codes) == 1:
            cl_total = figures[present_cl_codes[0]]
        else:
            cl_total = add_figures(
                tuple((figures[code], 1) for code in present_cl_codes),
                label="Current liabilities = sum of current liability components",
                input_refs=present_cl_codes,
            )
        lines["CURRENT_LIABILITIES"] = line(
            "CURRENT_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_LIABILITIES"),
            cl_total,
            subtotal=True,
            input_codes=present_cl_codes,
        )
    lines["TOTAL_CURRENT_LIABILITIES"] = line(
        "TOTAL_CURRENT_LIABILITIES",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_CURRENT_LIABILITIES"),
        cl_total if cl_total is not None else missing_figure("No current liabilities reported."),
        subtotal=True,
        input_codes=present_cl_codes or ("CURRENT_LIABILITIES",),
    )

    present_ncl_codes = (
        *tuple(c for c in _NON_CURRENT_LIABILITY_DETAIL if c in figures),
        *extra_ncl,
    )
    ncl_total: Figure | None = figures.get("LONG_TERM_LIABILITIES")
    if ncl_total is None and present_ncl_codes:
        if len(present_ncl_codes) == 1:
            ncl_total = figures[present_ncl_codes[0]]
        else:
            ncl_total = add_figures(
                tuple((figures[code], 1) for code in present_ncl_codes),
                label="Non-current liabilities = sum of non-current liability components",
                input_refs=present_ncl_codes,
            )
        lines["LONG_TERM_LIABILITIES"] = line(
            "LONG_TERM_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "LONG_TERM_LIABILITIES"),
            ncl_total,
            subtotal=True,
            input_codes=present_ncl_codes,
        )
    lines["TOTAL_NONCURRENT_LIABILITIES"] = line(
        "TOTAL_NONCURRENT_LIABILITIES",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_NONCURRENT_LIABILITIES"),
        ncl_total
        if ncl_total is not None
        else missing_figure("No non-current liabilities reported."),
        subtotal=True,
        input_codes=present_ncl_codes or ("LONG_TERM_LIABILITIES",),
    )

    liability_codes: list[str] = []
    liabilities_total = figures.get("TOTAL_LIABILITIES")
    if liabilities_total is None:
        liability_terms: list[tuple[Figure, int]] = []
        if "CURRENT_LIABILITIES" in figures:
            liability_terms.append((figures["CURRENT_LIABILITIES"], 1))
            liability_codes.append("CURRENT_LIABILITIES")
        else:
            liability_terms.extend((figures[code], 1) for code in present_cl_codes)
            liability_codes.extend(present_cl_codes)
        if "LONG_TERM_LIABILITIES" in figures:
            liability_terms.append((figures["LONG_TERM_LIABILITIES"], 1))
            liability_codes.append("LONG_TERM_LIABILITIES")
        else:
            liability_terms.extend((figures[code], 1) for code in present_ncl_codes)
            liability_codes.extend(present_ncl_codes)
        liabilities_total = add_figures(
            liability_terms,
            label="Total liabilities = current and non-current liabilities",
            input_refs=tuple(liability_codes),
        )
    lines["TOTAL_LIABILITIES"] = line(
        "TOTAL_LIABILITIES",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_LIABILITIES"),
        liabilities_total,
        subtotal=True,
        input_codes=tuple(liability_codes) or ("TOTAL_LIABILITIES",),
    )

    cap_codes = (
        (("SHARE_CAPITAL",) if "SHARE_CAPITAL" in figures else ()) + extra_eq_cap
    )
    if cap_codes and ("RETAINED_EARNINGS" in figures or extra_eq_other):
        eq_terms: list[tuple[Figure, int]] = [(figures[c], 1) for c in cap_codes]
        eq_refs: list[str] = list(cap_codes)
        if "RETAINED_EARNINGS" in figures:
            eq_terms.append((figures["RETAINED_EARNINGS"], 1))
            eq_refs.append("RETAINED_EARNINGS")
        for c in extra_eq_other:
            eq_terms.append((figures[c], 1))
            eq_refs.append(c)
        eq_terms.append((current_period_pat.figure, 1))
        eq_refs.append("PROFIT_AFTER_TAX")
        equity = add_figures(
            tuple(eq_terms),
            label="Total equity = equity capital + reserves/retained earnings + OCI + PAT",
            input_refs=tuple(eq_refs),
        )
        lines["PROFIT_AFTER_TAX"] = line(
            "PROFIT_AFTER_TAX",
            f"{AccountingFrameworkMaps.get_label(framework, 'PROFIT_AFTER_TAX')} (current period)",
            current_period_pat.figure,
            input_codes=("PROFIT_AFTER_TAX",),
        )
    else:
        eq_refs = ["SHARE_CAPITAL", "RETAINED_EARNINGS", "PROFIT_AFTER_TAX"]
        equity = add_figures(
            (),
            label="Total equity",
            input_refs=tuple(eq_refs),
        )
    lines["EQUITY_TOTAL"] = line(
        "EQUITY_TOTAL",
        AccountingFrameworkMaps.get_label(framework, "EQUITY_TOTAL"),
        equity,
        subtotal=True,
        input_codes=tuple(eq_refs),
    )
    lines["TOTAL_EQUITY"] = line(
        "TOTAL_EQUITY",
        AccountingFrameworkMaps.get_label(framework, "TOTAL_EQUITY"),
        equity,
        subtotal=True,
        input_codes=tuple(eq_refs),
    )

    # Derived Balance Sheet analytics (exact Decimal, missing stays None).
    if ca_total is not None and cl_total is not None:
        nca_net = add_figures(
            ((ca_total, 1), (cl_total, -1)),
            label="Net current assets = total current assets - total current liabilities",
            input_refs=("TOTAL_CURRENT_ASSETS", "TOTAL_CURRENT_LIABILITIES"),
        )
    else:
        nca_net = missing_figure("Net current assets requires both current assets and liabilities.")
    lines["NET_CURRENT_ASSETS"] = line(
        "NET_CURRENT_ASSETS",
        AccountingFrameworkMaps.get_label(framework, "NET_CURRENT_ASSETS"),
        nca_net,
        subtotal=True,
        input_codes=("TOTAL_CURRENT_ASSETS", "TOTAL_CURRENT_LIABILITIES"),
    )

    debt_codes_present = tuple(c for c in present_codes if c in V2_ALL_DEBT_CODES)
    cash_codes_present = tuple(c for c in present_codes if c in V2_CASH_CODES)
    if debt_codes_present or cash_codes_present:
        nd_terms: list[tuple[Figure, int]] = [(figures[c], 1) for c in debt_codes_present]
        nd_terms.extend((figures[c], -1) for c in cash_codes_present)
        net_debt = add_figures(
            tuple(nd_terms),
            label="Net debt = borrowings + lease liabilities - cash and cash equivalents",
            input_refs=(*debt_codes_present, *cash_codes_present),
        )
    else:
        net_debt = missing_figure("Net debt requires borrowings/lease or cash inputs.")
    lines["NET_DEBT"] = line(
        "NET_DEBT",
        AccountingFrameworkMaps.get_label(framework, "NET_DEBT"),
        net_debt,
        subtotal=True,
        input_codes=(*debt_codes_present, *cash_codes_present) or ("NET_DEBT",),
    )

    st_debt_present = tuple(c for c in present_codes if c in V2_SHORT_TERM_DEBT_CODES)
    if ca_total is not None and cl_total is not None:
        wc_terms: list[tuple[Figure, int]] = [(ca_total, 1), (cl_total, -1)]
        wc_refs: list[str] = ["TOTAL_CURRENT_ASSETS", "TOTAL_CURRENT_LIABILITIES"]
        for c in cash_codes_present:
            wc_terms.append((figures[c], -1))
            wc_refs.append(c)
        for c in st_debt_present:
            wc_terms.append((figures[c], 1))
            wc_refs.append(c)
        working_capital = add_figures(
            tuple(wc_terms),
            label="Working capital = (CA - cash) - (CL - short-term borrowings)",
            input_refs=tuple(wc_refs),
        )
    else:
        working_capital = missing_figure(
            "Working capital requires both current assets and current liabilities."
        )
        wc_refs = ["TOTAL_CURRENT_ASSETS", "TOTAL_CURRENT_LIABILITIES"]
    lines["WORKING_CAPITAL"] = line(
        "WORKING_CAPITAL",
        AccountingFrameworkMaps.get_label(framework, "WORKING_CAPITAL"),
        working_capital,
        subtotal=True,
        input_codes=tuple(wc_refs),
    )

    extra_ca_sorted = tuple(sorted(extra_ca, key=lambda c: (v2_report_order(c) or 9999, c)))
    extra_nca_sorted = tuple(sorted(extra_nca, key=lambda c: (v2_report_order(c) or 9999, c)))
    extra_cl_sorted = tuple(sorted(extra_cl, key=lambda c: (v2_report_order(c) or 9999, c)))
    extra_ncl_sorted = tuple(sorted(extra_ncl, key=lambda c: (v2_report_order(c) or 9999, c)))
    extra_eq_sorted = tuple(
        sorted((*extra_eq_cap, *extra_eq_other), key=lambda c: (v2_report_order(c) or 9999, c))
    )
    order = (
        *_CURRENT_ASSET_DETAIL,
        *extra_ca_sorted,
        "CURRENT_ASSETS",
        "TOTAL_CURRENT_ASSETS",
        *_NON_CURRENT_ASSET_DETAIL,
        *extra_nca_sorted,
        "TOTAL_NONCURRENT_ASSETS",
        "TOTAL_ASSETS",
        *_CURRENT_LIABILITY_DETAIL,
        *extra_cl_sorted,
        "CURRENT_LIABILITIES",
        "TOTAL_CURRENT_LIABILITIES",
        *_NON_CURRENT_LIABILITY_DETAIL,
        *extra_ncl_sorted,
        "LONG_TERM_LIABILITIES",
        "TOTAL_NONCURRENT_LIABILITIES",
        "TOTAL_LIABILITIES",
        "SHARE_CAPITAL",
        "RETAINED_EARNINGS",
        *extra_eq_sorted,
        "PROFIT_AFTER_TAX",
        "EQUITY_TOTAL",
        "TOTAL_EQUITY",
        "NET_CURRENT_ASSETS",
        "NET_DEBT",
        "WORKING_CAPITAL",
    )
    statement = Statement(
        statement_type=StatementType.BALANCE_SHEET,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=tuple(lines[code] for code in dict.fromkeys(order) if code in lines),
    )
    return statement, exceptions
