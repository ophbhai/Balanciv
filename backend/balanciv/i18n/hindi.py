"""F14 Hindi/Devanagari statement heading alias proposals & Indian lakh formatting."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from balanciv.kernel.money import D, q

# Proposals ONLY — never auto-approved without reviewer confirmation.
HINDI_STATEMENT_ALIASES: dict[str, tuple[str, str]] = {
    "कुल परिसंपत्तियां": ("TOTAL_ASSETS", "PROPOSED"),
    "नकद और नकद समकक्ष": ("CASH_AND_EQUIVALENTS", "PROPOSED"),
    "व्यापार प्राप्य": ("TRADE_RECEIVABLES", "PROPOSED"),
    "व्यापार देय": ("TRADE_PAYABLES", "PROPOSED"),
    "परिचालन से राजस्व": ("REVENUE_FROM_OPERATIONS", "PROPOSED"),
    "शेयर पूंजी": ("SHARE_CAPITAL", "PROPOSED"),
    "आरक्षित एवं अधिशेष": ("RETAINED_EARNINGS", "PROPOSED"),
}


def format_indian_lakh(value: Decimal | int | str) -> str:
    """Format Decimal using Indian lakh/crore digit grouping (e.g. ``12,34,567.89``)."""
    dec = q(D(value), "0.01")
    neg = dec < 0
    s = format(abs(dec), "f")
    whole, frac = s.split(".")
    if len(whole) > 3:
        tail = whole[-3:]
        head = whole[:-3]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        grouped = ",".join(groups) + "," + tail
    else:
        grouped = whole
    return f"-{grouped}.{frac}" if neg else f"{grouped}.{frac}"


def find_missing_i18n_keys(
    primary: Mapping[str, str],
    secondary: Mapping[str, str],
) -> list[str]:
    return sorted(set(primary.keys()) - set(secondary.keys()))


def lookup_hindi_alias(heading: str) -> tuple[str, str] | None:
    """Return ``(node_key, "PROPOSED")``; never auto-approves."""
    return HINDI_STATEMENT_ALIASES.get(heading.strip())
