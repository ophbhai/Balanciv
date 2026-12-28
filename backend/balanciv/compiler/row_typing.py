"""Twelve-rule ordered row classifier with V3 footer/rounding guards & arithmetic pass."""

from __future__ import annotations

import re
from collections.abc import Sequence

from balanciv.compiler.models import (
    AMOUNT_ROLES,
    ColumnAssignment,
    CompilerFlag,
    DocMode,
    RowType,
    TypedCell,
    TypedRow,
)

_TITLE_RE = re.compile(
    r"\b(statement of profit|statement of financial|balance sheet|cash flow statement|"
    r"statement of cash flows|trial balance|profit and loss account|income statement|"
    r"standalone financial|consolidated financial|as at|for the year ended|"
    r"amounts? in|figures? in|all figures|inr in|rs\.?\s+in)\b",
    re.IGNORECASE,
)
_HEADER_TOKENS = (
    "particulars",
    "account code",
    "account name",
    "ledger",
    "note",
    "note no",
    "debit",
    "credit",
    "amount",
    "group",
    "opening",
    "closing",
    "fy",
)
_NOTE_HEADER_RE = re.compile(r"^\s*note\s+\d+[a-z]?(?:\s*[:\-–.]|\s|$)", re.IGNORECASE)
_GRAND_TOTAL_RE = re.compile(
    r"\b(grand\s+total|total\s+assets|total\s+equity\s+and\s+liabilities|"
    r"total\s+liabilities\s+and\s+equity|net\s+increase\s*/?\s*\(?decrease\)?\s+in\s+cash)\b",
    re.IGNORECASE,
)
_SUBTOTAL_RE = re.compile(
    r"^(?:total\b|sub\s*[- ]?total\b|net\s+cash\s+(?:from|used\s+in)|"
    r"cash\s+and\s+cash\s+equivalents\s+at\s+the\s+end|"
    r"profit\s+(?:before|after)\s+tax\b|"
    r"profit\s+/\s*\(?loss\)?\s+(?:before|after|for)\b|"
    r"operating\s+profit\b|gross\s+profit\b|ebitda\b|"
    r"total\s+comprehensive\s+income\b|"
    r"total\s+income\b|total\s+expenses\b|total\s+equity\b|"
    r"total\s+(?:non[- ]?current|current)\s+(?:assets|liabilities)\b|"
    r"net\s+change\s+in\s+cash\b|net\s+profit\b)",
    re.IGNORECASE,
)
_MEMO_RE = re.compile(
    r"^\s*(?:memo(?:randum)?\s*:|of\s+which\b)|"
    r"\b(contingent\s+liabilities|capital\s+commitments|earnings?\s+per\s+(?:equity\s+)?share|"
    r"basic\s+eps|diluted\s+eps|per\s+share|face\s+value|weighted\s+average\s+number)\b",
    re.IGNORECASE,
)
_CHECK_ROW_RE = re.compile(
    r"\b(difference|diff\.?|check\s+row|tally\s+check|balancing\s+diff|rounding)\b",
    re.IGNORECASE,
)
_FOOTER_RE = re.compile(
    r"\b(for\s+and\s+on\s+behalf\s+of|chartered\s+accountants|firm\s+registration|"
    r"frn\s*[:.]?|din\s*[:.]?|membership\s+no|m\.?\s*no\.?|managing\s+director|"
    r"chief\s+financial\s+officer|company\s+secretary|statutory\s+auditors?|"
    r"partner|place\s*:|date\s*:|page\s+\d+\s+of\s+\d+|sd/-|signed\s+in\s+terms)\b",
    re.IGNORECASE,
)
_SECTION_EXACT_RE = re.compile(
    r"^(?:assets|liabilities|equity|equity\s+and\s+liabilities|income|revenue|expenses|"
    r"non[- ]?current\s+assets|current\s+assets|non[- ]?current\s+liabilities|"
    r"current\s+liabilities|cash\s+flows?\s+from\s+(?:operating|investing|financing)|"
    r"operating\s+activities|investing\s+activities|financing\s+activities|"
    r"earnings?\s+per\s+(?:equity\s+)?share|other\s+comprehensive\s+income|"
    r"shareholders'?\s+equity|capital\s+and\s+reserves|tax\s+expense)\b",
    re.IGNORECASE,
)


