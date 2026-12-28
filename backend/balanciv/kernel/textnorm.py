"""Deterministic text normalization for Indian/global accounting labels."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_MULTI_WS_RE = re.compile(r"\s+")
_ABBR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\ba\s*/\s*c\b", re.IGNORECASE), "account"),
    (re.compile(r"\bp\s*&\s*l\b", re.IGNORECASE), "profit and loss"),
    (re.compile(r"\bdr\.?\b", re.IGNORECASE), "debit"),
    (re.compile(r"\bcr\.?\b", re.IGNORECASE), "credit"),
)


def expand_abbreviations(text: str) -> str:
    """Expand standard Indian accounting abbreviations (``a/c``, ``p&l``, ``dr``, ``cr``)."""
    result = unicodedata.normalize("NFKC", text)
    for pattern, replacement in _ABBR_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def normalize_text(text: str, *, expand_abbr: bool = True) -> str:
    """Normalize text with NFKC, casefold, punctuation collapse, and optional abbreviations."""
    normalized = unicodedata.normalize("NFKC", text)
    if expand_abbr:
        normalized = expand_abbreviations(normalized)
    normalized = normalized.casefold().replace("&", " and ")
    normalized = _NON_ALNUM_RE.sub(" ", normalized)
    return _MULTI_WS_RE.sub(" ", normalized).strip()
