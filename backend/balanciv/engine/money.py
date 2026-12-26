"""Deterministic money primitives for the Balanciv engine.

Rules enforced here:

- Every amount is a ``decimal.Decimal``. ``float`` and ``bool`` inputs raise
  ``TypeError`` — no silent binary-float drift.
- Every amount carries an explicit :class:`Currency` and :class:`Scale`.
- Arithmetic never rounds mid-calculation: addition/subtraction rescale exactly
  (powers of ten), multiplication and division use a context with wide
  precision and large exponent limits. Rounding only happens in the explicit
  presentation helpers (:meth:`Money.round_display`, :func:`quantize_display`).
- Mixing currencies in arithmetic raises :class:`CurrencyMismatchError`; it is
  never silently allowed.
- ``Money`` is immutable and hashable; equality compares economic value, so
  ``Money(Decimal("1"), INR, Scale.LAKHS) == Money(Decimal("100000"), INR)``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from enum import StrEnum
from typing import Any, Final

__all__ = [
    "Currency",
    "CurrencyMismatchError",
    "Money",
    "Scale",
    "convert_scale",
    "quantize_display",
    "sum_money",
]


class Currency(StrEnum):
    """Supported reporting currencies with display metadata."""

    INR = "INR"
    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"

    @property
    def display_places(self) -> int:
        """Decimal places used for presentation (paise / cents)."""
        return 2

    @property
    def symbol(self) -> str:
        return _CURRENCY_SYMBOLS[self]


_CURRENCY_SYMBOLS: Final[dict[Currency, str]] = {
    Currency.INR: "\u20b9",
    Currency.USD: "$",
    Currency.EUR: "\u20ac",
    Currency.GBP: "\u00a3",
}


class Scale(StrEnum):
    """Reporting scales. Each is an exact power-of-ten multiplier."""

    UNITS = "UNITS"
    THOUSANDS = "THOUSANDS"
    LAKHS = "LAKHS"
    MILLIONS = "MILLIONS"
    CRORES = "CRORES"

    @property
    def power(self) -> int:
        """Power of ten applied to convert this scale to units."""
        return _SCALE_POWERS[self]

    @property
    def factor(self) -> Decimal:
        """Exact multiplier to convert this scale to units (``LAKHS`` -> 100000)."""
        return _POWERS_OF_TEN[self.power]

    @property
    def label(self) -> str:
        """Human-readable label, e.g. ``Lakhs``."""
        return _SCALE_LABELS[self]


_SCALE_POWERS: Final[dict[Scale, int]] = {
    Scale.UNITS: 0,
    Scale.THOUSANDS: 3,
    Scale.LAKHS: 5,
    Scale.MILLIONS: 6,
    Scale.CRORES: 7,
}

_SCALE_LABELS: Final[dict[Scale, str]] = {
    Scale.UNITS: "Units",
    Scale.THOUSANDS: "Thousands",
    Scale.LAKHS: "Lakhs",
    Scale.MILLIONS: "Millions",
    Scale.CRORES: "Crores",
}


class CurrencyMismatchError(ValueError):
    """Raised when an operation mixes amounts in different currencies."""


def _power_of_ten(exponent: int) -> Decimal:
    """Return ``10 ** exponent`` exactly, for any integer exponent."""
    if exponent >= 0:
        return Decimal(1).scaleb(exponent)
    return Decimal(1).scaleb(exponent).quantize(Decimal(1).scaleb(exponent))


# Precompute exact powers of ten used by the scales (0 .. 7).
_POWERS_OF_TEN: Final[dict[int, Decimal]] = {p: _power_of_ten(p) for p in range(8)}


def _rescale(amount: Decimal, from_scale: Scale, to_scale: Scale) -> Decimal:
    """Convert ``amount`` between scales exactly (power-of-ten shift only)."""
    exponent = from_scale.power - to_scale.power
    if exponent == 0:
        return amount
    needed = max(_WORKING_PRECISION, len(amount.as_tuple().digits) + abs(exponent) + 1)
    ctx = Context(
        prec=needed,
        Emax=_WORKING_EMAX,
        Emin=_WORKING_EMIN,
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )
    with localcontext(ctx):
        return amount.scaleb(exponent)


# Wide working context: 60 significant digits and exponent limits far beyond any
# realistic financial amount, so multiplication/division do not round at the
# default 28-digit context. This is a working precision, not presentation rounding.
_WORKING_PRECISION: Final[int] = 60
_WORKING_EMAX: Final[int] = 999_999
_WORKING_EMIN: Final[int] = -999_999


def _decimal_context() -> Context:
    return Context(
        prec=_WORKING_PRECISION,
        Emax=_WORKING_EMAX,
        Emin=_WORKING_EMIN,
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )


def _coerce_amount(value: Any, *, operation: str) -> Decimal:
    """Validate a ``Money.amount``: Decimal or exact int accepted, float/bool rejected."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(
            f"{operation} requires decimal.Decimal or int; float/bool input is rejected "
            f"(got {type(value).__name__}: {value!r}). Convert explicitly with "
            "Decimal(str(value)) at the data boundary."
        )
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{operation} requires a finite Decimal (got {value!r}).")
        return value
    raise TypeError(
        f"{operation} requires decimal.Decimal or int (got {type(value).__name__}). "
        "Convert explicitly with Decimal(str(value)) at the data boundary."
    )


