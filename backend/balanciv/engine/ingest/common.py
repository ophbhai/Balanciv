"""Common utilities for trial balance ingest: header normalization, period/amount parsing.

Reuses ``ledger_row_from_text`` from ``balanciv.engine.model`` and exception codes
from ``balanciv.engine`` (no duplicate text-to-Decimal logic, no ``float`` math,
never coerce genuinely blank cells to ``0``).
"""

from __future__ import annotations

import calendar
import hashlib
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

from balanciv.engine.model import (
    AuditException,
    Currency,
    LedgerRow,
    NormalBalance,
    Scale,
    SourceRef,
    exception_codes,
    ledger_row_from_text,
)

DocumentMode = Literal["TRIAL_BALANCE", "PUBLISHED_STATEMENT"]
SourceFormat = Literal["CSV", "TSV", "XLSX", "XLS", "TALLY_XML", "XBRL", "PDF", "PDF (OCR)"]

_SUPPORTED_EXTENSION_ORDER: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".xlsx",
    ".xls",
    ".xml",
    ".xbrl",
    ".xhtml",
    ".pdf",
)
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(_SUPPORTED_EXTENSION_ORDER)
UNSUPPORTED_EXT_MSG: str = (
    "Unsupported file extension. Supported extensions are: "
    f"{', '.join(_SUPPORTED_EXTENSION_ORDER[:-1])}, and {_SUPPORTED_EXTENSION_ORDER[-1]}."
)


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Universal ingestion envelope preserving detected format, mode, and scale."""

    rows: tuple[LedgerRow, ...]
    exceptions: tuple[AuditException, ...]
    source_format: SourceFormat
    document_mode: DocumentMode
    detected_scale: Scale = Scale.UNITS

# ---------------------------------------------------------------------------
# Header / column name normalization
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")
_CURRENCY_TOKEN_RE = re.compile(r"(?:₹|Rs\.?|INR|USD|EUR|GBP|\$|€|£)", re.IGNORECASE)
_DR_CR_SUFFIX_RE = re.compile(r"^(.*?)\s*\b(DR|CR)\.?$", re.IGNORECASE)
_BINARY_FLOAT_NOISE_RE = re.compile(r"\.\d*(?:0{6,}\d|9{6,}\d)$")
_INT_FLOAT_CODE_RE = re.compile(r"^(\d+)\.0+$")

_ZERO_PLACEHOLDERS = frozenset({"-", "—", "–", "nil", "n/a", "na"})
_SUMMARY_LABELS = frozenset(
    {
        "total",
        "totals",
        "grand total",
        "sub total",
        "subtotal",
        "total debits",
        "total credits",
        "difference",
        "net profit/loss",
        "net profit / loss",
        "profit/loss for the year",
        "profit/(loss) for the year",
        "total comprehensive income",
        "closing balance",
        "total:",
        "grand total:",
        "sub total:",
        "subtotal:",
        "closing balance:",
        "balance c/f",
        "balance b/f",
    }
)

ACCOUNT_CODE_ALIASES: tuple[str, ...] = (
    "account_code",
    "account code",
    "acct_code",
    "acct code",
    "gl_code",
    "gl code",
    "code",
    "account no",
    "account_no",
    "account number",
    "account_number",
    "acct_no",
    "acct no",
    "ledger code",
    "ledger_code",
    "ledger_id",
    "ledger id",
    "sno",
    "sr no",
    "sr_no",
    "sl no",
    "sl_no",
)
ACCOUNT_NAME_ALIASES: tuple[str, ...] = (
    "ledger_name",
    "ledger name",
    "account_name",
    "account name",
    "particulars",
    "account",
    "ledger",
    "description",
    "name",
    "head",
    "line_item",
    "line item",
)
DEBIT_ALIASES: tuple[str, ...] = (
    "debit",
    "dr",
    "debit_amount",
    "debit amount",
    "dr amount",
    "dr_amount",
    "closing debit",
    "closing_debit",
)
CREDIT_ALIASES: tuple[str, ...] = (
    "credit",
    "cr",
    "credit_amount",
    "credit amount",
    "cr amount",
    "cr_amount",
    "closing credit",
    "closing_credit",
)
PERIOD_ALIASES: tuple[str, ...] = (
    "fiscal_year",
    "fiscal year",
    "financial_year",
    "financial year",
    "period",
    "fy",
    "year",
    "data_classification",
)
CURRENCY_ALIASES: tuple[str, ...] = ("currency", "curr", "ccy")
ACCOUNT_GROUP_ALIASES: tuple[str, ...] = (
    "account_group",
    "account group",
    "group",
    "parent",
    "account_type",
    "account type",
    "category",
    "nature",
)

_HEADER_SCALE_SUFFIX_RE = re.compile(
    r"\s*[\(\[]\s*(?:₹|rs\.?|inr|usd|eur|gbp|\$)?\s*(?:in\s+)?"
    r"(crores?|cr\.?|lakhs?|lacs?|millions?|mn\.?|thousands?|['’]?000|units?)\s*[\)\]]\s*$",
    re.IGNORECASE,
)


def extract_header_scale(raw: str) -> tuple[str, Scale | None]:
    """Strip unit suffixes like ``(in Lakhs)`` from a header -> ``(base_header, Scale | None)``.

    Exact factors: UNITS=1, THOUSANDS=1000, LAKHS=100000, MILLIONS=1000000, CRORES=10000000.
    """
    cleaned = raw.strip()
    match = _HEADER_SCALE_SUFFIX_RE.search(cleaned)
    if match is None:
        return cleaned, None
    unit_tok = match.group(1).casefold().rstrip(".")
    base = cleaned[: match.start()].strip()
    if unit_tok in {"crore", "crores", "cr"}:
        return base, Scale.CRORES
    if unit_tok in {"lakh", "lakhs", "lac", "lacs"}:
        return base, Scale.LAKHS
    if unit_tok in {"million", "millions", "mn"}:
        return base, Scale.MILLIONS
    if unit_tok in {"thousand", "thousands", "000", "'000", "’000"}:
        return base, Scale.THOUSANDS
    return base, Scale.UNITS

_MIN_VALID_YEAR = 1990
_MAX_VALID_YEAR = 2099
_DASH_CHARS_RE = re.compile(r"[\u2013\u2014\u2212]")
_ISO_DATE_PERIOD_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_FY_RANGE_PERIOD_RE = re.compile(r"^(?:FY\s*)?(\d{4})\s*[-/]\s*(\d{2,4})$", re.IGNORECASE)
_FY_TWO_DIGIT_RE = re.compile(r"^FY\s*(\d{2})$", re.IGNORECASE)
_FY_FOUR_DIGIT_RE = re.compile(r"^(?:FY\s*)?(\d{4})$", re.IGNORECASE)
_COMPACT_YYYYMMDD_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DMY_2Y_DATE_RE = re.compile(r"^(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{2})$")
_NAMED_2Y_DATE_RE = re.compile(
    r"^(?:(\d{1,2})[-\s]+([A-Za-z]+)[-\s,]+(\d{2}))$"
)


def _is_valid_year(year: int) -> bool:
    return _MIN_VALID_YEAR <= year <= _MAX_VALID_YEAR


def normalize_header(raw: str) -> str:
    """Normalize a column header for matching.

    Strips surrounding whitespace, collapses runs of internal whitespace, lowercases,
    and removes leading/trailing underscores so that user files with slightly different
    capitalisation / spacing still match our expected names.
    """
    cleaned = raw.strip()
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    cleaned = cleaned.strip("_- ")
    return cleaned.lower()


# ---------------------------------------------------------------------------
# Expected column name sets (matches the CSV/xlsx fixture format)
# ---------------------------------------------------------------------------

BASE_COLUMNS = {
    "data_classification",
    "fiscal_year",
    "account_code",
    "account_name",
    "account_type",
    "currency",
}

FY_COLUMNS: dict[str, tuple[str, str, str, str]] = {
    "FY25": ("debit_FY25", "credit_FY25", "debit_FY26", "credit_FY26"),
}


def detect_fiscal_year(columns: list[str]) -> dict[str, tuple[str, str, str, str]] | None:
    """Detect which fiscal year columns are present and return their mapping."""
    normalized = [normalize_header(c) for c in columns]
    detected: dict[str, tuple[str, str, str, str]] = {}

    for fy_key, (d_key, c_key, d6_key, c6_key) in FY_COLUMNS.items():
        if d_key in normalized and c_key in normalized:
            detected[fy_key] = (d_key, c_key, d6_key, c6_key)

    return detected or None


# ---------------------------------------------------------------------------
# Multi-year period parsing & chronological ordering
# ---------------------------------------------------------------------------


_FY_TWO_DIGIT_RANGE_RE = re.compile(r"^(?:FY\s*)?(\d{2})\s*[-/]\s*(\d{2})$", re.IGNORECASE)
_EMBEDDED_PERIOD_RE = re.compile(
    r"(FY\s*\d{4}\s*[-/\u2013\u2014]\s*\d{2,4}"
    r"|FY\s*\d{2}\s*[-/\u2013\u2014]\s*\d{2}"
    r"|\b\d{4}\s*[-/\u2013\u2014]\s*\d{2}\b"
    r"|\bFY\s*\d{2}\b)",
    re.IGNORECASE,
)


def normalize_period_label(raw: str, *, fy_start_month: int = 4) -> str:
    """Canonicalize diverse FY strings and dates to one form (e.g. ``FY2023-24``).

    - Normalizes en-dash/em-dash/minus to ASCII ``-`` and collapses whitespace.
    - Strips leading phrases such as ``Year ended`` / ``As at`` / ``For the year ended``.
    - Standardizes ``FY 2023-24``, ``FY2023–24``, ``FY2023-2024``, ``2023-24``,
      ``FY23-24``, ``FY24``, ``Year ended 31 March 2024``, ``As at 31 March 2024``,
      ``2024-03-31``, and ``20240331`` all to ``FY2023-24``.
    """
    cleaned = _DASH_CHARS_RE.sub("-", _WHITESPACE_RE.sub(" ", raw.strip()))
    if not cleaned:
        return ""
    cleaned = _AS_AT_PREFIX_RE.sub("", cleaned).strip()

    compact_match = _COMPACT_YYYYMMDD_RE.match(cleaned)
    if compact_match is not None:
        yr, mo, dy = (
            int(compact_match.group(1)),
            int(compact_match.group(2)),
            int(compact_match.group(3)),
        )
        if not _is_valid_year(yr):
            return cleaned
        try:
            dt = date(yr, mo, dy)
        except ValueError:
            return cleaned
        if fy_start_month == 4:
            start_yr = yr - 1 if mo < 4 else yr
            return f"FY{start_yr}-{str(start_yr + 1)[-2:]}"
        return dt.isoformat()

    iso_match = _ISO_DATE_PERIOD_RE.match(cleaned)
    if iso_match is not None:
        yr, mo, dy = (
            int(iso_match.group(1)),
            int(iso_match.group(2)),
            int(iso_match.group(3)),
        )
        if not _is_valid_year(yr):
            return cleaned
        if fy_start_month == 4 and mo == 3 and dy == 31:
            return f"FY{yr - 1}-{str(yr)[-2:]}"
        return cleaned

    dmy = _DMY_DATE_RE.fullmatch(cleaned)
    if dmy is not None:
        day_n, month_n, year_n = int(dmy.group(1)), int(dmy.group(2)), int(dmy.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if fy_start_month == 4 and month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return cleaned

    dmy2 = _DMY_2Y_DATE_RE.fullmatch(cleaned)
    if dmy2 is not None:
        day_n, month_n, year_n = int(dmy2.group(1)), int(dmy2.group(2)), 2000 + int(dmy2.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if fy_start_month == 4 and month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return cleaned

    named = _NAMED_DATE_RE.fullmatch(cleaned)
    if named is not None:
        if named.group(1):
            day_n = int(named.group(1))
            month_n = _MONTH_MAP.get(named.group(2).casefold(), 0)
            year_n = int(named.group(3))
        else:
            month_n = _MONTH_MAP.get(named.group(4).casefold(), 0)
            day_n = int(named.group(5))
            year_n = int(named.group(6))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if fy_start_month == 4 and month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return cleaned

    named2 = _NAMED_2Y_DATE_RE.fullmatch(cleaned)
    if named2 is not None:
        day_n = int(named2.group(1))
        month_n = _MONTH_MAP.get(named2.group(2).casefold(), 0)
        year_n = 2000 + int(named2.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if fy_start_month == 4 and month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return cleaned

    range_match = _FY_RANGE_PERIOD_RE.match(cleaned)
    if range_match is not None:
        start_year = int(range_match.group(1))
        if not _is_valid_year(start_year):
            return cleaned
        end_token = range_match.group(2)
        end_2d = end_token[-2:] if len(end_token) == 4 else end_token.zfill(2)
        return f"FY{start_year}-{end_2d}"

    two_range_match = _FY_TWO_DIGIT_RANGE_RE.match(cleaned)
    if two_range_match is not None:
        start_year = 2000 + int(two_range_match.group(1))
        if not _is_valid_year(start_year):
            return cleaned
        end_2d = two_range_match.group(2).zfill(2)
        return f"FY{start_year}-{end_2d}"

    two_digit_match = _FY_TWO_DIGIT_RE.match(cleaned)
    if two_digit_match is not None:
        end_year = 2000 + int(two_digit_match.group(1))
        if not _is_valid_year(end_year):
            return cleaned
        start_year = end_year if fy_start_month == 1 else end_year - 1
        return f"FY{start_year}-{str(end_year)[-2:]}"

    return cleaned


canonicalize_period_label = normalize_period_label


def extract_period_from_text_or_filename(
    text: str,
    filename: str = "",
    *,
    default: str = "FY2025-26",
) -> str:
    """Deterministically infer a canonical FY period from banner text or filename."""
    for candidate in (text, filename.replace("_", " ")):
        if not candidate:
            continue
        hit = _EMBEDDED_PERIOD_RE.search(candidate)
        if hit is not None:
            return normalize_period_label(hit.group(1))
    return default


def parse_period_label(
    raw: str,
    fy_start_month: int = 4,
) -> tuple[str, str, int] | None:
    """Parse diverse period formats into ``(start_iso, end_iso, fy_start_year)``.

    Supports:
    - ``FY2018-19``, ``FY 2024-25``, ``FY2024–25``, ``FY2024-2025``, ``2024-25``
    - ``FY25``, ``FY 25`` (2-digit FY *ending* year -> ``2024-04-01..2025-03-31`` when April start)
    - ``FY2025``, ``2025``
    - ``2025-03-31`` (period end date)
    """
    cleaned = _DASH_CHARS_RE.sub("-", _WHITESPACE_RE.sub(" ", raw.strip()))
    if not cleaned:
        return None

    iso_match = _ISO_DATE_PERIOD_RE.match(cleaned)
    if iso_match is not None:
        end_year = int(iso_match.group(1))
        if not _is_valid_year(end_year):
            return None
        end_month = int(iso_match.group(2))
        end_day = int(iso_match.group(3))
        try:
            end_dt = date(end_year, end_month, end_day)
        except ValueError:
            return None
        start_year = end_year - 1 if end_month < fy_start_month else end_year
        if end_month == 12 and end_day == 31 and fy_start_month == 1:
            start_dt = date(end_year, 1, 1)
        else:
            next_month = 1 if end_month == 12 else end_month + 1
            next_year = end_year if end_month == 12 else end_year - 1
            start_dt = date(next_year, next_month, 1)
            start_year = start_dt.year
        return start_dt.isoformat(), end_dt.isoformat(), start_year

    range_match = _FY_RANGE_PERIOD_RE.match(cleaned)
    if range_match is not None:
        start_year = int(range_match.group(1))
        if not _is_valid_year(start_year):
            return None
        start_dt = date(start_year, fy_start_month, 1)
        if fy_start_month == 1:
            end_year, end_month = start_year, 12
        else:
            end_year, end_month = start_year + 1, fy_start_month - 1
        end_day = calendar.monthrange(end_year, end_month)[1]
        return start_dt.isoformat(), date(end_year, end_month, end_day).isoformat(), start_year

    two_range_match = _FY_TWO_DIGIT_RANGE_RE.match(cleaned)
    if two_range_match is not None:
        start_year = 2000 + int(two_range_match.group(1))
        if not _is_valid_year(start_year):
            return None
        start_dt = date(start_year, fy_start_month, 1)
        if fy_start_month == 1:
            end_year, end_month = start_year, 12
        else:
            end_year, end_month = start_year + 1, fy_start_month - 1
        end_day = calendar.monthrange(end_year, end_month)[1]
        return start_dt.isoformat(), date(end_year, end_month, end_day).isoformat(), start_year

    two_digit_match = _FY_TWO_DIGIT_RE.match(cleaned)
    if two_digit_match is not None:
        end_year = 2000 + int(two_digit_match.group(1))
        if not _is_valid_year(end_year):
            return None
        if fy_start_month == 1:
            start_year = end_year
            start_dt = date(start_year, 1, 1)
            end_dt = date(end_year, 12, 31)
        else:
            start_year = end_year - 1
            start_dt = date(start_year, fy_start_month, 1)
            end_month = fy_start_month - 1
            end_dt = date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])
        return start_dt.isoformat(), end_dt.isoformat(), start_year

    four_digit_match = _FY_FOUR_DIGIT_RE.match(cleaned)
    if four_digit_match is not None:
        start_year = int(four_digit_match.group(1))
        if not _is_valid_year(start_year):
            return None
        start_dt = date(start_year, fy_start_month, 1)
        if fy_start_month == 1:
            end_year, end_month = start_year, 12
        else:
            end_year, end_month = start_year + 1, fy_start_month - 1
        end_day = calendar.monthrange(end_year, end_month)[1]
        return start_dt.isoformat(), date(end_year, end_month, end_day).isoformat(), start_year

    return None


def period_sort_key(period: str, fy_start_month: int = 4) -> tuple[str, str]:
    """Chronological sort key placing pre-2020, FY25, ISO dates, and post-2031 in order."""
    parsed = parse_period_label(period, fy_start_month=fy_start_month)
    if parsed is not None:
        return parsed[1], period
    return f"9999-{period}", period


def extract_period_year_suffix(period: str) -> str:
    """Return 2-digit ending year suffix (e.g. ``'25'`` for ``FY2024-25``, ``2025-03-31``)."""
    parsed = parse_period_label(period, fy_start_month=4)
    if parsed is not None:
        return parsed[1][2:4]
    cleaned = period.strip()
    return cleaned[-2:] if len(cleaned) >= 2 else cleaned


# ---------------------------------------------------------------------------
# Messy real-world amount, Dr/Cr, account code, and summary-row helpers
# ---------------------------------------------------------------------------


def _strip_decimal_zeros(text: str) -> str:
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def parse_messy_amount_text(raw: str | None) -> str:
    """Normalize messy Indian/international numeric text into a plain Decimal string.

    - Truly blank cells (``None``, ``""``, whitespace) remain ``""`` so the model layer
      continues raising ``MISSING_VALUE`` (never silently coerced to zero).
    - Explicit zero placeholders (``"-"``, ``"—"``, ``"–"``, ``"NIL"``, ``"N/A"``) -> ``"0"``.
    - Strips currency symbols/codes (``₹``, ``Rs.``, ``Rs``, ``INR``, ``$``, ``€``, ``£``)
      and comma grouping (both Indian ``1,25,00,000.50`` and international ``12,500,000.50``).
    - Converts accounting negatives: ``(50,000.00)``, ``−50,000``, ``50,000-``.
    - Preserves ``"TRUE"`` / ``"FALSE"`` / malformed text verbatim so ``INVALID_VALUE`` fires.
    """
    if raw is None:
        return ""
    stripped = raw.strip()
    if not stripped:
        return ""
    if stripped.casefold() in _ZERO_PLACEHOLDERS:
        return "0"

    cleaned = stripped.replace("\u2212", "-").replace("\u00a0", " ")
    cleaned = _CURRENCY_TOKEN_RE.sub("", cleaned).strip()
    if cleaned.casefold() in _ZERO_PLACEHOLDERS:
        return "0"

    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1].strip()
    elif cleaned.endswith("-") and not cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[:-1].strip()
    elif cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:].strip()

    cleaned = cleaned.replace(",", "").replace(" ", "")
    if not cleaned:
        return stripped
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return stripped
    if not dec.is_finite():
        return stripped
    if negative:
        dec = -dec
    return _strip_decimal_zeros(format(dec, "f"))


def resolve_dr_cr_amount(raw: str | None) -> tuple[str, str]:
    """Split a single-column amount carrying a trailing ``Dr`` / ``Cr`` marker."""
    if raw is None:
        return "", ""
    stripped = raw.strip()
    if not stripped:
        return "", ""
    match = _DR_CR_SUFFIX_RE.match(stripped)
    if match is None:
        normalized = parse_messy_amount_text(stripped)
        if not normalized or normalized == "0":
            return "0", "0"
        try:
            dec = Decimal(normalized)
        except InvalidOperation:
            return stripped, ""
        if dec < 0:
            return "0", _strip_decimal_zeros(format(-dec, "f"))
        return normalized, "0"

    num_text, side = match.group(1).strip(), match.group(2).upper()
    normalized = parse_messy_amount_text(num_text)
    if side == "DR":
        return normalized, "0"
    return "0", normalized


def normalize_account_code(raw: str) -> str:
    """Preserve alphanumeric and leading-zero codes; strip Excel ``1001.0`` noise."""
    cleaned = raw.strip()
    match = _INT_FLOAT_CODE_RE.match(cleaned)
    if match is not None:
        return match.group(1)
    return cleaned


def normalize_excel_cell_value(value: object, *, is_code: bool = False) -> str:
    """Convert an openpyxl cell value to clean text without binary float artifacts."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        text = repr(value)
        if _BINARY_FLOAT_NOISE_RE.search(text) or "e" in text.lower():
            quantized = Decimal(f"{value:.10f}").quantize(
                Decimal("0.0000000001"), rounding=ROUND_HALF_UP
            )
            cleaned = _strip_decimal_zeros(format(quantized, "f"))
        else:
            cleaned = _strip_decimal_zeros(text)
        return normalize_account_code(cleaned) if is_code else cleaned
    text = str(value).strip()
    return normalize_account_code(text) if is_code else text