def _cell_minor_or_zero(cell: TypedCell) -> tuple[int, int]:
    """Return ``(minor_value, quantum_minor)`` treating DASH/NIL/empty as 0 for checks."""
    if cell.amount_minor is not None:
        return cell.amount_minor, cell.quantum_minor
    if cell.null_reason in {"DASH", "NIL", "EMPTY", None}:
        return 0, cell.quantum_minor
    return 0, cell.quantum_minor


def _verify_block_sum(
    target_row: TypedRow,
    candidate_rows: Sequence[TypedRow],
    primary_cols: Sequence[int],
) -> bool | None:
    """Check whether ``target_row`` equals sum of ``candidate_rows`` within R11 interval tol."""
    if not candidate_rows or not primary_cols:
        return None
    target_by_col = {c.col: c for c in target_row.cells if c.role in AMOUNT_ROLES}
    checked_any = False
    for col in primary_cols:
        t_cell = target_by_col.get(col)
        if t_cell is None or t_cell.amount_minor is None:
            continue
        checked_any = True
        child_sum = 0
        quantum_sum = t_cell.quantum_minor
        for crow in candidate_rows:
            cmap = {c.col: c for c in crow.cells}
            cc = cmap.get(col)
            if cc is None:
                continue
            val, q_m = _cell_minor_or_zero(cc)
            child_sum += val
            quantum_sum += q_m
        tol_minor = (quantum_sum + 1) // 2
        if abs(t_cell.amount_minor - child_sum) > tol_minor:
            return False
    return True if checked_any else None


