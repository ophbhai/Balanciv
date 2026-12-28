"""``O6`` candidate lattice, ``K.numeric`` validation, ``V2/V1/V0`` levels & ``V2.8`` flags."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from balanciv.kernel.numeric import parse_amount
from balanciv_ocr.contracts import OcrCellCandidate, OcrFlagCode, VerificationLevel
from balanciv_ocr.engines import DualPassCellRead

_CONFUSIONS: dict[str, tuple[str, ...]] = {
    "0": ("O",),
    "O": ("0",),
    "o": ("0",),
    "1": ("7", "l"),
    "7": ("1",),
    "l": ("1",),
    "I": ("1",),
    "5": ("6", "S"),
    "6": ("5",),
    "S": ("5",),
    "8": ("B",),
    "B": ("8",),
    "2": ("Z",),
    "Z": ("2",),
    "9": ("4",),
    "4": ("9",),
}


@dataclass(frozen=True, slots=True)
class LatticeConfig:
    """Explicit configurable thresholds for ``O6`` candidate lattice & level assignment."""

    max_candidates: int = 6
    low_conf_char_threshold: float = 0.92
    v2_min_digit_conf: float = 0.95
    v1_min_cell_conf: float = 0.98
    low_conf_flag_threshold: float = 0.90


class LatticeDecision(BaseModel):
    """Output of ``O6`` lattice building & level/flag assignment for one cell."""

    model_config = ConfigDict(frozen=True)

    cell_id: str
    text_top1: str
    conf_top1: float = Field(ge=0.0, le=1.0)
    candidates: tuple[OcrCellCandidate, ...]
    verification_level: VerificationLevel
    is_dash_or_nil_token: bool = False
    format_ambiguous: bool = False
    flags: tuple[dict[str, Any], ...] = ()


def _normalize_compare_text(text: str) -> str:
    return " ".join(text.strip().split())


def _is_dash_or_nil(text: str) -> bool:
    parsed = parse_amount(text)
    return parsed.null_reason in {"DASH", "NIL"}


def _min_digit_confidence(text: str, char_confs: tuple[float, ...], fallback: float) -> float:
    digit_confs = [
        char_confs[i] if i < len(char_confs) else fallback
        for i, ch in enumerate(text)
        if ch.isdigit()
    ]
    return min(digit_confs) if digit_confs else fallback


def _separator_and_bracket_variants(text: str) -> list[str]:
    variants: list[str] = []
    if "," in text:
        variants.append(text.replace(",", "."))
    if "." in text:
        variants.append(text.replace(".", ","))
    if text.startswith("(") and not text.endswith(")"):
        variants.append(text + ")")
    if text.endswith(")") and not text.startswith("("):
        variants.append("(" + text)
    if text.startswith("\u2212"):
        variants.append("-" + text[1:])
    if text.startswith("-") and len(text) > 1:
        variants.append("(" + text[1:] + ")")
    return variants


def build_candidate_lattice(
    read: DualPassCellRead,
    *,
    config: LatticeConfig | None = None,
    page_no: int = 1,
    table_id: str = "",
) -> LatticeDecision:
    """Build capped candidate lattice, validate via ``K.numeric``, and assign ``V2/V1/V0``."""
    cfg = config if config is not None else LatticeConfig()
    prim = read.primary
    sec = read.secondary
    flags: list[dict[str, Any]] = []

    raw_top1 = prim.text.strip()
    top1_conf = max(0.0, min(1.0, prim.confidence))

    # Missing/unreadable primary engine failure -> V0 + flag.
    if prim.error is not None or not raw_top1:
        code: OcrFlagCode = "UNREADABLE" if prim.error is not None else "MISSING"
        flags.append(
            {
                "scope": "CELL",
                "target_id": read.cell_id,
                "code": code,
                "severity": "ERROR",
                "detail": {
                    "table_id": table_id,
                    "cell_id": read.cell_id,
                    "page_no": page_no,
                    "error": prim.error,
                },
            }
        )
        return LatticeDecision(
            cell_id=read.cell_id,
            text_top1="",
            conf_top1=0.0,
            candidates=(),
            verification_level="V0",
            flags=tuple(flags),
        )

    scored: dict[str, tuple[float, str]] = {}

    def _add(cand_text: str, score: float, engine: str) -> None:
        cleaned = _normalize_compare_text(cand_text)
        if not cleaned:
            return
        penalty = 0.0
        if read.is_numeric:
            parsed = parse_amount(cleaned)
            if parsed.null_reason == "INVALID" or not parsed.grouping_ok:
                penalty = 0.18
        adj_score = max(0.0, min(1.0, round(score - penalty, 4)))
        prev = scored.get(cleaned)
        if prev is None or adj_score > prev[0]:
            scored[cleaned] = (adj_score, engine)

    # 1. Primary n-best.
    _add(raw_top1, top1_conf, prim.engine)
    for alt_text, alt_score in prim.n_best:
        _add(alt_text, alt_score, f"{prim.engine}:nbest")

    # 2. Secondary read.
    if sec is not None and sec.error is None and sec.text.strip():
        _add(sec.text, sec.confidence, sec.engine)

    # 3. Confusion substitutions ONLY at low-confidence character positions.
    if read.is_numeric:
        confs = prim.char_confidences
        for idx, ch in enumerate(raw_top1):
            c_conf = confs[idx] if idx < len(confs) else top1_conf
            if c_conf >= cfg.low_conf_char_threshold and top1_conf >= cfg.low_conf_char_threshold:
                continue
            for repl in _CONFUSIONS.get(ch, ()):
                mutated = raw_top1[:idx] + repl + raw_top1[idx + 1 :]
                _add(mutated, top1_conf * 0.88, "lattice:confusion")

        # 4. Separator & bracket variants.
        for var in _separator_and_bracket_variants(raw_top1):
            _add(var, top1_conf * 0.82, "lattice:separator")

        # 5. Single missing-digit / extra-digit hypotheses at low-conf positions.
        if top1_conf < cfg.low_conf_char_threshold:
            for idx, ch in enumerate(raw_top1):
                if ch.isdigit():
                    dropped = raw_top1[:idx] + raw_top1[idx + 1 :]
                    _add(dropped, top1_conf * 0.72, "lattice:del_digit")
                    break

    ordered = sorted(
        (
            OcrCellCandidate(engine=eng, text=txt, confidence=sc)
            for txt, (sc, eng) in scored.items()
        ),
        key=lambda c: (-c.confidence, c.text),
    )[: cfg.max_candidates]

    # Validate top-1 via shared kernel K.numeric (never reimplement number parsing!).
    format_ambig = False
    is_dash_nil = False
    if read.is_numeric:
        parsed_top1 = parse_amount(raw_top1)
        is_dash_nil = parsed_top1.null_reason in {"DASH", "NIL"}
        if not is_dash_nil and (
            parsed_top1.null_reason == "INVALID" or not parsed_top1.grouping_ok
        ):
            format_ambig = True
            flags.append(
                {
                    "scope": "CELL",
                    "target_id": read.cell_id,
                    "code": "FORMAT_AMBIGUOUS",
                    "severity": "WARNING",
                    "detail": {
                        "table_id": table_id,
                        "cell_id": read.cell_id,
                        "page_no": page_no,
                        "raw_text": raw_top1,
                    },
                }
            )

    # Verification level assignment (NO V3 in P6!).
    engines_agree = (
        sec is not None
        and sec.error is None
        and _normalize_compare_text(sec.text) == _normalize_compare_text(raw_top1)
    )
    min_d_conf = _min_digit_confidence(raw_top1, prim.char_confidences, top1_conf)
    sec_min_d_conf = (
        _min_digit_confidence(sec.text, sec.char_confidences, sec.confidence)
        if sec is not None
        else 0.0
    )

    if (
        read.second_opinion_independent
        and engines_agree
        and min(min_d_conf, sec_min_d_conf) >= cfg.v2_min_digit_conf
        and not format_ambig
    ):
        level: VerificationLevel = "V2"
    elif top1_conf >= cfg.v1_min_cell_conf and not format_ambig:
        level = "V1"
    else:
        level = "V0"

    if sec is not None and sec.error is None and sec.text.strip() and not engines_agree:
        flags.append(
            {
                "scope": "CELL",
                "target_id": read.cell_id,
                "code": "ENGINE_CONFLICT",
                "severity": "ERROR",
                "detail": {
                    "table_id": table_id,
                    "cell_id": read.cell_id,
                    "page_no": page_no,
                    "primary": raw_top1,
                    "secondary": sec.text,
                    "independent": read.second_opinion_independent,
                },
            }
        )
    elif level == "V0" and not format_ambig and top1_conf < cfg.low_conf_flag_threshold:
        flags.append(
            {
                "scope": "CELL",
                "target_id": read.cell_id,
                "code": "LOW_CONF",
                "severity": "WARNING",
                "detail": {
                    "table_id": table_id,
                    "cell_id": read.cell_id,
                    "page_no": page_no,
                    "confidence": top1_conf,
                },
            }
        )

    return LatticeDecision(
        cell_id=read.cell_id,
        text_top1=raw_top1,
        conf_top1=top1_conf,
        candidates=tuple(ordered),
        verification_level=level,
        is_dash_or_nil_token=is_dash_nil,
        format_ambiguous=format_ambig,
        flags=tuple(flags),
    )
