"""Universal Indian financial period-key normalizer for Block ``B4``."""

from __future__ import annotations

import calendar
import re
from datetime import date

from balanciv.compiler.models import PeriodKey

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_INTERIM_FY_RE = re.compile(
    r"\b(Q[1-4]|H[12]|9M|6M|3M)\s*[-/]?\s*(?:FY\s*)?(\d{2,4})(?:\s*[-/]\s*(\d{2,4}))?\b",
    re.IGNORECASE,
)
_BARE_INTERIM_RE = re.compile(r"^\s*(Q[1-4]|H[12]|9M|6M|3M)\s*$", re.IGNORECASE)
_FY_RANGE_RE = re.compile(
    r"\b(?:FY\s*)?(\d{4})\s*[-/]\s*(\d{2,4})\b",
    re.IGNORECASE,
)
_FY_SHORT_RE = re.compile(r"\bFY\s*'?(\d{2}|\d{4})\b", re.IGNORECASE)
_DMY_MONTH_NAME_RE = re.compile(
    r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})[.,]?\s+(\d{4})\b",
    re.IGNORECASE,
)
_MDY_MONTH_NAME_RE = re.compile(
    r"\b([A-Za-z]{3,9})[.,]?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4})[-./](\d{1,2})[-./](\d{1,2})\b")
_NUM_DATE_RE = re.compile(r"\b(\d{1,2})[-./](\d{1,2})[-./](\d{4})\b")
_STANDALONE_YEAR_RE = re.compile(r"\b(199\d|20\d{2})\b")


def _expand_year(raw: str) -> int:
    yr = int(raw)
    if yr < 100:
        return 2000 + yr if yr < 80 else 1900 + yr
    return yr


def _month_end_date(year: int, month: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day)


def _fy_bounds(end_year: int, fy_start_month: int) -> tuple[date, date]:
    if fy_start_month == 1:
        return date(end_year, 1, 1), date(end_year, 12, 31)
    start_year = end_year - 1
    end_month = fy_start_month - 1
    return date(start_year, fy_start_month, 1), _month_end_date(end_year, end_month)


def _add_months(d: date, months: int) -> date:
    total = (d.year * 12 + (d.month - 1)) + months
    yr, m0 = divmod(total, 12)
    return date(yr, m0 + 1, 1)


def _fy_label(end_year: int, fy_start_month: int) -> str:
    if fy_start_month == 1:
        return f"FY{end_year}"
    return f"FY{end_year - 1}-{str(end_year)[-2:]}"


