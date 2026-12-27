"""Common utilities for trial balance ingest: header normalization, period/column detection.

Reuses ``ledger_row_from_text`` from ``balanciv.engine.model`` and exception codes
from ``balanciv.engine`` (no duplicate text-to-Decimal logic, no ``float``, never
coerce blanks to ``0``).
"""

from __future__ import annotations

from balanciv.engine.model import (
    Currency,
    LedgerRow,
    Scale,
    SourceRef,
    exception_codes,
    ledger_row_from_text,
)

# ---------------------------------------------------------------------------
# Header / column name normalization
# ---------------------------------------------------------------------------

def normalize_header(raw: str) -> str:
    """Normalize a column header for matching.

    Strips surrounding whitespace, collapses runs of internal whitespace, lowercases,
    and removes leading/trailing underscores so that user files with slightly different
    capitalisation / spacing still match our expected names.
    """
    import re
    cleaned = raw.strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.strip("_- ")
    return cleaned.lower()


# ---------------------------------------------------------------------------
# Expected column name sets (matches the CSV/xlsx fixture format)
# ---------------------------------------------------------------------------

# Base columns that appear on every trial balance file
BASE_COLUMNS = {
    "data_classification",
    "fiscal_year",
    "account_code",
    "account_name",
    "account_type",
    "currency",
}

# Period/ debit-credit column pairs for each fiscal year
# These are the exact normalized names we expect from a valid TB file
FY_COLUMNS: dict[str, tuple[str, str, str, str]] = {
    "FY25": ("debit_FY25", "credit_FY25", "debit_FY26", "credit_FY26"),
}


def detect_fiscal_year(columns: list[str]) -> dict[str, tuple[str, str, str, str]] | None:
    """Detect which fiscal year columns are present and return their mapping.

    Scans the normalized header column names and returns a dict mapping each detected
    fiscal year key to a 4-tuple of (debit_col_name, credit_col_name, debit_key, credit_key)
    where the key strings are the normalized names used internally.

    Returns ``None`` if no recognized fiscal-year column set is found.
    """
    normalized = [normalize_header(c) for c in columns]
    detected: dict[str, tuple[str, str, str, str]] = {}

    # Check each known FY key
    for fy_key, (d_key, c_key, d6_key, c6_key) in FY_COLUMNS.items():
        # Must have at least the debit and credit columns for the first year to count
        if d_key in normalized and c_key in normalized:
            detected[fy_key] = (d_key, c_key, d6_key, c6_key)

    if not detected:
        return None
    return detected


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
) -> LedgerRow:
    """Build a ``LedgerRow`` from raw debit/credit text strings.

    This is a thin wrapper that delegates to ``ledger_row_from_text`` in
    ``balanciv.engine.model``.  It ensures we never duplicate the Decimal parsing
    logic and never coerce blanks to ``0`` — blank cells become ``None`` with a
    ``MISSING_VALUE`` exception via the model layer.

    Raises ``TypeError`` / ``ValueError`` from the underlying model if inputs are
    malformed.
    """
    if isinstance(currency, str):
        cur = Currency[currency]
    else:
        cur = currency
    if isinstance(scale, str):
        sc = Scale[scale]
    else:
        sc = scale

    return ledger_row_from_text(
        account_code=account_code,
        account_name=account_name,
        period=period,
        debit_text=debit_text,
        credit_text=credit_text,
        source_ref=source_ref,
        currency=cur,
        scale=sc,
    )


# ---------------------------------------------------------------------------
# Exception-code accessor (re-export from model package, no duplication)
# ---------------------------------------------------------------------------

def get_exception_codes() -> dict[str, str]:
    """Return a copy of the known audit-exception codes and their default severities.

    This delegates to ``balanciv.engine.exception_codes()`` so that ingest modules
    do not duplicate the code dictionary.
    """
    return {k: v.value for k, v in exception_codes().items()}