"""Indirect-method cash flow statement construction with line-by-line reconciliation."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from balanciv.catalog_v2.rollup import (
    V2_CAPEX_CODES,
    v2_label,
    v2_statement_of,
)
from balanciv.engine.ingest.common import period_sort_key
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
from balanciv.engine.statements.pnl import build_pnl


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


def _is_nonzero(figure: Figure) -> bool:
    return figure.value is not None and figure.value.amount != Decimal("0")


def build_cash_flow(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    current_period_pat: StatementLine,
    interest_in_financing: bool | None = None,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build an auditable line-by-line indirect Cash Flow statement.

    For ``AccountingFramework.IND_AS_SCH_III``, interest paid defaults to Financing
    Activities per Ind AS 7 para 33 (``CF_INTEREST_ADD_BACK`` in Operating and
    ``CF_INTEREST_PAID`` outflow in Financing). Under ``IFRS`` / ``US_GAAP``,
    interest remains in Operating Activities unless ``interest_in_financing=True``.
    Total ``NET_CHANGE_IN_CASH`` and ``CLOSING_CASH`` are identical across policies.
    """
    use_financing_interest = (
        framework is AccountingFramework.IND_AS_SCH_III
        if interest_in_financing is None
        else interest_in_financing
    )

    current_rows = period_rows(rows, period)
    mapped_current, exceptions = map_ledger_rows(
        current_rows, framework=framework, allocations=allocations
    )
    available_periods = periods(rows)
    current_key = period_sort_key(period)
    prior_periods = tuple(
        candidate for candidate in available_periods if period_sort_key(candidate) < current_key
    )
    prior_period = prior_periods[-1] if prior_periods else None
    if prior_period is None:
        mapped_prior: tuple[StatementLine, ...] = ()
        prior_label = "the prior period"
        prior_pat_figure: Figure | None = None
    else:
        mapped_prior_list, prior_exceptions = map_ledger_rows(
            period_rows(rows, prior_period), framework=framework, allocations=allocations
        )
        mapped_prior = tuple(mapped_prior_list)
        exceptions.extend(prior_exceptions)
        prior_label = prior_period
        prior_pnl, _prior_pnl_exc = build_pnl(
            rows, framework=framework, period=prior_period, allocations=allocations
        )
        prior_pat_figure = prior_pnl["NET_PROFIT"].figure

    currency = next(
        (item.figure.value.currency for item in mapped_current if item.figure.value is not None),
        Currency.INR,
    )
    scale = next(
        (item.figure.value.scale for item in mapped_current if item.figure.value is not None),
        Scale.UNITS,
    )

    # Opening-period guard: keep Year-1 closing cash without fabricating zero flows.
    closing_cash = _balance(mapped_current, "CASH_AND_CASH_EQUIVALENTS", period)
    if prior_period is None:
        missing_cfo = missing_figure(
            f"Prior period balance sheet unavailable to compute CFO for {period}."
        )
        missing_cfi = missing_figure(
            f"Prior period balance sheet unavailable to compute CFI for {period}."
        )
        missing_cff = missing_figure(
            f"Prior period balance sheet unavailable to compute CFF for {period}."
        )
        missing_net = missing_figure(
            f"Prior period balance sheet unavailable to compute net cash change for {period}."
        )
        statement_lines: tuple[StatementLine, ...] = (
            line(
                "CASH_FROM_OPERATIONS",
                "Cash Flow from Operating Activities",
                missing_cfo,
                subtotal=True,
            ),
            line(
                "CASH_USED_INVESTING",
                "Cash Flow from Investing Activities",
                missing_cfi,
                subtotal=True,
            ),
            line(
                "CASH_FROM_FINANCING",
                "Cash Flow from Financing Activities",
                missing_cff,
                subtotal=True,
            ),
            line(
                "NET_CHANGE_IN_CASH",
                "Net Change in Cash and Cash Equivalents",
                missing_net,
                subtotal=True,
            ),
            line("CLOSING_CASH", "Closing Cash and Cash Equivalents", closing_cash),
        )
        return (
            Statement(
                statement_type=StatementType.CASH_FLOW,
                framework=framework,
                period=period,
                currency=currency,
                scale=scale,
                lines=statement_lines,
            ),
            exceptions,
        )

    # --- Operating Activities ---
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
    current_interest = sum_code(
        mapped_current,
        code="INTEREST_EXPENSE",
        label=f"Finance costs for {period}",
    )
    include_interest_reclass = use_financing_interest and _is_nonzero(current_interest)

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

    cfo_terms: list[tuple[Figure, int]] = [
        (current_period_pat.figure, 1),
        (current_depreciation, 1),
    ]
    cfo_refs: list[str] = ["CF_NET_PROFIT", "CF_DEPRECIATION_ADD_BACK"]
    operating_lines: list[StatementLine] = [
        line("CF_NET_PROFIT", "Net Profit for the Period", current_period_pat.figure),
        line("CF_DEPRECIATION_ADD_BACK", "Depreciation and Amortization", current_depreciation),
    ]
    if include_interest_reclass:
        cfo_terms.append((current_interest, 1))
        cfo_refs.append("CF_INTEREST_ADD_BACK")
        operating_lines.append(
            line("CF_INTEREST_ADD_BACK", "Finance Costs Added Back", current_interest)
        )
    cfo_terms.extend(((ar_change, 1), (inventory_change, 1), (payables_change, 1)))
    cfo_refs.extend(("CF_CHANGE_RECEIVABLES", "CF_CHANGE_INVENTORIES", "CF_CHANGE_PAYABLES"))
    operating_lines.extend(
        (
            line("CF_CHANGE_RECEIVABLES", "Change in Trade Receivables", ar_change),
            line("CF_CHANGE_INVENTORIES", "Change in Inventories", inventory_change),
            line("CF_CHANGE_PAYABLES", "Change in Trade Payables", payables_change),
        )
    )
    cfo = add_figures(
        tuple(cfo_terms),
        label="CFO (indirect) = sum of operating leaf reconciliation lines",
        input_refs=tuple(cfo_refs),
    )
    operating_lines.append(
        line("CASH_FROM_OPERATIONS", "Cash Flow from Operating Activities", cfo, subtotal=True)
    )

    # --- Investing Activities ---
    current_ppe = _balance(mapped_current, "FIXED_ASSETS_PPE", period)
    prior_ppe = _balance(mapped_prior, "FIXED_ASSETS_PPE", prior_label)
    capex_ppe_gross = add_figures(
        ((current_ppe, 1), (prior_ppe, -1), (current_depreciation, 1)),
        label="PPE CapEx = (closing net PPE - opening net PPE) + depreciation",
        input_refs=(
            "closing FIXED_ASSETS_PPE",
            "opening FIXED_ASSETS_PPE",
            "DEPRECIATION_AMORTIZATION",
        ),
    )
    capex_ppe_cf = add_figures(
        ((capex_ppe_gross, -1),),
        label="Purchase / Disposal of Property, Plant & Equipment = -PPE CapEx",
        input_refs=("PPE_CAPEX",),
    )
    cfi_terms: list[tuple[Figure, int]] = [(capex_ppe_cf, 1)]
    cfi_refs: list[str] = ["CF_CAPEX_PPE"]
    investing_lines: list[StatementLine] = [
        line(
            "CF_CAPEX_PPE",
            "Purchase / Disposal of Property, Plant & Equipment",
            capex_ppe_cf,
        )
    ]

    current_intang = _balance(mapped_current, "INTANGIBLE_ASSETS", period)
    prior_intang = _balance(mapped_prior, "INTANGIBLE_ASSETS", prior_label)
    if current_intang.value is not None and prior_intang.value is not None:
        intang_cf = _change(
            current_intang,
            prior_intang,
            label="Purchase / Disposal of Intangible Assets = opening - closing intangibles",
            closing_code="INTANGIBLE_ASSETS",
            opening_code="OPENING_INTANGIBLE_ASSETS",
            closing_sign=-1,
        )
        if _is_nonzero(intang_cf):
            cfi_terms.append((intang_cf, 1))
            cfi_refs.append("CF_CAPEX_INTANGIBLES")
            investing_lines.append(
                line(
                    "CF_CAPEX_INTANGIBLES",
                    "Purchase / Disposal of Intangible Assets",
                    intang_cf,
                )
            )
    cfi = add_figures(
        tuple(cfi_terms),
        label="CFI = sum of investing leaf reconciliation lines",
        input_refs=tuple(cfi_refs),
    )
    investing_lines.append(
        line("CASH_USED_INVESTING", "Cash Flow from Investing Activities", cfi, subtotal=True)
    )

    # --- Financing Activities ---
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
    cff_terms: list[tuple[Figure, int]] = [(borrowing_change, 1)]
    cff_refs: list[str] = ["CF_BORROWINGS_CHANGE"]
    financing_lines: list[StatementLine] = [
        line(
            "CF_BORROWINGS_CHANGE",
            "Net Proceeds / Repayment of Borrowings",
            borrowing_change,
        )
    ]
    if _is_nonzero(share_capital_change):
        cff_terms.append((share_capital_change, 1))
        cff_refs.append("CF_SHARE_CAPITAL_CHANGE")
        financing_lines.append(
            line(
                "CF_SHARE_CAPITAL_CHANGE",
                "Proceeds from Issue of Share Capital",
                share_capital_change,
            )
        )

    # Dividends paid derived deterministically from Retained Earnings roll-forward:
    # dividends_cf = closing_RE - (opening_RE + prior_PAT)  (negative = cash outflow).
    current_re = _balance(mapped_current, "RETAINED_EARNINGS", period)
    prior_re = _balance(mapped_prior, "RETAINED_EARNINGS", prior_label)
    if (
        current_re.value is not None
        and prior_re.value is not None
        and prior_pat_figure is not None
        and prior_pat_figure.value is not None
    ):
        dividends_cf = add_figures(
            ((current_re, 1), (prior_re, -1), (prior_pat_figure, -1)),
            label="Dividends paid = closing RE - (opening RE + prior period profit)",
            input_refs=("RETAINED_EARNINGS", "OPENING_RETAINED_EARNINGS", "PRIOR_PAT"),
        )
        if _is_nonzero(dividends_cf):
            cff_terms.append((dividends_cf, 1))
            cff_refs.append("CF_DIVIDENDS_PAID")
            financing_lines.append(line("CF_DIVIDENDS_PAID", "Dividends Paid", dividends_cf))

    if include_interest_reclass:
        interest_paid_cf = add_figures(
            ((current_interest, -1),),
            label="Interest paid (Ind AS 7 para 33 financing outflow) = -INTEREST_EXPENSE",
            input_refs=("INTEREST_EXPENSE",),
        )
        cff_terms.append((interest_paid_cf, 1))
        cff_refs.append("CF_INTEREST_PAID")
        financing_lines.append(line("CF_INTEREST_PAID", "Interest Paid", interest_paid_cf))

    cff = add_figures(
        tuple(cff_terms),
        label="CFF = sum of financing leaf reconciliation lines",
        input_refs=tuple(cff_refs),
    )
    financing_lines.append(
        line("CASH_FROM_FINANCING", "Cash Flow from Financing Activities", cff, subtotal=True)
    )

    # --- Cash Reconciliation + Direct v2.0 CF Lines + Derived v2.0 Totals ---
    net_change = add_figures(
        ((cfo, 1), (cfi, 1), (cff, 1)),
        label="Net change in cash = CFO + CFI + CFF",
        input_refs=("CASH_FROM_OPERATIONS", "CASH_USED_INVESTING", "CASH_FROM_FINANCING"),
    )
    opening_cash = _balance(mapped_prior, "CASH_AND_CASH_EQUIVALENTS", prior_label)

    existing_cf_codes = {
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
        "CASH_FROM_INVESTING",
        "CF_BORROWINGS_CHANGE",
        "CF_SHARE_CAPITAL_CHANGE",
        "CF_DIVIDENDS_PAID",
        "CF_INTEREST_PAID",
        "CASH_FROM_FINANCING",
        "NET_CHANGE_IN_CASH",
        "FREE_CASH_FLOW",
        "OPENING_CASH",
        "CLOSING_CASH",
    }
    direct_v2_cf_lines: list[StatementLine] = []
    capex_terms: list[tuple[Figure, int]] = []
    capex_refs: list[str] = []
    for item in mapped_current:
        if v2_statement_of(item.code) == "CF" and item.code not in existing_cf_codes:
            existing_cf_codes.add(item.code)
            fig = sum_code(
                mapped_current,
                code=item.code,
                label=f"Reported {item.code.replace('_', ' ').title()}",
            )
            direct_v2_cf_lines.append(
                line(
                    item.code,
                    v2_label(item.code) or item.label,
                    fig,
                    input_codes=(item.code,),
                )
            )
            if item.code in V2_CAPEX_CODES and fig.value is not None:
                capex_terms.append((fig, 1))
                capex_refs.append(item.code)

    if not capex_terms:
        for inv_line in investing_lines:
            if inv_line.code in {"CF_CAPEX_PPE", "CF_CAPEX_INTANGIBLES"} and (
                inv_line.figure.value is not None
            ):
                capex_terms.append((inv_line.figure, 1))
                capex_refs.append(inv_line.code)

    if cfo.value is not None and capex_terms:
        # CapEx lines are cash outflows (negative); FCF = CFO + capex_outflows.
        free_cash_flow = add_figures(
            ((cfo, 1), *capex_terms),
            label="Free cash flow = operating cash flow + capital expenditure outflows",
            input_refs=("CASH_FROM_OPERATIONS", *capex_refs),
        )
        fcf_refs: tuple[str, ...] = ("CASH_FROM_OPERATIONS", *capex_refs)
    else:
        free_cash_flow = missing_figure(
            "Free cash flow requires operating cash flow and capital expenditure inputs."
        )
        fcf_refs = ("CASH_FROM_OPERATIONS", "CF_CAPEX_PPE")

    statement_lines = (
        *operating_lines,
        *investing_lines,
        line(
            "CASH_FROM_INVESTING",
            "Cash Flow from Investing Activities",
            cfi,
            subtotal=True,
            input_codes=tuple(cfi_refs),
        ),
        *financing_lines,
        *direct_v2_cf_lines,
        line(
            "NET_CHANGE_IN_CASH",
            "Net Change in Cash and Cash Equivalents",
            net_change,
            subtotal=True,
        ),
        line(
            "FREE_CASH_FLOW",
            "Free Cash Flow",
            free_cash_flow,
            subtotal=True,
            input_codes=fcf_refs,
        ),
        line("OPENING_CASH", "Opening Cash and Cash Equivalents", opening_cash),
        line("CLOSING_CASH", "Closing Cash and Cash Equivalents", closing_cash),
    )
    statement = Statement(
        statement_type=StatementType.CASH_FLOW,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=statement_lines,
    )
    return statement, exceptions
