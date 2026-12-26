"""Tests for the deterministic money primitives (balanciv.engine.money)."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

import pytest

from balanciv.engine.money import (
    Currency,
    CurrencyMismatchError,
    Money,
    Scale,
    convert_scale,
    quantize_display,
    sum_money,
)

INR = Currency.INR
USD = Currency.USD


def inr(amount: str, scale: Scale = Scale.UNITS) -> Money:
    return Money(Decimal(amount), INR, scale)


def usd(amount: str, scale: Scale = Scale.UNITS) -> Money:
    return Money(Decimal(amount), USD, scale)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


def test_currency_enum_values() -> None:
    assert {c.value for c in Currency} == {"INR", "USD", "EUR", "GBP"}
    assert Currency.INR == "INR"
    assert Currency.INR.display_places == 2
    assert Currency.INR.symbol == "\u20b9"
    assert Currency.USD.symbol == "$"


def test_scale_factors_are_exact_powers_of_ten() -> None:
    assert Scale.UNITS.power == 0
    assert Scale.THOUSANDS.power == 3
    assert Scale.LAKHS.power == 5
    assert Scale.MILLIONS.power == 6
    assert Scale.CRORES.power == 7
    assert Scale.UNITS.factor == Decimal("1")
    assert Scale.THOUSANDS.factor == Decimal("1000")
    assert Scale.LAKHS.factor == Decimal("100000")
    assert Scale.MILLIONS.factor == Decimal("1000000")
    assert Scale.CRORES.factor == Decimal("10000000")
    assert Scale.LAKHS.label == "Lakhs"


# ---------------------------------------------------------------------------
# Construction and validation
# ---------------------------------------------------------------------------


def test_money_accepts_decimal_and_int() -> None:
    money = Money(Decimal("1250.50"), INR, Scale.THOUSANDS)
    assert money.amount == Decimal("1250.50")
    assert money.currency is INR
    assert money.scale is Scale.THOUSANDS

    whole = Money(100, INR)  # type: ignore[arg-type]
    assert whole.amount == Decimal("100")
    assert isinstance(whole.amount, Decimal)
    assert whole.scale is Scale.UNITS


def test_money_rejects_float_with_clear_type_error() -> None:
    with pytest.raises(TypeError, match="float"):
        Money(1.5, INR)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Decimal"):
        Money(0.0, INR)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="float"):
        Money(1e6, USD, Scale.MILLIONS)  # type: ignore[arg-type]


def test_money_rejects_bool_str_and_none() -> None:
    with pytest.raises(TypeError):
        Money(True, INR)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Money("100", INR)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Money(None, INR)  # type: ignore[arg-type]


def test_money_rejects_non_finite_decimal() -> None:
    with pytest.raises(ValueError, match="finite"):
        Money(Decimal("NaN"), INR)
    with pytest.raises(ValueError, match="finite"):
        Money(Decimal("Infinity"), INR)


def test_money_rejects_non_enum_currency_and_scale() -> None:
    with pytest.raises(TypeError, match="Currency"):
        Money(Decimal("1"), "INR")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scale"):
        Money(Decimal("1"), INR, "UNITS")  # type: ignore[arg-type]


def test_money_is_immutable() -> None:
    money = inr("100")
    with pytest.raises(AttributeError):
        setattr(money, "amount", Decimal("1"))  # noqa: B010
    with pytest.raises(AttributeError):
        delattr(money, "amount")


def test_money_zero_factory() -> None:
    zero = Money.zero(USD, Scale.LAKHS)
    assert zero == Money(Decimal("0"), USD, Scale.LAKHS)
    assert zero.currency is USD
    assert zero.scale is Scale.LAKHS
    assert isinstance(zero.amount, Decimal)


# ---------------------------------------------------------------------------
# Arithmetic
# ---------------------------------------------------------------------------


def test_add_same_currency_and_scale() -> None:
    assert inr("100.25") + inr("50.75") == inr("151.00")
    assert inr("100.25").amount + inr("50.75").amount == Decimal("151.00")


def test_add_converts_different_scales_exactly() -> None:
    # 1 lakh + 50 thousand = 1.5 lakh
    total = inr("1", Scale.LAKHS) + inr("50", Scale.THOUSANDS)
    assert total == inr("1.5", Scale.LAKHS)
    assert total.scale is Scale.LAKHS

    # Left operand's scale wins: 50 thousand + 1 lakh = 150 thousand
    other_order = inr("50", Scale.THOUSANDS) + inr("1", Scale.LAKHS)
    assert other_order == inr("150", Scale.THOUSANDS)
    assert other_order.scale is Scale.THOUSANDS


def test_add_currency_mismatch_raises() -> None:
    with pytest.raises(CurrencyMismatchError, match="INR.*USD"):
        _ = inr("100") + usd("100")
    assert issubclass(CurrencyMismatchError, ValueError)


def test_subtraction_and_negation() -> None:
    assert inr("100") - inr("35.50") == inr("64.50")
    assert -inr("25") == inr("-25")
    assert abs(inr("-25")) == inr("25")
    assert +inr("25") == inr("25")
    assert inr("10") - inr("25") == inr("-15")
    # Different scales: 1 crore - 10 lakh = 90 lakh
    assert inr("1", Scale.CRORES) - inr("10", Scale.LAKHS) == inr("90", Scale.LAKHS)


def test_sub_currency_mismatch_raises() -> None:
    with pytest.raises(CurrencyMismatchError):
        _ = usd("100") - inr("100")


def test_multiplication_by_int_and_decimal() -> None:
    assert inr("100.25") * 4 == inr("401.00")
    assert 4 * inr("100.25") == inr("401.00")
    assert inr("10", Scale.LAKHS) * Decimal("2.5") == inr("25", Scale.LAKHS)
    assert Decimal("0.1") * inr("3") == inr("0.3")
    assert (inr("100") * 2).scale is Scale.UNITS


def test_multiplication_by_float_bool_and_money_rejected() -> None:
    with pytest.raises(TypeError, match="float"):
        _ = inr("100") * 1.5
    with pytest.raises(TypeError, match="float"):
        _ = 1.5 * inr("100")
    with pytest.raises(TypeError):
        _ = inr("100") * True
    with pytest.raises(TypeError):
        _ = inr("100") * inr("2")


def test_division_money_by_scalar() -> None:
    assert inr("100") / 4 == inr("25")
    assert inr("100") / Decimal("2.5") == inr("40")
    result = inr("10", Scale.LAKHS) / 2
    assert result == inr("5", Scale.LAKHS)
    assert isinstance(result, Money)
    assert result.scale is Scale.LAKHS


def test_division_by_zero_raises() -> None:
    with pytest.raises(ZeroDivisionError):
        _ = inr("100") / 0
    with pytest.raises(ZeroDivisionError):
        _ = inr("100") / Decimal("0")
    with pytest.raises(ZeroDivisionError):
        _ = inr("100") / inr("0")


def test_division_money_by_money_returns_ratio() -> None:
    ratio = inr("1", Scale.LAKHS) / inr("50", Scale.THOUSANDS)
    assert ratio == Decimal("2")
    assert isinstance(ratio, Decimal)
    assert inr("300") / inr("100") == Decimal("3")


def test_division_currency_mismatch_and_float_rejected() -> None:
    with pytest.raises(CurrencyMismatchError):
        _ = inr("100") / usd("2")
    with pytest.raises(TypeError, match="float"):
        _ = inr("100") / 2.0
    with pytest.raises(TypeError):
        _ = inr("100") / True


def test_add_decimal_rejected_but_builtin_sum_works() -> None:
    with pytest.raises(TypeError):
        _ = inr("100") + Decimal("1")
    assert sum([inr("10"), inr("20"), inr("30")]) == inr("60")
    assert sum([], inr("0")) == inr("0")


def test_exact_addition_beyond_default_context_precision() -> None:
    huge = Decimal("1" + "0" * 30)  # 31 digits, above the default 28-digit precision
    result = Money(huge, INR) + inr("0.01")
    assert result.amount == Decimal("1000000000000000000000000000000.01")


def test_exact_multiplication_beyond_default_context_precision() -> None:
    a = Decimal("12345678901234567890")
    b = Decimal("98765432109876543210")
    result = Money(a, INR) * b
    assert result.amount == Decimal("1219326311370217952237463801111263526900")
    assert str(result.amount) == "1219326311370217952237463801111263526900"


# ---------------------------------------------------------------------------
# Equality, hashing, ordering
# ---------------------------------------------------------------------------


def test_equality_across_scales_and_hashing() -> None:
    one_lakh = inr("1", Scale.LAKHS)
    hundred_thousand = inr("100000", Scale.UNITS)
    assert one_lakh == hundred_thousand
    assert hash(one_lakh) == hash(hundred_thousand)
    assert len({one_lakh, hundred_thousand}) == 1


def test_equality_across_currencies_is_false_not_an_error() -> None:
    assert inr("1") != usd("1")
    assert (inr("1") == usd("1")) is False
    assert inr("1") != Decimal("1")


def test_ordering_same_currency_across_scales() -> None:
    assert inr("1", Scale.LAKHS) > inr("99", Scale.THOUSANDS)
    assert inr("50", Scale.THOUSANDS) < inr("1", Scale.LAKHS)
    assert inr("1", Scale.LAKHS) <= inr("100000", Scale.UNITS)
    assert inr("1", Scale.LAKHS) >= inr("100000", Scale.UNITS)


def test_ordering_currency_mismatch_raises() -> None:
    with pytest.raises(CurrencyMismatchError):
        _ = inr("1") < usd("2")
    with pytest.raises(CurrencyMismatchError):
        _ = usd("2") >= inr("1")


# ---------------------------------------------------------------------------
# Scale conversion helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "from_scale", "to_scale", "expected"),
    [
        ("1", Scale.MILLIONS, Scale.LAKHS, "10"),
        ("1", Scale.CRORES, Scale.MILLIONS, "10"),
        ("1", Scale.CRORES, Scale.LAKHS, "100"),
        ("1", Scale.LAKHS, Scale.THOUSANDS, "100"),
        ("2.5", Scale.CRORES, Scale.LAKHS, "250"),
        ("12.5", Scale.LAKHS, Scale.THOUSANDS, "1250"),
        ("12500000", Scale.UNITS, Scale.CRORES, "1.25"),
        ("1", Scale.CRORES, Scale.UNITS, "10000000"),
        ("1", Scale.THOUSANDS, Scale.LAKHS, "0.01"),
        ("1", Scale.LAKHS, Scale.MILLIONS, "0.1"),
        ("7", Scale.UNITS, Scale.UNITS, "7"),
    ],
)
def test_convert_scale_lakhs_crores_millions(
    amount: str, from_scale: Scale, to_scale: Scale, expected: str
) -> None:
    result = convert_scale(Decimal(amount), from_scale, to_scale)
    assert isinstance(result, Decimal)
    assert result == Decimal(expected)


def test_convert_scale_is_exact_for_large_values() -> None:
    huge = Decimal("123456789012345678901234567890.12")
    in_crores = convert_scale(huge, Scale.UNITS, Scale.CRORES)
    assert in_crores == Decimal("12345678901234567890123.456789012")
    assert convert_scale(in_crores, Scale.CRORES, Scale.UNITS) == huge


def test_convert_scale_rejects_float_and_non_enum() -> None:
    with pytest.raises(TypeError, match="float"):
        convert_scale(1.5, Scale.LAKHS, Scale.UNITS)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Scale"):
        convert_scale(Decimal("1"), "LAKHS", Scale.UNITS)  # type: ignore[arg-type]


def test_money_to_scale_preserves_original_and_currency() -> None:
    original = usd("1", Scale.MILLIONS)
    converted = original.to_scale(Scale.LAKHS)
    assert converted == usd("10", Scale.LAKHS)
    assert converted.currency is USD
    assert converted.scale is Scale.LAKHS
    assert original.amount == Decimal("1")
    assert original.scale is Scale.MILLIONS
    assert usd("1.25", Scale.CRORES).to_units() == usd("12500000", Scale.UNITS)


# ---------------------------------------------------------------------------
# Presentation rounding
# ---------------------------------------------------------------------------


def test_round_display_defaults_to_two_places_half_up() -> None:
    assert inr("1234.565").round_display() == inr("1234.57")
    assert inr("1.005").round_display() == inr("1.01")
    assert inr("1234.564").round_display() == inr("1234.56")
    original = inr("1234.565")
    rounded = original.round_display()
    assert original.amount == Decimal("1234.565")  # never mutates
    assert rounded.amount == Decimal("1234.57")


def test_round_display_half_up_vs_half_even() -> None:
    assert inr("2.5").round_display(places=0) == inr("3")
    assert inr("2.5").round_display(places=0, rounding=ROUND_HALF_EVEN) == inr("2")
    assert inr("3.5").round_display(places=0, rounding=ROUND_HALF_EVEN) == inr("4")
    assert inr("-2.5").round_display(places=0, rounding=ROUND_HALF_UP) == inr("-3")


def test_round_display_respects_places_and_scale() -> None:
    assert inr("12.3456", Scale.LAKHS).round_display() == inr("12.35", Scale.LAKHS)
    assert inr("12.3456", Scale.LAKHS).round_display(places=3) == inr("12.346", Scale.LAKHS)
    assert inr("1234.56").round_display(places=0) == inr("1235")
    assert inr("1234.56").round_display(places=1) == inr("1234.6")


def test_round_display_rejects_invalid_arguments() -> None:
    with pytest.raises(ValueError, match="places"):
        inr("1").round_display(places=-1)
    with pytest.raises(TypeError):
        inr("1").round_display(places=1.5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        inr("1").round_display(places=True)
    with pytest.raises(ValueError, match="rounding"):
        inr("1").round_display(rounding="ROUND_SIDEWAYS")


def test_quantize_display_function() -> None:
    assert quantize_display(Decimal("1234.565")) == Decimal("1234.57")
    assert quantize_display(Decimal("1234.565"), places=0) == Decimal("1235")
    assert quantize_display(Decimal("-2.5"), places=0, rounding=ROUND_HALF_EVEN) == Decimal("-2")


# ---------------------------------------------------------------------------
# Summing
# ---------------------------------------------------------------------------


def test_sum_money_mixed_scales() -> None:
    total = sum_money(
        [inr("1", Scale.LAKHS), inr("50", Scale.THOUSANDS), inr("100000", Scale.UNITS)],
        currency=INR,
        scale=Scale.LAKHS,
    )
    assert total == inr("2.5", Scale.LAKHS)
    assert total.scale is Scale.LAKHS


def test_sum_money_empty_returns_zero() -> None:
    total = sum_money([], currency=USD, scale=Scale.MILLIONS)
    assert total == Money.zero(USD, Scale.MILLIONS)
    assert total.scale is Scale.MILLIONS


def test_sum_money_rejects_mismatches() -> None:
    with pytest.raises(CurrencyMismatchError):
        sum_money([inr("1"), usd("1")], currency=INR)
    with pytest.raises(TypeError):
        sum_money([inr("1"), Decimal("1")], currency=INR)  # type: ignore[list-item]


def test_str_and_repr() -> None:
    assert str(inr("12.5", Scale.LAKHS)) == "INR 12.5 (Lakhs)"
    assert "Money(amount=Decimal('12.5')" in repr(inr("12.5", Scale.LAKHS))
