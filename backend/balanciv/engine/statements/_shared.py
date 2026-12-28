"""Shared exact arithmetic and provenance helpers for statement builders."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from balanciv.engine.ingest.common import period_sort_key
from balanciv.engine.model import (
    EXCEPTION_CODES,
    AuditException,
    ComputationTrace,
    Figure,
    LedgerRow,
    SourceRef,
    StatementLine,
)
from balanciv.engine.money import Money, sum_money


def unique_sources(figures: Sequence[Figure]) -> tuple[SourceRef, ...]:
    """Return source refs in stable first-seen order."""
    result: list[SourceRef] = []
    for figure in figures:
        for source in figure.source_refs:
            if source not in result:
                result.append(source)
    return tuple(result)


def add_figures(
    terms: Sequence[tuple[Figure, int]], *, label: str, input_refs: tuple[str, ...]
) -> Figure:
    """Calculate a signed sum, propagating missing data instead of using zero."""
    if not terms:
        return missing_figure(f"Cannot compute {label}: no reported inputs are available.")
    figures = tuple(figure for figure, _coefficient in terms)
    exceptions = tuple(exc for figure in figures for exc in figure.exceptions)
    sources = unique_sources(figures)
    if any(figure.value is None for figure in figures):
        if not exceptions:
            exceptions = (
                AuditException(
                    code="MISSING_VALUE",
                    severity=EXCEPTION_CODES["MISSING_VALUE"],
                    message=f"Cannot compute {label}: one or more inputs are missing.",
                    source_ref=sources[0] if sources else None,
                ),
            )
        return Figure(
            value=None,
            trace=ComputationTrace(
                formula_label=label,
                input_refs=input_refs or tuple(source.location for source in sources),
            ),
            source_refs=sources,
            exceptions=exceptions,
            input_refs=input_refs,
        )

    values = tuple(figure.value for figure in figures)
    present_values = tuple(value for value in values if value is not None)
    currency = present_values[0].currency
    scale = present_values[0].scale
    if any(value.currency is not currency for value in present_values):
        exception = AuditException(
            code="CURRENCY_MISMATCH",
            severity=EXCEPTION_CODES["CURRENCY_MISMATCH"],
            message=f"Cannot compute {label}: input currencies differ.",
            source_ref=sources[0] if sources else None,
        )
        return Figure(
            value=None,
            trace=ComputationTrace(
                formula_label=label,
                input_refs=input_refs or tuple(source.location for source in sources),
            ),
            source_refs=sources,
            exceptions=(exception,),
            input_refs=input_refs,
        )

    aligned = tuple(value.to_scale(scale) for value in present_values)
    total = sum_money(
        (value * coefficient for value, (_figure, coefficient) in zip(aligned, terms, strict=True)),
        currency=currency,
        scale=scale,
    )
    trace = ComputationTrace(
        formula_label=label,
        input_refs=input_refs or tuple(source.location for source in sources),
        input_values=present_values,
    )
    return Figure(
        value=total,
        trace=trace,
        source_refs=sources,
        exceptions=exceptions,
        input_refs=input_refs,
    )


def missing_figure(message: str, *, sources: Sequence[SourceRef] = ()) -> Figure:
    """Create an explicit missing result with an auditable exception."""
    source_refs = tuple(sources)
    exception = AuditException(
        code="MISSING_VALUE",
        severity=EXCEPTION_CODES["MISSING_VALUE"],
        message=message,
        source_ref=source_refs[0] if source_refs else None,
    )
    return Figure(
        value=None,
        trace=ComputationTrace(
            formula_label=f"Not computed: {message}",
            input_refs=tuple(source.location for source in source_refs),
        ),
        source_refs=source_refs,
        exceptions=(exception,),
    )


def sum_code(mapped_lines: Sequence[StatementLine], *, code: str, label: str) -> Figure:
    """Aggregate all mapped account lines for one canonical code."""
    figures = tuple(line.figure for line in mapped_lines if line.code == code)
    return add_figures(
        tuple((figure, 1) for figure in figures),
        label=label,
        input_refs=tuple(code for _figure in figures),
    )


def line(
    code: str,
    label: str,
    figure: Figure,
    *,
    subtotal: bool = False,
    input_codes: tuple[str, ...] = (),
) -> StatementLine:
    return StatementLine(
        code=code,
        label=label,
        figure=figure,
        is_subtotal=subtotal,
        input_codes=input_codes,
    )


def period_rows(rows: Sequence[LedgerRow], period: str) -> tuple[LedgerRow, ...]:
    return tuple(row for row in rows if row.period == period)


def periods(rows: Sequence[LedgerRow]) -> tuple[str, ...]:
    return tuple(sorted({row.period for row in rows}, key=period_sort_key))


def as_money_sum(figures: Sequence[Figure], *, label: str) -> Money | None:
    """Sum only present figures; callers must establish missing semantics first."""
    values: list[Money] = []
    for figure in figures:
        if figure.value is None:
            return None
        values.append(figure.value)
    if not values:
        return None
    del label
    return sum_money(values, currency=values[0].currency, scale=values[0].scale)


def decimal_money(value: Decimal, template: Money) -> Money:
    """Create a Money amount using an existing input's explicit unit metadata."""
    return Money(value, template.currency, template.scale)