def classify_and_verify_rows(
    draft_rows: Sequence[TypedRow],
    columns: Sequence[ColumnAssignment],
    *,
    doc_mode: DocMode,
    header_row_nums: set[int],
) -> tuple[tuple[TypedRow, ...], list[CompilerFlag]]:
    """Run 12 ordered rules + V3 footer/rounding guards + at most 1 arithmetic re-typing pass."""
    flags: list[CompilerFlag] = []
    primary_amt_cols = [c.col for c in columns if c.role in AMOUNT_ROLES]
    non_label_header_cols = {
        c.col
        for c in columns
        if c.role
        in {"debit", "credit", "amount_current", "amount_previous", "amount_period_n"}
    }

    # Pass 1: label + position + V3 guard hypothesis classification.
    pass1: list[TypedRow] = []
    current_section: str | None = None
    for row in draft_rows:
        label = row.label.strip()
        non_empty_cells = [c for c in row.cells if c.raw_text.strip()]
        has_amount_value = any(
            c.role in AMOUNT_ROLES and (c.amount_minor is not None or c.parsed_decimal is not None)
            for c in row.cells
        )

        # Rule 1: BLANK.
        if not non_empty_cells and not label:
            rtype: RowType = "BLANK"
        # Rule 3 (explicit header rows from B3 always stay HEADER).
        elif row.row_num in header_row_nums:
            rtype = "HEADER"
        # V3 Footer Guard (before Rule 12 LEDGER so DIN/FRN/page numbers are NEVER LEDGER!).
        elif _FOOTER_RE.search(label) or (
            any(_FOOTER_RE.search(c.raw_text) for c in non_empty_cells)
            and not row.account_code
        ):
            rtype = "NOISE"
        # Rule 2: TITLE.
        elif not has_amount_value and len(non_empty_cells) <= 2 and _TITLE_RE.search(label):
            rtype = "TITLE"
        # Rule 3: HEADER (2+ column-role header tokens and no numeric amounts).
        elif (
            not has_amount_value
            and sum(
                1
                for c in non_empty_cells
                if any(tok in c.raw_text.casefold() for tok in _HEADER_TOKENS)
            )
            >= 2
        ):
            rtype = "HEADER"
        # Rule 4: NOTE_HEADER.
        elif not has_amount_value and _NOTE_HEADER_RE.match(label):
            rtype = "NOTE_HEADER"
        # Rule 5: SECTION (text-only heading).
        elif not has_amount_value and label and (
            _SECTION_EXACT_RE.match(label)
            or (
                len(non_empty_cells) == 1
                and (
                    all(c.raw_text.isupper() for c in non_empty_cells if c.raw_text.isalpha())
                    or label.endswith(":")
                )
            )
        ):
            rtype = "SECTION"
            current_section = label
        # Rule 8: MEMO (check before SUBTOTAL so "Memo: cash interest paid" never becomes SUBTOTAL).
        elif _MEMO_RE.search(label) or row.value_kind in {"PER_SHARE", "COUNT", "MONEY_MEMO"}:
            rtype = "MEMO"
        # Rule 9: RATIO.
        elif row.value_kind in {"RATIO", "PERCENT"}:
            rtype = "RATIO"
        # Rule 6: GRAND_TOTAL hypothesis (even if values are DASH-only, never type as LEDGER).
        elif _GRAND_TOTAL_RE.search(label) and (
            has_amount_value
            or any(c.col in non_label_header_cols and c.null_reason == "DASH" for c in row.cells)
        ):
            rtype = "GRAND_TOTAL"
        # Rule 7: SUBTOTAL hypothesis (even if values are DASH-only, never type as LEDGER).
        elif _SUBTOTAL_RE.search(label) and (
            has_amount_value
            or any(c.col in non_label_header_cols and c.null_reason == "DASH" for c in row.cells)
        ):
            rtype = "SUBTOTAL"
        # Rule 10: CHECK_ROW (V3 Exception: "rounding" ledger with account_code in TB -> LEDGER!).
        elif _CHECK_ROW_RE.search(label):
            if doc_mode == "TRIAL_BALANCE" and row.account_code:
                rtype = "LEDGER"
            else:
                rtype = "CHECK_ROW"
        # Rule 12: LEDGER (amount + non-total label) else NOISE.
        elif has_amount_value and label:
            rtype = "LEDGER"
        elif (
            any(c.col in non_label_header_cols and c.null_reason == "DASH" for c in row.cells)
            and label
        ):
            rtype = "LEDGER"
        else:
            rtype = "NOISE"

        pass1.append(
            TypedRow(
                row_id=row.row_id,
                sheet_or_page=row.sheet_or_page,
                row_num=row.row_num,
                source_rows=row.source_rows,
                label=row.label,
                row_type=rtype,
                value_kind=row.value_kind,
                account_code=row.account_code,
                account_group=row.account_group,
                note_ref=row.note_ref,
                section=row.section or current_section,
                cells=row.cells,
                subtotal_verified=None,
                is_aggregatable=(rtype == "LEDGER" and row.value_kind == "MONEY"),
                block_rows=(),
            )
        )

    # Pass 2 (single deterministic arithmetic re-typing pass for SUBTOTAL / GRAND_TOTAL).
    final_rows: list[TypedRow] = []
    block_ledgers: list[TypedRow] = []
    section_subtotals: list[TypedRow] = []
    all_ledgers_since_start: list[TypedRow] = []

    for row in pass1:
        if row.row_type == "LEDGER":
            if row.value_kind == "MONEY":
                block_ledgers.append(row)
                all_ledgers_since_start.append(row)
            final_rows.append(row)
            continue

        if row.row_type == "SECTION":
            # Reset child block cleanly when a new section heading starts.
            block_ledgers = []
            final_rows.append(row)
            continue

        if row.row_type == "SUBTOTAL":
            candidates = block_ledgers if block_ledgers else all_ledgers_since_start
            # Also handle cash flow summary / Profit before tax = sum of prior subtotals.
            verified = _verify_block_sum(row, candidates, primary_amt_cols)
            used_block = candidates
            if verified is False and section_subtotals:
                alt_verified = _verify_block_sum(row, section_subtotals, primary_amt_cols)
                if alt_verified is True:
                    verified = True
                    used_block = section_subtotals
            if verified is False:
                # Hard rule: failed total-labelled row -> UNVERIFIED + SUBTOTAL_MISMATCH!
                flags.append(
                    CompilerFlag(
                        code="SUBTOTAL_MISMATCH",
                        severity="ERROR",
                        message=(
                            f"Subtotal row {row.row_num} ({row.label!r}) failed arithmetic "
                            "verification against its child block; marked UNVERIFIED."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                    )
                )
                final_rows.append(
                    TypedRow(
                        row_id=row.row_id,
                        sheet_or_page=row.sheet_or_page,
                        row_num=row.row_num,
                        source_rows=row.source_rows,
                        label=row.label,
                        row_type="UNVERIFIED",
                        value_kind=row.value_kind,
                        account_code=row.account_code,
                        account_group=row.account_group,
                        note_ref=row.note_ref,
                        section=row.section,
                        cells=row.cells,
                        subtotal_verified=False,
                        is_aggregatable=False,
                        block_rows=tuple(r.row_num for r in used_block),
                    )
                )
                block_ledgers = []
                continue

            # If no child ledger rows exist above this total label (e.g., standalone summary line
            # like "Net cash from operating activities (A)" in a compact extract), keep SUBTOTAL!
            section_subtotals.append(row)
            final_rows.append(
                TypedRow(
                    row_id=row.row_id,
                    sheet_or_page=row.sheet_or_page,
                    row_num=row.row_num,
                    source_rows=row.source_rows,
                    label=row.label,
                    row_type="SUBTOTAL",
                    value_kind=row.value_kind,
                    account_code=row.account_code,
                    account_group=row.account_group,
                    note_ref=row.note_ref,
                    section=row.section,
                    cells=row.cells,
                    subtotal_verified=verified,
                    is_aggregatable=False,
                    block_rows=tuple(r.row_num for r in used_block),
                )
            )
            block_ledgers = []
            continue

        if row.row_type == "GRAND_TOTAL":
            # Check section subtotals first, then fallback to all ledgers (e.g. TB Grand Total).
            candidates = section_subtotals if section_subtotals else all_ledgers_since_start
            verified = _verify_block_sum(row, candidates, primary_amt_cols)
            used_block = candidates
            if verified is False and section_subtotals and all_ledgers_since_start:
                alt_verified = _verify_block_sum(row, all_ledgers_since_start, primary_amt_cols)
                if alt_verified is True:
                    verified = True
                    used_block = all_ledgers_since_start
            if verified is False:
                flags.append(
                    CompilerFlag(
                        code="SUBTOTAL_MISMATCH",
                        severity="ERROR",
                        message=(
                            f"Grand total row {row.row_num} ({row.label!r}) failed arithmetic "
                            "verification; marked UNVERIFIED."
                        ),
                        sheet_or_page=row.sheet_or_page,
                        row=row.row_num,
                    )
                )
                final_rows.append(
                    TypedRow(
                        row_id=row.row_id,
                        sheet_or_page=row.sheet_or_page,
                        row_num=row.row_num,
                        source_rows=row.source_rows,
                        label=row.label,
                        row_type="UNVERIFIED",
                        value_kind=row.value_kind,
                        account_code=row.account_code,
                        account_group=row.account_group,
                        note_ref=row.note_ref,
                        section=row.section,
                        cells=row.cells,
                        subtotal_verified=False,
                        is_aggregatable=False,
                        block_rows=tuple(r.row_num for r in used_block),
                    )
                )
                continue
            final_rows.append(
                TypedRow(
                    row_id=row.row_id,
                    sheet_or_page=row.sheet_or_page,
                    row_num=row.row_num,
                    source_rows=row.source_rows,
                    label=row.label,
                    row_type="GRAND_TOTAL",
                    value_kind=row.value_kind,
                    account_code=row.account_code,
                    account_group=row.account_group,
                    note_ref=row.note_ref,
                    section=row.section,
                    cells=row.cells,
                    subtotal_verified=verified,
                    is_aggregatable=False,
                    block_rows=tuple(r.row_num for r in used_block),
                )
            )
            block_ledgers = []
            section_subtotals = []
            continue

        final_rows.append(row)

    return tuple(final_rows), flags
