"""Deterministic Canonical Mapping Catalog v2.0 resolver (Decimal scoring, zero floats)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from balanciv.catalog_v2.data import SELECTABLE_CATALOG_V2, CatalogEntryV2
from balanciv.catalog_v2.guards import format_report_preview
from balanciv.kernel.money import D

WEIGHTS: dict[str, Decimal] = {
    "exact_alias": Decimal("1.00"),
    "exact_code": Decimal("0.98"),
    "group_and_keyword": Decimal("0.92"),
    "group_default": Decimal("0.84"),
    "model_suggestion": Decimal("0.78"),
}
CONTRA_PENALTY = Decimal("0.10")
AUTO_ACCEPT_MIN = Decimal("0.85")
AUTO_ACCEPT_MARGIN = Decimal("0.08")

_ABBR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\ba\s+c\b"), "account"),
    (re.compile(r"\bdr\b"), "debit"),
    (re.compile(r"\bcr\b"), "credit"),
    (re.compile(r"\bgst\b"), "goods and services tax"),
    (re.compile(r"\btds\b"), "tax deducted at source"),
    (re.compile(r"\bpf\b"), "provident fund"),
    (re.compile(r"\bmsme\b"), "micro small medium enterprise"),
)


def normalise(name: str) -> str:
    """Normalise ledger text per Section 12.3 (word-boundary safe abbreviations)."""
    text = name.casefold().strip()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pat, repl in _ABBR_PATTERNS:
        text = pat.sub(repl, text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True, slots=True)
class ResolveCandidateV2:
    code: str
    label: str
    score: Decimal
    reason: str
    report_preview: str
    normal_balance: str
    industry: tuple[str, ...]
    industry_pack_enabled: bool
    sign_flag: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "label": self.label,
            "score": format(self.score.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"),
            "reason": self.reason,
            "report_preview": self.report_preview,
            "normal_balance": self.normal_balance,
            "industry": list(self.industry),
            "industry_pack_enabled": self.industry_pack_enabled,
            "sign_flag": self.sign_flag,
        }


def auto_accept_v2(candidates: Sequence[ResolveCandidateV2]) -> str | None:
    """Return winning code only if score >= 0.85 and margin over #2 >= 0.08."""
    if not candidates:
        return None
    best = candidates[0]
    second = candidates[1].score if len(candidates) > 1 else Decimal("0")
    if best.score >= AUTO_ACCEPT_MIN and (best.score - second) >= AUTO_ACCEPT_MARGIN:
        return best.code
    return None


def resolve_v2(
    ledger_name: str,
    *,
    tally_group: str = "",
    amount: Decimal | int | str | None = None,
    enabled_industries: Sequence[str] | None = None,
    catalog: Sequence[CatalogEntryV2] = SELECTABLE_CATALOG_V2,
    limit: int = 3,
) -> tuple[str, list[ResolveCandidateV2], str | None]:
    """Resolve a ledger name deterministically against selectable v2 codes only."""
    text = normalise(ledger_name)
    group_cf = tally_group.strip().casefold()
    dec_amt = D(amount) if amount is not None else None
    enabled = {"general"}
    for raw in enabled_industries or ():
        for part in raw.split(","):
            if part.strip():
                enabled.add(part.strip().casefold())

    scored: list[ResolveCandidateV2] = []
    for item in catalog:
        # Never resolve to derived or non-selectable totals (C2).
        if item.derived or not item.selectable:
            continue
        score = Decimal("0")
        reason = ""
        norm_aliases = {normalise(a) for a in item.aliases}
        if text and (text in norm_aliases or text == normalise(item.label)):
            score = WEIGHTS["exact_alias"]
            reason = "exact alias"
        elif text and text == normalise(item.code):
            score = WEIGHTS["exact_code"]
            reason = "exact code"
        elif group_cf and any(g.casefold() == group_cf for g in item.tally_groups):
            norm_kw = [normalise(k) for k in item.keywords if normalise(k)]
            if text and any(k in text for k in norm_kw):
                score = WEIGHTS["group_and_keyword"]
                reason = "group + keyword"
            else:
                score = WEIGHTS["group_default"]
                reason = "group default"
        elif text:
            # Weak keyword hit across industry/alias terms when Tally group absent.
            norm_kw = [normalise(k) for k in item.keywords if len(normalise(k)) >= 4]
            if any(k in text for k in norm_kw):
                score = WEIGHTS["model_suggestion"]
                reason = "keyword match"

        if score <= 0:
            continue

        sign_flag = False
        if dec_amt is not None and dec_amt != 0:
            if item.normal_balance == "debit" and dec_amt < 0:
                score = max(Decimal("0"), score - CONTRA_PENALTY)
                reason += "; contra balance"
                sign_flag = True
            elif item.normal_balance == "credit" and dec_amt > 0:
                score = max(Decimal("0"), score - CONTRA_PENALTY)
                reason += "; wrong sign"
                sign_flag = True

        pack_enabled = any(ind.casefold() in enabled for ind in item.industry)
        scored.append(
            ResolveCandidateV2(
                code=item.code,
                label=item.label,
                score=score.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                reason=reason,
                report_preview=format_report_preview(item),
                normal_balance=item.normal_balance,
                industry=item.industry,
                industry_pack_enabled=pack_enabled,
                sign_flag=sign_flag,
            )
        )

    scored.sort(key=lambda c: (-c.score, 0 if c.industry_pack_enabled else 1, c.code))
    top = scored[: max(1, limit)]
    return text, top, auto_accept_v2(top)
