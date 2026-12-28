"""F11 FP&A add-ons strictly on approved numbers (projections never alter audited statements)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from balanciv.ai.proposals import render_note_template
from balanciv.kernel.money import D, q


@dataclass(frozen=True, slots=True)
class ScenarioProjection:
    name: str  # base | upside | downside
    revenue: Decimal
    ebitda: Decimal
    is_projection: bool = True  # Always True; never mixes into audited statements.


def run_scenarios(
    *,
    approved_revenue: Decimal,
    approved_margin_pct: Decimal,
    drivers: Mapping[
        str, tuple[Decimal, Decimal]
    ],  # scenario -> (rev_growth_pct, margin_delta_bps)
) -> dict[str, ScenarioProjection]:
    base_rev = D(approved_revenue)
    base_margin = D(approved_margin_pct)
    out: dict[str, ScenarioProjection] = {}
    for name, (growth_pct, margin_delta_bps) in drivers.items():
        rev = q(base_rev * (Decimal("1") + D(growth_pct) / Decimal("100")))
        margin = base_margin + D(margin_delta_bps) / Decimal("100")
        ebitda = q(rev * margin / Decimal("100"))
        out[name] = ScenarioProjection(name=name, revenue=rev, ebitda=ebitda, is_projection=True)
    return out


def budget_vs_actual(
    *,
    budget: Decimal,
    actual: Decimal,
    forecast: Decimal,
) -> dict[str, Decimal]:
    b, a, f = D(budget), D(actual), D(forecast)
    return {
        "actual_minus_budget": q(a - b),
        "forecast_minus_budget": q(f - b),
        "variance_pct": q((a - b) * Decimal("100") / abs(b)) if b != 0 else Decimal("0.00"),
    }


def working_capital_driver_tree(
    *,
    receivables: Decimal,
    inventory: Decimal,
    payables: Decimal,
    revenue: Decimal,
    cogs: Decimal,
    days: int = 365,
) -> dict[str, Decimal | None]:
    d_days = Decimal(days)
    dso = q(D(receivables) * d_days / D(revenue)) if D(revenue) > 0 else None
    dio = q(D(inventory) * d_days / D(cogs)) if D(cogs) > 0 else None
    dpo = q(D(payables) * d_days / D(cogs)) if D(cogs) > 0 else None
    ccc = q(dso + dio - dpo) if (dso is not None and dio is not None and dpo is not None) else None
    return {"DSO": dso, "DIO": dio, "DPO": dpo, "CCC": ccc}


def dupont_3_and_5_step(
    *,
    net_income: Decimal,
    ebt: Decimal,
    ebit: Decimal,
    revenue: Decimal,
    avg_assets: Decimal,
    avg_equity: Decimal,
) -> dict[str, Decimal]:
    ni, d_ebt, d_ebit = D(net_income), D(ebt), D(ebit)
    rev, assets, equity = D(revenue), D(avg_assets), D(avg_equity)
    if rev <= 0 or assets <= 0 or equity <= 0 or d_ebt == 0 or d_ebit == 0:
        raise ValueError("DuPont requires positive revenue, assets, equity and nonzero EBT/EBIT.")
    net_margin = ni / rev
    asset_turnover = rev / assets
    equity_mult = assets / equity
    tax_burden = ni / d_ebt
    interest_burden = d_ebt / d_ebit
    ebit_margin = d_ebit / rev
    roe_direct = ni / equity
    return {
        "roe_direct": q(roe_direct, "0.0001"),
        "dupont_3_roe": q(net_margin * asset_turnover * equity_mult, "0.0001"),
        "dupont_5_roe": q(
            tax_burden * interest_burden * ebit_margin * asset_turnover * equity_mult,
            "0.0001",
        ),
    }


def valuation_bridge(
    *,
    ebitda: Decimal,
    multiple: Decimal,
    net_debt: Decimal,
    minority_interest: Decimal = Decimal("0"),
    source: str = "user_input",
) -> dict[str, object]:
    ev = q(D(ebitda) * D(multiple))
    eq_val = q(ev - D(net_debt) - D(minority_interest))
    return {"ev": ev, "equity_value": eq_val, "source": source, "is_projection": True}


def aggregate_segments(rows: Sequence[tuple[str, Decimal]]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for seg, amt in rows:
        totals[seg] = q(totals.get(seg, Decimal("0.00")) + D(amt))
    return totals


def build_board_pack_narrative(
    template: str,
    approved_amounts: Mapping[tuple[str, str], Decimal],
) -> str:
    """Guarantee board pack contains zero unapproved literal numbers."""
    return render_note_template(template, approved_amounts)
