"""F7 Indian-statement OCR hardening & TextLines -> B4 scale hierarchy (isolated in S-OCR)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

_FOOTNOTE_SUFFIX_RE = re.compile(
    r"^(?P<num>[(\-]?\d[\d,]*(?:\.\d+)?[)\-]?)\s*(?P<note>\([a-zA-Z0-9]+\)|[¹²³⁴⁵⁶⁷⁸⁹⁰\*†‡]+)$"
)
_DOTTED_LEADER_RE = re.compile(r"\.{3,}|_{3,}")
_CONTD_RE = re.compile(r"\(\s*contd\.?\s*\)|\bcontinued\b", re.IGNORECASE)
_SCALE_UNIT_RE = re.compile(
    r"\b(?:rs\.?|inr|₹)?\s*(?:in\s+)?(crores?|crs?\.?|lakhs?|lacs?|millions?|thousands?)\b",
    re.IGNORECASE,
)


def strip_footnote_marker(token: str) -> tuple[str, str]:
    """Separate glued markers like ``1,200(a)`` or ``500¹`` -> ``(num, note)``."""
    cleaned = token.strip()
    match = _FOOTNOTE_SUFFIX_RE.match(cleaned)
    if match is None:
        return cleaned, ""
    return match.group("num"), match.group("note")


def clean_dotted_leaders(text: str) -> str:
    """Collapse dotted leader lines and underscores commonly used in Indian print schedules."""
    return re.sub(r"\s{2,}", " ", _DOTTED_LEADER_RE.sub(" ", text)).strip()


def is_continuation_table(heading: str) -> bool:
    return bool(_CONTD_RE.search(heading))


def split_two_page_spread(width: int, height: int) -> tuple[tuple[int, int, int, int], ...]:
    """Split landscape double-page spread at gutter when aspect ratio > 1.35."""
    if width > int(height * 1.35) and width > 0 and height > 0:
        mid = width // 2
        return ((0, 0, mid, height), (mid, 0, width, height))
    return ((0, 0, width, height),)


@dataclass(frozen=True, slots=True)
class HardenedCellDecision:
    value_text: str
    verification_level: str
    flags: tuple[str, ...]
    auto_accept_allowed: bool


def assess_handwriting_or_strike(
    text: str,
    *,
    has_strikethrough: bool = False,
    is_handwritten: bool = False,
    has_stamp_overlap: bool = False,
) -> HardenedCellDecision:
    """Never auto-accept struck-through, handwritten, or stamp-obscured entries."""
    flags: list[str] = []
    if has_strikethrough:
        flags.append("STRIKETHROUGH")
    if is_handwritten:
        flags.append("HANDWRITTEN")
        flags.append("UNREADABLE")
    if has_stamp_overlap:
        flags.append("STAMP_OVERLAP")
    if flags:
        return HardenedCellDecision(
            value_text=text,
            verification_level="V0",
            flags=tuple(flags),
            auto_accept_allowed=False,
        )
    return HardenedCellDecision(
        value_text=text,
        verification_level="V1",
        flags=(),
        auto_accept_allowed=True,
    )


def quality_too_low_advice(quality_score: float, *, threshold: float = 0.35) -> str | None:
    if quality_score < threshold:
        return "QUALITY_TOO_LOW: rescan at 300 dpi or supply digital Excel/XBRL."
    return None


def _norm_scale(word: str) -> str:
    low = word.casefold()
    if low.startswith(("crore", "cr")):
        return "CRORES"
    if low.startswith(("lakh", "lac")):
        return "LAKHS"
    if low.startswith("mill"):
        return "MILLIONS"
    if low.startswith("thous"):
        return "THOUSANDS"
    return "UNITS"


def extract_title_scale_hint(text_lines: Sequence[str]) -> str | None:
    """Extract normalized unit scale hint from OCR ``TextLines`` (titles/unit notes)."""
    for line in text_lines:
        match = _SCALE_UNIT_RE.search(line)
        if match is not None:
            return _norm_scale(match.group(1))
    return None


def resolve_title_vs_header_scale(
    text_lines: Sequence[str],
    header_scale_hint: str | None,
) -> dict[str, object]:
    """Wire OCR TextLines into B4 scale resolution; mark UNCLEAR & defer on conflict."""
    title_scale = extract_title_scale_hint(text_lines)
    norm_header = _norm_scale(header_scale_hint) if header_scale_hint else None
    if title_scale and norm_header and title_scale != norm_header:
        return {
            "scale": "UNCLEAR",
            "source": "CONFLICT_TITLE_VS_HEADER",
            "title_scale": title_scale,
            "header_scale": norm_header,
            "defer_constraints": True,
        }
    resolved = norm_header or title_scale or "UNITS"
    source = "HEADER" if norm_header else ("TITLE_TEXT_LINE" if title_scale else "DEFAULT")
    return {
        "scale": resolved,
        "source": source,
        "title_scale": title_scale,
        "header_scale": norm_header,
        "defer_constraints": False,
    }
