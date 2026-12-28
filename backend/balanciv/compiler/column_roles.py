"""Five-signal global column-role solver for Block ``B4`` (fixes Note vs Particulars swap)."""

from __future__ import annotations

import re
from decimal import Decimal

from balanciv.compiler.models import (
    ColumnAssignment,
    ColumnRole,
    CompilerFlag,
    GridLike,
    PeriodKey,
)
from balanciv.compiler.period_keys import normalize_period_key
from balanciv.kernel.numeric import parse_amount
from balanciv.kernel.textnorm import normalize_text

_SHORT_INT_RE = re.compile(r"^\d{1,3}[A-Za-z]?$")
_NOTE_RANGE_RE = re.compile(r"^(?:[1-9]|[1-5]\d|60)[A-Za-z]?$")
_MULTI_WORD_ALPHA_RE = re.compile(r"[A-Za-z]{2,}\s+[A-Za-z]{2,}")
_CODE_TOKEN_RE = re.compile(r"^(?:0\d+|[A-Z]{1,4}[-_/]?\d{2,6}|\d{3,8})$")


def _cell_profile(values: list[str]) -> dict[str, Decimal]:
    non_empty = [v.strip() for v in values if v.strip()]
    total = len(non_empty)
    if total == 0:
        return {
            "count": Decimal("0"),
            "short_int_ratio": Decimal("0"),
            "note_range_ratio": Decimal("0"),
            "multi_word_ratio": Decimal("0"),
            "numeric_ratio": Decimal("0"),
            "code_ratio": Decimal("0"),
            "alpha_ratio": Decimal("0"),
            "leading_zero_ratio": Decimal("0"),
        }
    short_ints = sum(1 for v in non_empty if _SHORT_INT_RE.match(v))
    note_ints = sum(1 for v in non_empty if _NOTE_RANGE_RE.match(v))
    multi_words = sum(1 for v in non_empty if _MULTI_WORD_ALPHA_RE.search(v))
    codes = sum(1 for v in non_empty if _CODE_TOKEN_RE.match(v))
    leading_zeros = sum(1 for v in non_empty if len(v) >= 2 and v.startswith("0") and v.isdigit())
    alpha = sum(1 for v in non_empty if any(ch.isalpha() for ch in v))
    numeric = 0
    for v in non_empty:
        p = parse_amount(v)
        if p.value is not None or p.null_reason in {"DASH", "NIL"}:
            numeric += 1
    d_tot = Decimal(total)
    return {
        "count": d_tot,
        "short_int_ratio": Decimal(short_ints) / d_tot,
        "note_range_ratio": Decimal(note_ints) / d_tot,
        "multi_word_ratio": Decimal(multi_words) / d_tot,
        "numeric_ratio": Decimal(numeric) / d_tot,
        "code_ratio": Decimal(codes) / d_tot,
        "alpha_ratio": Decimal(alpha) / d_tot,
        "leading_zero_ratio": Decimal(leading_zeros) / d_tot,
    }


def _header_signal(hdr_norm: str, role: ColumnRole, period_key: PeriodKey | None) -> Decimal:
    score = Decimal("0")
    if role == "particulars":
        if any(
            tok in hdr_norm
            for tok in (
                "particulars",
                "account name",
                "ledger name",
                "line item",
                "description",
                "heads of account",
                "account",
                "ledger",
            )
        ):
            score += Decimal("3.0")
        if "code" in hdr_norm or "group" in hdr_norm:
            score -= Decimal("2.0")
    elif role == "note_ref":
        if any(tok in hdr_norm for tok in ("note", "notes", "note no", "sch", "schedule", "ref")):
            score += Decimal("3.5")
    elif role == "account_code":
        if any(
            tok in hdr_norm
            for tok in ("account code", "acct code", "gl code", "ledger code", "code", "account no")
        ):
            score += Decimal("3.5")
    elif role == "account_group":
        if any(tok in hdr_norm for tok in ("group", "account group", "parent", "category", "head")):
            score += Decimal("3.2")
    elif role == "opening_debit":
        if "opening" in hdr_norm and ("debit" in hdr_norm or re.search(r"\bdr\b", hdr_norm)):
            score += Decimal("4.0")
    elif role == "opening_credit":
        if "opening" in hdr_norm and ("credit" in hdr_norm or re.search(r"\bcr\b", hdr_norm)):
            score += Decimal("4.0")
    elif role == "closing_debit":
        if "closing" in hdr_norm and ("debit" in hdr_norm or re.search(r"\bdr\b", hdr_norm)):
            score += Decimal("4.0")
    elif role == "closing_credit":
        if "closing" in hdr_norm and ("credit" in hdr_norm or re.search(r"\bcr\b", hdr_norm)):
            score += Decimal("4.0")
    elif role == "debit":
        if (
            ("debit" in hdr_norm or re.search(r"\bdr\b", hdr_norm))
            and "opening" not in hdr_norm
            and "closing" not in hdr_norm
        ):
            score += Decimal("3.8")
    elif role == "credit":
        if (
            ("credit" in hdr_norm or re.search(r"\bcr\b", hdr_norm))
            and "opening" not in hdr_norm
            and "closing" not in hdr_norm
        ):
            score += Decimal("3.8")
    elif role in {"amount_current", "amount_previous", "amount_period_n"}:
        if period_key is not None:
            score += Decimal("2.8")
        if any(tok in hdr_norm for tok in ("amount", "balance", "total", "value")):
            score += Decimal("1.2")
        if any(tok in hdr_norm for tok in ("debit", "credit", "note", "code", "particulars")):
            score -= Decimal("2.0")
    return score


