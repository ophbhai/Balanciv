"""Balance sheet construction, including pre-closing current-period profit."""

from __future__ import annotations

from collections.abc import Sequence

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
from balanciv.engine.statements._shared import add_figures, line, period_rows, sum_code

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


def build_balance_sheet(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    current_period_pat: StatementLine,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build the balance sheet for a period from its pre-closing trial balance."""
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
    source_codes = (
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
    figures = {
        code: sum_code(mapped, code=code, label=f"Reported {code.replace('_', ' ').title()}")
        for code in source_codes
        if any(item.code == code for item in mapped)
    }
    lines: dict[str, StatementLine] = {}
    for code, figure in figures.items():
        lines[code] = line(
            code,
            AccountingFrameworkMaps.get_label(framework, code),
            figure,
            input_codes=(code,),
        )

    present_current_asset_codes = tuple(c for c in _CURRENT_ASSET_DETAIL if c in figures)
    if "CURRENT_ASSETS" not in figures and present_current_asset_codes:
        current_assets = add_figures(
            tuple((figures[code], 1) for code in present_current_asset_codes),
            label="Current assets = sum of current asset components",
            input_refs=present_current_asset_codes,
        )
        lines["CURRENT_ASSETS"] = line(
            "CURRENT_ASSETS",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_ASSETS"),
            current_assets,
            subtotal=True,
            input_codes=present_current_asset_codes,
        )

    asset_total = figures.get("TOTAL_ASSETS")
    if asset_total is None:
        asset_terms: list[tuple[Figure, int]] = []
        asset_codes: list[str] = []
        if "CURRENT_ASSETS" in figures:
            asset_terms.append((figures["CURRENT_ASSETS"], 1))
            asset_codes.append("CURRENT_ASSETS")
        else:
            asset_terms.extend((figures[code], 1) for code in present_current_asset_codes)
            asset_codes.extend(present_current_asset_codes)
        present_nc_asset_codes = tuple(c for c in _NON_CURRENT_ASSET_DETAIL if c in figures)
        asset_terms.extend((figures[code], 1) for code in present_nc_asset_codes)
        asset_codes.extend(present_nc_asset_codes)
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
        input_codes=tuple(code for code in (*_ASSET_DETAIL, "CURRENT_ASSETS") if code in figures),
    )

    present_current_liab_codes = tuple(c for c in _CURRENT_LIABILITY_DETAIL if c in figures)
    if "CURRENT_LIABILITIES" not in figures and present_current_liab_codes:
        if len(present_current_liab_codes) == 1:
            current_liabilities = figures[present_current_liab_codes[0]]
        else:
            current_liabilities = add_figures(
                tuple((figures[code], 1) for code in present_current_liab_codes),
                label="Current liabilities = sum of current liability components",
                input_refs=present_current_liab_codes,
            )
        lines["CURRENT_LIABILITIES"] = line(
            "CURRENT_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_LIABILITIES"),
            current_liabilities,
            subtotal=True,
            input_codes=present_current_liab_codes,
        )

    present_nc_liab_codes = tuple(c for c in _NON_CURRENT_LIABILITY_DETAIL if c in figures)
    if "LONG_TERM_LIABILITIES" not in figures and present_nc_liab_codes:
        if len(present_nc_liab_codes) == 1:
            long_liabilities = figures[present_nc_liab_codes[0]]
        else:
            long_liabilities = add_figures(
                tuple((figures[code], 1) for code in present_nc_liab_codes),
                label="Non-current liabilities = sum of non-current liability components",
                input_refs=present_nc_liab_codes,
            )
        lines["LONG_TERM_LIABILITIES"] = line(
            "LONG_TERM_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "LONG_TERM_LIABILITIES"),
            long_liabilities,
            subtotal=True,
            input_codes=present_nc_liab_codes,
        )

    liability_codes: list[str] = []
    liabilities_total = figures.get("TOTAL_LIABILITIES")
    if liabilities_total is None:
        liability_terms: list[tuple[Figure, int]] = []
        if "CURRENT_LIABILITIES" in figures:
            liability_terms.append((figures["CURRENT_LIABILITIES"], 1))
            liability_codes.append("CURRENT_LIABILITIES")
        else:
            liability_terms.extend((figures[code], 1) for code in present_current_liab_codes)
            liability_codes.extend(present_current_liab_codes)
        if "LONG_TERM_LIABILITIES" in figures:
            liability_terms.append((figures["LONG_TERM_LIABILITIES"], 1))
            liability_codes.append("LONG_TERM_LIABILITIES")
        else:
            liability_terms.extend((figures[code], 1) for code in present_nc_liab_codes)
            liability_codes.extend(present_nc_liab_codes)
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

    if "SHARE_CAPITAL" in figures and "RETAINED_EARNINGS" in figures:
        equity_terms = (
            (figures["SHARE_CAPITAL"], 1),
            (figures["RETAINED_EARNINGS"], 1),
            (current_period_pat.figure, 1),
        )
        equity = add_figures(
            equity_terms,
            label="Total equity = share capital + retained earnings + current-period PAT",
            input_refs=("SHARE_CAPITAL", "RETAINED_EARNINGS", "PROFIT_AFTER_TAX"),
        )
        lines["PROFIT_AFTER_TAX"] = line(
            "PROFIT_AFTER_TAX",
            f"{AccountingFrameworkMaps.get_label(framework, 'PROFIT_AFTER_TAX')} (current period)",
            current_period_pat.figure,
            input_codes=("PROFIT_AFTER_TAX",),
        )
    else:
        equity = add_figures(
            (),
            label="Total equity",
            input_refs=("SHARE_CAPITAL", "RETAINED_EARNINGS", "PROFIT_AFTER_TAX"),
        )
    lines["EQUITY_TOTAL"] = line(
        "EQUITY_TOTAL",
        AccountingFrameworkMaps.get_label(framework, "EQUITY_TOTAL"),
        equity,
        subtotal=True,
        input_codes=("SHARE_CAPITAL", "RETAINED_EARNINGS", "PROFIT_AFTER_TAX"),
    )

    order = (
        *_CURRENT_ASSET_DETAIL,
        "CURRENT_ASSETS",
        *_NON_CURRENT_ASSET_DETAIL,
        "TOTAL_ASSETS",
        *_CURRENT_LIABILITY_DETAIL,
        "CURRENT_LIABILITIES",
        *_NON_CURRENT_LIABILITY_DETAIL,
        "LONG_TERM_LIABILITIES",
        "TOTAL_LIABILITIES",
        "SHARE_CAPITAL",
        "RETAINED_EARNINGS",
        "PROFIT_AFTER_TAX",
        "EQUITY_TOTAL",
    )
    statement = Statement(
        statement_type=StatementType.BALANCE_SHEET,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=tuple(lines[code] for code in order if code in lines),
    )
    return statement, exceptions
