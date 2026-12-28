"""Public ``SemanticCompiler`` facade orchestrating Block ``B4`` in exact blueprint order."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from balanciv.compiler.column_roles import solve_column_roles
from balanciv.compiler.constraints import build_constraints, run_bounded_ocr_resolve
from balanciv.compiler.mode_detector import detect_document_mode
from balanciv.compiler.models import (
    AMOUNT_ROLES,
    CompiledConstraint,
    CompiledDocument,
    CompiledTable,
    CompilerFlag,
    DashPolicy,
    DocMode,
    GridLike,
    MemoFact,
    OcrResolveClient,
    TallyCalibrationResult,
    TextLineLike,
    TypedCell,
    TypedRow,
)
from balanciv.compiler.null_policy import apply_null_policy
from balanciv.compiler.row_typing import classify_and_verify_rows
from balanciv.compiler.scale_resolver import (
    classify_value_kind,
    resolve_cell_scale,
    resolve_table_scale,
    scale_money_value,
)
from balanciv.compiler.tally_calibration import calibrate_tally_signs
from balanciv.kernel.ids import cell_id, sha256_text
from balanciv.kernel.numeric import parse_amount


def _compile_single_table(
    grid: GridLike,
    text_lines: Sequence[TextLineLike],
    *,
    fy_start_month: int,
    dash_policy: DashPolicy,
    workbook_metadata_text: str,
) -> CompiledTable:
    flags: list[CompilerFlag] = []

    # 1. Scale Evidence (Levels 3-6 + R01 XBRL detection + conflict check).
    table_scale, col_scales, scale_flags = resolve_table_scale(
        grid, text_lines, workbook_metadata_text
    )
    flags.extend(scale_flags)
    has_scale_conflict = bool(table_scale and table_scale.conflict)

    # 2. Global 5-Signal Column Roles (fixes Note vs Particulars swap permanently).
    columns, col_flags = solve_column_roles(grid, fy_start_month=fy_start_month)
    flags.extend(col_flags)
    col_role_map = {c.col: c.role for c in columns}
    col_period_map = {c.col: c.period_key for c in columns}

    # Emit pre-flight flags for ambiguous/unconfirmed period keys.
    for col_info in columns:
        if col_info.period_key is not None and col_info.period_key.needs_confirmation:
            flags.append(
                CompilerFlag(
                    code="PERIOD_NEEDS_CONFIRMATION",
                    severity="WARNING",
                    message=(
                        f"Period header {col_info.header!r} in column {col_info.col} "
                        "is ambiguous and requires confirmation."
                    ),
                    sheet_or_page=grid.sheet_or_page,
                    col=col_info.col,
                    details=col_info.period_key.to_dict(),
                )
            )

    # Mode preview from columns + vocab (used for Cr/Dr disambiguation hint in K.numeric).
    mode_preview = detect_document_mode(grid, columns, text_lines)
    locale_hints = {"mode": "tb" if mode_preview.mode == "TRIAL_BALANCE" else "statement"}

    # Group normalized cells by physical row.
    rows_map: dict[int, list[Any]] = {}
    for cell in grid.cells:
        rows_map.setdefault(cell.row, []).append(cell)

    header_row_set = set(grid.header_rows)
    part_col = next((c.col for c in columns if c.role == "particulars"), None)
    code_col = next((c.col for c in columns if c.role == "account_code"), None)
    group_col = next((c.col for c in columns if c.role == "account_group"), None)
    note_col = next((c.col for c in columns if c.role == "note_ref"), None)

    is_structured_source = bool(
        dict(grid.metadata).get("r01_full_amount") == "true"
        or "raw_ctrl_stripped" in dict(grid.metadata)
        or grid.blob_sha256
    )

    draft_rows: list[TypedRow] = []
    memo_facts: list[MemoFact] = []
    deemed_pos_map: dict[int, str] = {}
    current_section: str | None = None

    for r_num in sorted(rows_map):
        raw_cells = sorted(rows_map[r_num], key=lambda item: item.col)
        cmap = {c.col: c for c in raw_cells}
        label_cell = (
            cmap.get(part_col)
            if part_col is not None
            else (cmap.get(1) if 1 in cmap else None)
        )
        label = label_cell.raw_text.strip() if label_cell is not None else ""
        # Preserve leading zeros on account_code strictly verbatim!
        acct_code = cmap[code_col].raw_text.strip() if (code_col and code_col in cmap) else None
        acct_group = cmap[group_col].raw_text.strip() if (group_col and group_col in cmap) else None
        note_ref = cmap[note_col].raw_text.strip() if (note_col and note_col in cmap) else None
        source_rows = tuple(
            dict.fromkeys(sr for c in raw_cells for sr in (c.source_rows or (r_num,)))
        )

        # Track section context for EPS / Per-Share shielding before row typing finalizes.
        has_raw_numeric_in_amt = any(
            col_role_map.get(c.col, "unknown") in AMOUNT_ROLES
            and parse_amount(c.raw_text, locale_hints=locale_hints).value is not None
            for c in raw_cells
            if r_num not in header_row_set
        )
        if not has_raw_numeric_in_amt and label and r_num not in header_row_set:
            if "earnings per" in label.casefold() or label.isupper() or label.endswith(":"):
                current_section = label

        # 3. Numeric Parse via K + 5. value_kind & Scale Assignment.
        row_has_percent = any(
            col_role_map.get(c.col, "unknown") in AMOUNT_ROLES
            and parse_amount(c.raw_text, locale_hints=locale_hints).is_percent
            for c in raw_cells
            if r_num not in header_row_set
        )
        row_value_kind = classify_value_kind(
            label=label,
            section=current_section,
            has_numeric_value=has_raw_numeric_in_amt,
            is_percent_token=row_has_percent,
            in_money_column=any(r in AMOUNT_ROLES for r in col_role_map.values()),
        )

        typed_cells: list[TypedCell] = []
        for c in raw_cells:
            role = col_role_map.get(c.col, "unknown")
            c_meta = dict(c.metadata)
            if "is_deemed_positive" in c_meta and c_meta["is_deemed_positive"]:
                deemed_pos_map[r_num] = c_meta["is_deemed_positive"]

            cid = cell_id(grid.blob_sha256, grid.sheet_or_page, r_num, c.col)
            if r_num in header_row_set or role not in AMOUNT_ROLES:
                typed_cells.append(
                    TypedCell(
                        cell_id=cid,
                        col=c.col,
                        role=role,
                        raw_text=c.raw_text,
                        value_kind="TEXT",
                        verification_level="V2" if is_structured_source else "V1",
                        level_basis="SOURCE_EXACT" if is_structured_source else "PARSED",
                    )
                )
                continue

            parsed = parse_amount(c.raw_text, locale_hints=locale_hints)
            scale_dec = resolve_cell_scale(
                row_label=label,
                parsed=parsed,
                col=c.col,
                col_scales=col_scales,
                table_scale=table_scale,
                cell_metadata=c_meta,
            )
            cell_kind = row_value_kind
            if parsed.is_percent:
                cell_kind = "PERCENT"

            amount_minor: int | None = None
            q_minor = 0
            had_subpaise = False
            if cell_kind == "MONEY" and parsed.value is not None:
                amount_minor, q_minor, had_subpaise = scale_money_value(parsed, scale_dec)
                if had_subpaise:
                    flags.append(
                        CompilerFlag(
                            code="SUBPAISE_ROUNDED",
                            severity="INFO",
                            message=(
                                f"Row {r_num} col {c.col} rounded sub-paisa precision "
                                f"for {c.raw_text!r}."
                            ),
                            sheet_or_page=grid.sheet_or_page,
                            row=r_num,
                            col=c.col,
                        )
                    )
            elif cell_kind != "MONEY" and parsed.value is not None:
                # Non-MONEY row isolated into MemoFact (never scaled into paise!).
                pk = col_period_map.get(c.col)
                memo_facts.append(
                    MemoFact(
                        fact_id=f"mf_{sha256_text(f'{grid.table_id}:{r_num}:{c.col}')[:16]}",
                        sheet_or_page=grid.sheet_or_page,
                        row_num=r_num,
                        label=label,
                        value_kind=cell_kind,
                        raw_text=c.raw_text,
                        period_label=pk.canonical_label if pk else "",
                        unit_hint=scale_dec.label if scale_dec.level == 1 else None,
                        reason="NON_MONEY_VALUE_KIND_ISOLATION",
                    )
                )

            if parsed.null_reason == "INVALID" and c.raw_text.strip():
                flags.append(
                    CompilerFlag(
                        code="FORMAT_AMBIGUOUS",
                        severity="WARNING",
                        message=(
                            f"Could not parse numeric token {c.raw_text!r} at R{r_num}C{c.col}."
                        ),
                        sheet_or_page=grid.sheet_or_page,
                        row=r_num,
                        col=c.col,
                    )
                )

            typed_cells.append(
                TypedCell(
                    cell_id=cid,
                    col=c.col,
                    role=role,
                    raw_text=c.raw_text,
                    value_kind=cell_kind,
                    parsed_decimal=parsed.value,
                    amount_minor=amount_minor,
                    quantum_minor=q_minor,
                    had_subpaise=had_subpaise,
                    null_reason=parsed.null_reason,
                    scale_pow10=scale_dec.scale_pow10,
                    scale_level=scale_dec.level,
                    scale_source=scale_dec.source,
                    scale_unclear=scale_dec.conflict,
                    verification_level="V2" if is_structured_source else "V1",
                    level_basis="SOURCE_EXACT" if is_structured_source else "PARSED",
                    side=parsed.side,
                )
            )

        draft_rows.append(
            TypedRow(
                row_id=f"row_{sha256_text(f'{grid.table_id}:{r_num}')[:16]}",
                sheet_or_page=grid.sheet_or_page,
                row_num=r_num,
                source_rows=source_rows,
                label=label,
                row_type="BLANK",
                value_kind=row_value_kind,
                account_code=acct_code,
                account_group=acct_group,
                note_ref=note_ref,
                section=current_section,
                cells=tuple(typed_cells),
            )
        )

    # 6. Mode Detection (final confirmation using columns + labels).
    mode_res = detect_document_mode(grid, columns, text_lines)
    flags.extend(mode_res.flags)

    # 4. Twelve-Rule Row Typing + Footer/Rounding Guards + Single Arithmetic Re-typing Pass.
    typed_rows, row_flags = classify_and_verify_rows(
        draft_rows,
        columns,
        doc_mode=mode_res.mode,
        header_row_nums=header_row_set,
    )
    flags.extend(row_flags)

    # 7. Auditable NullPolicyEngine (R20).
    typed_rows, null_summary, null_flags = apply_null_policy(
        typed_rows,
        columns,
        doc_mode=mode_res.mode,
        dash_policy=dash_policy,
        sheet_or_page=grid.sheet_or_page,
    )
    flags.extend(null_flags)

    # 8. Tally Sign Calibration (R02 — only when Tally metadata or group+sign rows exist).
    tally_cal: TallyCalibrationResult | None = None
    has_tally_hint = bool(
        deemed_pos_map
        or "raw_ctrl_stripped" in dict(grid.metadata)
        or (
            mode_preview.mode == "TRIAL_BALANCE"
            and any(c.role == "account_group" for c in columns)
            and any(
                c.amount_minor is not None and c.amount_minor < 0
                for r in typed_rows
                for c in r.cells
            )
        )
    )
    if has_tally_hint:
        tally_cal, cal_flags = calibrate_tally_signs(
            typed_rows,
            deemed_positive_map=deemed_pos_map or None,
            sheet_or_page=grid.sheet_or_page,
        )
        flags.extend(cal_flags)

    # 9. Period Keys (already attached on ColumnAssignment) + 10. ConstraintSet (R11).
    constraints: tuple[CompiledConstraint, ...] = build_constraints(
        typed_rows,
        columns,
        doc_mode=mode_res.mode,
        sheet_or_page=grid.sheet_or_page,
        has_scale_conflict=has_scale_conflict,
    )

    return CompiledTable(
        table_id=grid.table_id,
        sheet_or_page=grid.sheet_or_page,
        doc_mode=mode_res.mode,
        mode_confidence=mode_res.confidence,
        scale_decision=table_scale,
        column_assignments=columns,
        typed_rows=typed_rows,
        memo_facts=tuple(memo_facts),
        constraints=constraints,
        flags=tuple(flags),
        null_policy_summary=null_summary,
        tally_calibration=tally_cal,
    )


class SemanticCompiler:
    """Block ``B4`` compiler converting ``B3`` normalized grids into typed financial artifacts."""

    def __init__(
        self,
        *,
        fy_start_month: int = 4,
        dash_policy: DashPolicy = "AUTO",
    ) -> None:
        self.fy_start_month = fy_start_month
        self.dash_policy: DashPolicy = dash_policy

    def compile(
        self,
        grids: Sequence[GridLike],
        text_lines: Sequence[TextLineLike] = (),
        *,
        workbook_metadata_text: str = "",
    ) -> CompiledDocument:
        compiled_tables = tuple(
            _compile_single_table(
                g,
                text_lines,
                fy_start_month=self.fy_start_month,
                dash_policy=self.dash_policy,
                workbook_metadata_text=workbook_metadata_text,
            )
            for g in grids
        )

        # Aggregate document-level mode (weighted by table row count).
        tb_weight = sum(
            len(t.typed_rows) for t in compiled_tables if t.doc_mode == "TRIAL_BALANCE"
        )
        ps_weight = sum(
            len(t.typed_rows) for t in compiled_tables if t.doc_mode == "PUBLISHED_STATEMENT"
        )
        doc_mode: DocMode = "TRIAL_BALANCE" if tb_weight > ps_weight else "PUBLISHED_STATEMENT"
        total_w = tb_weight + ps_weight
        mode_conf = (
            (Decimal(max(tb_weight, ps_weight)) / Decimal(total_w)).quantize(Decimal("0.01"))
            if total_w > 0
            else Decimal("0.00")
        )

        period_cols = tuple(
            c
            for t in compiled_tables
            for c in t.column_assignments
            if c.period_key is not None
        )
        all_rows = tuple(r for t in compiled_tables for r in t.typed_rows)
        all_memos = tuple(m for t in compiled_tables for m in t.memo_facts)
        all_constraints = tuple(k for t in compiled_tables for k in t.constraints)
        all_flags = tuple(f for t in compiled_tables for f in t.flags)
        all_nulls = tuple(
            t.null_policy_summary for t in compiled_tables if t.null_policy_summary is not None
        )
        tally_cal = next(
            (t.tally_calibration for t in compiled_tables if t.tally_calibration),
            None,
        )

        preflight_required = any(
            f.code
            in {
                "SCALE_UNCLEAR",
                "MODE_AMBIGUOUS",
                "COLUMN_ROLE_AMBIGUOUS",
                "PERIOD_NEEDS_CONFIRMATION",
                "SUBTOTAL_MISMATCH",
                "TB-016",
            }
            for f in all_flags
        )

        return CompiledDocument(
            doc_mode=doc_mode,
            mode_confidence=mode_conf,
            tables=compiled_tables,
            period_columns=period_cols,
            typed_rows=all_rows,
            memo_facts=all_memos,
            constraints=all_constraints,
            flags=all_flags,
            null_policy_summary=all_nulls,
            tally_calibration=tally_cal,
            preflight_required=preflight_required,
        )

    def compile_with_ocr_resolver(
        self,
        grids: Sequence[GridLike],
        text_lines: Sequence[TextLineLike] = (),
        *,
        ocr_client: OcrResolveClient | None = None,
        workbook_metadata_text: str = "",
        max_rounds: int = 2,
    ) -> CompiledDocument:
        """Compile with bounded 2-round P7-ready ``OcrClient.resolve`` hook."""
        doc, rounds = run_bounded_ocr_resolve(
            lambda: self.compile(
                grids, text_lines, workbook_metadata_text=workbook_metadata_text
            ),
            ocr_client,
            max_rounds=max_rounds,
        )
        return CompiledDocument(
            doc_mode=doc.doc_mode,
            mode_confidence=doc.mode_confidence,
            tables=doc.tables,
            period_columns=doc.period_columns,
            typed_rows=doc.typed_rows,
            memo_facts=doc.memo_facts,
            constraints=doc.constraints,
            flags=doc.flags,
            null_policy_summary=doc.null_policy_summary,
            tally_calibration=doc.tally_calibration,
            preflight_required=doc.preflight_required,
            resolve_rounds=rounds,
        )
