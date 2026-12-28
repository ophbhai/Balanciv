"""Deterministic financial ratios with explicit audit provenance."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from balanciv.catalog_v2.rollup import (
    V2_ALL_DEBT_CODES,
    V2_INVENTORY_CODES,
    V2_RECEIVABLE_CODES,
    v2_rollup_bucket,
)
from balanciv.engine.model import (
    EXCEPTION_CODES,
    AuditException,
    ComputationTrace,
    Figure,
    Severity,
    SourceRef,
    Statement,
    StatementType,
)
from balanciv.engine.money import CurrencyMismatchError, Money

RatioUnit = Literal["%", "x"]


class RatioCategory(StrEnum):
    """Reporting category for a standard financial ratio."""

    PROFITABILITY = "Profitability"
    LIQUIDITY = "Liquidity"
    LEVERAGE_SOLVENCY = "Leverage / Solvency"
    EFFICIENCY = "Efficiency"
    CASH_FLOW = "Cash Flow"


@dataclass(frozen=True, slots=True)
class RatioResult:
    """One ratio value, formula, operands, trace, and any audit exceptions.

    Percentage values are stored as decimal fractions (for example, ``0.25``)
    so presentation layers can apply a percentage number format without
    changing the underlying calculation.
    """

    code: str
    name: str
    category: RatioCategory
    period: str
    value: Decimal | None
    unit: RatioUnit
    formula: str
    numerator_ref: str
    denominator_ref: str
    numerator: Money | None
    denominator: Money | None
    trace: ComputationTrace
    source_refs: tuple[SourceRef, ...] = ()
    exceptions: tuple[AuditException, ...] = ()

    def __post_init__(self) -> None:
        for field_name in (
            "code",
            "name",
            "period",
            "formula",
            "numerator_ref",
            "denominator_ref",
        ):
            field_value = getattr(self, field_name)
            if not isinstance(field_value, str) or not field_value.strip():
                raise ValueError(f"RatioResult.{field_name} must be a non-empty string.")
        if not isinstance(self.category, RatioCategory):
            raise TypeError("RatioResult.category must be a RatioCategory.")
        if self.unit not in {"%", "x"}:
            raise ValueError(f"RatioResult.unit must be '%' or 'x' (got {self.unit!r}).")
        if self.value is not None and not isinstance(self.value, Decimal):
            raise TypeError("RatioResult.value must be a finite Decimal or None.")
        if self.value is not None and not self.value.is_finite():
            raise ValueError("RatioResult.value must be a finite Decimal or None.")
        if self.numerator is not None and not isinstance(self.numerator, Money):
            raise TypeError("RatioResult.numerator must be Money or None.")
        if self.denominator is not None and not isinstance(self.denominator, Money):
            raise TypeError("RatioResult.denominator must be Money or None.")
        if not isinstance(self.trace, ComputationTrace):
            raise TypeError("RatioResult.trace must be a ComputationTrace.")
        sources = tuple(self.source_refs)
        exceptions = tuple(self.exceptions)
        if any(not isinstance(source, SourceRef) for source in sources):
            raise TypeError("RatioResult.source_refs must contain SourceRef values.")
        if any(not isinstance(exception, AuditException) for exception in exceptions):
            raise TypeError("RatioResult.exceptions must contain AuditException values.")
        if self.value is None and not exceptions:
            raise ValueError("A missing ratio value requires an explicit AuditException.")
        object.__setattr__(self, "source_refs", sources)
        object.__setattr__(self, "exceptions", exceptions)

    @property
    def has_value(self) -> bool:
        """Whether the ratio could be computed from available inputs."""
        return self.value is not None


def _statement_figure(statement: Statement, code: str) -> Figure | None:
    try:
        return statement[code].figure
    except KeyError:
        return None


def _first_figure(statement: Statement, *codes: str) -> Figure | None:
    for code in codes:
        fig = _statement_figure(statement, code)
        if fig is not None:
            return fig
    return None


def _sum_statement_codes(statement: Statement, codes: frozenset[str] | set[str]) -> Money | None:
    values: list[Money] = []
    for stmt_line in statement.lines:
        if stmt_line.code in codes and stmt_line.figure.value is not None:
            values.append(stmt_line.figure.value)
    return _sum_present_money(tuple(values))


def _figure_value(figure: Figure | None) -> Money | None:
    return None if figure is None else figure.value


def _unique_sources(figures: Sequence[Figure | None]) -> tuple[SourceRef, ...]:
    sources: list[SourceRef] = []
    for figure in figures:
        if figure is not None:
            for source in figure.source_refs:
                if source not in sources:
                    sources.append(source)
    return tuple(sources)


def _source_exceptions(figures: Sequence[Figure | None]) -> tuple[AuditException, ...]:
    result: list[AuditException] = []
    for figure in figures:
        if figure is not None:
            for exception in figure.exceptions:
                if exception not in result:
                    result.append(exception)
    return tuple(result)


def _ratio(
    *,
    code: str,
    name: str,
    category: RatioCategory,
    period: str,
    numerator: Money | None,
    denominator: Money | None,
    numerator_ref: str,
    denominator_ref: str,
    formula: str,
    unit: RatioUnit,
    source_figures: Sequence[Figure | None],
    require_positive_denominator: bool = False,
) -> RatioResult:
    """Divide Money operands safely and preserve all source links."""
    sources = _unique_sources(source_figures)
    exceptions = list(_source_exceptions(source_figures))
    trace = ComputationTrace(
        formula_label=formula,
        input_refs=(numerator_ref, denominator_ref),
        input_values=tuple(value for value in (numerator, denominator) if value is not None),
    )
    value: Decimal | None = None

    if numerator is None or denominator is None:
        missing_refs = tuple(
            reference
            for reference, amount in (
                (numerator_ref, numerator),
                (denominator_ref, denominator),
            )
            if amount is None
        )
        exceptions.append(
            AuditException(
                code="RATIO_MISSING_INPUT",
                severity=EXCEPTION_CODES.get("MISSING_VALUE", Severity.ERROR),
                message=(
                    f"Cannot compute {name} for {period}; missing input(s): "
                    f"{', '.join(missing_refs)}."
                ),
                source_ref=sources[0] if sources else None,
            )
        )
    elif denominator.amount == 0:
        exceptions.append(
            AuditException(
                code="RATIO_ZERO_DENOMINATOR",
                severity=Severity.ERROR,
                message=f"Cannot compute {name} for {period}; {denominator_ref} is zero.",
                source_ref=sources[-1] if sources else None,
            )
        )
    elif require_positive_denominator and denominator.amount < 0:
        exceptions.append(
            AuditException(
                code="RATIO_NEGATIVE_OR_ZERO_EQUITY",
                severity=Severity.WARNING,
                message=(
                    f"Cannot compute {name} for {period}; "
                    f"{denominator_ref} is negative ({denominator.amount})."
                ),
                source_ref=sources[-1] if sources else None,
            )
        )
    else:
        try:
            divided = numerator / denominator
            if isinstance(divided, Decimal):
                value = divided
            else:  # Defensive guard for the Money operator's overloaded return type.
                raise TypeError("Money divided by Money must return Decimal.")
        except CurrencyMismatchError as exc:
            exceptions.append(
                AuditException(
                    code="RATIO_CURRENCY_MISMATCH",
                    severity=Severity.ERROR,
                    message=f"Cannot compute {name} for {period}: {exc}",
                    source_ref=sources[0] if sources else None,
                )
            )

    return RatioResult(
        code=code,
        name=name,
        category=category,
        period=period,
        value=value,
        unit=unit,
        formula=formula,
        numerator_ref=numerator_ref,
        denominator_ref=denominator_ref,
        numerator=numerator,
        denominator=denominator,
        trace=trace,
        source_refs=sources,
        exceptions=tuple(exceptions),
    )


def _sum_money(values: Sequence[Money | None]) -> Money | None:
    """Sum present Money operands, returning None if any input is absent."""
    if not values or any(value is None for value in values):
        return None
    present = tuple(value for value in values if value is not None)
    try:
        total = present[0]
        for value in present[1:]:
            total = total + value
    except CurrencyMismatchError:
        return None
    return total


_DEBT_CODES: tuple[str, ...] = (
    "BORROWINGS",
    "CURRENT_BORROWINGS",
    "NON_CURRENT_LEASE_LIABILITIES",
    "CURRENT_LEASE_LIABILITIES",
)


def _sum_present_money(values: Sequence[Money | None]) -> Money | None:
    """Sum all non-None Money operands (used for Total Debt across BS debt/lease lines)."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    try:
        total = present[0]
        for value in present[1:]:
            total = total + value
    except CurrencyMismatchError:
        return None
    return total


