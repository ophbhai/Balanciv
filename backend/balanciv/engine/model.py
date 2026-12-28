"""Canonical financial models and provenance types for the Balanciv engine.

Every figure that flows through Balanciv is a :class:`Figure`: a ``Money``
value (or ``None``) plus the trace of how it was computed and the source
locations it came from. Rules enforced here:

- Missing financial data stays ``None`` with an :class:`AuditException`; it is
  never silently coerced to ``0``. A zero that is genuinely reported is a
  ``Money(0)`` value and is distinct from ``None``.
- Derived figures (``sum_figures``) never treat a missing input as zero: the
  result is ``None`` and the upstream exception propagates.
- Provenance is structured (:class:`SourceRef`: file, sheet, cell/range, row,
  page) and immutable, so every number can be clicked back to its source.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Final, TypeVar

from balanciv.engine.money import Currency, CurrencyMismatchError, Money, Scale, sum_money

__all__ = [
    "EXCEPTION_CODES",
    "Account",
    "AccountingFramework",
    "AuditException",
    "CheckResult",
    "ComputationTrace",
    "Figure",
    "LedgerRow",
    "NormalBalance",
    "Severity",
    "SourceRef",
    "Statement",
    "StatementLine",
    "StatementType",
    "exception_codes",
    "figure_from_input",
    "ledger_row_from_text",
    "sum_figures",
]

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class AccountingFramework(StrEnum):
    """Reporting framework. Always an explicit toggle, never implicit."""

    IND_AS_SCH_III = "IND_AS_SCH_III"
    US_GAAP = "US_GAAP"
    IFRS = "IFRS"


class NormalBalance(StrEnum):
    """Natural side of an account. ``sign`` gives its contribution to net worth."""

    DEBIT = "DEBIT"
    CREDIT = "CREDIT"

    @property
    def sign(self) -> int:
        return 1 if self is NormalBalance.DEBIT else -1


class Severity(StrEnum):
    """Severity of an audit exception or failed check."""

    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK: Final[dict[Severity, int]] = {
    Severity.INFO: 10,
    Severity.WARNING: 20,
    Severity.ERROR: 30,
    Severity.CRITICAL: 40,
}


class StatementType(StrEnum):
    PROFIT_AND_LOSS = "PROFIT_AND_LOSS"
    BALANCE_SHEET = "BALANCE_SHEET"
    CASH_FLOW = "CASH_FLOW"


# Known audit-exception codes and their default severity.
EXCEPTION_CODES: Final[dict[str, Severity]] = {
    "MISSING_VALUE": Severity.ERROR,
    "INVALID_VALUE": Severity.ERROR,
    "CURRENCY_MISMATCH": Severity.ERROR,
    "TRIAL_BALANCE_UNBALANCED": Severity.ERROR,
    "BALANCE_SHEET_UNBALANCED": Severity.ERROR,
    "CASH_FLOW_TIEOUT_FAILED": Severity.ERROR,
    "UNMAPPED_ACCOUNT": Severity.WARNING,
    "DUPLICATE_ACCOUNT": Severity.WARNING,
    "NEGATIVE_VALUE": Severity.WARNING,
    "OUT_OF_PERIOD_ROW": Severity.INFO,
}


def exception_codes() -> dict[str, Severity]:
    """Return a copy of the known audit-exception codes and default severities."""
    return dict(EXCEPTION_CODES)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _require_text(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string (got {value!r}).")
    return value


def _require_optional_int(value: Any, *, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} must be an int or None (got {type(value).__name__}).")
    return value


def _as_tuple[T](value: Any, item_type: type[T], *, field: str) -> tuple[T, ...]:
    """Normalise an iterable into a tuple and type-check every item."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(f"{field} must be a sequence of {item_type.__name__}.")
    items = tuple(value)
    for item in items:
        if not isinstance(item, item_type):
            raise TypeError(
                f"{field} items must be {item_type.__name__} (got {type(item).__name__})."
            )
    return items


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Pointer back to the exact place a number came from.

    Examples::

        SourceRef("indian_sme_tb_valid.xlsx", sheet="Trial Balance", cell="D13")
        SourceRef("indian_sme_tb_valid.csv", row=13)
        SourceRef("annual_report.pdf", page=42)
    """

    file_name: str
    sheet: str | None = None
    cell: str | None = None
    row: int | None = None
    page: int | None = None

    def __post_init__(self) -> None:
        _require_text(self.file_name, field="SourceRef.file_name")
        for name in ("sheet", "cell"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"SourceRef.{name} must be a non-empty string when provided.")
        row = _require_optional_int(self.row, field="SourceRef.row")
        page = _require_optional_int(self.page, field="SourceRef.page")
        if row is not None and row < 1:
            raise ValueError("SourceRef.row must be >= 1.")
        if page is not None and page < 1:
            raise ValueError("SourceRef.page must be >= 1.")

    @property
    def location(self) -> str:
        """Compact human-readable location, e.g. ``tb.xlsx :: Trial Balance!D13``."""
        parts: list[str] = []
        if self.sheet is not None and self.cell is not None:
            parts.append(f"{self.sheet}!{self.cell}")
        elif self.sheet is not None:
            parts.append(self.sheet)
        elif self.cell is not None:
            parts.append(self.cell)
        if self.row is not None:
            parts.append(f"row {self.row}")
        if self.page is not None:
            parts.append(f"page {self.page}")
        if not parts:
            return self.file_name
        return f"{self.file_name} :: {', '.join(parts)}"


@dataclass(frozen=True, slots=True)
class ComputationTrace:
    """How a derived figure was computed, for audit display and export."""

    formula_label: str
    input_refs: tuple[str, ...] = ()
    input_values: tuple[Money, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.formula_label, field="ComputationTrace.formula_label")
        object.__setattr__(self, "input_refs", _as_tuple(self.input_refs, str, field="input_refs"))
        object.__setattr__(
            self, "input_values", _as_tuple(self.input_values, Money, field="input_values")
        )


@dataclass(frozen=True, slots=True)
class AuditException:
    """A flagged data or model problem. Exceptions are surfaced, never hidden."""

    code: str
    severity: Severity
    message: str
    source_ref: SourceRef | None = None

    def __post_init__(self) -> None:
        _require_text(self.code, field="AuditException.code")
        _require_text(self.message, field="AuditException.message")
        if not isinstance(self.severity, Severity):
            raise TypeError(
                f"AuditException.severity must be a Severity (got {type(self.severity).__name__})."
            )
        if self.source_ref is not None and not isinstance(self.source_ref, SourceRef):
            raise TypeError("AuditException.source_ref must be a SourceRef or None.")


@dataclass(frozen=True, slots=True)
class Figure:
    """A financial figure with its value, computation trace, sources, and exceptions.

    ``value=None`` means the data is missing or could not be computed; it is
    never equal to zero. A genuinely reported zero is ``Money(0)``.
    """

    value: Money | None
    trace: ComputationTrace | None = None
    source_refs: tuple[SourceRef, ...] = ()
    exceptions: tuple[AuditException, ...] = ()
    input_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.value is not None and not isinstance(self.value, Money):
            raise TypeError(
                f"Figure.value must be Money or None (got {type(self.value).__name__})."
            )
        if self.trace is not None and not isinstance(self.trace, ComputationTrace):
            raise TypeError(
                f"Figure.trace must be ComputationTrace or None (got {type(self.trace).__name__})."
            )
        object.__setattr__(
            self, "source_refs", _as_tuple(self.source_refs, SourceRef, field="source_refs")
        )
        object.__setattr__(
            self, "exceptions", _as_tuple(self.exceptions, AuditException, field="exceptions")
        )
        object.__setattr__(self, "input_refs", _as_tuple(self.input_refs, str, field="input_refs"))

    @property
    def has_value(self) -> bool:
        return self.value is not None

    @property
    def is_clean(self) -> bool:
        """No exceptions, and any present value carries a computation trace."""
        if self.exceptions:
            return False
        return not (self.value is not None and self.trace is None)

    @property
    def primary_source(self) -> SourceRef | None:
        return self.source_refs[0] if self.source_refs else None

    @property
    def display_value(self) -> str:
        """Empty string for a missing value; otherwise the formatted Money."""
        return "" if self.value is None else str(self.value)


def figure_from_input(
    value: Money | None, source_ref: SourceRef, *, label: str | None = None
) -> Figure:
    """Wrap a directly observed value (an input cell) as a traced :class:`Figure`.

    ``None`` means the source data is missing: the figure stays ``None`` and
    carries a ``MISSING_VALUE`` audit exception pointing at ``source_ref``.
    """
    if value is not None and not isinstance(value, Money):
        raise TypeError(f"figure_from_input expects Money or None (got {type(value).__name__}).")
    if not isinstance(source_ref, SourceRef):
        raise TypeError("figure_from_input requires a SourceRef.")
    if value is None:
        exc = AuditException(
            code="MISSING_VALUE",
            severity=EXCEPTION_CODES["MISSING_VALUE"],
            message=(
                f"Missing value at {source_ref.location}; left as None (never coerced to zero)."
            ),
            source_ref=source_ref,
        )
        return Figure(value=None, trace=None, source_refs=(source_ref,), exceptions=(exc,))
    trace = ComputationTrace(
        formula_label=label or f"Input value from {source_ref.location}",
        input_refs=(source_ref.location,),
        input_values=(value,),
    )
    return Figure(value=value, trace=trace, source_refs=(source_ref,))


def _missing_figure(source_ref: SourceRef, *, code: str, message: str) -> Figure:
    exc = AuditException(
        code=code,
        severity=EXCEPTION_CODES.get(code, Severity.ERROR),
        message=message,
        source_ref=source_ref,
    )
    return Figure(value=None, trace=None, source_refs=(source_ref,), exceptions=(exc,))


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Account:
    """A chart-of-accounts entry."""

    code: str
    name: str
    normal_balance: NormalBalance

    def __post_init__(self) -> None:
        _require_text(self.code, field="Account.code")
        _require_text(self.name, field="Account.name")
        if not isinstance(self.normal_balance, NormalBalance):
            raise TypeError(
                "Account.normal_balance must be a NormalBalance "
                f"(got {type(self.normal_balance).__name__})."
            )


@dataclass(frozen=True, slots=True)
class LedgerRow:
    """One account's debit and credit for one period, as reported in a trial balance."""

    account_code: str
    account_name: str
    period: str
    debit: Figure
    credit: Figure
    source_ref: SourceRef
    account_group: str = ""

    def __post_init__(self) -> None:
        _require_text(self.account_code, field="LedgerRow.account_code")
        _require_text(self.account_name, field="LedgerRow.account_name")
        _require_text(self.period, field="LedgerRow.period")
        if not isinstance(self.debit, Figure) or not isinstance(self.credit, Figure):
            raise TypeError("LedgerRow.debit and LedgerRow.credit must be Figures.")
        if not isinstance(self.source_ref, SourceRef):
            raise TypeError("LedgerRow.source_ref must be a SourceRef.")
        if not isinstance(self.account_group, str):
            raise TypeError("LedgerRow.account_group must be a str.")

    @property
    def exceptions(self) -> tuple[AuditException, ...]:
        return self.debit.exceptions + self.credit.exceptions

    @property
    def is_complete(self) -> bool:
        """Both debit and credit have a reported value (missing stays ``None``)."""
        return self.debit.value is not None and self.credit.value is not None

    @property
    def is_balanced(self) -> bool:
        """A single row balances only if both sides were reported and are equal."""
        return self.is_complete and self.debit.value == self.credit.value


