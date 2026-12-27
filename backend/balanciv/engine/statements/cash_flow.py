"""Indirect-method cash flow statement construction."""

from __future__ import annotations

from collections.abc import Sequence

from balanciv.engine.mapping import MappingAllocation, map_ledger_rows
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
    periods,
    sum_code,
)


def _balance(mapped: Sequence[StatementLine], code: str, period_name: str) -> Figure:
    matches = tuple(item.figure for item in mapped if item.code == code)
    if not matches:
        return missing_figure(
            f"No {code.replace('_', ' ').lower()} balance was reported for {period_name}."
        )
    return add_figures(
        tuple((figure, 1) for figure in matches),
        label=f"Reported {code.replace('_', ' ').title()} balance for {period_name}",
        input_refs=(code,),
    )


def _change(
    closing: Figure,
    opening: Figure,
    *,
    label: str,
    closing_code: str,
    opening_code: str,
    closing_sign: int = 1,
) -> Figure:
    return add_figures(
        ((closing, closing_sign), (opening, -closing_sign)),
        label=label,
        input_refs=(opening_code, closing_code),
    )


def build_cash_flow(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    current_period_pat: StatementLine,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build CFO, CFI, CFF and net change using opening and closing TB balances."""
    current_rows = period_rows(rows, period)
    mapped_current, exceptions = map_ledger_rows(
        current_rows, framework=framework, allocations=allocations
    )
    available_periods = periods(rows)
    prior_periods = tuple(candidate for candidate in available_periods if candidate < period)
    prior_period = prior_periods[-1] if prior_periods else None
    if prior_period is None:
        mapped_prior: tuple[StatementLine, ...] = ()
        prior_label = "the prior period"
    else:
        mapped_prior_list, prior_exceptions = map_ledger_rows(
            period_rows(rows, prior_period), framework=framework, allocations=allocations
        )
        mapped_prior = tuple(mapped_prior_list)
        exceptions.extend(prior_exceptions)
        prior_label = prior_period

    currency = next(
        (item.figure.value.currency for item in mapped_current if item.figure.value is not None),
        Currency.INR,
    )
    scale = next(
        (item.figure.value.scale for item in mapped_current if item.figure.value is not None),
        Scale.UNITS,
    )

    current_ar = _balance(mapped_current, "TRADE_RECEIVABLES", period)
    prior_ar = _balance(mapped_prior, "TRADE_RECEIVABLES", prior_label)
    current_inventory = _balance(mapped_current, "INVENTORIES", period)
    prior_inventory = _balance(mapped_prior, "INVENTORIES", prior_label)
    current_payables = _balance(mapped_current, "TRADE_PAYABLES", period)
    prior_payables = _balance(mapped_prior, "TRADE_PAYABLES", prior_label)
    current_depreciation = sum_code(
        mapped_current,
        code="DEPRECIATION_AMORTIZATION",
        label=f"Depreciation and amortization for {period}",
    )

    ar_change = _change(
        current_ar,
        prior_ar,
        label="Operating cash adjustment = opening receivables - closing receivables",
        closing_code="TRADE_RECEIVABLES",
        opening_code="OPENING_TRADE_RECEIVABLES",
        closing_sign=-1,
    )
    inventory_change = _change(
        current_inventory,
        prior_inventory,
        label="Operating cash adjustment = opening inventory - closing inventory",
        closing_code="INVENTORIES",
        opening_code="OPENING_INVENTORIES",
        closing_sign=-1,
    )
    payables_change = _change(
        current_payables,
        prior_payables,
        label="Operating cash adjustment = closing payables - opening payables",
        closing_code="TRADE_PAYABLES",
        opening_code="OPENING_TRADE_PAYABLES",
    )
    cfo = add_figures(
        (
            (current_period_pat.figure, 1),
            (current_depreciation, 1),
            (ar_change, 1),
            (inventory_change, 1),
            (payables_change, 1),
        ),
        label="CFO (indirect) = PAT + depreciation - increase in working capital",
        input_refs=(
            "PROFIT_AFTER_TAX",
            "DEPRECIATION_AMORTIZATION",
            "TRADE_RECEIVABLES change",
            "INVENTORIES change",
            "TRADE_PAYABLES change",
        ),
    )

    current_ppe = _balance(mapped_current, "FIXED_ASSETS_PPE", period)
    prior_ppe = _balance(mapped_prior, "FIXED_ASSETS_PPE", prior_label)
    capex = add_figures(
        ((current_ppe, 1), (prior_ppe, -1), (current_depreciation, 1)),
        label="CapEx = (closing net PPE - opening net PPE) + depreciation",
        input_refs=(
            "closing FIXED_ASSETS_PPE",
            "opening FIXED_ASSETS_PPE",
            "DEPRECIATION_AMORTIZATION",
        ),
    )
    cfi = add_figures(
        ((capex, -1),),
        label="Cash used in investing = -CapEx",
        input_refs=("CAPEX",),
    )

    current_borrowings = _balance(mapped_current, "BORROWINGS", period)
    prior_borrowings = _balance(mapped_prior, "BORROWINGS", prior_label)
    current_share_capital = _balance(mapped_current, "SHARE_CAPITAL", period)
    prior_share_capital = _balance(mapped_prior, "SHARE_CAPITAL", prior_label)
    borrowing_change = _change(
        current_borrowings,
        prior_borrowings,
        label="Financing cash flow = closing borrowings - opening borrowings",
        closing_code="BORROWINGS",
        opening_code="OPENING_BORROWINGS",
    )
    share_capital_change = _change(
        current_share_capital,
        prior_share_capital,
        label="Financing cash flow = closing share capital - opening share capital",
        closing_code="SHARE_CAPITAL",
        opening_code="OPENING_SHARE_CAPITAL",
    )
    cff = add_figures(
        ((borrowing_change, 1), (share_capital_change, 1)),
        label="CFF = change in borrowings + change in share capital",
        input_refs=("BORROWINGS change", "SHARE_CAPITAL change"),
    )
    net_change = add_figures(
        ((cfo, 1), (cfi, 1), (cff, 1)),
        label="Net change in cash = CFO + CFI + CFF",
        input_refs=("CASH_FROM_OPERATIONS", "CASH_USED_INVESTING", "CASH_FROM_FINANCING"),
    )
    opening_cash = _balance(mapped_prior, "CASH_AND_CASH_EQUIVALENTS", prior_label)
    closing_cash = _balance(mapped_current, "CASH_AND_CASH_EQUIVALENTS", period)

    statement_lines = [
        line("CASH_FROM_OPERATIONS", "Cash Flow from Operating Activities", cfo, subtotal=True),
        line("CASH_USED_INVESTING", "Cash Flow from Investing Activities", cfi, subtotal=True),
        line("CASH_FROM_FINANCING", "Cash Flow from Financing Activities", cff, subtotal=True),
        line("NET_CHANGE_IN_CASH", "Net Change in Cash", net_change, subtotal=True),
    ]
    if prior_period is not None:
        statement_lines.append(
            line("OPENING_CASH", "Opening Cash and Cash Equivalents", opening_cash)
        )
    statement_lines.append(line("CLOSING_CASH", "Closing Cash and Cash Equivalents", closing_cash))
    statement = Statement(
        statement_type=StatementType.CASH_FLOW,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=tuple(statement_lines),
    )
    return statement, exceptions
