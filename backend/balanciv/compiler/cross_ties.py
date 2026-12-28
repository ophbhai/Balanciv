"""``B4 <-> S-OCR`` two-round resolve protocol & cross-statement constraint builder (P7.3)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from balanciv.compiler.constraints import build_tie_constraint
from balanciv.compiler.models import CompiledConstraint


@dataclass(frozen=True, slots=True)
class CrossStatementAnchor:
    """Single canonical line anchor from one extracted statement for cross-statement ties."""

    statement_id: str
    cell_id: str
    key: str  # e.g. "closing_cash", "pbt", "depreciation", "finance_cost", "tax", "equity"
    amount_minor: int
    quantum_minor: int = 0
    scale_unclear: bool = False


def build_cross_statement_constraints(
    anchors: Sequence[CrossStatementAnchor],
) -> tuple[CompiledConstraint, ...]:
    """Build P7.3 cross-statement ties across BS, P&L, CF, SOCIE, and Notes."""
    by_stmt_key: dict[tuple[str, str], CrossStatementAnchor] = {
        (a.statement_id, a.key): a for a in anchors
    }
    values = {a.cell_id: a.amount_minor for a in anchors}
    quanta = {a.cell_id: a.quantum_minor for a in anchors}
    unclear = {a.cell_id for a in anchors if a.scale_unclear}

    pairs: tuple[tuple[str, str, str, str, str], ...] = (
        ("tie_cf_bs_cash", "CF closing cash == BS cash", "CF", "closing_cash", "BS"),
        ("tie_pnl_cf_pbt", "P&L PBT == CF start PBT", "PL", "pbt", "CF"),
        ("tie_pnl_cf_dep", "P&L depreciation == CF add-back", "PL", "depreciation", "CF"),
        ("tie_pnl_cf_fin", "P&L finance cost == CF add-back", "PL", "finance_cost", "CF"),
        ("tie_pnl_cf_tax", "P&L tax == CF tax", "PL", "tax", "CF"),
        ("tie_socie_bs_eq", "SOCIE closing == BS equity", "SOCIE", "equity", "BS"),
        ("tie_open_prev_close", "Opening == prior closing", "BS_CURR", "opening_cash", "BS_PRIOR"),
    )
    key_rhs_map = {
        "tie_cf_bs_cash": "cash",
        "tie_pnl_cf_pbt": "pbt",
        "tie_pnl_cf_dep": "depreciation",
        "tie_pnl_cf_fin": "finance_cost",
        "tie_pnl_cf_tax": "tax",
        "tie_socie_bs_eq": "equity",
        "tie_open_prev_close": "closing_cash",
    }

    built: list[CompiledConstraint] = []
    for cid, label, lhs_stmt, lhs_key, rhs_stmt in pairs:
        rhs_key = key_rhs_map[cid]
        lhs_a = by_stmt_key.get((lhs_stmt, lhs_key))
        rhs_a = by_stmt_key.get((rhs_stmt, rhs_key))
        if lhs_a is None or rhs_a is None:
            continue
        built.append(
            build_tie_constraint(
                constraint_id=cid,
                label=label,
                lhs_terms=((lhs_a.cell_id, 1),),
                rhs_terms=((rhs_a.cell_id, 1),),
                quanta_minor=quanta,
                values_minor=values,
                scale_unclear_cells=unclear,
            )
        )
    return tuple(built)


def run_two_round_resolve(
    *,
    table_id: str,
    constraints: Sequence[CompiledConstraint],
    resolve_fn: Callable[[str, Sequence[CompiledConstraint], int], list[dict[str, Any]]],
    manual_overrides: Mapping[str, str] | None = None,
    max_rounds: int = 2,
) -> dict[str, Any]:
    """Enforce bounded 2-round ``B4 <-> S-OCR`` resolve loop with audit records."""
    capped = max(1, min(max_rounds, 2))
    audit_events: list[dict[str, Any]] = []
    all_resolutions: list[dict[str, Any]] = []
    changed_cells: set[str] = set()

    for rnd in range(1, capped + 1):
        round_res = resolve_fn(table_id, constraints, rnd)
        audit_events.append(
            {
                "event": "RESOLVE_ROUND",
                "table_id": table_id,
                "round": rnd,
                "manual_override_count": len(manual_overrides or {}),
                "result_count": len(round_res),
            }
        )
        new_changes = {
            str(r["cell_id"])
            for r in round_res
            if r.get("outcome") == "ACCEPTED" and str(r["cell_id"]) not in changed_cells
        }
        all_resolutions = round_res
        if not new_changes:
            break
        changed_cells.update(new_changes)

    return {
        "table_id": table_id,
        "rounds_executed": len(audit_events),
        "changed_cells": sorted(changed_cells),
        "resolutions": all_resolutions,
        "audit_events": audit_events,
    }