def _parse_amount_cell(
    text: str | None, *, currency: Currency, scale: Scale
) -> tuple[Money | None, str | None, str | None]:
    """Parse a raw cell string. Returns ``(value, exception_code, exception_message)``."""
    if text is None or not text.strip():
        return None, "MISSING_VALUE", "Cell is blank; value left as None (never coerced to zero)."
    cleaned = text.strip().replace(",", "")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        return None, "INVALID_VALUE", f"Cell text {text!r} is not a valid decimal number."
    if not amount.is_finite():
        return None, "INVALID_VALUE", f"Cell text {text!r} is not a finite number."
    return Money(amount, currency, scale), None, None


def ledger_row_from_text(
    *,
    account_code: str,
    account_name: str,
    period: str,
    debit_text: str | None,
    credit_text: str | None,
    source_ref: SourceRef,
    currency: Currency = Currency.INR,
    scale: Scale = Scale.UNITS,
    account_group: str = "",
) -> LedgerRow:
    """Build a :class:`LedgerRow` from raw cell text without any lossy coercion.

    Blank cells become ``None`` with a ``MISSING_VALUE`` exception; unparseable
    cells become ``None`` with an ``INVALID_VALUE`` exception. Parsing uses
    ``Decimal`` directly from text — no ``float`` ever touches the amount.
    """
    if not isinstance(source_ref, SourceRef):
        raise TypeError("ledger_row_from_text requires a SourceRef.")

    def to_figure(text: str | None, side: str) -> Figure:
        value, code, message = _parse_amount_cell(text, currency=currency, scale=scale)
        if code is not None:
            return _missing_figure(source_ref, code=code, message=f"{side}: {message}")
        return figure_from_input(value, source_ref, label=f"{side} from {source_ref.location}")

    return LedgerRow(
        account_code=account_code,
        account_name=account_name,
        period=period,
        debit=to_figure(debit_text, "Debit"),
        credit=to_figure(credit_text, "Credit"),
        source_ref=source_ref,
        account_group=account_group,
    )


