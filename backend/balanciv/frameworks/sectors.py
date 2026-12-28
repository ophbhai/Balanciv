"""P14.5 Sector packs (ratio applicability & alias suggestions ONLY — never alter amounts)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SectorPack:
    sector_id: str
    aliases: dict[str, tuple[str, ...]]
    na_ratios: frozenset[str]
    mpm_hints: tuple[str, ...] = ()


SECTOR_PACKS: dict[str, SectorPack] = {
    "telecom": SectorPack(
        sector_id="telecom",
        aliases={
            "SPECTRUM_ASSET": ("spectrum", "spectrum rights"),
            "LICENSE_FEE_EXPENSE": ("licence fee", "license fees"),
            "INTERCONNECT_COST": ("access charges", "interconnect"),
            "NETWORK_OPEX": ("network operating expenses", "tower rental"),
            "DEFERRED_PAYMENT_LIABILITY": ("deferred payment liabilities", "dot liability"),
        },
        na_ratios=frozenset({"gross_margin"}),  # No-COGS handling.
        mpm_hints=("ARPU", "Adjusted EBITDAaL"),
    ),
    "saas": SectorPack(
        sector_id="saas",
        aliases={"UNEARNED_REVENUE": ("deferred revenue", "subscription liability")},
        na_ratios=frozenset({"inventory_turnover"}),
        mpm_hints=("ARR", "NRR"),
    ),
    "manufacturing": SectorPack(
        sector_id="manufacturing",
        aliases={"INVENTORY": ("raw materials", "work in progress", "finished goods")},
        na_ratios=frozenset(),
    ),
    "epc": SectorPack(
        sector_id="epc",
        aliases={
            "CONTRACT_ASSET": ("unbilled revenue", "contract assets"),
            "CONTRACT_LIABILITY": ("advance from customers", "contract liabilities"),
            "RETENTION_RECEIVABLE": ("retention money", "retention receivable"),
        },
        na_ratios=frozenset(),
    ),
    "retail": SectorPack(
        sector_id="retail",
        aliases={"INVENTORY": ("merchandise", "stock in trade")},
        na_ratios=frozenset(),
    ),
}


def ratio_applicability(sector_id: str, ratio_name: str) -> bool:
    pack = SECTOR_PACKS.get(sector_id.casefold())
    if pack is None:
        return True
    return ratio_name.casefold() not in {r.casefold() for r in pack.na_ratios}
