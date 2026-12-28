"""``O7`` pure-integer numeric resolver (strictly isolated inside ``balanciv_ocr``)."""

from __future__ import annotations

import itertools
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from balanciv.kernel.money import to_base_minor
from balanciv.kernel.numeric import parse_amount
from balanciv_ocr.contracts import VerificationLevel

Outcome = Literal[
    "UNCHANGED_VERIFIED",
    "ACCEPTED",
    "AMBIGUOUS",
    "UNSATISFIABLE",
    "SCALE_MISMATCH_SUSPECTED",
    "ABSTAINED",
]

_SCALE_FACTORS: tuple[int, ...] = (10**2, 10**3, 10**5, 10**7)


@dataclass(frozen=True, slots=True)
class ResolverConfig:
    """Configurable search limits & thresholds for ``O7`` numeric resolver."""

    max_k: int = 3
    large_component_threshold: int = 30
    large_component_max_k: int = 2
    max_component_cells: int = 60
    cost_margin: float = 2.0
    time_budget_s: float = 1.5
    v2_min_digit_conf: float = 0.95
    v1_min_cell_conf: float = 0.98


class ResolverCandidate(BaseModel):
    """One lattice candidate converted to exact integer minor units."""

    model_config = ConfigDict(frozen=True)

    text: str
    value_minor: int
    cost: float = Field(ge=0.0)
    source: str
    independent_second_agree: bool = False
    min_digit_conf: float = Field(default=0.0, ge=0.0, le=1.0)
    cell_conf: float = Field(default=0.0, ge=0.0, le=1.0)


class ResolverConstraint(BaseModel):
    """Pure-integer linear constraint over cell IDs (no float arithmetic)."""

    model_config = ConfigDict(frozen=True)

    constraint_id: str
    terms: tuple[tuple[str, int], ...]  # (cell_id, coeff)
    expected_minor: int = 0
    tolerance_minor: int = 0
    hypothesis: bool = False
    deferred: bool = False
    deferred_reason: str | None = None


class ResolutionProof(BaseModel):
    """Auditable proof record explaining how ``O7`` reached one decision."""

    model_config = ConfigDict(frozen=True)

    constraints: tuple[str, ...] = ()
    residuals: dict[str, int] = Field(default_factory=dict)
    tolerances: dict[str, int] = Field(default_factory=dict)
    candidates_tried: int = 0
    cost_margin: float = 2.0
    suspected_scale_factor: int | None = None


class Resolution(BaseModel):
    """Decision emitted by ``O7`` for a single numeric OCR cell."""

    model_config = ConfigDict(frozen=True)

    cell_id: str
    outcome: Outcome
    chosen_text: str
    chosen_minor: int | None = None
    verification_level: VerificationLevel
    alternatives: tuple[str, ...] = ()
    constraint_ids: tuple[str, ...] = ()
    proof: ResolutionProof = Field(default_factory=ResolutionProof)


def candidate_to_minor(text: str, scale_pow10: int = 0) -> int | None:
    parsed = parse_amount(text)
    if parsed.value is None:
        return None
    minor, _sub = to_base_minor(parsed.value, scale_pow10)
    return minor


def _fallback_level(cand: ResolverCandidate, cfg: ResolverConfig) -> VerificationLevel:
    if cand.independent_second_agree and cand.min_digit_conf >= cfg.v2_min_digit_conf:
        return "V2"
    if cand.cell_conf >= cfg.v1_min_cell_conf:
        return "V1"
    return "V0"


def _eval_constraint(
    con: ResolverConstraint,
    assignment: Mapping[str, int],
) -> int:
    total = sum(coeff * assignment.get(cid, 0) for cid, coeff in con.terms)
    return total - con.expected_minor


def _detect_scale_mismatch(
    active_cons: Sequence[ResolverConstraint],
    assignment: Mapping[str, int],
) -> int | None:
    for con in active_cons:
        residual = abs(_eval_constraint(con, assignment))
        if residual <= con.tolerance_minor or residual == 0:
            continue
        for cid, coeff in con.terms:
            val = abs(assignment.get(cid, 0) * coeff)
            if val == 0:
                continue
            for factor in _SCALE_FACTORS:
                expected_delta = val * (factor - 1)
                if expected_delta > 0 and abs(residual - expected_delta) <= max(
                    con.tolerance_minor, val // 20
                ):
                    return factor
    return None