def normalize_period_key(
    raw_label: str,
    *,
    fy_start_month: int = 4,
) -> PeriodKey | None:
    """Parse an Indian/global financial period label into a structured ``PeriodKey``."""
    cleaned = " ".join(raw_label.strip().split())
    if not cleaned:
        return None
    if not (1 <= fy_start_month <= 12):
        raise ValueError(f"fy_start_month must be in 1..12, got {fy_start_month}.")

    # Bare interim label like "Q4" without any year -> needs_confirmation.
    bare_m = _BARE_INTERIM_RE.match(cleaned)
    if bare_m is not None:
        tok = bare_m.group(1).upper()
        dur = (
            3
            if tok.startswith("Q")
            else (9 if tok == "9M" else (6 if tok in {"6M", "H1", "H2"} else 3))
        )
        return PeriodKey(
            period_start=None,
            period_end=None,
            duration_months=dur,
            is_interim=True,
            canonical_label=tok,
            needs_confirmation=True,
            raw_label=raw_label,
        )

    # Interim + FY: e.g. "Q4 FY25", "9M FY25", "H1 FY 2024-25".
    int_m = _INTERIM_FY_RE.search(cleaned)
    if int_m is not None:
        tok = int_m.group(1).upper()
        y1 = _expand_year(int_m.group(2))
        y2 = int_m.group(3)
        end_year = _expand_year(y2) if y2 else y1
        if y2 and end_year < y1:
            end_year = (y1 // 100) * 100 + (end_year % 100)
        fy_start, _fy_end = _fy_bounds(end_year, fy_start_month)
        if tok == "Q1":
            p_start = fy_start
            dur = 3
        elif tok == "Q2":
            p_start = _add_months(fy_start, 3)
            dur = 3
        elif tok == "Q3":
            p_start = _add_months(fy_start, 6)
            dur = 3
        elif tok == "Q4":
            p_start = _add_months(fy_start, 9)
            dur = 3
        elif tok in {"H1", "6M"}:
            p_start = fy_start
            dur = 6
        elif tok == "H2":
            p_start = _add_months(fy_start, 6)
            dur = 6
        elif tok == "9M":
            p_start = fy_start
            dur = 9
        else:
            p_start = fy_start
            dur = 3
        p_end_first = _add_months(p_start, dur - 1)
        p_end = _month_end_date(p_end_first.year, p_end_first.month)
        return PeriodKey(
            period_start=p_start,
            period_end=p_end,
            duration_months=dur,
            is_interim=True,
            canonical_label=f"{tok} {_fy_label(end_year, fy_start_month)}",
            needs_confirmation=False,
            raw_label=raw_label,
        )

    # Full date with month name: "As at 31 March 2025", "Year ended March 31, 2025".
    is_as_at = bool(re.search(r"\bas\s+at\b|\bas\s+on\b|\bas\s+of\b", cleaned, re.IGNORECASE))
    dmy_m = _DMY_MONTH_NAME_RE.search(cleaned)
    if dmy_m is not None:
        day = int(dmy_m.group(1))
        month = _MONTH_NAMES.get(dmy_m.group(2).casefold())
        year = int(dmy_m.group(3))
        if (
            month is not None
            and 1 <= day <= calendar.monthrange(year, month)[1]
            and 1990 <= year <= 2099
        ):
            dmy_end = date(year, month, day)
            dmy_start: date | None = None if is_as_at else _fy_bounds(year, fy_start_month)[0]
            dmy_dur: int | None = None if is_as_at else 12
            canon = (
                _fy_label(year, fy_start_month)
                if month == (fy_start_month - 1 or 12)
                else dmy_end.isoformat()
            )
            return PeriodKey(
                period_start=dmy_start,
                period_end=dmy_end,
                duration_months=dmy_dur,
                is_interim=False,
                canonical_label=canon,
                needs_confirmation=False,
                raw_label=raw_label,
            )

    mdy_m = _MDY_MONTH_NAME_RE.search(cleaned)
    if mdy_m is not None:
        month = _MONTH_NAMES.get(mdy_m.group(1).casefold())
        day = int(mdy_m.group(2))
        year = int(mdy_m.group(3))
        if (
            month is not None
            and 1 <= day <= calendar.monthrange(year, month)[1]
            and 1990 <= year <= 2099
        ):
            mdy_end = date(year, month, day)
            mdy_start: date | None = None if is_as_at else _fy_bounds(year, fy_start_month)[0]
            mdy_dur: int | None = None if is_as_at else 12
            canon = (
                _fy_label(year, fy_start_month)
                if month == (fy_start_month - 1 or 12)
                else mdy_end.isoformat()
            )
            return PeriodKey(
                period_start=mdy_start,
                period_end=mdy_end,
                duration_months=mdy_dur,
                is_interim=False,
                canonical_label=canon,
                needs_confirmation=False,
                raw_label=raw_label,
            )

    # ISO date: YYYY-MM-DD.
    iso_m = _ISO_DATE_RE.search(cleaned)
    if iso_m is not None:
        year, month, day = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        if (
            1990 <= year <= 2099
            and 1 <= month <= 12
            and 1 <= day <= calendar.monthrange(year, month)[1]
        ):
            iso_end = date(year, month, day)
            iso_start: date | None = None if is_as_at else _fy_bounds(year, fy_start_month)[0]
            canon = (
                _fy_label(year, fy_start_month)
                if month == (fy_start_month - 1 or 12)
                else iso_end.isoformat()
            )
            return PeriodKey(
                period_start=iso_start,
                period_end=iso_end,
                duration_months=None if is_as_at else 12,
                is_interim=False,
                canonical_label=canon,
                needs_confirmation=False,
                raw_label=raw_label,
            )

    # Numeric date: DD-MM-YYYY (flag ambiguous when both day <= 12 and month <= 12).
    num_m = _NUM_DATE_RE.search(cleaned)
    if num_m is not None:
        a, b, year = int(num_m.group(1)), int(num_m.group(2)), int(num_m.group(3))
        if 1990 <= year <= 2099 and 1 <= a <= 31 and 1 <= b <= 31:
            num_end: date | None
            if a > 12 and 1 <= b <= 12 and a <= calendar.monthrange(year, b)[1]:
                num_end = date(year, b, a)
                ambig = False
            elif b > 12 and 1 <= a <= 12 and b <= calendar.monthrange(year, a)[1]:
                num_end = date(year, a, b)
                ambig = False
            elif 1 <= a <= 12 and 1 <= b <= 12:
                # Default to Indian DD-MM-YYYY but require user confirmation!
                num_end = date(year, b, a)
                ambig = True
            else:
                num_end = None
                ambig = True
            if num_end is not None:
                return PeriodKey(
                    period_start=None if is_as_at else _fy_bounds(year, fy_start_month)[0],
                    period_end=num_end,
                    duration_months=None if is_as_at else 12,
                    is_interim=False,
                    canonical_label=(
                        _fy_label(year, fy_start_month)
                        if (not ambig and num_end.month == (fy_start_month - 1 or 12))
                        else num_end.isoformat()
                    ),
                    needs_confirmation=ambig,
                    raw_label=raw_label,
                )

    # FY range: "FY 2024-25", "2024-2025", "2024-25".
    range_m = _FY_RANGE_RE.search(cleaned)
    if range_m is not None:
        y1 = int(range_m.group(1))
        y2_raw = int(range_m.group(2))
        end_year = y2_raw if y2_raw >= 1000 else (y1 // 100) * 100 + y2_raw
        if 1990 <= y1 <= 2099 and end_year in {y1, y1 + 1}:
            p_start, p_end = _fy_bounds(end_year, fy_start_month)
            return PeriodKey(
                period_start=p_start,
                period_end=p_end,
                duration_months=12,
                is_interim=False,
                canonical_label=_fy_label(end_year, fy_start_month),
                needs_confirmation=False,
                raw_label=raw_label,
            )

    # Short FY: "FY25", "FY2025".
    fy_m = _FY_SHORT_RE.search(cleaned)
    if fy_m is not None:
        end_year = _expand_year(fy_m.group(1))
        if 1990 <= end_year <= 2099:
            p_start, p_end = _fy_bounds(end_year, fy_start_month)
            return PeriodKey(
                period_start=p_start,
                period_end=p_end,
                duration_months=12,
                is_interim=False,
                canonical_label=_fy_label(end_year, fy_start_month),
                needs_confirmation=False,
                raw_label=raw_label,
            )

    # Standalone 4-digit valid year ONLY when no ambiguous words surround non-period numbers.
    yr_m = _STANDALONE_YEAR_RE.search(cleaned)
    if yr_m is not None and len(cleaned) <= 24:
        end_year = int(yr_m.group(1))
        p_start, p_end = _fy_bounds(end_year, fy_start_month)
        return PeriodKey(
            period_start=p_start,
            period_end=p_end,
            duration_months=12,
            is_interim=False,
            canonical_label=_fy_label(end_year, fy_start_month),
            needs_confirmation=False,
            raw_label=raw_label,
        )

    return None