def _arithmetic_signal(values: list[str], role: ColumnRole) -> Decimal:
    """Signal 4: numeric values participating in sums/balances."""
    if role not in {
        "amount_current",
        "amount_previous",
        "amount_period_n",
        "debit",
        "credit",
        "opening_debit",
        "opening_credit",
        "closing_debit",
        "closing_credit",
    }:
        return Decimal("0")
    nums = [parse_amount(v).value for v in values]
    valid = [n for n in nums if n is not None]
    if len(valid) >= 2:
        # Presence of a column sum or meaningful magnitude variation signals numeric role.
        return Decimal("0.8") if any(n != 0 for n in valid) else Decimal("0.2")
    return Decimal("-1.5") if len(valid) == 0 else Decimal("0")


def solve_column_roles(
    grid: GridLike,
    *,
    fy_start_month: int = 4,
) -> tuple[tuple[ColumnAssignment, ...], list[CompilerFlag]]:
    """Solve global one-role-per-column assignment using all 5 independent signals."""
    flags: list[CompilerFlag] = []
    max_col = max(
        len(grid.composite_headers),
        max((c.col for c in grid.cells), default=0),
    )
    if max_col == 0:
        return (), flags

    header_set = set(grid.header_rows)
    col_values: dict[int, list[str]] = {c: [] for c in range(1, max_col + 1)}
    for cell in grid.cells:
        if cell.row in header_set or cell.is_header:
            continue
        col_values.setdefault(cell.col, []).append(cell.raw_text)

    headers: dict[int, str] = {}
    headers_norm: dict[int, str] = {}
    periods: dict[int, PeriodKey | None] = {}
    profiles: dict[int, dict[str, Decimal]] = {}
    for c in range(1, max_col + 1):
        h = grid.composite_headers[c - 1] if c - 1 < len(grid.composite_headers) else ""
        headers[c] = h
        headers_norm[c] = normalize_text(h)
        periods[c] = normalize_period_key(h, fy_start_month=fy_start_month)
        profiles[c] = _cell_profile(col_values[c])

    # Cross-check: which columns are text-heavy (for adjacent note_ref signal).
    text_cols = {
        c for c, prof in profiles.items() if prof["multi_word_ratio"] >= Decimal("0.40")
    }
    if not text_cols:
        text_cols = {c for c, prof in profiles.items() if prof["alpha_ratio"] >= Decimal("0.60")}

    candidate_roles: tuple[ColumnRole, ...] = (
        "particulars",
        "note_ref",
        "account_code",
        "account_group",
        "opening_debit",
        "opening_credit",
        "closing_debit",
        "closing_credit",
        "debit",
        "credit",
        "amount_current",
        "amount_previous",
        "amount_period_n",
    )

    scores: dict[tuple[int, ColumnRole], Decimal] = {}
    hard_forced_notes: set[int] = set()
    for c in range(1, max_col + 1):
        prof = profiles[c]
        hdr_n = headers_norm[c]
        pk = periods[c]
        adjacent_to_text = (c - 1 in text_cols) or (c + 1 in text_cols)
        is_sparse_note = (
            adjacent_to_text
            and prof["count"] > 0
            and prof["note_range_ratio"] > Decimal("0.70")
            and prof["multi_word_ratio"] < Decimal("0.20")
            and (
                "note" in hdr_n
                or "sch" in hdr_n
                or "ref" in hdr_n
                or (
                    prof["count"] <= Decimal(max(1, len(col_values[c])))
                    and prof["leading_zero_ratio"] == 0
                )
            )
            and "code" not in hdr_n
            and "debit" not in hdr_n
            and "credit" not in hdr_n
        )
        if is_sparse_note and prof["note_range_ratio"] > Decimal("0.70"):
            hard_forced_notes.add(c)

        for role in candidate_roles:
            s = _header_signal(hdr_n, role, pk)
            # Signal 2: cell value profile.
            if role == "particulars":
                s += (
                    prof["multi_word_ratio"] * Decimal("2.5")
                    + prof["alpha_ratio"] * Decimal("1.5")
                )
                s -= prof["numeric_ratio"] * Decimal("3.0")
                # Hard guard: >60% short integers can NEVER be particulars!
                if prof["short_int_ratio"] > Decimal("0.60"):
                    s = Decimal("-100")
            elif role == "note_ref":
                s += prof["note_range_ratio"] * Decimal("2.5")
                if adjacent_to_text:
                    s += Decimal("1.2")
                # Hard guard: multi-word text can NEVER be note_ref!
                if prof["multi_word_ratio"] >= Decimal("0.50"):
                    s = Decimal("-100")
            elif role == "account_code":
                s += (
                    prof["code_ratio"] * Decimal("2.0")
                    + prof["leading_zero_ratio"] * Decimal("2.5")
                )
                # Hard guard: multi-word descriptive text can NEVER be account_code!
                if prof["multi_word_ratio"] >= Decimal("0.50"):
                    s = Decimal("-100")
            elif role == "account_group":
                s += (
                    prof["alpha_ratio"] * Decimal("1.5")
                    - prof["numeric_ratio"] * Decimal("2.5")
                )
            else:
                s += (
                    prof["numeric_ratio"] * Decimal("2.0")
                    - prof["multi_word_ratio"] * Decimal("3.0")
                )

            # Signal 3: column position.
            if role in {"account_code", "particulars", "account_group"} and c <= 3:
                s += Decimal("0.6")
            if role == "note_ref" and 2 <= c <= 4:
                s += Decimal("0.5")
            if (
                role in {"amount_current", "amount_previous", "amount_period_n"}
                and c >= max(2, max_col - 3)
            ):
                s += Decimal("0.5")

            # Signal 4: arithmetic participation.
            s += _arithmetic_signal(col_values[c], role)

            # Signal 5: cross-check adjacent-note rule.
            if c in hard_forced_notes and role == "note_ref":
                s += Decimal("5.0")

            scores[(c, role)] = s

    # Solve global assignment: assign unique non-period roles, allow period columns left-to-right.
    assigned: dict[int, ColumnRole] = {}
    used_unique_roles: set[ColumnRole] = set()
    unique_roles = {
        "particulars",
        "note_ref",
        "account_code",
        "account_group",
        "opening_debit",
        "opening_credit",
        "closing_debit",
        "closing_credit",
        "debit",
        "credit",
    }

    # First lock hard-forced note_ref columns.
    for c in sorted(hard_forced_notes):
        if "note_ref" not in used_unique_roles:
            assigned[c] = "note_ref"
            used_unique_roles.add("note_ref")

    # Sort all remaining (col, role) pairs by descending score.
    all_pairs = sorted(
        (
            (scores[(c, r)], c, r)
            for c in range(1, max_col + 1)
            for r in candidate_roles
            if c not in assigned
        ),
        key=lambda item: (-item[0], item[1], item[2]),
    )
    period_cols_assigned: list[int] = []
    for score, c, role in all_pairs:
        if c in assigned or score <= Decimal("0.20"):
            continue
        if role in unique_roles and role in used_unique_roles:
            continue
        if role in {"amount_current", "amount_previous", "amount_period_n"}:
            assigned[c] = "amount_period_n"
            period_cols_assigned.append(c)
        else:
            assigned[c] = role
            used_unique_roles.add(role)

    # Order period columns chronologically (or left-to-right: latest=current, prior=previous).
    if period_cols_assigned:
        sorted_pcols = sorted(
            period_cols_assigned,
            key=lambda c: (
                periods[c].period_end.isoformat() if (periods[c] and periods[c].period_end) else "",  # type: ignore[union-attr]
                -c,
            ),
            reverse=True,
        )
        assigned[sorted_pcols[0]] = "amount_current"
        if len(sorted_pcols) >= 2:
            assigned[sorted_pcols[1]] = "amount_previous"
        for extra_c in sorted_pcols[2:]:
            assigned[extra_c] = "amount_period_n"

    # Build final ColumnAssignment records + ambiguity flags.
    results: list[ColumnAssignment] = []
    for c in range(1, max_col + 1):
        role = assigned.get(c, "unknown")
        ranked_for_c = sorted(
            ((scores[(c, r)], r) for r in candidate_roles if scores[(c, r)] > Decimal("-50")),
            key=lambda item: (-item[0], item[1]),
        )
        best_score = ranked_for_c[0][0] if ranked_for_c else Decimal("0")
        close_candidates = [
            r
            for sc, r in ranked_for_c
            if r != role and sc > Decimal("0.5") and abs(best_score - sc) < Decimal("0.25")
            and not (role.startswith("amount_") and r.startswith("amount_"))
        ]
        is_ambig = bool(close_candidates) and role != "note_ref" and c not in hard_forced_notes
        if is_ambig:
            flags.append(
                CompilerFlag(
                    code="COLUMN_ROLE_AMBIGUOUS",
                    severity="WARNING",
                    message=(
                        f"Column {c} ({headers[c]!r}) has close competing roles: "
                        f"{[role, *close_candidates]}."
                    ),
                    sheet_or_page=grid.sheet_or_page,
                    col=c,
                    details={"chosen": role, "alternatives": close_candidates},
                )
            )
        results.append(
            ColumnAssignment(
                col=c,
                role=role,
                header=headers[c],
                score=best_score.quantize(Decimal("0.01")),
                period_key=(
                    periods[c]
                    if role.startswith("amount_") or role in {"debit", "credit"}
                    else None
                ),
                ambiguous=is_ambig,
                candidates=tuple(r for _sc, r in ranked_for_c[:3]),
            )
        )
    return tuple(results), flags