def _average_balance(
    current: Figure | None,
    prior: Figure | None,
    *,
    code: str,
    period: str,
) -> tuple[Money | None, str]:
    current_value = _figure_value(current)
    if prior is None:
        return current_value, f"Closing {code} ({period}; opening balance unavailable)"
    prior_value = _figure_value(prior)
    if current_value is None or prior_value is None:
        return None, f"Average {code} (opening and closing balances)"
    if current_value.currency is not prior_value.currency:
        return None, f"Average {code} (currency mismatch)"
    return (current_value * Decimal("0.5")) + (prior_value * Decimal("0.5")), (
        f"Average {code} (prior-period closing and {period} closing)"
    )


def compute_ratios(
    pnl: Statement,
    bs: Statement,
    cf: Statement,
    prior_bs: Statement | None = None,
) -> tuple[RatioResult, ...]:
    """Compute 15 deterministic ratios for one period of linked statements.

    Average balance-sheet denominators use ``prior_bs`` when supplied. For the
    first available period, the closing balance is used and stated in the
    denominator reference. Missing inputs and zero denominators produce an
    explicit ratio exception and a ``None`` value.
    """
    if pnl.statement_type is not StatementType.PROFIT_AND_LOSS:
        raise ValueError("pnl must be a Profit and Loss statement.")
    if bs.statement_type is not StatementType.BALANCE_SHEET:
        raise ValueError("bs must be a Balance Sheet statement.")
    if cf.statement_type is not StatementType.CASH_FLOW:
        raise ValueError("cf must be a Cash Flow statement.")
    if not (pnl.period == bs.period == cf.period):
        raise ValueError("P&L, Balance Sheet, and Cash Flow statements must share a period.")
    if prior_bs is not None:
        if prior_bs.statement_type is not StatementType.BALANCE_SHEET:
            raise ValueError("prior_bs must be a Balance Sheet statement.")
        if prior_bs.period >= bs.period:
            raise ValueError("prior_bs.period must precede the current period.")

    period = pnl.period
    pnl_figures = {
        code: _statement_figure(pnl, code)
        for code in (
            "REVENUE",
            "COST_OF_GOODS_SOLD",
            "GROSS_PROFIT",
            "PROFIT_BEFORE_TAX",
            "NET_PROFIT",
            "PROFIT_FOR_PERIOD",
            "EBITDA",
            "INTEREST_EXPENSE",
            "DEPRECIATION_AMORTIZATION",
        )
    }
    bs_figures = {
        code: _statement_figure(bs, code)
        for code in (
            "CURRENT_ASSETS",
            "TOTAL_CURRENT_ASSETS",
            "CURRENT_LIABILITIES",
            "TOTAL_CURRENT_LIABILITIES",
            "CASH_AND_CASH_EQUIVALENTS",
            "INVENTORIES",
            "TRADE_RECEIVABLES",
            *_DEBT_CODES,
            "TOTAL_ASSETS",
            "EQUITY_TOTAL",
            "TOTAL_EQUITY",
        )
    }
    cf_figures = {"CASH_FROM_OPERATIONS": _statement_figure(cf, "CASH_FROM_OPERATIONS")}
    prior_figures = {
        code: _statement_figure(prior_bs, code) if prior_bs is not None else None
        for code in (
            "TOTAL_ASSETS",
            "EQUITY_TOTAL",
            "TOTAL_EQUITY",
            "INVENTORIES",
            "TRADE_RECEIVABLES",
        )
    }

    revenue = _figure_value(pnl_figures["REVENUE"])
    if revenue is None:
        rev_v2_codes = {
            ln.code for ln in pnl.lines if v2_rollup_bucket(ln.code) == "revenue"
        }
        revenue = _sum_statement_codes(pnl, rev_v2_codes)
    cogs = _figure_value(pnl_figures["COST_OF_GOODS_SOLD"])
    if cogs is None:
        cogs_v2_codes = {ln.code for ln in pnl.lines if v2_rollup_bucket(ln.code) == "cogs"}
        cogs = _sum_statement_codes(pnl, cogs_v2_codes)
    gross_profit = _figure_value(pnl_figures["GROSS_PROFIT"])
    pbt = _figure_value(pnl_figures["PROFIT_BEFORE_TAX"])
    pat = _figure_value(_first_figure(pnl, "NET_PROFIT", "PROFIT_FOR_PERIOD"))
    interest = _figure_value(pnl_figures["INTEREST_EXPENSE"])
    if interest is None:
        fin_codes = {ln.code for ln in pnl.lines if v2_rollup_bucket(ln.code) == "finance_costs"}
        interest = _sum_statement_codes(pnl, fin_codes)
    depreciation = _figure_value(pnl_figures["DEPRECIATION_AMORTIZATION"])
    if depreciation is None:
        da_codes = {
            ln.code
            for ln in pnl.lines
            if v2_rollup_bucket(ln.code) in {"depreciation_amortisation", "impairment"}
        }
        depreciation = _sum_statement_codes(pnl, da_codes)
    ebitda = _figure_value(pnl_figures["EBITDA"])
    if ebitda is None:
        ebitda = _sum_money((pbt, interest, depreciation))
    ebit = _sum_money((pbt, interest))

    ca_fig = _first_figure(bs, "CURRENT_ASSETS", "TOTAL_CURRENT_ASSETS")
    cl_fig = _first_figure(bs, "CURRENT_LIABILITIES", "TOTAL_CURRENT_LIABILITIES")
    eq_fig = _first_figure(bs, "EQUITY_TOTAL", "TOTAL_EQUITY")
    prior_eq_fig = (
        _first_figure(prior_bs, "EQUITY_TOTAL", "TOTAL_EQUITY") if prior_bs is not None else None
    )
    current_assets = _figure_value(ca_fig)
    current_liabilities = _figure_value(cl_fig)
    cash = _figure_value(bs_figures["CASH_AND_CASH_EQUIVALENTS"])
    inventory = _figure_value(bs_figures["INVENTORIES"])
    if inventory is None:
        inventory = _sum_statement_codes(bs, V2_INVENTORY_CODES)
    debt_codes_all = set(_DEBT_CODES) | V2_ALL_DEBT_CODES
    debt_figures = tuple(
        ln.figure for ln in bs.lines if ln.code in debt_codes_all
    )
    borrowings = _sum_statement_codes(bs, debt_codes_all)
    closing_assets = _figure_value(bs_figures["TOTAL_ASSETS"])
    closing_equity = _figure_value(eq_fig)
    total_assets, total_assets_ref = _average_balance(
        bs_figures["TOTAL_ASSETS"],
        prior_figures["TOTAL_ASSETS"],
        code="total assets",
        period=period,
    )
    equity, equity_ref = _average_balance(
        eq_fig,
        prior_eq_fig,
        code="total equity",
        period=period,
    )
    inv_fig = bs_figures["INVENTORIES"] or _first_figure(bs, *sorted(V2_INVENTORY_CODES))
    prior_inv_fig = prior_figures["INVENTORIES"] or (
        _first_figure(prior_bs, *sorted(V2_INVENTORY_CODES)) if prior_bs is not None else None
    )
    average_inventory, inventory_ref = _average_balance(
        inv_fig,
        prior_inv_fig,
        code="inventory",
        period=period,
    )
    ar_fig = bs_figures["TRADE_RECEIVABLES"] or _first_figure(bs, *sorted(V2_RECEIVABLE_CODES))
    prior_ar_fig = prior_figures["TRADE_RECEIVABLES"] or (
        _first_figure(prior_bs, *sorted(V2_RECEIVABLE_CODES)) if prior_bs is not None else None
    )
    average_receivables, receivables_ref = _average_balance(
        ar_fig,
        prior_ar_fig,
        code="trade receivables",
        period=period,
    )
    try:
        quick_assets = (
            None if current_assets is None or inventory is None else current_assets - inventory
        )
    except CurrencyMismatchError:
        quick_assets = None

    rows: list[RatioResult] = []

    def add(
        code: str,
        name: str,
        category: RatioCategory,
        numerator: Money | None,
        denominator: Money | None,
        numerator_ref: str,
        denominator_ref: str,
        formula: str,
        unit: RatioUnit,
        source_figures: Sequence[Figure | None],
        require_positive_denominator: bool = False,
    ) -> None:
        rows.append(
            _ratio(
                code=code,
                name=name,
                category=category,
                period=period,
                numerator=numerator,
                denominator=denominator,
                numerator_ref=numerator_ref,
                denominator_ref=denominator_ref,
                formula=formula,
                unit=unit,
                source_figures=source_figures,
                require_positive_denominator=require_positive_denominator,
            )
        )

    if cogs is None or cogs.amount == 0:
        gm_sources = _unique_sources(
            (
                pnl_figures["GROSS_PROFIT"],
                pnl_figures["COST_OF_GOODS_SOLD"],
                pnl_figures["REVENUE"],
            )
        )
        gm_exc = (
            *_source_exceptions(
                (pnl_figures["GROSS_PROFIT"], pnl_figures["COST_OF_GOODS_SOLD"])
            ),
            AuditException(
                code="RATIO_MISSING_INPUT",
                severity=Severity.WARNING,
                message=(
                    f"Cannot compute Gross Margin for {period}; "
                    "cost of goods sold is unmapped or zero."
                ),
                source_ref=gm_sources[0] if gm_sources else None,
            ),
        )
        rows.append(
            RatioResult(
                code="GROSS_MARGIN",
                name="Gross Margin",
                category=RatioCategory.PROFITABILITY,
                period=period,
                value=None,
                unit="%",
                formula="Gross profit / Revenue",
                numerator_ref="Gross profit",
                denominator_ref="Revenue",
                numerator=gross_profit,
                denominator=revenue,
                trace=ComputationTrace(
                    formula_label="Gross profit / Revenue (requires non-zero COGS)",
                    input_refs=("Gross profit", "Revenue", "Cost of goods sold"),
                    input_values=tuple(
                        value for value in (gross_profit, revenue, cogs) if value is not None
                    ),
                ),
                source_refs=gm_sources,
                exceptions=gm_exc,
            )
        )
    else:
        add(
            "GROSS_MARGIN",
            "Gross Margin",
            RatioCategory.PROFITABILITY,
            gross_profit,
            revenue,
            "Gross profit",
            "Revenue",
            "Gross profit / Revenue",
            "%",
            (pnl_figures["GROSS_PROFIT"], pnl_figures["REVENUE"]),
        )
    add(
        "EBITDA_MARGIN",
        "EBITDA Margin",
        RatioCategory.PROFITABILITY,
        ebitda,
        revenue,
        "EBITDA = PBT + interest + depreciation",
        "Revenue",
        "(PBT + interest + depreciation) / Revenue",
        "%",
        (
            pnl_figures["PROFIT_BEFORE_TAX"],
            pnl_figures["INTEREST_EXPENSE"],
            pnl_figures["DEPRECIATION_AMORTIZATION"],
            pnl_figures["REVENUE"],
        ),
    )
    add(
        "NET_PROFIT_MARGIN",
        "Net Profit Margin",
        RatioCategory.PROFITABILITY,
        pat,
        revenue,
        "Net profit",
        "Revenue",
        "Net profit / Revenue",
        "%",
        (pnl_figures["NET_PROFIT"], pnl_figures["REVENUE"]),
    )
    add(
        "ROA",
        "Return on Assets",
        RatioCategory.PROFITABILITY,
        pat,
        total_assets,
        "Net profit",
        total_assets_ref,
        "Net profit / Average total assets",
        "%",
        (pnl_figures["NET_PROFIT"], bs_figures["TOTAL_ASSETS"], prior_figures["TOTAL_ASSETS"]),
    )
    add(
        "ROE",
        "Return on Equity",
        RatioCategory.PROFITABILITY,
        pat,
        equity,
        "Net profit",
        equity_ref,
        "Net profit / Average total equity",
        "%",
        (pnl_figures["NET_PROFIT"], bs_figures["EQUITY_TOTAL"], prior_figures["EQUITY_TOTAL"]),
        require_positive_denominator=True,
    )

    add(
        "CURRENT_RATIO",
        "Current Ratio",
        RatioCategory.LIQUIDITY,
        current_assets,
        current_liabilities,
        "Current assets",
        "Current liabilities",
        "Current assets / Current liabilities",
        "x",
        (bs_figures["CURRENT_ASSETS"], bs_figures["CURRENT_LIABILITIES"]),
    )
    add(
        "QUICK_RATIO",
        "Quick Ratio",
        RatioCategory.LIQUIDITY,
        quick_assets,
        current_liabilities,
        "Current assets - inventory",
        "Current liabilities",
        "(Current assets - inventory) / Current liabilities",
        "x",
        (
            bs_figures["CURRENT_ASSETS"],
            bs_figures["INVENTORIES"],
            bs_figures["CURRENT_LIABILITIES"],
        ),
    )
    add(
        "CASH_RATIO",
        "Cash Ratio",
        RatioCategory.LIQUIDITY,
        cash,
        current_liabilities,
        "Cash and cash equivalents",
        "Current liabilities",
        "Cash / Current liabilities",
        "x",
        (bs_figures["CASH_AND_CASH_EQUIVALENTS"], bs_figures["CURRENT_LIABILITIES"]),
    )

    add(
        "DEBT_TO_EQUITY",
        "Debt-to-Equity",
        RatioCategory.LEVERAGE_SOLVENCY,
        borrowings,
        closing_equity,
        "Total debt (borrowings + lease liabilities)",
        f"Closing total equity ({period})",
        "Total debt / Closing total equity",
        "x",
        (*debt_figures, bs_figures["EQUITY_TOTAL"]),
        require_positive_denominator=True,
    )
    add(
        "DEBT_TO_ASSETS",
        "Debt-to-Assets",
        RatioCategory.LEVERAGE_SOLVENCY,
        borrowings,
        closing_assets,
        "Total debt (borrowings + lease liabilities)",
        f"Closing total assets ({period})",
        "Total debt / Closing total assets",
        "%",
        (*debt_figures, bs_figures["TOTAL_ASSETS"]),
    )
    add(
        "INTEREST_COVERAGE",
        "Interest Coverage Ratio",
        RatioCategory.LEVERAGE_SOLVENCY,
        ebit,
        interest,
        "EBIT = PBT + interest",
        "Interest expense",
        "(PBT + interest) / Interest expense",
        "x",
        (pnl_figures["PROFIT_BEFORE_TAX"], pnl_figures["INTEREST_EXPENSE"]),
    )

    add(
        "ASSET_TURNOVER",
        "Asset Turnover",
        RatioCategory.EFFICIENCY,
        revenue,
        total_assets,
        "Revenue",
        total_assets_ref,
        "Revenue / Average total assets",
        "x",
        (pnl_figures["REVENUE"], bs_figures["TOTAL_ASSETS"], prior_figures["TOTAL_ASSETS"]),
    )
    add(
        "INVENTORY_TURNOVER",
        "Inventory Turnover",
        RatioCategory.EFFICIENCY,
        cogs,
        average_inventory,
        "Cost of goods sold",
        inventory_ref,
        "Cost of goods sold / Average inventory",
        "x",
        (
            pnl_figures["COST_OF_GOODS_SOLD"],
            bs_figures["INVENTORIES"],
            prior_figures["INVENTORIES"],
        ),
    )
    add(
        "RECEIVABLES_TURNOVER",
        "Receivables Turnover",
        RatioCategory.EFFICIENCY,
        revenue,
        average_receivables,
        "Revenue",
        receivables_ref,
        "Revenue / Average trade receivables",
        "x",
        (
            pnl_figures["REVENUE"],
            bs_figures["TRADE_RECEIVABLES"],
            prior_figures["TRADE_RECEIVABLES"],
        ),
    )

    add(
        "OPERATING_CASH_FLOW_MARGIN",
        "Operating Cash Flow Margin",
        RatioCategory.CASH_FLOW,
        _figure_value(cf_figures["CASH_FROM_OPERATIONS"]),
        revenue,
        "Cash from operations",
        "Revenue",
        "Cash from operations / Revenue",
        "%",
        (cf_figures["CASH_FROM_OPERATIONS"], pnl_figures["REVENUE"]),
    )
    return tuple(rows)


__all__ = ["RatioCategory", "RatioResult", "RatioUnit", "compute_ratios"]