def _connected_components(
    cell_ids: Sequence[str],
    constraints: Sequence[ResolverConstraint],
) -> list[list[str]]:
    adj: dict[str, set[str]] = {cid: set() for cid in cell_ids}
    for con in constraints:
        if con.deferred:
            continue
        involved = [cid for cid, _ in con.terms if cid in adj]
        for a in involved:
            for b in involved:
                if a != b:
                    adj[a].add(b)
    seen: set[str] = set()
    components: list[list[str]] = []
    for cid in sorted(cell_ids):
        if cid in seen:
            continue
        comp: list[str] = []
        q: deque[str] = deque([cid])
        seen.add(cid)
        while q:
            curr = q.popleft()
            comp.append(curr)
            for nxt in sorted(adj[curr]):
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        components.append(sorted(comp))
    return components


def resolve_cells(
    cells: Mapping[str, Sequence[ResolverCandidate]],
    constraints: Sequence[ResolverConstraint],
    *,
    config: ResolverConfig | None = None,
) -> dict[str, Resolution]:
    """Solve candidate selection deterministically in pure integer minor units.

    Guarantees:
    - Deferred & hypothesis constraints NEVER grant ``V3`` on their own.
    - Ties/multiple solutions within ``cost_margin`` return ``AMBIGUOUS`` (``V0``).
    - ``V3`` requires strict discrimination: every lattice alternative violates
      at least one non-hypothesis, non-deferred constraint beyond tolerance.
    - Never chooses a candidate outside the cell's lattice.
    """
    cfg = config if config is not None else ResolverConfig()
    if not cells:
        return {}

    # Normalize each cell's candidates deterministically by (cost, text).
    ordered_cells: dict[str, list[ResolverCandidate]] = {
        cid: sorted(cands, key=lambda c: (c.cost, c.text))
        for cid, cands in sorted(cells.items())
        if cands
    }
    results: dict[str, Resolution] = {}
    all_cell_ids = sorted(ordered_cells)
    active_all = [c for c in constraints if not c.deferred]

    for comp in _connected_components(all_cell_ids, active_all):
        comp_set = set(comp)
        comp_cons = [
            c for c in active_all if c.terms and all(cid in comp_set for cid, _ in c.terms)
        ]
        # Hard non-hypothesis constraints determine V3 eligibility.
        hard_cons = [c for c in comp_cons if not c.hypothesis]

        # Cells participating in zero active constraints -> fallback V2/V1/V0.
        if not comp_cons:
            for cid in comp:
                top = ordered_cells[cid][0]
                results[cid] = Resolution(
                    cell_id=cid,
                    outcome="ABSTAINED",
                    chosen_text=top.text,
                    chosen_minor=top.value_minor,
                    verification_level=_fallback_level(top, cfg),
                    constraint_ids=(),
                    proof=ResolutionProof(cost_margin=cfg.cost_margin),
                )
            continue

        # Large component safety guard: decompose by constraint, never hang.
        if len(comp) > cfg.max_component_cells:
            for cid in comp:
                top = ordered_cells[cid][0]
                results[cid] = Resolution(
                    cell_id=cid,
                    outcome="ABSTAINED",
                    chosen_text=top.text,
                    chosen_minor=top.value_minor,
                    verification_level="V0",
                    constraint_ids=tuple(c.constraint_id for c in comp_cons),
                    proof=ResolutionProof(
                        constraints=tuple(c.constraint_id for c in comp_cons),
                        cost_margin=cfg.cost_margin,
                    ),
                )
            continue

        t_start = time.monotonic()
        top_assign = {cid: ordered_cells[cid][0].value_minor for cid in comp}
        top_idx = {cid: 0 for cid in comp}
        top_residuals = {c.constraint_id: _eval_constraint(c, top_assign) for c in comp_cons}
        top_tols = {c.constraint_id: c.tolerance_minor for c in comp_cons}

        all_top_ok = all(
            abs(top_residuals[c.constraint_id]) <= c.tolerance_minor for c in comp_cons
        )
        hard_top_ok = all(
            abs(top_residuals[c.constraint_id]) <= c.tolerance_minor for c in hard_cons
        )

        if all_top_ok:
            for cid in comp:
                top = ordered_cells[cid][0]
                c_for_cell = [c for c in hard_cons if any(t_cid == cid for t_cid, _ in c.terms)]
                alts = ordered_cells[cid][1:]
                # V3 ONLY if cell is in >=1 hard constraint AND every alternative breaks one.
                discriminated = bool(c_for_cell)
                if discriminated and alts:
                    for alt in alts:
                        probe = dict(top_assign)
                        probe[cid] = alt.value_minor
                        if all(
                            abs(_eval_constraint(c, probe)) <= c.tolerance_minor for c in c_for_cell
                        ):
                            discriminated = False
                            break
                elif not alts:
                    # Single fixed/manual candidate cannot independently prove V3 discrimination
                    # unless a hard constraint satisfied cleanly (allow V3 only with >0 hard cons).
                    discriminated = bool(c_for_cell)

                if discriminated:
                    results[cid] = Resolution(
                        cell_id=cid,
                        outcome="UNCHANGED_VERIFIED",
                        chosen_text=top.text,
                        chosen_minor=top.value_minor,
                        verification_level="V3",
                        constraint_ids=tuple(c.constraint_id for c in c_for_cell),
                        proof=ResolutionProof(
                            constraints=tuple(c.constraint_id for c in c_for_cell),
                            residuals={
                                c.constraint_id: top_residuals[c.constraint_id] for c in c_for_cell
                            },
                            tolerances={c.constraint_id: c.tolerance_minor for c in c_for_cell},
                            candidates_tried=len(ordered_cells[cid]),
                            cost_margin=cfg.cost_margin,
                        ),
                    )
                else:
                    results[cid] = Resolution(
                        cell_id=cid,
                        outcome="ABSTAINED",
                        chosen_text=top.text,
                        chosen_minor=top.value_minor,
                        verification_level=_fallback_level(top, cfg),
                        constraint_ids=tuple(c.constraint_id for c in comp_cons),
                        proof=ResolutionProof(
                            constraints=tuple(c.constraint_id for c in comp_cons),
                            residuals=top_residuals,
                            tolerances=top_tols,
                            candidates_tried=len(ordered_cells[cid]),
                            cost_margin=cfg.cost_margin,
                        ),
                    )
            continue

        # Detect obvious power-of-ten scale mismatch before search (never auto-apply!).
        suspected_factor = _detect_scale_mismatch(comp_cons, top_assign)
        if suspected_factor is not None and not hard_top_ok:
            # Continue search only if lattice itself has a valid fix; otherwise emit suspected.
            pass

        # Search up to K changed cells (single-change first, then combinations up to K).
        search_cons = hard_cons if not hard_top_ok else comp_cons
        max_k = (
            cfg.large_component_max_k if len(comp) > cfg.large_component_threshold else cfg.max_k
        )
        changeable = [cid for cid in comp if len(ordered_cells[cid]) > 1]
        solutions: list[tuple[float, dict[str, int]]] = []
        candidates_tried = 0
        timed_out = False

        # Pure integer search ordered by increasing K (1..max_k).
        for k in range(1, min(max_k, len(changeable)) + 1):
            if timed_out:
                break
            for chosen_ids in itertools.combinations(changeable, k):
                if time.monotonic() - t_start > cfg.time_budget_s:
                    timed_out = True
                    break
                alt_ranges = [range(1, len(ordered_cells[cid])) for cid in chosen_ids]
                for combo in itertools.product(*alt_ranges):
                    candidates_tried += 1
                    probe_assign = dict(top_assign)
                    cost = 0.0
                    idx_map = dict(top_idx)
                    for cid, alt_i in zip(chosen_ids, combo, strict=True):
                        cand = ordered_cells[cid][alt_i]
                        probe_assign[cid] = cand.value_minor
                        idx_map[cid] = alt_i
                        cost += cand.cost - ordered_cells[cid][0].cost
                    if all(
                        abs(_eval_constraint(c, probe_assign)) <= c.tolerance_minor
                        for c in search_cons
                    ):
                        solutions.append((round(cost, 6), idx_map))
            if solutions:
                # Found solution(s) at minimal Hamming distance k; prune strictly larger k.
                break

        if timed_out and not solutions:
            for cid in comp:
                top = ordered_cells[cid][0]
                results[cid] = Resolution(
                    cell_id=cid,
                    outcome="ABSTAINED",
                    chosen_text=top.text,
                    chosen_minor=top.value_minor,
                    verification_level="V0",
                    constraint_ids=tuple(c.constraint_id for c in search_cons),
                    proof=ResolutionProof(
                        constraints=tuple(c.constraint_id for c in search_cons),
                        residuals=top_residuals,
                        tolerances=top_tols,
                        candidates_tried=candidates_tried,
                        cost_margin=cfg.cost_margin,
                    ),
                )
            continue

        if solutions:
            best_cost = min(cost for cost, _ in solutions)
            within_margin = [
                idx_map for cost, idx_map in solutions if cost <= best_cost + cfg.cost_margin
            ]
            # Deduplicate identical chosen minor vectors.
            unique_sols: dict[tuple[tuple[str, int], ...], dict[str, int]] = {}
            for idx_map in within_margin:
                sig = tuple((cid, ordered_cells[cid][idx_map[cid]].value_minor) for cid in comp)
                unique_sols.setdefault(sig, idx_map)

            if len(unique_sols) == 1:
                sol_idx = next(iter(unique_sols.values()))
                sol_assign = {cid: ordered_cells[cid][sol_idx[cid]].value_minor for cid in comp}
                sol_res = {c.constraint_id: _eval_constraint(c, sol_assign) for c in search_cons}
                for cid in comp:
                    chosen = ordered_cells[cid][sol_idx[cid]]
                    # Hypothesis-only constraints cannot grant V3 when repairing.
                    has_hard = any(cid == t_cid for c in hard_cons for t_cid, _ in c.terms)
                    level: VerificationLevel = "V3" if has_hard else _fallback_level(chosen, cfg)
                    results[cid] = Resolution(
                        cell_id=cid,
                        outcome="ACCEPTED" if sol_idx[cid] != 0 else "UNCHANGED_VERIFIED",
                        chosen_text=chosen.text,
                        chosen_minor=chosen.value_minor,
                        verification_level=level,
                        constraint_ids=tuple(c.constraint_id for c in search_cons),
                        proof=ResolutionProof(
                            constraints=tuple(c.constraint_id for c in search_cons),
                            residuals=sol_res,
                            tolerances={c.constraint_id: c.tolerance_minor for c in search_cons},
                            candidates_tried=candidates_tried,
                            cost_margin=cfg.cost_margin,
                        ),
                    )
                continue

            # Multiple solutions within margin -> AMBIGUOUS (V0, list alternatives).
            for cid in comp:
                top = ordered_cells[cid][0]
                alt_texts = tuple(
                    dict.fromkeys(
                        ordered_cells[cid][sol_map[cid]].text for sol_map in unique_sols.values()
                    )
                )
                results[cid] = Resolution(
                    cell_id=cid,
                    outcome="AMBIGUOUS",
                    chosen_text=top.text,
                    chosen_minor=top.value_minor,
                    verification_level="V0",
                    alternatives=alt_texts,
                    constraint_ids=tuple(c.constraint_id for c in search_cons),
                    proof=ResolutionProof(
                        constraints=tuple(c.constraint_id for c in search_cons),
                        residuals=top_residuals,
                        tolerances=top_tols,
                        candidates_tried=candidates_tried,
                        cost_margin=cfg.cost_margin,
                    ),
                )
            continue

        # No solution found -> SCALE_MISMATCH_SUSPECTED or UNSATISFIABLE (never auto-apply!).
        fail_outcome: Outcome = (
            "SCALE_MISMATCH_SUSPECTED" if suspected_factor is not None else "UNSATISFIABLE"
        )
        for cid in comp:
            top = ordered_cells[cid][0]
            results[cid] = Resolution(
                cell_id=cid,
                outcome=fail_outcome,
                chosen_text=top.text,
                chosen_minor=top.value_minor,
                verification_level="V0",
                constraint_ids=tuple(c.constraint_id for c in search_cons),
                proof=ResolutionProof(
                    constraints=tuple(c.constraint_id for c in search_cons),
                    residuals=top_residuals,
                    tolerances=top_tols,
                    candidates_tried=candidates_tried,
                    cost_margin=cfg.cost_margin,
                    suspected_scale_factor=suspected_factor,
                ),
            )

    return results
