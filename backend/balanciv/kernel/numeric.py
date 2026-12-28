"""Locale-aware, non-throwing numeric parser for Shared Kernel ``K``."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

NullReason = Literal["EMPTY", "DASH", "NIL", "NA", "PERCENT", "INVALID"]
SignSource = Literal["NONE", "PLUS", "LEADING_MINUS", "TRAILING_MINUS", "PAREN"]
Side = Literal["NONE", "DR", "CR"]

_DASH_CHARS = frozenset({"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"})
_MINUS_TRANSLATION = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u00a0": " ",
        "\u2007": " ",
        "\u202f": " ",
    }
)
_NIL_TOKENS = frozenset({"nil", "nil.", "zero"})
_NA_TOKENS = frozenset({"n/a", "na", "n.a.", "n.a", "not applicable", "none", "null"})
_SIDE_SUFFIX_RE = re.compile(r"^(.*?)\s*\b(DR|CR)\.?$", re.IGNORECASE)
_CURRENCY_RE = re.compile(r"(?:₹|Rs\.?|INR|USD|EUR|GBP|\$|€|£)", re.IGNORECASE)
_SCALE_SUFFIX_RE = re.compile(
    r"^(.*?)\s*(crores?|crs?|cr\.?|lakhs?|lacs?|millions?|mn\.?|thousands?|k)\s*$",
    re.IGNORECASE,
)
_INDIAN_GROUP_RE = re.compile(r"^\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d+)?$")
_WESTERN_GROUP_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_PLAIN_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_UNICODE_DIGIT_RE = re.compile(r"\d")


def _normalize_digits_and_text(raw: str) -> str:
    nfkc = unicodedata.normalize("NFKC", raw).translate(_MINUS_TRANSLATION)
    chars: list[str] = []
    for ch in nfkc:
        if _UNICODE_DIGIT_RE.fullmatch(ch) and not ("0" <= ch <= "9"):
            chars.append(str(unicodedata.digit(ch)))
        else:
            chars.append(ch)
    return " ".join("".join(chars).strip().split())


def _scale_pow10_from_token(token: str) -> int:
    low = token.casefold().rstrip(".")
    if low in {"crore", "crores", "cr", "crs"}:
        return 7
    if low in {"lakh", "lakhs", "lac", "lacs"}:
        return 5
    if low in {"million", "millions", "mn"}:
        return 6
    if low in {"thousand", "thousands", "k"}:
        return 3
    return 0


def _validate_grouping(num_part: str) -> bool:
    if "," not in num_part:
        return bool(_PLAIN_NUM_RE.fullmatch(num_part))
    return bool(
        _INDIAN_GROUP_RE.fullmatch(num_part) or _WESTERN_GROUP_RE.fullmatch(num_part)
    )


@dataclass(frozen=True, slots=True)
class ParsedAmount:
    """Structured outcome of :func:`parse_amount` (never throws on bad input)."""

    raw_text: str
    value: Decimal | None
    null_reason: NullReason | None = None
    sign_source: SignSource = "NONE"
    grouping_ok: bool = True
    side: Side = "NONE"
    suffix_scale_pow10: int = 0
    is_percent: bool = False


def parse_amount(
    raw: str | None,
    locale_hints: Mapping[str, str] | None = None,
) -> ParsedAmount:
    """Parse any messy financial amount token deterministically without raising."""
    raw_text = "" if raw is None else raw
    if raw is None:
        return ParsedAmount(raw_text="", value=None, null_reason="EMPTY")

    cleaned = _normalize_digits_and_text(raw)
    if not cleaned:
        return ParsedAmount(raw_text=raw_text, value=None, null_reason="EMPTY")

    # Lone dash tokens (hyphen, en/em/figure dash, Unicode minus) -> DASH (None).
    if len(cleaned) == 1 and cleaned in _DASH_CHARS:
        return ParsedAmount(raw_text=raw_text, value=None, null_reason="DASH")
    if set(cleaned) <= _DASH_CHARS:
        return ParsedAmount(raw_text=raw_text, value=None, null_reason="DASH")

    low = cleaned.casefold()
    if low in _NIL_TOKENS:
        return ParsedAmount(raw_text=raw_text, value=Decimal("0"), null_reason="NIL")
    if low in _NA_TOKENS:
        return ParsedAmount(raw_text=raw_text, value=None, null_reason="NA")

    is_percent = False
    if cleaned.endswith("%"):
        is_percent = True
        body = cleaned[:-1].strip()
    else:
        body = cleaned

    # Disambiguate Indian "Cr" (Crores vs Credit side):
    # - Explicit multi-letter words (crore/crores/crs/lakh/lac/million/thousand/k) -> scale.
    # - Short "Cr"/"Cr." when unsigned decimal (or locale_hints={"mode": "statement"}) -> Crores.
    # - "Dr"/"DR" or signed/all-caps "CR" (or locale_hints={"mode": "tb"}) -> Trial Balance side.
    hint_mode = (locale_hints or {}).get("mode", "").casefold()
    side: Side = "NONE"
    suffix_scale = 0
    scale_match = _SCALE_SUFFIX_RE.match(body)
    if scale_match is not None:
        candidate_body = scale_match.group(1).strip()
        token_raw = scale_match.group(2).strip()
        token_low = token_raw.casefold().rstrip(".")
        is_ambiguous_cr = token_low == "cr"
        treat_as_side = is_ambiguous_cr and (
            hint_mode == "tb"
            or token_raw == "CR"
            or candidate_body.startswith(("-", "+", "("))
        )
        if not treat_as_side and any(ch.isdigit() for ch in candidate_body):
            body = candidate_body
            suffix_scale = _scale_pow10_from_token(token_raw)

    if suffix_scale == 0:
        side_match = _SIDE_SUFFIX_RE.match(body)
        if side_match is not None:
            body = side_match.group(1).strip()
            side = "DR" if side_match.group(2).upper() == "DR" else "CR"

    # Strip currency symbols/codes before sign/grouping inspection.
    body = _CURRENCY_RE.sub("", body).strip()

    sign_source: SignSource = "NONE"
    negative = False
    if body.startswith("(") and body.endswith(")"):
        negative = True
        sign_source = "PAREN"
        body = body[1:-1].strip()
    elif body.startswith("-"):
        negative = True
        sign_source = "LEADING_MINUS"
        body = body[1:].strip()
    elif body.endswith("-"):
        negative = True
        sign_source = "TRAILING_MINUS"
        body = body[:-1].strip()
    elif body.startswith("+"):
        sign_source = "PLUS"
        body = body[1:].strip()

    # Handle currency symbol left inside parentheses (e.g. "(₹1,200)").
    body = _CURRENCY_RE.sub("", body).strip()
    # Remove spaces used as thin thousands separators only when digits surround them.
    compact = re.sub(r"(?<=\d)\s+(?=\d)", "", body)
    if not compact:
        return ParsedAmount(
            raw_text=raw_text,
            value=None,
            null_reason="INVALID",
            sign_source=sign_source,
            grouping_ok=False,
            side=side,
            suffix_scale_pow10=suffix_scale,
            is_percent=is_percent,
        )

    grouping_ok = _validate_grouping(compact)
    if not grouping_ok:
        return ParsedAmount(
            raw_text=raw_text,
            value=None,
            null_reason="INVALID",
            sign_source=sign_source,
            grouping_ok=False,
            side=side,
            suffix_scale_pow10=suffix_scale,
            is_percent=is_percent,
        )

    plain = compact.replace(",", "")
    try:
        dec = Decimal(plain)
    except InvalidOperation:
        return ParsedAmount(
            raw_text=raw_text,
            value=None,
            null_reason="INVALID",
            sign_source=sign_source,
            grouping_ok=False,
            side=side,
            suffix_scale_pow10=suffix_scale,
            is_percent=is_percent,
        )
    if not dec.is_finite():
        return ParsedAmount(
            raw_text=raw_text,
            value=None,
            null_reason="INVALID",
            sign_source=sign_source,
            grouping_ok=False,
            side=side,
            suffix_scale_pow10=suffix_scale,
            is_percent=is_percent,
        )
    if negative and side == "NONE":
        dec = -dec
    elif negative and side != "NONE":
        # Dr/Cr suffix sets the side explicitly; negate only when no side marker exists.
        dec = abs(dec)

    if is_percent:
        return ParsedAmount(
            raw_text=raw_text,
            value=dec,
            null_reason="PERCENT",
            sign_source=sign_source,
            grouping_ok=True,
            side=side,
            suffix_scale_pow10=0,
            is_percent=True,
        )

    return ParsedAmount(
        raw_text=raw_text,
        value=dec,
        null_reason=None,
        sign_source=sign_source,
        grouping_ok=True,
        side=side,
        suffix_scale_pow10=suffix_scale,
        is_percent=False,
    )
