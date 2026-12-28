"""Auditable ``NullPolicyEngine`` (R20: ``TB_PAIRED_DASH_AS_ZERO`` & ``PS_DASH_AS_NIL``)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from balanciv.compiler.models import (
    AMOUNT_ROLES,
    CREDIT_ROLES,
    DEBIT_ROLES,
    ColumnAssignment,
    CompilerFlag,
    DashPolicy,
    DocMode,
    NullPolicySummary,
    TypedCell,
    TypedRow,
)

TB_POLICY_ID = "TB_PAIRED_DASH_AS_ZERO"
PS_POLICY_ID = "PS_DASH_AS_NIL"
POLICY_VERSION = "1.0"


def _find_dr_cr_pair(columns: Sequence[ColumnAssignment]) -> tuple[int, int] | None:
    dr_cols = [c.col for c in columns if c.role in DEBIT_ROLES]
    cr_cols = [c.col for c in columns if c.role in CREDIT_ROLES]
    if not dr_cols or not cr_cols:
        return None
    # Match exact plain debit/credit first, else closing, else opening.
    for dr_role, cr_role in (
        ("debit", "credit"),
        ("closing_debit", "closing_credit"),
        ("opening_debit", "opening_credit"),
    ):
        d_hit = next((c.col for c in columns if c.role == dr_role), None)
        c_hit = next((c.col for c in columns if c.role == cr_role), None)
        if d_hit is not None and c_hit is not None:
            return d_hit, c_hit
    return dr_cols[0], cr_cols[0]


def _replace_cell(cell: TypedCell, **updates: object) -> TypedCell:
    return TypedCell(
        cell_id=cell.cell_id,
        col=cell.col,
        role=cell.role,
        raw_text=cell.raw_text,
        value_kind=cell.value_kind,
        parsed_decimal=updates.get("parsed_decimal", cell.parsed_decimal),  # type: ignore[arg-type]
        amount_minor=updates.get("amount_minor", cell.amount_minor),  # type: ignore[arg-type]
        quantum_minor=cell.quantum_minor,
        had_subpaise=cell.had_subpaise,
        null_reason=cell.null_reason,
        resolved_as=updates.get("resolved_as", cell.resolved_as),  # type: ignore[arg-type]
        policy_id=updates.get("policy_id", cell.policy_id),  # type: ignore[arg-type]
        policy_version=updates.get("policy_version", cell.policy_version),  # type: ignore[arg-type]
        scale_pow10=cell.scale_pow10,
        scale_level=cell.scale_level,
        scale_source=cell.scale_source,
        scale_unclear=cell.scale_unclear,
        verification_level=cell.verification_level,
        level_basis=cell.level_basis,
        side=cell.side,
    )


def apply_null_policy(
    rows: Sequence[TypedRow],
    columns: Sequence[ColumnAssignment],
    *,
    doc_mode: DocMode,
    dash_policy: DashPolicy = "AUTO",
    sheet_or_page: str = "",
) -> tuple[tuple[TypedRow, ...], NullPolicySummary | None, list[CompilerFlag]]:
    """Apply auditable dash-to-zero policies without touching HEADER/SUBTOTAL/GRAND_TOTAL/MEMO."""
    flags: list[CompilerFlag] = []
    if dash_policy == "OFF":
        return tuple(rows), None, flags

    if doc_mode == "TRIAL_BALANCE":
        pair = _find_dr_cr_pair(columns)
        if pair is None:
            return tuple(rows), None, flags
        dr_col, cr_col = pair

        # AUTO convention detection across LEDGER rows with exactly one numeric side.
        single_side_total = 0
        dash_opposite = 0
        for row in rows:
            if row.row_type != "LEDGER":
                continue
            cmap = {c.col: c for c in row.cells}
            dc = cmap.get(dr_col)
            cc = cmap.get(cr_col)
            d_num = dc is not None and dc.amount_minor is not None
            c_num = cc is not None and cc.amount_minor is not None
            if d_num ^ c_num:
                single_side_total += 1
                other = cc if d_num else dc
                if other is not None and other.null_reason == "DASH":
                    dash_opposite += 1

        convention_stat = (
            (Decimal(dash_opposite) / Decimal(single_side_total)).quantize(Decimal("0.01"))
            if single_side_total > 0
            else Decimal("0")
        )
        # Exact integer check: dash_opposite / single_side_total >= 90% with min 5 rows.
        auto_active = single_side_total >= 5 and (dash_opposite * 10 >= single_side_total * 9)
        policy_active = (dash_policy == "ALWAYS") or auto_active
        if not policy_active:
            return tuple(rows), None, flags

        applied_count = 0
        zero_balance_rows = 0
        missing_count = 0
        ambiguous_count = 0
        sample_rows: list[int] = []
        updated_rows: list[TypedRow] = []

        for row in rows:
            # NEVER apply policy to HEADER, SUBTOTAL, GRAND_TOTAL, MEMO, or non-LEDGER rows.
            if row.row_type != "LEDGER":
                updated_rows.append(row)
                continue
            cmap = {c.col: c for c in row.cells}
            dc = cmap.get(dr_col)
            cc = cmap.get(cr_col)
            d_num = dc is not None and dc.amount_minor is not None
            c_num = cc is not None and cc.amount_minor is not None
            d_nr = dc.null_reason if dc is not None else "EMPTY"
            c_nr = cc.null_reason if cc is not None else "EMPTY"

            new_cells = dict(cmap)
            # Case: (DASH, DASH) -> both zero + INFO "zero-balance ledger".
            if d_nr == "DASH" and c_nr == "DASH" and dc is not None and cc is not None:
                new_cells[dr_col] = _replace_cell(
                    dc,
                    parsed_decimal=Decimal("0"),
                    amount_minor=0,
                    resolved_as="ZERO_BY_POLICY",
                    policy_id=TB_POLICY_ID,
                    policy_version=POLICY_VERSION,
                )
                new_cells[cr_col] = _replace_cell(
                    cc,
                    parsed_decimal=Decimal("0"),
                    amount_minor=0,
                    resolved_as="ZERO_BY_POLICY",
                    policy_id=TB_POLICY_ID,
                    policy_version=POLICY_VERSION,
                )
                applied_count += 2
                zero_balance_rows += 1
                if len(sample_rows) < 5:
                    sample_rows.append(row.row_num)
                flags.append(
                    CompilerFlag(
                        code="ZERO_BALANCE_LEDGER",
                        severity="INFO",
                        message=(
                            f"Row {row.row_num} ({row.label!r}): zero-balance ledger "
                            "(both sides DASH)."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                    )
                )
            elif d_num and c_nr == "DASH" and cc is not None:
                new_cells[cr_col] = _replace_cell(
                    cc,
                    parsed_decimal=Decimal("0"),
                    amount_minor=0,
                    resolved_as="ZERO_BY_POLICY",
                    policy_id=TB_POLICY_ID,
                    policy_version=POLICY_VERSION,
                )
                applied_count += 1
                if len(sample_rows) < 5:
                    sample_rows.append(row.row_num)
            elif c_num and d_nr == "DASH" and dc is not None:
                new_cells[dr_col] = _replace_cell(
                    dc,
                    parsed_decimal=Decimal("0"),
                    amount_minor=0,
                    resolved_as="ZERO_BY_POLICY",
                    policy_id=TB_POLICY_ID,
                    policy_version=POLICY_VERSION,
                )
                applied_count += 1
                if len(sample_rows) < 5:
                    sample_rows.append(row.row_num)
            elif (d_num and c_nr == "EMPTY") or (c_num and d_nr == "EMPTY"):
                missing_count += 1
                flags.append(
                    CompilerFlag(
                        code="MISSING",
                        severity="WARNING",
                        message=(
                            f"Row {row.row_num} ({row.label!r}): blank cell opposite numeric "
                            "side while paired-dash convention is active."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                        col=cr_col if d_num else dr_col,
                    )
                )
            elif (d_num and c_nr == "NA") or (c_num and d_nr == "NA"):
                ambiguous_count += 1
                flags.append(
                    CompilerFlag(
                        code="FORMAT_AMBIGUOUS",
                        severity="WARNING",
                        message=(
                            f"Row {row.row_num} ({row.label!r}): N/A token opposite numeric "
                            "side; NOT converted to zero."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                        col=cr_col if d_num else dr_col,
                    )
                )
            elif (
                not d_num
                and not c_num
                and d_nr == "EMPTY"
                and c_nr == "EMPTY"
                and row.label.strip()
            ):
                missing_count += 1
                flags.append(
                    CompilerFlag(
                        code="MISSING",
                        severity="WARNING",
                        message=(
                            f"Row {row.row_num} ({row.label!r}): ledger row has empty "
                            "Dr/Cr cells."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                    )
                )

            ordered_cells = tuple(new_cells[c] for c in sorted(new_cells))
            updated_rows.append(
                TypedRow(
                    row_id=row.row_id,
                    sheet_or_page=row.sheet_or_page,
                    row_num=row.row_num,
                    source_rows=row.source_rows,
                    label=row.label,
                    row_type=row.row_type,
                    value_kind=row.value_kind,
                    account_code=row.account_code,
                    account_group=row.account_group,
                    note_ref=row.note_ref,
                    section=row.section,
                    cells=ordered_cells,
                    subtotal_verified=row.subtotal_verified,
                    is_aggregatable=row.is_aggregatable,
                    block_rows=row.block_rows,
                )
            )

        summary = NullPolicySummary(
            policy_id=TB_POLICY_ID,
            policy_version=POLICY_VERSION,
            mode=doc_mode,
            applied_count=applied_count,
            zero_balance_rows=zero_balance_rows,
            missing_count=missing_count,
            ambiguous_count=ambiguous_count,
            convention_stat=convention_stat,
            sample_rows=tuple(sample_rows),
        )
        flags.append(
            CompilerFlag(
                code="TB-018",
                severity="INFO",
                message=(
                    f"{TB_POLICY_ID} applied {applied_count} dash-to-zero conversion(s) "
                    f"(convention={convention_stat}, zero_balance={zero_balance_rows}, "
                    f"missing={missing_count}, ambiguous={ambiguous_count})."
                ),
                sheet_or_page=sheet_or_page,
                details=summary.to_dict(),
            )
        )
        return tuple(updated_rows), summary, flags

    # PUBLISHED_STATEMENT: PS_DASH_AS_NIL converts DASH -> 0 ONLY if parent subtotal verifies!
    verified_child_rows: set[int] = set()
    for row in rows:
        if row.row_type in {"SUBTOTAL", "GRAND_TOTAL"} and row.subtotal_verified is True:
            verified_child_rows.update(row.block_rows)

    applied_ps = 0
    sample_ps: list[int] = []
    updated_ps: list[TypedRow] = []
    for row in rows:
        if row.row_type != "LEDGER" or row.row_num not in verified_child_rows:
            updated_ps.append(row)
            continue
        new_list: list[TypedCell] = []
        changed = False
        for cell in row.cells:
            if (
                cell.role in AMOUNT_ROLES
                and cell.null_reason == "DASH"
                and cell.amount_minor is None
            ):
                new_list.append(
                    _replace_cell(
                        cell,
                        parsed_decimal=Decimal("0"),
                        amount_minor=0,
                        resolved_as="ZERO_BY_POLICY",
                        policy_id=PS_POLICY_ID,
                        policy_version=POLICY_VERSION,
                    )
                )
                applied_ps += 1
                changed = True
            else:
                new_list.append(cell)
        if changed and len(sample_ps) < 5:
            sample_ps.append(row.row_num)
        updated_ps.append(
            TypedRow(
                row_id=row.row_id,
                sheet_or_page=row.sheet_or_page,
                row_num=row.row_num,
                source_rows=row.source_rows,
                label=row.label,
                row_type=row.row_type,
                value_kind=row.value_kind,
                account_code=row.account_code,
                account_group=row.account_group,
                note_ref=row.note_ref,
                section=row.section,
                cells=tuple(new_list),
                subtotal_verified=row.subtotal_verified,
                is_aggregatable=row.is_aggregatable,
                block_rows=row.block_rows,
            )
        )

    if applied_ps == 0:
        return tuple(updated_ps), None, flags

    ps_summary = NullPolicySummary(
        policy_id=PS_POLICY_ID,
        policy_version=POLICY_VERSION,
        mode=doc_mode,
        applied_count=applied_ps,
        zero_balance_rows=0,
        missing_count=0,
        ambiguous_count=0,
        convention_stat=Decimal("1.00"),
        sample_rows=tuple(sample_ps),
    )
    return tuple(updated_ps), ps_summary, flags
