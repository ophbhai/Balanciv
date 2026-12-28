"""``ConstraintSet`` builder with exact R11 interval tolerance & bounded 2-round resolve."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from balanciv.compiler.models import (
    AMOUNT_ROLES,
    CREDIT_ROLES,
    DEBIT_ROLES,
    ColumnAssignment,
    CompiledConstraint,
    CompiledDocument,
    DocMode,
    OcrResolveClient,
    TypedRow,
)


def compute_interval_tolerance_minor(
    terms: Sequence[tuple[str, int]],
    quanta_minor: Mapping[str, int],
) -> int:
    """Exact R11 half-quantum interval tolerance (zero float math)."""
    weighted = sum(abs(coeff) * quanta_minor.get(cid, 0) for cid, coeff in terms)
    return (weighted + 1) // 2


def build_tie_constraint(
    *,
    constraint_id: str,
    label: str,
    lhs_terms: Sequence[tuple[str, int]],
    rhs_terms: Sequence[tuple[str, int]],
    quanta_minor: Mapping[str, int],
    values_minor: Mapping[str, int] | None = None,
    scale_unclear_cells: set[str] | None = None,
) -> CompiledConstraint:
    """Build a cross-table / mixed-scale ``TIE`` constraint using R11 half-quantum tolerance."""
    terms: list[tuple[str, int]] = [(k, c) for k, c in lhs_terms]
    terms.extend((k, -c) for k, c in rhs_terms)
    tol_minor = compute_interval_tolerance_minor(terms, quanta_minor)

    unclear = bool(scale_unclear_cells and any(k in scale_unclear_cells for k, _ in terms))
    if unclear:
        return CompiledConstraint(
            constraint_id=constraint_id,
            kind="TIE",
            label=label,
            terms=tuple(terms),
            expected_minor=0,
            tolerance_minor=tol_minor,
            hypothesis=False,
            deferred=True,
            deferred_reason="SCALE_UNCLEAR",
            satisfies=None,
        )

    satisfies: bool | None = None
    if values_minor is not None and all(k in values_minor for k, _ in terms):
        lhs_minus_rhs = sum(values_minor[k] * c for k, c in terms)
        satisfies = abs(lhs_minus_rhs) <= tol_minor
    return CompiledConstraint(
        constraint_id=constraint_id,
        kind="TIE",
        label=label,
        terms=tuple(terms),
        expected_minor=0,
        tolerance_minor=tol_minor,
        hypothesis=False,
        deferred=False,
        satisfies=satisfies,
    )


def build_constraints(
    rows: Sequence[TypedRow],
    columns: Sequence[ColumnAssignment],
    *,
    doc_mode: DocMode,
    sheet_or_page: str,
    has_scale_conflict: bool = False,
) -> tuple[CompiledConstraint, ...]:
    """Build integer-paise ``SUM`` and ``COLSUM`` constraints for one compiled table."""
    constraints: list[CompiledConstraint] = []
    quanta_map: dict[str, int] = {}
    values_map: dict[str, int] = {}
    unclear_ids: set[str] = set()
    rows_by_num: dict[int, TypedRow] = {}
    for row in rows:
        rows_by_num[row.row_num] = row
        for cell in row.cells:
            quanta_map[cell.cell_id] = cell.quantum_minor
            if cell.amount_minor is not None:
                values_map[cell.cell_id] = cell.amount_minor
            if cell.scale_unclear or has_scale_conflict:
                unclear_ids.add(cell.cell_id)

    amount_cols = [c.col for c in columns if c.role in AMOUNT_ROLES]

    # SUM constraints for SUBTOTAL / GRAND_TOTAL / UNVERIFIED total-labelled rows.
    for row in rows:
        if row.row_type not in {"SUBTOTAL", "GRAND_TOTAL", "UNVERIFIED"}:
            continue
        if not row.block_rows:
            continue
        target_by_col = {c.col: c for c in row.cells if c.role in AMOUNT_ROLES}
        for col in amount_cols:
            t_cell = target_by_col.get(col)
            if t_cell is None or t_cell.amount_minor is None:
                continue
            terms: list[tuple[str, int]] = [(t_cell.cell_id, 1)]
            for b_rnum in row.block_rows:
                brow = rows_by_num.get(b_rnum)
                if brow is None:
                    continue
                b_cell = next((c for c in brow.cells if c.col == col), None)
                if b_cell is not None and b_cell.amount_minor is not None:
                    terms.append((b_cell.cell_id, -1))
            if len(terms) < 2:
                continue
            tol = compute_interval_tolerance_minor(terms, quanta_map)
            deferred = any(cid in unclear_ids for cid, _ in terms)
            satisfies: bool | None = None
            if not deferred:
                residual = sum(values_map.get(cid, 0) * coeff for cid, coeff in terms)
                satisfies = abs(residual) <= tol
            constraints.append(
                CompiledConstraint(
                    constraint_id=f"sum_{sheet_or_page}_r{row.row_num}_c{col}",
                    kind="SUM",
                    label=f"{row.label} (col {col})",
                    terms=tuple(terms),
                    expected_minor=0,
                    tolerance_minor=tol,
                    hypothesis=(row.subtotal_verified is None or row.row_type == "UNVERIFIED"),
                    deferred=deferred,
                    deferred_reason="SCALE_UNCLEAR" if deferred else None,
                    satisfies=satisfies,
                )
            )

    # COLSUM constraint for Trial Balance Dr/Cr balance check.
    if doc_mode == "TRIAL_BALANCE":
        dr_col = next((c.col for c in columns if c.role in DEBIT_ROLES), None)
        cr_col = next((c.col for c in columns if c.role in CREDIT_ROLES), None)
        if dr_col is not None and cr_col is not None:
            tb_terms: list[tuple[str, int]] = []
            for row in rows:
                if row.row_type != "LEDGER" or not row.is_aggregatable:
                    continue
                for cell in row.cells:
                    if cell.col == dr_col and cell.amount_minor is not None:
                        tb_terms.append((cell.cell_id, 1))
                    elif cell.col == cr_col and cell.amount_minor is not None:
                        tb_terms.append((cell.cell_id, -1))
            if tb_terms:
                tol = compute_interval_tolerance_minor(tb_terms, quanta_map)
                deferred = any(cid in unclear_ids for cid, _ in tb_terms)
                satisfies_tb: bool | None = None
                if not deferred:
                    residual_tb = sum(values_map.get(cid, 0) * coeff for cid, coeff in tb_terms)
                    satisfies_tb = abs(residual_tb) <= tol
                constraints.append(
                    CompiledConstraint(
                        constraint_id=f"colsum_{sheet_or_page}_dr_cr",
                        kind="COLSUM",
                        label=f"Trial Balance Dr/Cr ({sheet_or_page})",
                        terms=tuple(tb_terms),
                        expected_minor=0,
                        tolerance_minor=tol,
                        hypothesis=False,
                        deferred=deferred,
                        deferred_reason="SCALE_UNCLEAR" if deferred else None,
                        satisfies=satisfies_tb,
                    )
                )

    return tuple(constraints)


def run_bounded_ocr_resolve(
    compile_fn: Callable[[], CompiledDocument],
    ocr_client: OcrResolveClient | None,
    *,
    max_rounds: int = 2,
) -> tuple[CompiledDocument, int]:
    """Bounded P7-ready resolve hook (max 2 rounds per table, never loops unbounded)."""
    capped_rounds = max(0, min(max_rounds, 2))
    doc = compile_fn()
    if ocr_client is None or capped_rounds == 0:
        return doc, 0

    rounds_executed = 0
    for round_num in range(1, capped_rounds + 1):
        unresolved_any = False
        for tbl in doc.tables:
            flagged_rows = [
                f.row
                for f in tbl.flags
                if f.code in {"SUBTOTAL_MISMATCH", "SCALE_UNCLEAR"} and f.row is not None
            ]
            if not flagged_rows:
                continue
            unresolved_cells: list[dict[str, Any]] = [
                {"row": r, "table_id": tbl.table_id} for r in flagged_rows
            ]
            responses = ocr_client.resolve(
                table_id=tbl.table_id,
                unresolved_cells=unresolved_cells,
                round_num=round_num,
            )
            if responses:
                unresolved_any = True
        if not unresolved_any:
            break
        rounds_executed = round_num
        doc = compile_fn()
    return doc, rounds_executed