# ---------------------------------------------------------------------------
# Statements and checks
# ---------------------------------------------------------------------------


_CHECK_STATUSES = frozenset({"PASS", "FAIL", "NOT_RUN", "BLOCKED", "NOT_APPLICABLE"})


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of a model sanity check (e.g. balance-sheet tally, cash tie-out).

    ``passed=True`` requires a zero (or omitted) difference; ``passed=False``
    with status ``"FAIL"`` requires a reported non-zero difference. Non-executed
    statuses (``"NOT_RUN"``, ``"BLOCKED"``, ``"NOT_APPLICABLE"``) allow
    ``passed=False`` with ``difference=None``.
    """

    code: str
    passed: bool
    message: str
    difference: Money | None = None
    source_refs: tuple[SourceRef, ...] = ()
    status: str = ""

    def __post_init__(self) -> None:
        _require_text(self.code, field="CheckResult.code")
        _require_text(self.message, field="CheckResult.message")
        if not isinstance(self.passed, bool):
            raise TypeError("CheckResult.passed must be a bool.")
        if self.difference is not None and not isinstance(self.difference, Money):
            raise TypeError("CheckResult.difference must be Money or None.")
        object.__setattr__(
            self, "source_refs", _as_tuple(self.source_refs, SourceRef, field="source_refs")
        )
        resolved_status = self.status.strip().upper() if self.status else (
            "PASS" if self.passed else "FAIL"
        )
        if resolved_status not in _CHECK_STATUSES:
            raise ValueError(
                f"Check {self.code}: invalid status {self.status!r}; "
                f"expected one of {sorted(_CHECK_STATUSES)}."
            )
        object.__setattr__(self, "status", resolved_status)
        if resolved_status == "PASS":
            if not self.passed:
                raise ValueError(f"Check {self.code}: status='PASS' requires passed=True.")
            if self.difference is not None and self.difference.amount != 0:
                raise ValueError(
                    f"Check {self.code}: passed=True requires a zero difference "
                    f"(got {self.difference})."
                )
        elif resolved_status == "FAIL":
            if self.passed:
                raise ValueError(f"Check {self.code}: status='FAIL' requires passed=False.")
            if self.difference is None or self.difference.amount == 0:
                raise ValueError(
                    f"Check {self.code}: passed=False requires a non-zero difference."
                )
        elif self.passed:
            raise ValueError(
                f"Check {self.code}: status={resolved_status!r} requires passed=False."
            )


@dataclass(frozen=True, slots=True)
class StatementLine:
    """One line of a financial statement."""

    code: str
    label: str
    figure: Figure
    is_subtotal: bool = False
    input_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.code, field="StatementLine.code")
        _require_text(self.label, field="StatementLine.label")
        if not isinstance(self.figure, Figure):
            raise TypeError("StatementLine.figure must be a Figure.")
        if not isinstance(self.is_subtotal, bool):
            raise TypeError("StatementLine.is_subtotal must be a bool.")
        object.__setattr__(
            self, "input_codes", _as_tuple(self.input_codes, str, field="input_codes")
        )


@dataclass(frozen=True, slots=True)
class Statement:
    """A complete statement: ordered lines, sanity checks, framework and scale."""

    statement_type: StatementType
    framework: AccountingFramework
    period: str
    currency: Currency
    scale: Scale
    lines: tuple[StatementLine, ...]
    checks: tuple[CheckResult, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.statement_type, StatementType):
            raise TypeError("Statement.statement_type must be a StatementType.")
        if not isinstance(self.framework, AccountingFramework):
            raise TypeError("Statement.framework must be an AccountingFramework.")
        if not isinstance(self.currency, Currency):
            raise TypeError("Statement.currency must be a Currency.")
        if not isinstance(self.scale, Scale):
            raise TypeError("Statement.scale must be a Scale.")
        _require_text(self.period, field="Statement.period")
        lines = _as_tuple(self.lines, StatementLine, field="lines")
        checks = _as_tuple(self.checks, CheckResult, field="checks")
        seen: set[str] = set()
        for line in lines:
            if line.code in seen:
                raise ValueError(f"Duplicate statement line code: {line.code!r}.")
            seen.add(line.code)
        object.__setattr__(self, "lines", lines)
        object.__setattr__(self, "checks", checks)

    def __getitem__(self, code: str) -> StatementLine:
        for line in self.lines:
            if line.code == code:
                return line
        raise KeyError(code)

    def by_code(self, code: str) -> StatementLine:
        """Same as ``statement[code]``, as an explicit method."""
        return self[code]

    @property
    def exceptions(self) -> tuple[AuditException, ...]:
        return tuple(exc for line in self.lines for exc in line.figure.exceptions)

    @property
    def has_exceptions(self) -> bool:
        return bool(self.exceptions)

    @property
    def has_failures(self) -> bool:
        return any(not check.passed for check in self.checks)


# ---------------------------------------------------------------------------
# Aggregation helper
# ---------------------------------------------------------------------------


def sum_figures(figures: Sequence[Figure], *, label: str, inputs: tuple[str, ...] = ()) -> Figure:
    """Sum figures exactly, propagating provenance and never treating ``None`` as zero.

    - Any missing input value ⇒ the result is ``None`` and the upstream
      exceptions are carried forward.
    - No inputs at all ⇒ ``None`` with a ``MISSING_VALUE`` exception.
    - Currency mismatch ⇒ ``None`` with a ``CURRENCY_MISMATCH`` exception.
    """
    _require_text(label, field="sum_figures.label")
    collected = tuple(figures)
    if not collected:
        exc = AuditException(
            code="MISSING_VALUE",
            severity=EXCEPTION_CODES["MISSING_VALUE"],
            message=f"No input figures to compute {label!r}.",
        )
        return Figure(value=None, exceptions=(exc,), input_refs=inputs)

    source_refs: list[SourceRef] = []
    exceptions: list[AuditException] = []
    values: list[Money] = []
    has_missing = False
    for figure in collected:
        if not isinstance(figure, Figure):
            raise TypeError(f"sum_figures expects Figure items (got {type(figure).__name__}).")
        exceptions.extend(figure.exceptions)
        source_refs.extend(r for r in figure.source_refs if r not in source_refs)
        if figure.value is None:
            has_missing = True
        else:
            values.append(figure.value)

    if has_missing:
        propagated = tuple(exceptions) or (
            AuditException(
                code="MISSING_VALUE",
                severity=EXCEPTION_CODES["MISSING_VALUE"],
                message=f"Cannot compute {label!r}: an input value is missing.",
            ),
        )
        return Figure(
            value=None, source_refs=tuple(source_refs), exceptions=propagated, input_refs=inputs
        )

    try:
        total = sum_money(values, currency=values[0].currency, scale=values[0].scale)
    except CurrencyMismatchError as exc:
        return Figure(
            value=None,
            source_refs=tuple(source_refs),
            exceptions=(
                AuditException(
                    code="CURRENCY_MISMATCH",
                    severity=EXCEPTION_CODES["CURRENCY_MISMATCH"],
                    message=f"Cannot compute {label!r}: {exc}",
                ),
            ),
            input_refs=inputs,
        )

    input_values = tuple(values)
    trace = ComputationTrace(
        formula_label=label,
        input_refs=inputs if inputs else tuple(r.location for r in source_refs),
        input_values=input_values,
    )
    return Figure(
        value=total,
        trace=trace,
        source_refs=tuple(source_refs),
        exceptions=tuple(exceptions),
        input_refs=inputs,
    )
