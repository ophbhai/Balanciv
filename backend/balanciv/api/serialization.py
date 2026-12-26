"""Exact JSON serialization for engine values and API result snapshots."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from decimal import Decimal
from enum import Enum
from typing import Any

from balanciv.engine.money import Money


def to_json_value(value: Any) -> Any:
    """Convert engine objects to JSON values without converting amounts to floats."""
    if isinstance(value, Money):
        return {
            "amount": format(value.amount, "f"),
            "currency": value.currency.value,
            "scale": value.scale.value,
            "scale_label": value.scale.label,
        }
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [to_json_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError(f"Cannot serialize value of type {type(value).__name__}.")
