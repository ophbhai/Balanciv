"""P14.6 Multi-currency FX translation (0-dec JPY, 2-dec INR/USD) & two-entity consolidation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext

from balanciv.kernel.ids import canonical_json, sha256_text
from balanciv.kernel.money import D

CURRENCY_DECIMALS: dict[str, int] = {
    "INR": 2,
    "USD": 2,
    "GBP": 2,
    "EUR": 2,
    "CNY": 2,
    "JPY": 0,
}


@dataclass(frozen=True, slots=True)
class FxRateEvidence:
    base_ccy: str
    quote_ccy: str
    closing_rate: Decimal
    average_rate: Decimal
    historical_rate: Decimal
    source: str
    as_of_date: str

    def __post_init__(self) -> None:
        D(self.closing_rate)
        D(self.average_rate)
        D(self.historical_rate)
        if not self.source or not self.as_of_date:
            raise ValueError("FX rate evidence requires source and as_of_date.")

    def hash_key(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "base": self.base_ccy,
                    "quote": self.quote_ccy,
                    "closing": format(self.closing_rate, "f"),
                    "average": format(self.average_rate, "f"),
                    "historical": format(self.historical_rate, "f"),
                    "source": self.source,
                    "as_of_date": self.as_of_date,
                }
            )
        )


def translate_minor(
    amount_minor: int, rate: Decimal, *, from_ccy: str, to_ccy: str
) -> tuple[int, int]:
    """Convert minor units via Decimal rate -> ``(translated, rounding_residual)``."""
    from_dec = CURRENCY_DECIMALS.get(from_ccy.upper(), 2)
    to_dec = CURRENCY_DECIMALS.get(to_ccy.upper(), 2)
    with localcontext() as ctx:
        ctx.prec = 40
        src_major = Decimal(amount_minor).scaleb(-from_dec)
        dst_major = src_major * D(rate)
        scaled = dst_major.scaleb(to_dec)
        rounded = scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        residual = int((rounded - scaled).scaleb(2).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return int(rounded), residual


@dataclass(frozen=True, slots=True)
class SubsidiaryTranslation:
    assets_minor: dict[str, int]
    liabilities_minor: dict[str, int]
    equity_minor: dict[str, int]
    pnl_minor: dict[str, int]
    fctr_minor: int
    rounding_diff_minor: int


def translate_foreign_entity(
    *,
    assets_minor: Mapping[str, int],
    liabilities_minor: Mapping[str, int],
    equity_minor: Mapping[str, int],
    pnl_minor: Mapping[str, int],
    rate: FxRateEvidence,
) -> SubsidiaryTranslation:
    """Translate BS assets/liabilities at closing, P&L at average, equity at historical -> FCTR."""
    t_assets: dict[str, int] = {}
    t_liabs: dict[str, int] = {}
    t_eq: dict[str, int] = {}
    t_pnl: dict[str, int] = {}
    rounding_acc = 0

    for k, v in assets_minor.items():
        val, res = translate_minor(
            v, rate.closing_rate, from_ccy=rate.base_ccy, to_ccy=rate.quote_ccy
        )
        t_assets[k] = val
        rounding_acc += res
    for k, v in liabilities_minor.items():
        val, res = translate_minor(
            v, rate.closing_rate, from_ccy=rate.base_ccy, to_ccy=rate.quote_ccy
        )
        t_liabs[k] = val
        rounding_acc += res
    for k, v in equity_minor.items():
        val, res = translate_minor(
            v, rate.historical_rate, from_ccy=rate.base_ccy, to_ccy=rate.quote_ccy
        )
        t_eq[k] = val
        rounding_acc += res
    for k, v in pnl_minor.items():
        val, res = translate_minor(
            v, rate.average_rate, from_ccy=rate.base_ccy, to_ccy=rate.quote_ccy
        )
        t_pnl[k] = val
        rounding_acc += res

    net_pnl = sum(t_pnl.values())
    fctr = sum(t_assets.values()) - sum(t_liabs.values()) - sum(t_eq.values()) - net_pnl
    return SubsidiaryTranslation(
        assets_minor=t_assets,
        liabilities_minor=t_liabs,
        equity_minor=t_eq,
        pnl_minor=t_pnl,
        fctr_minor=fctr,
        rounding_diff_minor=rounding_acc,
    )


@dataclass(frozen=True, slots=True)
class ConsolidatedSnapshot:
    total_assets_minor: int
    total_liabilities_minor: int
    total_equity_minor: int
    goodwill_minor: int
    nci_minor: int
    fctr_minor: int
    rounding_diff_minor: int
    consol_hash: str

    @property
    def bs_diff_minor(self) -> int:
        return self.total_assets_minor - (self.total_liabilities_minor + self.total_equity_minor)


def consolidate_two_entities(
    *,
    parent_assets_minor: int,
    parent_investment_in_sub_minor: int,
    parent_liabs_minor: int,
    parent_equity_minor: int,
    sub_assets_minor: int,
    sub_liabs_minor: int,
    sub_equity_minor: int,
    ownership_pct: Decimal,
    ic_receivable_payable_minor: int = 0,
    unrealised_inventory_profit_minor: int = 0,
    fctr_minor: int = 0,
    fx_hash: str = "",
) -> ConsolidatedSnapshot:
    """Two-entity consolidation in integer minor units with IC elimination, goodwill & NCI."""
    own = D(ownership_pct)
    if own <= 0 or own > Decimal("1"):
        raise ValueError("ownership_pct must be in (0, 1].")
    nci_pct = Decimal("1") - own

    with localcontext() as ctx:
        ctx.prec = 40
        sub_net_assets = sub_equity_minor
        parent_share = int(
            (Decimal(sub_net_assets) * own).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        nci_share = sub_net_assets - parent_share
        goodwill = parent_investment_in_sub_minor - parent_share
        exact_nci = Decimal(sub_net_assets) * nci_pct
        rounding_line = int(
            ((Decimal(nci_share) - exact_nci) * Decimal("100")).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )

    elim_assets = (
        parent_assets_minor
        - parent_investment_in_sub_minor
        + sub_assets_minor
        + goodwill
        - ic_receivable_payable_minor
        - unrealised_inventory_profit_minor
    )
    elim_liabs = parent_liabs_minor + sub_liabs_minor - ic_receivable_payable_minor
    elim_equity = parent_equity_minor + nci_share + fctr_minor - unrealised_inventory_profit_minor
    c_hash = sha256_text(
        canonical_json(
            {
                "pa": parent_assets_minor,
                "sa": sub_assets_minor,
                "inv": parent_investment_in_sub_minor,
                "ic": ic_receivable_payable_minor,
                "urp": unrealised_inventory_profit_minor,
                "fctr": fctr_minor,
                "fx_hash": fx_hash,
                "own": format(own, "f"),
            }
        )
    )
    return ConsolidatedSnapshot(
        total_assets_minor=elim_assets,
        total_liabilities_minor=elim_liabs,
        total_equity_minor=elim_equity,
        goodwill_minor=goodwill,
        nci_minor=nci_share,
        fctr_minor=fctr_minor,
        rounding_diff_minor=rounding_line,
        consol_hash=c_hash,
    )
