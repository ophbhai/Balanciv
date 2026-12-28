"""Deterministic workbook sheet classifier for Block ``B1``."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from balanciv.kernel.textnorm import normalize_text

SheetClass = Literal[
    "PRIMARY_PNL",
    "PRIMARY_BS",
    "PRIMARY_CF",
    "TRIAL_BALANCE",
    "NOTE_SCHEDULE",
    "IGNORE",
]

_IGNORE_TITLE_RE = re.compile(
    r"\b(cover|contents|table of contents|toc|index|readme|instructions?|guide|glossary|"
    r"dashboard|chart|charts|graph|graphs|summary kpi|kpi|ratios? only|about|notes index)\b"
)
_NOTE_TITLE_RE = re.compile(
    r"^(note|notes|sch|schedule|annex|annexure|appendix|sub\s*schedule|exhibit)\b|"
    r"\b(depreciation schedule|fixed asset schedule|ppe schedule|ageing|aging|"
    r"related party|segment reporting|breakup|break up|working notes?|supporting schedule)\b"
)
_TB_TITLE_RE = re.compile(r"\b(trial balance|tb|general ledger summary|gl summary)\b")
_CF_TITLE_RE = re.compile(r"\b(cash\s*flow|cfs|statement of cash flows?)\b")
_PNL_TITLE_RE = re.compile(
    r"\b(profit and loss|statement of profit|income statement|statement of operations|"
    r"pnl|p l|revenue and expense|earnings statement)\b"
)
_BS_TITLE_RE = re.compile(
    r"\b(balance sheet|statement of financial position|financial position|"
    r"statement of affairs|assets and liabilities)\b"
)


class SheetClassification(BaseModel):
    """Deterministic classification result for one workbook sheet."""

    model_config = ConfigDict(frozen=True)

    sheet_name: str
    sheet_class: SheetClass
    confidence: Decimal
    needs_preflight: bool
    reasons: tuple[str, ...] = ()


def _flatten_sample(sample_rows: Sequence[Sequence[str]], *, max_rows: int = 40) -> str:
    tokens: list[str] = []
    for row in sample_rows[:max_rows]:
        for cell in row[:20]:
            text = normalize_text(str(cell))
            if text:
                tokens.append(text)
    return " ".join(tokens)


def classify_sheet(
    sheet_name: str,
    sample_rows: Sequence[Sequence[str]] = (),
    *,
    hidden: bool = False,
) -> SheetClassification:
    """Classify a single workbook sheet without modifying or summing any values."""
    title_norm = normalize_text(sheet_name)
    body_norm = _flatten_sample(sample_rows)
    reasons: list[str] = []

    if hidden and not body_norm:
        return SheetClassification(
            sheet_name=sheet_name,
            sheet_class="IGNORE",
            confidence=Decimal("0.98"),
            needs_preflight=False,
            reasons=("hidden_empty_sheet",),
        )

    if _IGNORE_TITLE_RE.search(title_norm):
        return SheetClassification(
            sheet_name=sheet_name,
            sheet_class="IGNORE",
            confidence=Decimal("0.92"),
            needs_preflight=False,
            reasons=("ignore_title_pattern",),
        )

    if not body_norm and not (
        _TB_TITLE_RE.search(title_norm)
        or _CF_TITLE_RE.search(title_norm)
        or _PNL_TITLE_RE.search(title_norm)
        or _BS_TITLE_RE.search(title_norm)
        or _NOTE_TITLE_RE.search(title_norm)
    ):
        return SheetClassification(
            sheet_name=sheet_name,
            sheet_class="IGNORE",
            confidence=Decimal("0.80"),
            needs_preflight=True,
            reasons=("empty_or_unlabelled_sheet",),
        )

    # Strong title signals — Note/Schedule wins first so "Note 3 - PPE" never maps to BS.
    scores: dict[SheetClass, Decimal] = {
        "PRIMARY_PNL": Decimal("0"),
        "PRIMARY_BS": Decimal("0"),
        "PRIMARY_CF": Decimal("0"),
        "TRIAL_BALANCE": Decimal("0"),
        "NOTE_SCHEDULE": Decimal("0"),
        "IGNORE": Decimal("0"),
    }

    if _NOTE_TITLE_RE.search(title_norm):
        scores["NOTE_SCHEDULE"] += Decimal("0.85")
        reasons.append("note_schedule_title")
    if _TB_TITLE_RE.search(title_norm):
        scores["TRIAL_BALANCE"] += Decimal("0.85")
        reasons.append("trial_balance_title")
    if _CF_TITLE_RE.search(title_norm):
        scores["PRIMARY_CF"] += Decimal("0.85")
        reasons.append("cash_flow_title")
    if _PNL_TITLE_RE.search(title_norm):
        scores["PRIMARY_PNL"] += Decimal("0.85")
        reasons.append("pnl_title")
    if _BS_TITLE_RE.search(title_norm):
        scores["PRIMARY_BS"] += Decimal("0.85")
        reasons.append("balance_sheet_title")

    # Body structural cues.
    has_debit = "debit" in body_norm
    has_credit = "credit" in body_norm
    if has_debit and has_credit:
        scores["TRIAL_BALANCE"] += Decimal("0.60")
        reasons.append("debit_credit_headers")
    if "opening balance" in body_norm and "closing balance" in body_norm:
        scores["TRIAL_BALANCE"] += Decimal("0.25")
        reasons.append("opening_closing_balance_headers")

    cf_hits = sum(
        1
        for cue in ("operating activities", "investing activities", "financing activities")
        if cue in body_norm
    )
    if cf_hits >= 2:
        scores["PRIMARY_CF"] += Decimal("0.65")
        reasons.append("cash_flow_sections")

    pnl_hits = sum(
        1
        for cue in (
            "revenue from operations",
            "total income",
            "total expenses",
            "profit before tax",
            "profit after tax",
            "net profit",
            "gross profit",
            "operating profit",
            "cost of materials",
        )
        if cue in body_norm
    )
    if pnl_hits >= 2:
        scores["PRIMARY_PNL"] += Decimal("0.60")
        reasons.append("pnl_line_cues")

    bs_hits = sum(
        1
        for cue in (
            "total assets",
            "non current assets",
            "current assets",
            "total equity",
            "shareholders equity",
            "non current liabilities",
            "current liabilities",
            "equity and liabilities",
        )
        if cue in body_norm
    )
    if bs_hits >= 2:
        scores["PRIMARY_BS"] += Decimal("0.60")
        reasons.append("balance_sheet_line_cues")

    if "note no" in body_norm and "schedule" in body_norm and max(pnl_hits, bs_hits, cf_hits) < 2:
        scores["NOTE_SCHEDULE"] += Decimal("0.35")
        reasons.append("schedule_body_cue")

    if "notes to accounts" in body_norm or "accounting policies" in body_norm:
        scores["NOTE_SCHEDULE"] += Decimal("0.70")
        reasons.append("notes_to_accounts_cue")

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best_class, best_score = ranked[0]
    runner_up_score = ranked[1][1]

    if best_score == Decimal("0"):
        return SheetClassification(
            sheet_name=sheet_name,
            sheet_class="NOTE_SCHEDULE",
            confidence=Decimal("0.30"),
            needs_preflight=True,
            reasons=("no_strong_match_default_note_preflight",),
        )

    confidence = min(Decimal("0.98"), best_score.quantize(Decimal("0.01")))
    ambiguous = runner_up_score > Decimal("0") and (best_score - runner_up_score) < Decimal("0.25")
    if hidden:
        reasons.append("hidden_sheet")
    needs_preflight = confidence < Decimal("0.75") or ambiguous or hidden
    return SheetClassification(
        sheet_name=sheet_name,
        sheet_class=best_class,
        confidence=confidence,
        needs_preflight=needs_preflight,
        reasons=tuple(reasons),
    )
