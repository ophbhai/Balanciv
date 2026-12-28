"""Pure deterministic monetary primitives for Shared Kernel ``K``.

Rules:
- Zero ``float`` or ``bool`` inputs allowed anywhere.
- Fixed ``MINOR_EXP = 2`` (integer paise across every monetary row).
- High-precision ``localcontext(prec=40)`` with explicit ``ROUND_HALF_UP`` quantization.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Final

MINOR_EXP: Final[int] = 2
_PREC: Final[int] = 40
_TWO_PLACES: Final[Decimal] = Decimal("0.01")
_HUNDRED: Final[Decimal] = Decimal("100")


def D(value: Decimal | int | str) -> Decimal:
    """Convert ``Decimal | int | str`` strictly to a finite ``Decimal``.

    Explicitly rejects ``float`` and ``bool`` with ``TypeError``.
    """
    if isinstance(value, bool):
        raise TypeError("bool is not allowed as a monetary Decimal input.")
    if isinstance(value, float):
        raise TypeError(
            f"float is forbidden in K.money (got {value!r}); pass str, int, or Decimal."
        )
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Cannot convert empty string to Decimal.")
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal literal: {value!r}.") from exc
    else:
        raise TypeError(f"Unsupported type for D(): {type(value).__name__}.")
    if not dec.is_finite():
        raise ValueError(f"Non-finite Decimal is not allowed: {dec!r}.")
    return dec


def q(value: Decimal | int | str, places: str = "0.01") -> Decimal:
    """Quantize ``value`` to ``places`` using ``ROUND_HALF_UP``."""
    quant = D(places)
    with localcontext() as ctx:
        ctx.prec = _PREC
        return D(value).quantize(quant, rounding=ROUND_HALF_UP)


def to_base_minor(parsed: Decimal | int | str, scale_pow10: int) -> tuple[int, bool]:
    """Scale a parsed Decimal into integer minor units (fixed ``MINOR_EXP = 2``).

    Returns ``(minor_units, had_subpaise)`` where ``had_subpaise`` is ``True``
    whenever rounding to whole paise changed the exact value. Never uses raw
    ``int()`` truncation.
    """
    if isinstance(scale_pow10, bool) or not isinstance(scale_pow10, int):
        raise TypeError("scale_pow10 must be an int.")
    with localcontext() as ctx:
        ctx.prec = _PREC
        exact = D(parsed).scaleb(scale_pow10 + MINOR_EXP)
        whole = exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        had_subpaise = whole != exact
        return int(whole), had_subpaise


def quantum_minor(scale_pow10: int, decimals: int, exact: bool) -> int:
    """Return the rounding quantum in integer minor units (``0`` if exact)."""
    if isinstance(scale_pow10, bool) or not isinstance(scale_pow10, int):
        raise TypeError("scale_pow10 must be an int.")
    if isinstance(decimals, bool) or not isinstance(decimals, int):
        raise TypeError("decimals must be an int.")
    if exact:
        return 0
    exponent = max(0, scale_pow10 + MINOR_EXP - decimals)
    return int(10**exponent)


def allocate(total: Decimal | int | str, weights: list[Decimal | int | str]) -> list[Decimal]:
    """Allocate ``total`` across non-negative ``weights`` using largest-remainder.

    Guarantees ``sum(parts) == q(total)`` for both positive and negative totals.
    Ties break deterministically by line index (first line wins).
    """
    if not weights:
        raise ValueError("weights must contain at least one entry.")
    dec_weights = [D(w) for w in weights]
    if any(w < 0 for w in dec_weights):
        raise ValueError("Allocation weights must be non-negative.")
    weight_sum = sum(dec_weights, Decimal("0"))
    if weight_sum <= 0:
        raise ValueError("Sum of allocation weights must be positive.")

    target = q(total, "0.01")
    negative = target < 0
    abs_target = -target if negative else target

    with localcontext() as ctx:
        ctx.prec = _PREC
        target_paise = int(abs_target.scaleb(MINOR_EXP))
        raw_shares = [(abs_target * w / weight_sum).scaleb(MINOR_EXP) for w in dec_weights]
        floor_paise = [int(share.to_integral_value(rounding=ROUND_DOWN)) for share in raw_shares]
        remainders = [
            share - Decimal(floored)
            for share, floored in zip(raw_shares, floor_paise, strict=True)
        ]
        leftover = target_paise - sum(floor_paise)
        # Sort by largest remainder descending, breaking ties by ascending line index.
        order = sorted(range(len(dec_weights)), key=lambda idx: (-remainders[idx], idx))
        for idx in order[:leftover]:
            floor_paise[idx] += 1
        sign = -1 if negative else 1
        return [
            (Decimal(sign * paise).scaleb(-MINOR_EXP)).quantize(_TWO_PLACES)
            for paise in floor_paise
        ]


@dataclass(frozen=True, slots=True)
class RoundingTolerance:
    """Explicit comparison tolerance for deterministic reconciliation."""

    abs_tol: Decimal = Decimal("0.01")
    rel_tol: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if isinstance(self.abs_tol, (bool, float)) or not isinstance(self.abs_tol, Decimal):
            raise TypeError("abs_tol must be a Decimal.")
        if isinstance(self.rel_tol, (bool, float)) or not isinstance(self.rel_tol, Decimal):
            raise TypeError("rel_tol must be a Decimal.")
        if not self.abs_tol.is_finite() or self.abs_tol < 0:
            raise ValueError("abs_tol must be a finite non-negative Decimal.")
        if not self.rel_tol.is_finite() or self.rel_tol < 0:
            raise ValueError("rel_tol must be a finite non-negative Decimal.")

    def threshold_for(self, reference: Decimal) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = _PREC
            return max(self.abs_tol, abs(reference) * self.rel_tol)


def tax_line(taxable: Decimal | int | str, rate_pct: Decimal | int | str) -> Decimal:
    """Compute a tax amount from ``taxable`` and percentage rate ``rate_pct``."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        exact = D(taxable) * D(rate_pct) / _HUNDRED
        return exact.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def reconcile(
    book: Decimal | int | str,
    ret: Decimal | int | str,
    tol: RoundingTolerance | None = None,
) -> tuple[bool, Decimal]:
    """Compare ``book`` vs ``ret`` within ``tol``, returning ``(within_tol, diff)``."""
    tolerance = tol if tol is not None else RoundingTolerance()
    with localcontext() as ctx:
        ctx.prec = _PREC
        d_book = D(book)
        d_ret = D(ret)
        diff = d_book - d_ret
        limit = tolerance.threshold_for(max(abs(d_book), abs(d_ret)))
        return abs(diff) <= limit, diff
