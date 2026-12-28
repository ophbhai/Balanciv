"""Verification-level accounting, materiality policy & approval gate (P7.4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from balanciv.kernel.money import D

CheckStatus = Literal["PASS", "PASS_WITH_WARNING", "FAIL", "NOT_APPLICABLE", "UNVERIFIED"]
Level = Literal["V3", "V2", "V1", "V0", "M"]


@dataclass(frozen=True, slots=True)
class MaterialityPolicy:
    """Per-entity materiality rule (default: min/applicable 0.5% revenue or 1% total assets)."""

    revenue_pct: Decimal = Decimal("0.5")
    total_assets_pct: Decimal = Decimal("1.0")
    override_minor: int | None = None

    def threshold_minor(self, *, revenue_minor: int = 0, total_assets_minor: int = 0) -> int:
        if self.override_minor is not None:
            return max(0, self.override_minor)
        candidates: list[int] = []
        if revenue_minor > 0:
            rev_t = int(abs(D(revenue_minor)) * self.revenue_pct / Decimal("100"))
            candidates.append(rev_t)
        if total_assets_minor > 0:
            ast_t = int(abs(D(total_assets_minor)) * self.total_assets_pct / Decimal("100"))
            candidates.append(ast_t)
        return min(candidates) if candidates else 100_000_00  # Fallback Rs 1,00,000


@dataclass(frozen=True, slots=True)
class PostingVerificationSummary:
    counts: dict[str, int]
    overall_status: CheckStatus
    approval_blocked: bool
    v0_material_ids: tuple[str, ...]
    v1_above_materiality_ids: tuple[str, ...]
    reasons: tuple[str, ...]


def evaluate_posting_levels(
    postings: Sequence[dict[str, object]],
    *,
    policy: MaterialityPolicy | None = None,
    revenue_minor: int = 0,
    total_assets_minor: int = 0,
) -> PostingVerificationSummary:
    """Aggregate verification levels and enforce no-silent-PASS / V0 approval blocking."""
    mat = (policy or MaterialityPolicy()).threshold_minor(
        revenue_minor=revenue_minor,
        total_assets_minor=total_assets_minor,
    )
    counts = {"V3": 0, "V2": 0, "V1": 0, "V0": 0, "M": 0}
    v0_mat: list[str] = []
    v1_high: list[str] = []
    reasons: list[str] = []

    for p in postings:
        pid = str(p.get("id", ""))
        lvl = str(p.get("verification_level", "V0"))
        if lvl in counts:
            counts[lvl] += 1
        amt_raw = p.get("amount_minor")
        amt = abs(int(amt_raw)) if isinstance(amt_raw, int) else 0
        is_material = amt >= mat

        if lvl == "V0" and (is_material or amt == 0):
            v0_mat.append(pid)
        elif lvl == "V1" and is_material:
            v1_high.append(pid)

    if v0_mat:
        reasons.append(f"{len(v0_mat)} V0 material posting(s) block PASS/approval.")
        return PostingVerificationSummary(
            counts=counts,
            overall_status="UNVERIFIED",
            approval_blocked=True,
            v0_material_ids=tuple(v0_mat),
            v1_above_materiality_ids=tuple(v1_high),
            reasons=tuple(reasons),
        )
    if counts["V0"] > 0:
        reasons.append(f"{counts['V0']} V0 posting(s) remain unresolved.")
        return PostingVerificationSummary(
            counts=counts,
            overall_status="UNVERIFIED",
            approval_blocked=True,
            v0_material_ids=tuple(v0_mat),
            v1_above_materiality_ids=tuple(v1_high),
            reasons=tuple(reasons),
        )
    if v1_high:
        reasons.append(f"{len(v1_high)} V1 posting(s) exceed materiality threshold ({mat} paise).")
        return PostingVerificationSummary(
            counts=counts,
            overall_status="PASS_WITH_WARNING",
            approval_blocked=False,
            v0_material_ids=tuple(v0_mat),
            v1_above_materiality_ids=tuple(v1_high),
            reasons=tuple(reasons),
        )
    return PostingVerificationSummary(
        counts=counts,
        overall_status="PASS",
        approval_blocked=False,
        v0_material_ids=(),
        v1_above_materiality_ids=(),
        reasons=(),
    )
