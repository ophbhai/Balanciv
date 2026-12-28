"""P13.2-P13.6 AI proposal modules (retrieval, doc/col check, explainer, RAG, notes drafting)."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from balanciv.kernel.money import D, q

# --- P13.2 Mapping proposal hybrid lexical retrieval & calibration ---


@dataclass(frozen=True, slots=True)
class MappingProposal:
    node_key: str
    score: float
    calibrated_conf: float
    evidence: str
    auto_approve_allowed: bool = False  # Always False above materiality.


def _tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+", text.casefold()) if len(tok) > 1}


def calibrate_confidence(raw_score: float, history: Sequence[tuple[float, bool]]) -> float:
    """Simple monotonic empirical acceptance-rate calibration over history buckets."""
    if not history:
        return round(min(max(raw_score, 0.0), 0.99), 4)
    bucket_lo = max(0.0, raw_score - 0.15)
    bucket_hi = min(1.0, raw_score + 0.15)
    nearby = [accepted for s, accepted in history if bucket_lo <= s <= bucket_hi]
    if not nearby:
        return round(min(max(raw_score, 0.0), 0.99), 4)
    return round(sum(1 for a in nearby if a) / len(nearby), 4)


def retrieve_mapping_proposals(
    ledger_name: str,
    node_catalog: Mapping[str, Sequence[str]],
    *,
    acceptance_history: Sequence[tuple[float, bool]] = (),
    top_k: int = 3,
) -> list[MappingProposal]:
    """Deterministic lexical overlap retrieval (no network, no write path)."""
    q_toks = _tokens(ledger_name)
    scored: list[MappingProposal] = []
    for node_key, phrases in node_catalog.items():
        best = 0.0
        best_phrase = ""
        for phrase in phrases:
            p_toks = _tokens(phrase)
            if not q_toks or not p_toks:
                continue
            inter = len(q_toks & p_toks)
            union = len(q_toks | p_toks)
            jacc = inter / union
            if jacc > best:
                best = jacc
                best_phrase = phrase
        if best > 0.0:
            cal = calibrate_confidence(best, acceptance_history)
            scored.append(
                MappingProposal(
                    node_key=node_key,
                    score=round(best, 4),
                    calibrated_conf=cal,
                    evidence=f"alias={best_phrase}",
                    auto_approve_allowed=False,
                )
            )
    scored.sort(key=lambda p: (-p.score, p.node_key))
    return scored[:top_k]


# --- P13.3 Document type & column-role agreement checker ---


def reconcile_column_role_suggestion(
    ai_roles: Mapping[int, str],
    b4_arithmetic_roles: Mapping[int, str],
) -> tuple[bool, list[int]]:
    """Require exact agreement with B4 arithmetic scorer; disagreements route to review."""
    mismatched = sorted(
        col
        for col in set(ai_roles) | set(b4_arithmetic_roles)
        if ai_roles.get(col) != b4_arithmetic_roles.get(col)
    )
    return (not mismatched), mismatched


# --- P13.4 Proof-grounded check explainer + statistical anomaly screening ---


_RULE_OR_ROW_ID_RE = re.compile(r"\b(?:TB|PS|WS|ROW|CELL)-[A-Za-z0-9_]+\b")


def validate_explanation_citations(
    explanation_text: str,
    allowed_ids: frozenset[str],
) -> tuple[bool, list[str]]:
    """Reject hallucinated rule/row IDs not present in the source proof JSON."""
    cited = set(_RULE_OR_ROW_ID_RE.findall(explanation_text))
    hallucinated = sorted(cid for cid in cited if cid not in allowed_ids)
    return (not hallucinated), hallucinated


def detect_statistical_anomalies(
    amounts: Sequence[Decimal],
    *,
    prior_total: Decimal | None = None,
    curr_total: Decimal | None = None,
    yoy_pct_threshold: Decimal = Decimal("25"),
) -> list[dict[str, str]]:
    """Pure statistical screening first (Benford leading digit, round-number cluster, YoY)."""
    flags: list[dict[str, str]] = []
    nonzero = [abs(a) for a in amounts if a != 0]
    if len(nonzero) >= 10:
        round_count = sum(1 for a in nonzero if a % Decimal("1000") == 0)
        if round_count / len(nonzero) >= 0.6:
            flags.append(
                {
                    "kind": "ROUND_NUMBER_CLUSTER",
                    "label": "analytical",
                    "detail": (
                        f"{round_count}/{len(nonzero)} nonzero amounts are exact "
                        "multiples of 1000."
                    ),
                }
            )
        digits = Counter(str(int(a))[0] for a in nonzero if int(a) >= 1)
        total_d = sum(digits.values())
        if total_d >= 20:
            benford_1 = math.log10(2.0)
            obs_1 = digits.get("1", 0) / total_d
            if abs(obs_1 - benford_1) > 0.25:
                flags.append(
                    {
                        "kind": "BENFORD_DEVIATION",
                        "label": "analytical",
                        "detail": (
                            f"Leading digit '1' share {obs_1:.2f} deviates from "
                            f"Benford {benford_1:.2f}."
                        ),
                    }
                )
    if prior_total is not None and curr_total is not None and prior_total != 0:
        pct = q(abs(curr_total - prior_total) * Decimal("100") / abs(prior_total))
        if pct > yoy_pct_threshold:
            flags.append(
                {
                    "kind": "YOY_OUTLIER",
                    "label": "analytical",
                    "detail": f"YoY variance {pct}% exceeds {yoy_pct_threshold}%.",
                }
            )
    return flags


# --- P13.5 Standards RAG copilot (citations, refusal, stale warning) ---


@dataclass(frozen=True, slots=True)
class StandardPassage:
    passage_id: str
    standard: str
    paragraph: str
    jurisdiction: str
    text: str
    effective_from: date
    effective_to: date | None = None
    source_licence: str = "user_supplied"


@dataclass(frozen=True, slots=True)
class CopilotAnswer:
    answered: bool
    text: str
    citations: tuple[str, ...]
    jurisdiction: str = ""
    effective_date: str = ""
    stale_warning: bool = False
    banner: str = "Not audit advice — verify against authoritative standards."


def answer_standards_query(
    query: str,
    corpus: Sequence[StandardPassage],
    *,
    as_of: date | None = None,
) -> CopilotAnswer:
    check_date = as_of or date.today()
    q_toks = _tokens(query)
    matches: list[tuple[int, StandardPassage]] = []
    for passage in corpus:
        overlap = len(q_toks & _tokens(f"{passage.standard} {passage.paragraph} {passage.text}"))
        if overlap >= 2:
            matches.append((overlap, passage))
    if not matches:
        return CopilotAnswer(
            answered=False,
            text="No relevant standard passage found in the licensed corpus.",
            citations=(),
        )
    matches.sort(key=lambda item: (-item[0], item[1].passage_id))
    top = matches[0][1]
    stale = top.effective_to is not None and check_date > top.effective_to
    citation = f"{top.standard} {top.paragraph} ({top.passage_id})"
    return CopilotAnswer(
        answered=True,
        text=f"{top.text} [{citation}]",
        citations=(citation,),
        jurisdiction=top.jurisdiction,
        effective_date=top.effective_from.isoformat(),
        stale_warning=stale,
    )


# --- P13.6 Notes drafting with strict {{amount:node_key:period}} placeholders ---


_PLACEHOLDER_RE = re.compile(r"\{\{amount:([A-Za-z0-9_]+):([A-Za-z0-9_-]+)\}\}")
_ALLOWED_YEAR_OR_NOTE_RE = re.compile(
    r"\b(?:Note\s+\d+|20\d{2}-\d{2}|19\d{2}|20\d{2})\b",
    re.IGNORECASE,
)
_ANY_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")


def render_note_template(
    template: str,
    approved_amounts: Mapping[tuple[str, str], Decimal],
    *,
    scale_label: str = "INR",
) -> str:
    """Resolve ``{{amount:node_key:period}}`` placeholders; reject any literal number."""
    # Strip valid placeholders and allowed years/note refs before scanning for forbidden literals.
    scrubbed = _PLACEHOLDER_RE.sub("", template)
    scrubbed = _ALLOWED_YEAR_OR_NOTE_RE.sub("", scrubbed)
    stray = _ANY_NUMBER_RE.findall(scrubbed)
    if stray:
        raise ValueError(f"Forbidden literal numeric text in drafted note: {stray}")

    def _replace(match: re.Match[str]) -> str:
        node_key = match.group(1)
        period = match.group(2)
        if (node_key, period) not in approved_amounts:
            raise KeyError(f"Missing approved posting for placeholder ({node_key}, {period}).")
        val = q(D(approved_amounts[(node_key, period)]))
        return f"{scale_label} {val:,.2f}"

    return _PLACEHOLDER_RE.sub(_replace, template)
