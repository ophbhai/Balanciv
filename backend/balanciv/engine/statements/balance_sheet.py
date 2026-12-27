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

_ASSET_DETAIL = (
    "CASH_AND_CASH_EQUIVALENTS",
    "TRADE_RECEIVABLES",
    "INVENTORIES",
    "FIXED_ASSETS_PPE",
    "INTANGIBLE_ASSETS",
)
_LIABILITY_DETAIL = ("TRADE_PAYABLES", "BORROWINGS")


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

    current_asset_details = tuple(figures[code] for code in _ASSET_DETAIL[:3] if code in figures)
    if "CURRENT_ASSETS" not in figures and current_asset_details:
        current_assets = add_figures(
            tuple((figure, 1) for figure in current_asset_details),
            label="Current assets = cash + receivables + inventories",
            input_refs=_ASSET_DETAIL[:3],
        )
        lines["CURRENT_ASSETS"] = line(
            "CURRENT_ASSETS",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_ASSETS"),
            current_assets,
            subtotal=True,
            input_codes=_ASSET_DETAIL[:3],
        )

    asset_total = figures.get("TOTAL_ASSETS")
    if asset_total is None:
        asset_terms: list[tuple[Figure, int]] = []
        asset_codes: list[str] = []
        if "CURRENT_ASSETS" in figures:
            asset_terms.append((figures["CURRENT_ASSETS"], 1))
            asset_codes.append("CURRENT_ASSETS")
        else:
            asset_terms.extend((figures[code], 1) for code in _ASSET_DETAIL[:3] if code in figures)
            asset_codes.extend(code for code in _ASSET_DETAIL[:3] if code in figures)
        asset_terms.extend((figures[code], 1) for code in _ASSET_DETAIL[3:] if code in figures)
        asset_codes.extend(code for code in _ASSET_DETAIL[3:] if code in figures)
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

    if "CURRENT_LIABILITIES" not in figures and "TRADE_PAYABLES" in figures:
        current_liabilities = figures["TRADE_PAYABLES"]
        lines["CURRENT_LIABILITIES"] = line(
            "CURRENT_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "CURRENT_LIABILITIES"),
            current_liabilities,
            subtotal=True,
            input_codes=("TRADE_PAYABLES",),
        )
    if "LONG_TERM_LIABILITIES" not in figures and "BORROWINGS" in figures:
        long_liabilities = figures["BORROWINGS"]
        lines["LONG_TERM_LIABILITIES"] = line(
            "LONG_TERM_LIABILITIES",
            AccountingFrameworkMaps.get_label(framework, "LONG_TERM_LIABILITIES"),
            long_liabilities,
            subtotal=True,
            input_codes=("BORROWINGS",),
        )

    liability_codes: list[str] = []
    liabilities_total = figures.get("TOTAL_LIABILITIES")
    if liabilities_total is None:
        liability_terms: list[tuple[Figure, int]] = []
        if "CURRENT_LIABILITIES" in figures:
            liability_terms.append((figures["CURRENT_LIABILITIES"], 1))
            liability_codes.append("CURRENT_LIABILITIES")
        elif "TRADE_PAYABLES" in figures:
            liability_terms.append((figures["TRADE_PAYABLES"], 1))
            liability_codes.append("TRADE_PAYABLES")
        if "LONG_TERM_LIABILITIES" in figures:
            liability_terms.append((figures["LONG_TERM_LIABILITIES"], 1))
            liability_codes.append("LONG_TERM_LIABILITIES")
        elif "BORROWINGS" in figures:
            liability_terms.append((figures["BORROWINGS"], 1))
            liability_codes.append("BORROWINGS")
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
        "CASH_AND_CASH_EQUIVALENTS",
        "TRADE_RECEIVABLES",
        "INVENTORIES",
        "CURRENT_ASSETS",
        "FIXED_ASSETS_PPE",
        "INTANGIBLE_ASSETS",
        "TOTAL_ASSETS",
        "TRADE_PAYABLES",
        "CURRENT_LIABILITIES",
        "BORROWINGS",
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
