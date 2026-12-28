"""Scored mode detector (``TRIAL_BALANCE`` vs ``PUBLISHED_STATEMENT``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from balanciv.compiler.models import (
    CREDIT_ROLES,
    DEBIT_ROLES,
    ColumnAssignment,
    CompilerFlag,
    DocMode,
    GridLike,
    TextLineLike,
)
from balanciv.kernel.textnorm import normalize_text

_TB_VOCAB = (
    "trial balance",
    "sundry debtors",
    "sundry creditors",
    "suspense account",
    "opening balance",
    "closing balance",
    "capital account",
    "purchase accounts",
    "sales accounts",
    "duties and taxes",
    "cash in hand",
    "isdeemedpositive",
)
_PS_VOCAB = (
    "statement of profit and loss",
    "revenue from operations",
    "other equity",
    "total equity and liabilities",
    "total comprehensive income",
    "earnings per equity share",
    "cash flow statement",
    "operating activities",
    "investing activities",
    "financing activities",
    "non current assets",
    "non current liabilities",
    "trade receivables",
    "profit before tax",
)


@dataclass(frozen=True, slots=True)
class ModeDetectionResult:
    mode: DocMode
    confidence: Decimal
    tb_score: Decimal
    ps_score: Decimal
    ambiguous: bool
    reasons: tuple[str, ...]
    flags: tuple[CompilerFlag, ...]


def detect_document_mode(
    grid: GridLike,
    columns: Sequence[ColumnAssignment],
    text_lines: Sequence[TextLineLike] = (),
) -> ModeDetectionResult:
    """Classify a table/sheet as ``TRIAL_BALANCE`` or ``PUBLISHED_STATEMENT``."""
    meta = dict(grid.metadata)
    tb_score = Decimal("0")
    ps_score = Decimal("0")
    reasons: list[str] = []

    # Structured-source metadata hints (Tally XML / XBRL map to TB / PS directly).
    if meta.get("r01_full_amount") == "true" or meta.get("scope") in {
        "face_non_dimensional",
        "dimensional_excluded",
    }:
        ps_score += Decimal("4.0")
        reasons.append("xbrl_implies_published_statement")
    if "raw_ctrl_stripped" in meta or any(
        c.header.casefold() == "isdeemedpositive" for c in columns
    ):
        tb_score += Decimal("4.0")
        reasons.append("tally_implies_trial_balance")

    roles = {c.role for c in columns}
    if (roles & DEBIT_ROLES) and (roles & CREDIT_ROLES):
        tb_score += Decimal("2.5")
        reasons.append("paired_debit_credit_columns")
    if "account_code" in roles:
        tb_score += Decimal("1.5")
        reasons.append("account_code_column")
    if "account_group" in roles:
        tb_score += Decimal("1.5")
        reasons.append("account_group_column")
    if "note_ref" in roles:
        ps_score += Decimal("2.2")
        reasons.append("note_ref_column")
    if "amount_current" in roles and "amount_previous" in roles:
        ps_score += Decimal("1.8")
        reasons.append("comparative_period_columns")

    # Gather text sample from title, headers, TextLines, and cell labels.
    corpus_parts: list[str] = [grid.title or "", grid.sheet_or_page]
    corpus_parts.extend(grid.composite_headers)
    corpus_parts.extend(ln.text for ln in text_lines[:40])
    corpus_parts.extend(c.normalized_text for c in grid.cells[:120] if c.col <= 3)
    corpus = normalize_text(" ".join(corpus_parts))

    tb_hits = sum(1 for tok in _TB_VOCAB if tok in corpus)
    ps_hits = sum(1 for tok in _PS_VOCAB if tok in corpus)
    if tb_hits:
        tb_score += Decimal(min(tb_hits, 4)) * Decimal("0.7")
        reasons.append(f"tb_vocab_hits={tb_hits}")
    if ps_hits:
        ps_score += Decimal(min(ps_hits, 4)) * Decimal("0.7")
        reasons.append(f"ps_vocab_hits={ps_hits}")

    # Row shape: bold/uppercase sections + subtotal lines favor published statements.
    subtotal_like = sum(
        1
        for c in grid.cells
        if c.col <= 2
        and (
            c.normalized_text.startswith("total ")
            or c.normalized_text.startswith("net cash")
            or c.normalized_text in {"assets", "equity and liabilities", "expenses", "income"}
        )
    )
    if subtotal_like >= 2:
        ps_score += Decimal("1.2")
        reasons.append(f"hierarchical_subtotals={subtotal_like}")

    total_score = tb_score + ps_score
    mode: DocMode = "TRIAL_BALANCE" if tb_score >= ps_score else "PUBLISHED_STATEMENT"
    if total_score == 0:
        confidence = Decimal("0.40")
        ambiguous = True
    else:
        confidence = (max(tb_score, ps_score) / total_score).quantize(Decimal("0.01"))
        ambiguous = confidence < Decimal("0.60") or abs(tb_score - ps_score) < Decimal("0.25")

    flags: list[CompilerFlag] = []
    if ambiguous:
        flags.append(
            CompilerFlag(
                code="MODE_AMBIGUOUS",
                severity="WARNING",
                message=(
                    f"Document mode confidence is low ({confidence}); "
                    f"tentatively classified as {mode}. Confirm in pre-flight."
                ),
                sheet_or_page=grid.sheet_or_page,
                details={"tb_score": str(tb_score), "ps_score": str(ps_score)},
            )
        )
    return ModeDetectionResult(
        mode=mode,
        confidence=confidence,
        tb_score=tb_score,
        ps_score=ps_score,
        ambiguous=ambiguous,
        reasons=tuple(reasons),
        flags=tuple(flags),
    )