def _require_decimal(value: Any, *, operation: str) -> Decimal:
    """Validate that ``value`` is a finite ``Decimal`` (floats are rejected)."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(
            f"{operation} requires decimal.Decimal; float/bool input is rejected "
            f"(got {type(value).__name__}: {value!r}). Convert explicitly with "
            "Decimal(str(value)) at the data boundary."
        )
    if not isinstance(value, Decimal):
        raise TypeError(
            f"{operation} requires decimal.Decimal (got {type(value).__name__}). "
            "Convert explicitly with Decimal(str(value)) at the data boundary."
        )
    if not value.is_finite():
        raise ValueError(f"{operation} requires a finite Decimal (got {value!r}).")
    return value


def _require_scalar(value: Any, *, operation: str) -> Decimal:
    """Validate a scalar multiplier/divisor: int or Decimal (never float/bool)."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(
            f"{operation} requires int or decimal.Decimal; float/bool input is rejected "
            f"(got {type(value).__name__}: {value!r})."
        )
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{operation} requires a finite Decimal (got {value!r}).")
        return value
    raise TypeError(f"{operation} requires int or decimal.Decimal (got {type(value).__name__}).")


@dataclass(frozen=True, slots=True)
class Money:
    """An immutable amount in a currency at a reporting scale.

    ``amount`` is in the given ``scale`` (e.g. ``Money(Decimal("12.5"), INR, Scale.LAKHS)``
    is INR 12.5 lakh = INR 1,250,000).
    """

    amount: Decimal
    currency: Currency
    scale: Scale = Scale.UNITS

    def __post_init__(self) -> None:
        amount = _coerce_amount(self.amount, operation="Money.amount")
        if amount is not self.amount:
            object.__setattr__(self, "amount", amount)
        if not isinstance(self.currency, Currency):
            raise TypeError(
                "Money.currency must be a Currency enum member "
                f"(got {type(self.currency).__name__})."
            )
        if not isinstance(self.scale, Scale):
            raise TypeError(
                f"Money.scale must be a Scale enum member (got {type(self.scale).__name__})."
            )

    # -- constructors -------------------------------------------------------

    @classmethod
    def zero(cls, currency: Currency, scale: Scale = Scale.UNITS) -> Money:
        """Zero amount in the given currency and scale."""
        return cls(Decimal("0"), currency, scale)

    # -- scale conversion ---------------------------------------------------

    def to_scale(self, scale: Scale) -> Money:
        """Return the same economic value expressed in ``scale`` (exact)."""
        if not isinstance(scale, Scale):
            raise TypeError(f"scale must be a Scale enum member (got {type(scale).__name__}).")
        if scale is self.scale:
            return self
        return Money(_rescale(self.amount, self.scale, scale), self.currency, scale)

    def to_units(self) -> Money:
        """Return the amount in ``Scale.UNITS``."""
        return self.to_scale(Scale.UNITS)

    # -- presentation rounding (never used mid-calculation) -----------------

    def round_display(self, places: int | None = None, rounding: str = ROUND_HALF_UP) -> Money:
        """Return a new ``Money`` rounded for presentation only.

        ``places`` defaults to the currency's display places (2 for paise/cents).
        The original object is never modified.
        """
        if isinstance(places, bool) or (places is not None and not isinstance(places, int)):
            raise TypeError("places must be an int or None.")
        resolved_places = self.currency.display_places if places is None else places
        return Money(
            quantize_display(self.amount, places=resolved_places, rounding=rounding),
            self.currency,
            self.scale,
        )

    # -- arithmetic ---------------------------------------------------------

    def _check_same_currency(self, other: Money, operation: str) -> None:
        if self.currency is not other.currency:
            raise CurrencyMismatchError(
                f"Cannot {operation} {self.currency.value} and {other.currency.value} amounts."
            )

    def _align(self, other: Money) -> tuple[Decimal, Decimal]:
        """Express both amounts in ``self.scale`` (exact power-of-ten shift)."""
        return self.amount, _rescale(other.amount, other.scale, self.scale)

    def __add__(self, other: object) -> Money:
        if not isinstance(other, Money):
            return NotImplemented
        self._check_same_currency(other, "add")
        left, right = self._align(other)
        with localcontext(_decimal_context()):
            return Money(left + right, self.currency, self.scale)

    def __radd__(self, other: object) -> Money:
        # Supports builtin sum(): sum([...]) starts at 0.
        if other == 0:
            return self
        return NotImplemented

    def __sub__(self, other: object) -> Money:
        if not isinstance(other, Money):
            return NotImplemented
        self._check_same_currency(other, "subtract")
        left, right = self._align(other)
        with localcontext(_decimal_context()):
            return Money(left - right, self.currency, self.scale)

    def __neg__(self) -> Money:
        return Money(-self.amount, self.currency, self.scale)

    def __pos__(self) -> Money:
        return Money(+self.amount, self.currency, self.scale)

    def __abs__(self) -> Money:
        return Money(abs(self.amount), self.currency, self.scale)

    def __mul__(self, other: object) -> Money:
        if isinstance(other, Money):
            raise TypeError(
                "Cannot multiply Money by Money. Use division (Money / Money) for a ratio."
            )
        if isinstance(other, bool) or not isinstance(other, (int, Decimal)):
            return NotImplemented
        factor = _require_scalar(other, operation="Money multiplication")
        with localcontext(_decimal_context()):
            return Money(self.amount * factor, self.currency, self.scale)

    def __rmul__(self, other: object) -> Money:
        return self.__mul__(other)

    def __truediv__(self, other: object) -> Money | Decimal:
        if isinstance(other, Money):
            # Money / Money -> dimensionless Decimal ratio (exact scale alignment).
            self._check_same_currency(other, "divide")
            numerator, denominator = self._align(other)
            if denominator == 0:
                raise ZeroDivisionError("Cannot divide Money by a zero amount.")
            with localcontext(_decimal_context()):
                return numerator / denominator
        if isinstance(other, bool) or not isinstance(other, (int, Decimal)):
            return NotImplemented
        divisor = _require_scalar(other, operation="Money division")
        if divisor == 0:
            raise ZeroDivisionError("Cannot divide Money by zero.")
        with localcontext(_decimal_context()):
            return Money(self.amount / divisor, self.currency, self.scale)

    # -- comparison ---------------------------------------------------------

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        if self.currency is not other.currency:
            return False
        return self.to_units().amount == other.to_units().amount

    def _compare(self, other: Money, operator: str) -> Decimal:
        self._check_same_currency(other, f"compare ({operator})")
        left, right = self._align(other)
        return left - right

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return self._compare(other, "<") < 0

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return self._compare(other, "<=") <= 0

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return self._compare(other, ">") > 0

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return self._compare(other, ">=") >= 0

    def __hash__(self) -> int:
        # Equal across scales => hash on the unit value.
        return hash((self.currency, self.to_units().amount))

    # -- display ------------------------------------------------------------

    def __str__(self) -> str:
        return f"{self.currency.value} {self.amount} ({self.scale.label})"

    def __repr__(self) -> str:
        return (
            f"Money(amount={self.amount!r}, currency={self.currency.value}, "
            f"scale={self.scale.value})"
        )


