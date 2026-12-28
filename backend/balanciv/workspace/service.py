"""P9.6/P9.7 workspace layer: slots, hashes, staleness isolation, continuity & Stitcher."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from balanciv.kernel.ids import canonical_json, sha256_text
from balanciv.kernel.textnorm import normalize_text

BindingRole = Literal["PRIMARY", "ALTERNATE", "SUPERSEDED"]
SlotState = Literal["VALID", "STALE"]


@dataclass(frozen=True, slots=True)
class BoundaryHash:
    fy_label: str
    closing_hash: str
    opening_hash: str


@dataclass(frozen=True, slots=True)
class SlotBinding:
    fy_label: str
    version_hash: str
    role: BindingRole
    basis: str  # "TB" | "PUBLISHED"
    closing_postings: dict[str, int]
    opening_postings: dict[str, int]
    boundary_hash: str
    state: SlotState = "VALID"


def compute_boundary_hash(postings: Mapping[str, int]) -> str:
    return sha256_text(canonical_json({k: postings[k] for k in sorted(postings)}))


def compute_ws_hash(
    primary_bindings: Sequence[SlotBinding],
    *,
    stitch_rules_version: str = "1.0",
    pack_version: str = "1.0",
) -> str:
    pairs = sorted((b.fy_label, b.version_hash) for b in primary_bindings if b.role == "PRIMARY")
    return sha256_text(
        canonical_json(
            {
                "bindings": pairs,
                "stitch_rules_version": stitch_rules_version,
                "pack_version": pack_version,
            }
        )
    )


def compute_dep_hash(own_version_hash: str, prior_closing_hash: str, next_opening_hash: str) -> str:
    return sha256_text(canonical_json([own_version_hash, prior_closing_hash, next_opening_hash]))


class WorkspaceManager:
    """Manages FY slot bindings, ALTERNATE conflict detection & boundary-hash staleness."""

    def __init__(self, workspace_id: str) -> None:
        self.workspace_id = workspace_id
        self.bindings: list[SlotBinding] = []
        self.warnings: list[str] = []

    def bind(
        self,
        *,
        fy_label: str,
        version_hash: str,
        basis: str,
        closing_postings: Mapping[str, int],
        opening_postings: Mapping[str, int],
        replace_primary: bool = False,
    ) -> dict[str, object]:
        b_hash = compute_boundary_hash(closing_postings)
        existing_prim = next(
            (b for b in self.bindings if b.fy_label == fy_label and b.role == "PRIMARY"),
            None,
        )
        # Identical content hash -> no-op.
        if existing_prim is not None and existing_prim.version_hash == version_hash:
            return {"action": "NOOP", "stale_fys": [], "ws_hash": compute_ws_hash(self.bindings)}

        new_binding = SlotBinding(
            fy_label=fy_label,
            version_hash=version_hash,
            role="PRIMARY" if (existing_prim is None or replace_primary) else "ALTERNATE",
            basis=basis,
            closing_postings=dict(closing_postings),
            opening_postings=dict(opening_postings),
            boundary_hash=b_hash,
            state="VALID",
        )
        stale_fys: list[str] = []
        if existing_prim is not None and not replace_primary:
            if existing_prim.boundary_hash != b_hash:
                self.warnings.append(f"WS-RESTATE-001:{fy_label}")
            self.bindings.append(new_binding)
            return {
                "action": "ALTERNATE_ADDED",
                "stale_fys": [],
                "warning": f"WS-RESTATE-001:{fy_label}"
                if existing_prim.boundary_hash != b_hash
                else None,
                "ws_hash": compute_ws_hash(self.bindings),
            }

        if existing_prim is not None and replace_primary:
            boundary_changed = existing_prim.boundary_hash != b_hash
            updated: list[SlotBinding] = []
            ordered_fys = sorted({b.fy_label for b in self.bindings} | {fy_label})
            fy_pos = ordered_fys.index(fy_label)
            next_fy = ordered_fys[fy_pos + 1] if fy_pos + 1 < len(ordered_fys) else None
            for b in self.bindings:
                if b is existing_prim:
                    updated.append(
                        SlotBinding(
                            b.fy_label,
                            b.version_hash,
                            "SUPERSEDED",
                            b.basis,
                            b.closing_postings,
                            b.opening_postings,
                            b.boundary_hash,
                            "STALE",
                        )
                    )
                elif (
                    boundary_changed
                    and next_fy is not None
                    and b.fy_label == next_fy
                    and b.role == "PRIMARY"
                ):
                    updated.append(
                        SlotBinding(
                            b.fy_label,
                            b.version_hash,
                            b.role,
                            b.basis,
                            b.closing_postings,
                            b.opening_postings,
                            b.boundary_hash,
                            "STALE",
                        )
                    )
                    stale_fys.append(next_fy)
                else:
                    updated.append(b)
            if boundary_changed:
                new_binding = SlotBinding(
                    new_binding.fy_label,
                    new_binding.version_hash,
                    new_binding.role,
                    new_binding.basis,
                    new_binding.closing_postings,
                    new_binding.opening_postings,
                    new_binding.boundary_hash,
                    "STALE",
                )
                stale_fys.insert(0, fy_label)
            updated.append(new_binding)
            self.bindings = updated
            return {
                "action": "PRIMARY_REPLACED",
                "stale_fys": stale_fys,
                "ws_hash": compute_ws_hash(self.bindings),
            }

        self.bindings.append(new_binding)
        return {"action": "BOUND", "stale_fys": [], "ws_hash": compute_ws_hash(self.bindings)}


@dataclass(frozen=True, slots=True)
class LedgerIdentityMatch:
    prior_name: str | None
    curr_name: str | None
    status: Literal[
        "LINKED_EXACT",
        "LINKED_BY_BALANCE",
        "NEW_LEDGER",
        "DROPPED_WITH_BALANCE",
        "SPLIT_MERGE_PROPOSAL",
    ]


def link_ledgers_across_years(
    prior: Mapping[str, tuple[str, int]],  # name -> (group, closing_minor)
    curr: Mapping[str, tuple[str, int]],  # name -> (group, opening_minor)
) -> list[LedgerIdentityMatch]:
    """P9.7 TB-014 staged ledger identity linking (exact name+group, then unique balance)."""
    matches: list[LedgerIdentityMatch] = []
    used_prior: set[str] = set()
    used_curr: set[str] = set()

    prior_norm = {normalize_text(k): k for k in prior}
    for c_name, (c_grp, _c_open) in sorted(curr.items()):
        p_orig = prior_norm.get(normalize_text(c_name))
        if p_orig is not None and normalize_text(prior[p_orig][0]) == normalize_text(c_grp):
            matches.append(LedgerIdentityMatch(p_orig, c_name, "LINKED_EXACT"))
            used_prior.add(p_orig)
            used_curr.add(c_name)

    rem_prior = [p for p in sorted(prior) if p not in used_prior]
    rem_curr = [c for c in sorted(curr) if c not in used_curr]

    # Stage 2: unique non-zero closing == opening match within same group.
    for c_name in list(rem_curr):
        c_grp, c_open = curr[c_name]
        if c_open == 0:
            continue
        hits = [
            p
            for p in rem_prior
            if p not in used_prior
            and normalize_text(prior[p][0]) == normalize_text(c_grp)
            and prior[p][1] == c_open
        ]
        if len(hits) == 1:
            p_hit = hits[0]
            matches.append(LedgerIdentityMatch(p_hit, c_name, "LINKED_BY_BALANCE"))
            used_prior.add(p_hit)
            used_curr.add(c_name)

    for c_name in sorted(curr):
        if c_name not in used_curr:
            matches.append(LedgerIdentityMatch(None, c_name, "NEW_LEDGER"))
    for p_name in sorted(prior):
        if p_name not in used_prior and prior[p_name][1] != 0:
            matches.append(LedgerIdentityMatch(p_name, None, "DROPPED_WITH_BALANCE"))
    return matches


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    workspace_id: str
    ws_hash: str
    periods: tuple[str, ...]
    comparatives: dict[str, dict[str, int]]
    yoy_flags: dict[str, dict[str, bool]]
    derived_cf_closing_cash_minor: int | None
    unclassified_movement_minor: int
    approval_blocked: bool
    basis_badges: dict[str, str] = field(default_factory=dict)


class Stitcher:
    """Pure P9.7 stitcher producing ``WorkspaceSnapshot`` with derived indirect Cash Flow."""

    @staticmethod
    def stitch(
        workspace_id: str,
        bindings: Sequence[SlotBinding],
        *,
        pat_minor: int = 0,
        depreciation_minor: int = 0,
        delta_working_capital_minor: int = 0,
        capex_minor: int = 0,
        financing_minor: int = 0,
        opening_cash_minor: int | None = None,
        actual_closing_cash_minor: int | None = None,
    ) -> WorkspaceSnapshot:
        primaries = sorted(
            (b for b in bindings if b.role == "PRIMARY"),
            key=lambda b: b.fy_label,
        )
        ws_hash = compute_ws_hash(primaries)
        comparatives = {b.fy_label: dict(b.closing_postings) for b in primaries}
        basis_badges = {b.fy_label: b.basis for b in primaries}
        yoy_flags: dict[str, dict[str, bool]] = {}
        for idx in range(1, len(primaries)):
            prev = primaries[idx - 1].closing_postings
            curr = primaries[idx].closing_postings
            row_flags: dict[str, bool] = {}
            for key, c_val in curr.items():
                p_val = prev.get(key, 0)
                if p_val != 0:
                    pct = abs(Decimal(c_val - p_val)) / abs(Decimal(p_val))
                    if pct > Decimal("0.25"):
                        row_flags[key] = True
            yoy_flags[primaries[idx].fy_label] = row_flags

        derived_close: int | None = None
        unclassified = 0
        if opening_cash_minor is not None:
            cfo = pat_minor + depreciation_minor + delta_working_capital_minor
            derived_close = opening_cash_minor + cfo + capex_minor + financing_minor
            if actual_closing_cash_minor is not None:
                unclassified = actual_closing_cash_minor - derived_close

        return WorkspaceSnapshot(
            workspace_id=workspace_id,
            ws_hash=ws_hash,
            periods=tuple(b.fy_label for b in primaries),
            comparatives=comparatives,
            yoy_flags=yoy_flags,
            derived_cf_closing_cash_minor=derived_close,
            unclassified_movement_minor=unclassified,
            approval_blocked=(unclassified != 0),
            basis_badges=basis_badges,
        )
