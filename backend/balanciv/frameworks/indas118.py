"""P14.2 Ind AS 118 non-overwriting overlay, MPM register & transition reconciliation.

NOTE [VERIFY]: Verify paragraph-level classification rules (including main-business-activity
provisions) against the official notified Ind AS 118 text before production sign-off.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

IndAs118Category = Literal[
    "OPERATING",
    "INVESTING",
    "FINANCING",
    "INCOME_TAX",
    "DISCONTINUED",
]


@dataclass(frozen=True, slots=True)
class MpmEntry:
    name: str
    definition: str
    mpm_minor: int
    nearest_subtotal_name: str
    nearest_subtotal_minor: int
    reconciling_items_minor: tuple[tuple[str, int], ...]

    @property
    def reconciled(self) -> bool:
        return (
            self.nearest_subtotal_minor + sum(v for _, v in self.reconciling_items_minor)
            == self.mpm_minor
        )


@dataclass(frozen=True, slots=True)
class IndAs118Overlay:
    node_categories: dict[str, IndAs118Category]
    operating_profit_minor: int
    profit_before_financing_and_tax_minor: int
    net_profit_minor: int
    statutory_net_profit_minor: int
    reconciliation_diff_minor: int
    restated_audit_note: str


def suggest_indas118_category(
    node_key: str,
    *,
    main_business_investing: bool = False,
    main_business_financing: bool = False,
) -> IndAs118Category:
    """Propose Ind AS 118 category without overwriting statutory Schedule III mapping."""
    key = node_key.upper()
    if "TAX" in key:
        return "INCOME_TAX"
    if "DISCONTINUED" in key:
        return "DISCONTINUED"
    if any(
        tok in key
        for tok in ("INTEREST_EXPENSE", "FINANCE_COST", "LEASE_INTEREST", "BORROWING_COST")
    ):
        return "OPERATING" if main_business_financing else "FINANCING"
    if any(
        tok in key
        for tok in ("DIVIDEND_INCOME", "INVESTMENT_INCOME", "INTEREST_INCOME", "CASH_INCOME")
    ):
        return "OPERATING" if main_business_investing else "INVESTING"
    return "OPERATING"


def build_indas118_overlay(
    statutory_pnl_minor: Mapping[str, int],
    *,
    main_business_investing: bool = False,
    main_business_financing: bool = False,
    overrides: Mapping[str, IndAs118Category] | None = None,
) -> IndAs118Overlay:
    """Compute Ind AS 118 overlay & subtotals, reconciling strictly to statutory Net Profit."""
    cats: dict[str, IndAs118Category] = {}
    totals: dict[IndAs118Category, int] = {
        "OPERATING": 0,
        "INVESTING": 0,
        "FINANCING": 0,
        "INCOME_TAX": 0,
        "DISCONTINUED": 0,
    }
    for node_key, amount in statutory_pnl_minor.items():
        cat = (overrides or {}).get(node_key) or suggest_indas118_category(
            node_key,
            main_business_investing=main_business_investing,
            main_business_financing=main_business_financing,
        )
        cats[node_key] = cat
        totals[cat] += amount

    op_profit = totals["OPERATING"]
    pbfit = op_profit + totals["INVESTING"]
    net_profit = pbfit + totals["FINANCING"] + totals["INCOME_TAX"] + totals["DISCONTINUED"]
    statutory_net = sum(statutory_pnl_minor.values())
    return IndAs118Overlay(
        node_categories=cats,
        operating_profit_minor=op_profit,
        profit_before_financing_and_tax_minor=pbfit,
        net_profit_minor=net_profit,
        statutory_net_profit_minor=statutory_net,
        reconciliation_diff_minor=net_profit - statutory_net,
        restated_audit_note="Derived overlay only; statutory Schedule III mappings unchanged.",
    )


def validate_mpm_register(entries: tuple[MpmEntry, ...]) -> None:
    """Block export whenever any Management-defined Performance Measure lacks reconciliation."""
    for entry in entries:
        if not entry.reconciled:
            raise ValueError(
                f"MPM {entry.name!r} is unreconciled against "
                f"{entry.nearest_subtotal_name!r}; export blocked."
            )