def convert_scale(amount: Decimal, from_scale: Scale, to_scale: Scale) -> Decimal:
    """Convert a raw Decimal between reporting scales (exact power-of-ten shift).

    ``float`` is rejected. Example:
    ``convert_scale(Decimal("1"), Scale.CRORES, Scale.LAKHS) == Decimal("100")``.
    """
    _require_decimal(amount, operation="convert_scale")
    if not isinstance(from_scale, Scale):
        raise TypeError(
            f"from_scale must be a Scale enum member (got {type(from_scale).__name__})."
        )
    if not isinstance(to_scale, Scale):
        raise TypeError(f"to_scale must be a Scale enum member (got {type(to_scale).__name__}).")
    return _rescale(amount, from_scale, to_scale)


def quantize_display(
    amount: Decimal, places: int | None = None, rounding: str = ROUND_HALF_UP
) -> Decimal:
    """Round a raw Decimal for presentation only (default 2 places, half-up)."""
    _require_decimal(amount, operation="quantize_display")
    if isinstance(places, bool) or (places is not None and not isinstance(places, int)):
        raise TypeError("places must be an int or None.")
    resolved_places = 2 if places is None else places
    if resolved_places < 0:
        raise ValueError(f"places must be >= 0 (got {resolved_places}).")
    exponent = Decimal(1).scaleb(-resolved_places)
    with localcontext(_decimal_context()):
        try:
            result = amount.quantize(exponent, rounding=rounding)
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError(f"Invalid rounding mode: {rounding!r}") from exc
    if result == 0:
        # Avoid "-0.00" leaking into reports.
        return abs(result)
    return result


def sum_money(items: Iterable[Money], *, currency: Currency, scale: Scale = Scale.UNITS) -> Money:
    """Sum ``Money`` items exactly, returning the total in ``currency``/``scale``.

    Raises ``CurrencyMismatchError`` if any item is in another currency or if
    ``currency`` does not match the items. An empty iterable yields zero.
    """
    if not isinstance(currency, Currency):
        raise TypeError(f"currency must be a Currency enum member (got {type(currency).__name__}).")
    if not isinstance(scale, Scale):
        raise TypeError(f"scale must be a Scale enum member (got {type(scale).__name__}).")
    total = Decimal("0")
    with localcontext(_decimal_context()):
        for item in items:
            if not isinstance(item, Money):
                raise TypeError(f"sum_money expects Money items (got {type(item).__name__}).")
            if item.currency is not currency:
                raise CurrencyMismatchError(
                    f"Cannot sum {item.currency.value} amounts into {currency.value}."
                )
            total += _rescale(item.amount, item.scale, scale)
    return Money(total, currency, scale)