def synthetic_account_code(ledger_name: str) -> str:
    """Return a deterministic, unique-per-name code (``AUTO_`` + 8-char SHA-1 hex)."""
    norm = _WHITESPACE_RE.sub(" ", ledger_name.strip()).casefold()
    digest = hashlib.sha1(norm.encode("utf-8"), usedforsecurity=False).hexdigest()[:8].upper()
    return f"AUTO_{digest}"


def is_summary_row(account_code: str, account_name: str) -> bool:
    """Return True for obvious summary/total rows so they never double-count the TB."""
    code_norm = account_code.strip().casefold()
    name_norm = _WHITESPACE_RE.sub(" ", account_name.strip()).rstrip(":").casefold()
    if name_norm in {"grand total", "sub total", "subtotal", "closing balance"}:
        return True
    if name_norm in _SUMMARY_LABELS and (
        not code_norm or code_norm in _SUMMARY_LABELS or code_norm.isdigit()
    ):
        return True
    if not code_norm and (
        name_norm.startswith("grand total")
        or name_norm.startswith("sub total")
        or name_norm.startswith("subtotal")
        or name_norm.startswith("closing balance")
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Row-building helpers that reuse model.py primitives
# ---------------------------------------------------------------------------


def parse_currency(raw: str | None, *, source_ref: SourceRef | None = None) -> Currency:
    """Parse an explicit currency code, defaulting to ``INR`` only when blank/omitted.

    Raises ``ValueError`` for any unrecognized non-empty currency code so
    invalid currencies are never silently coerced to ``Currency.INR``.
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return Currency.INR
    try:
        return Currency[cleaned.upper()]
    except KeyError as exc:
        location = f" at {source_ref.location}" if source_ref is not None else ""
        supported = ", ".join(member.name for member in Currency)
        raise ValueError(
            f"Unrecognized currency code {cleaned!r}{location}. Supported codes: {supported}."
        ) from exc


def build_ledger_row_from_texts(
    account_code: str,
    account_name: str,
    period: str,
    debit_text: str | None,
    credit_text: str | None,
    source_ref: SourceRef,
    currency: Currency | str = Currency.INR,
    scale: Scale | str = Scale.UNITS,
    account_group: str = "",
) -> LedgerRow:
    """Build a ``LedgerRow`` from raw debit/credit text strings."""
    if isinstance(currency, str):
        cur = Currency[currency]
    else:
        cur = currency
    if isinstance(scale, str):
        sc = Scale[scale]
    else:
        sc = scale

    return ledger_row_from_text(
        account_code=normalize_account_code(account_code),
        account_name=account_name,
        period=canonicalize_period_label(period),
        debit_text=parse_messy_amount_text(debit_text),
        credit_text=parse_messy_amount_text(credit_text),
        source_ref=source_ref,
        currency=cur,
        scale=sc,
        account_group=account_group,
    )


def get_exception_codes() -> dict[str, str]:
    """Return a copy of the known audit-exception codes and their default severities."""
    return {k: v.value for k, v in exception_codes().items()}


# ---------------------------------------------------------------------------
# Universal document mode, scale, period-header, and published-statement helpers
# ---------------------------------------------------------------------------

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DMY_DATE_RE = re.compile(r"(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{4})")
_NAMED_DATE_RE = re.compile(
    r"(?:(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4}))|(?:([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4}))"
)
_AS_AT_PREFIX_RE = re.compile(
    r"^(?:as\s+at|as\s+of|year\s+ended|ended|for\s+the\s+year\s+ended|fy\s*ended)\s+",
    re.IGNORECASE,
)

_STATEMENT_SUBTOTAL_LABELS = frozenset(
    {
        "total revenue",
        "total income",
        "total expenses",
        "gross profit",
        "ebitda",
        "ebit",
        "operating profit",
        "profit before tax",
        "profit/(loss) before tax",
        "profit / (loss) before tax",
        "profit before exceptional items and tax",
        "profit after tax",
        "profit for the year",
        "profit for the period",
        "profit/(loss) for the year",
        "profit/(loss) for the period",
        "profit/(loss) after tax",
        "net profit",
        "net profit/(loss)",
        "net income",
        "other comprehensive income",
        "total comprehensive income",
        "total comprehensive income/(loss)",
        "total comprehensive loss",
        "earnings per share",
        "basic eps",
        "diluted eps",
        "total assets",
        "total current assets",
        "total non-current assets",
        "total non current assets",
        "total liabilities",
        "total current liabilities",
        "total non-current liabilities",
        "total non current liabilities",
        "total equity",
        "total equity and liabilities",
        "total shareholders equity",
        "total stockholders equity",
        "net change in cash",
        "net increase in cash",
        "cash flow from operating activities",
        "cash flow from investing activities",
        "cash flow from financing activities",
        "opening cash",
        "closing cash",
        "balance sheet",
        "statement of profit and loss",
        "statement of cash flows",
        "assets",
        "current assets",
        "non-current assets",
        "liabilities",
        "current liabilities",
        "non-current liabilities",
        "equity",
        "equity and liabilities",
        "income",
        "expenses",
        "particulars",
        "line item",
        "description",
    }
)


def detect_scale_from_text(text: str) -> Scale:
    """Detect reporting scale unit from table titles, headers, or page text."""
    lowered = text.casefold()
    if re.search(r"\bcrores?\b|in\s+cr\.?\b|₹\s*in\s+cr", lowered):
        return Scale.CRORES
    if re.search(r"\blakhs?\b|\blacs?\b|in\s+lakh|₹\s*in\s+lakh", lowered):
        return Scale.LAKHS
    if re.search(r"\bmillions?\b|in\s+mn\.?\b|₹\s*in\s+mn|\bin\s+m\b", lowered):
        return Scale.MILLIONS
    if re.search(r"\bthousands?\b|in\s+['’]?000\b", lowered):
        return Scale.THOUSANDS
    return Scale.UNITS


def detect_currency_from_text(text: str) -> Currency:
    """Detect reporting currency symbol/code from document text, defaulting to INR."""
    upper = text.upper()
    if "USD" in upper or "$" in text:
        return Currency.USD
    if "EUR" in upper or "€" in text:
        return Currency.EUR
    if "GBP" in upper or "£" in text:
        return Currency.GBP
    return Currency.INR


_MEMO_ROW_RE = re.compile(r"^\s*memo\s*[:\-\u2013\u2014]", re.IGNORECASE)
_NOTE_COL_RE = re.compile(
    r"^(?:notes?(?:\s*no\.?|\s*ref\.?)?|sch(?:edule)?\.?|ref\.?|sr\.?\s*no\.?|sl\.?\s*no\.?)$",
    re.IGNORECASE,
)
_CODE_COL_RE = re.compile(
    r"^(?:account\s*code|acct\s*code|gl\s*code|line\s*code|code)$",
    re.IGNORECASE,
)
_LABEL_COL_RE = re.compile(
    r"^(?:particulars?|line\s*item|description|account\s*name|account|ledger|head|item)$",
    re.IGNORECASE,
)
_SHORT_INT_OR_NOTE_RE = re.compile(r"^\d{1,3}(?:\.\d+)?[a-z]?$", re.IGNORECASE)


def is_memo_row(label: str) -> bool:
    """Return True for informational ``Memo: ...`` rows that must never be mapped."""
    return bool(_MEMO_ROW_RE.match(label.strip()))


def _looks_like_note_col(values: Sequence[str]) -> bool:
    non_empty = [v.strip() for v in values if v.strip()]
    if not non_empty:
        return False
    note_like = sum(1 for v in non_empty if _SHORT_INT_OR_NOTE_RE.match(v))
    return note_like / len(non_empty) >= 0.6


def _text_richness_score(values: Sequence[str]) -> tuple[int, int]:
    non_empty = [v.strip() for v in values if v.strip()]
    multi_word = sum(1 for v in non_empty if len(v.split()) >= 2 and re.search(r"[A-Za-z]{2,}", v))
    alpha = sum(1 for v in non_empty if re.search(r"[A-Za-z]{3,}", v))
    return (multi_word, alpha)


def resolve_published_statement_columns(
    header_row: Sequence[str],
    data_rows: Sequence[Sequence[str]],
    first_period_idx: int,
) -> tuple[int, int | None, int | None]:
    """Resolve ``(label_idx, code_idx, note_idx)`` for published statement tables.

    Deterministically prevents Note number columns (e.g., ``8``, ``9``, ``31–42``)
    from being swapped into ``account_name`` ahead of ``Particulars``.
    """
    candidates = list(range(max(1, first_period_idx)))
    if len(candidates) == 1:
        return candidates[0], None, None

    note_idx: int | None = None
    code_idx: int | None = None
    label_idx: int | None = None

    for idx in candidates:
        hdr = _WHITESPACE_RE.sub(" ", header_row[idx].strip()) if idx < len(header_row) else ""
        if not hdr:
            continue
        if _NOTE_COL_RE.match(hdr) and note_idx is None:
            note_idx = idx
        elif _CODE_COL_RE.match(hdr) and code_idx is None:
            code_idx = idx
        elif _LABEL_COL_RE.match(hdr) and label_idx is None:
            label_idx = idx

    sample_rows = data_rows[:40]
    col_samples = {
        idx: [r[idx] if idx < len(r) else "" for r in sample_rows]
        for idx in candidates
    }

    if label_idx is None:
        non_note = [idx for idx in candidates if idx != note_idx] or candidates
        label_idx = max(non_note, key=lambda idx: _text_richness_score(col_samples[idx]))

    # Sanity guard: never keep a predominantly numeric/Note column as label_idx when
    # another candidate column holds multi-word financial descriptions.
    if _looks_like_note_col(col_samples[label_idx]):
        better = [
            idx
            for idx in candidates
            if idx != label_idx
            and not _looks_like_note_col(col_samples[idx])
            and _text_richness_score(col_samples[idx])[1] > 0
        ]
        if better:
            best_idx = max(better, key=lambda idx: _text_richness_score(col_samples[idx]))
            old_label = label_idx
            label_idx = best_idx
            if note_idx is None:
                note_idx = old_label
            elif code_idx == best_idx:
                code_idx = old_label

    if code_idx is None and note_idx is None:
        # Check if a second non-label column is a Note column (don't treat Note as code).
        others = [idx for idx in candidates if idx != label_idx]
        for idx in others:
            if _looks_like_note_col(col_samples[idx]):
                note_idx = idx
                break
            elif code_idx is None:
                code_idx = idx

    if code_idx == label_idx or code_idx == note_idx:
        code_idx = None

    return label_idx, code_idx, note_idx


def is_statement_subtotal_label(label: str) -> bool:
    """Return True for published-statement header/subtotal rows that the engine recomputes."""
    norm = _WHITESPACE_RE.sub(" ", label.strip()).rstrip(":").casefold()
    if not norm:
        return True
    if norm in _STATEMENT_SUBTOTAL_LABELS:
        return True
    if re.search(r"profit\s*/\s*\(?loss\)?", norm) or "total comprehensive" in norm:
        return True
    return norm.startswith("total ") and norm not in {"total debt"}


def parse_published_period_header(raw: str) -> str | None:
    """Normalize comparative statement column headers into canonical period labels.

    Strictly rejects arbitrary numbers outside valid calendar years (1990..2099).
    """
    cleaned = _DASH_CHARS_RE.sub("-", _WHITESPACE_RE.sub(" ", raw.strip()))
    if not cleaned:
        return None
    stripped = _AS_AT_PREFIX_RE.sub("", cleaned).strip()
    if not stripped:
        return None
    # Strip trailing parenthetical qualifiers like "(Audited)" or "(Restated)" for checks.
    stripped_no_note = re.sub(
        r"\s*\((?:audited|unaudited|restated|fy\w*)\)\s*$",
        "",
        stripped,
        flags=re.I,
    ).strip()
    # Reject bare numbers outside valid calendar years 1990..2099 (e.g., 8300, 8570, 6741).
    if re.fullmatch(r"[-+]?[\d,]+(?:\.\d+)?", stripped_no_note):
        if re.fullmatch(r"\d{4}", stripped_no_note) and _is_valid_year(int(stripped_no_note)):
            return stripped_no_note
        return None
    if parse_period_label(stripped_no_note) is not None:
        return canonicalize_period_label(stripped_no_note)
    # 2-digit-year dates like "31-Mar-26", "31 Mar 26", "31.03.26", "31/03/26"
    dmy2 = _DMY_2Y_DATE_RE.fullmatch(stripped_no_note)
    if dmy2 is not None:
        day_n, month_n, year_n = int(dmy2.group(1)), int(dmy2.group(2)), 2000 + int(dmy2.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return None
    named2 = _NAMED_2Y_DATE_RE.fullmatch(stripped_no_note)
    if named2 is not None:
        day_n = int(named2.group(1))
        month_n = _MONTH_MAP.get(named2.group(2).casefold(), 0)
        year_n = 2000 + int(named2.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return None
    # Indian DD-MM-YYYY / DD.MM.YYYY / DD/MM/YYYY date (e.g., "31.03.2026")
    dmy = _DMY_DATE_RE.search(stripped_no_note)
    if dmy is not None:
        day_n, month_n, year_n = int(dmy.group(1)), int(dmy.group(2)), int(dmy.group(3))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return None
    # Named date (e.g., "31 March 2026", "31 Mar 2026", or "March 31, 2026")
    named = _NAMED_DATE_RE.search(stripped_no_note)
    if named is not None:
        if named.group(1):
            day_n = int(named.group(1))
            month_n = _MONTH_MAP.get(named.group(2).casefold(), 0)
            year_n = int(named.group(3))
        else:
            month_n = _MONTH_MAP.get(named.group(4).casefold(), 0)
            day_n = int(named.group(5))
            year_n = int(named.group(6))
        if _is_valid_year(year_n) and 1 <= month_n <= 12 and 1 <= day_n <= 31:
            if month_n == 3 and day_n == 31:
                return f"FY{year_n - 1}-{str(year_n)[-2:]}"
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return None
    # Embedded FY range like "FY 2024-25 (Audited)", "FY 25-26", "FY26"
    fy_embedded = re.search(
        r"(FY\s*\d{4}\s*[-/]\s*\d{2,4}|FY\s*\d{2}\s*[-/]\s*\d{2}|\b\d{4}-\d{2}\b|\bFY\s*\d{2}\b)",
        stripped_no_note,
        re.I,
    )
    if fy_embedded is not None:
        tok = fy_embedded.group(1)
        if parse_period_label(tok) is not None:
            return canonicalize_period_label(tok)
    return None


def extract_period_columns(headers: Sequence[str]) -> list[tuple[int, str]]:
    """Return ``[(col_index, normalized_period_label), ...]`` for comparative headers."""
    found: list[tuple[int, str]] = []
    for idx, header in enumerate(headers):
        label = parse_published_period_header(header)
        if label is not None:
            found.append((idx, label))
    return found


_PUBLISHED_DEFAULT_CODES: dict[str, tuple[str, NormalBalance]] = {
    "CASH_AND_CASH_EQUIVALENTS": ("1001", NormalBalance.DEBIT),
    "TRADE_RECEIVABLES": ("1101", NormalBalance.DEBIT),
    "INVENTORIES": ("1201", NormalBalance.DEBIT),
    "FIXED_ASSETS_PPE": ("1501", NormalBalance.DEBIT),
    "INTANGIBLE_ASSETS": ("1601", NormalBalance.DEBIT),
    "TRADE_PAYABLES": ("2001", NormalBalance.CREDIT),
    "BORROWINGS": ("2101", NormalBalance.CREDIT),
    "SHARE_CAPITAL": ("3001", NormalBalance.CREDIT),
    "RETAINED_EARNINGS": ("3101", NormalBalance.CREDIT),
    "REVENUE": ("4001", NormalBalance.CREDIT),
    "COST_OF_GOODS_SOLD": ("5001", NormalBalance.DEBIT),
    "EMPLOYEE_BENEFITS": ("5101", NormalBalance.DEBIT),
    "DEPRECIATION_AMORTIZATION": ("5201", NormalBalance.DEBIT),
    "INTEREST_EXPENSE": ("5301", NormalBalance.DEBIT),
    "TAX_EXPENSE": ("5401", NormalBalance.DEBIT),
    "OTHER_OPERATING_EXPENSES": ("5501", NormalBalance.DEBIT),
}


def build_published_statement_row(
    *,
    account_name: str,
    period: str,
    raw_amount_text: str,
    source_ref: SourceRef,
    currency: Currency = Currency.INR,
    scale: Scale = Scale.UNITS,
    account_code_override: str | None = None,
    normal_balance_override: NormalBalance | None = None,
) -> LedgerRow:
    """Convert one published-statement balance cell into a normal-balance LedgerRow."""
    from balanciv.engine.mapping import map_account_to_line

    canonical, _conf, mapped_nb = map_account_to_line(account_name, account_code_override)
    if account_code_override:
        code = normalize_account_code(account_code_override)
    elif canonical is not None and canonical in _PUBLISHED_DEFAULT_CODES:
        code = _PUBLISHED_DEFAULT_CODES[canonical][0]
    else:
        digest = zlib.crc32(account_name.casefold().encode("utf-8"))
        code = f"STMT_{digest % 9000 + 1000}"

    nb = normal_balance_override or mapped_nb or (
        _PUBLISHED_DEFAULT_CODES[canonical][1]
        if canonical in _PUBLISHED_DEFAULT_CODES
        else NormalBalance.DEBIT
    )

    canon_period = canonicalize_period_label(period)
    normalized = parse_messy_amount_text(raw_amount_text)
    if not normalized:
        return ledger_row_from_text(
            account_code=code,
            account_name=account_name.strip(),
            period=canon_period,
            debit_text="",
            credit_text="",
            source_ref=source_ref,
            currency=currency,
            scale=scale,
        )
    try:
        dec = Decimal(normalized)
    except InvalidOperation:
        return ledger_row_from_text(
            account_code=code,
            account_name=account_name.strip(),
            period=canon_period,
            debit_text=normalized,
            credit_text="0",
            source_ref=source_ref,
            currency=currency,
            scale=scale,
        )

    abs_text = _strip_decimal_zeros(format(abs(dec), "f"))
    if nb is NormalBalance.DEBIT:
        debit_text, credit_text = (abs_text, "0") if dec >= 0 else ("0", abs_text)
    else:
        debit_text, credit_text = ("0", abs_text) if dec >= 0 else (abs_text, "0")

    return ledger_row_from_text(
        account_code=code,
        account_name=account_name.strip(),
        period=canon_period,
        debit_text=debit_text,
        credit_text=credit_text,
        source_ref=source_ref,
        currency=currency,
        scale=scale,
    )
