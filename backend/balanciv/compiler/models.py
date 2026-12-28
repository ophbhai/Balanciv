"""Data contracts and protocols for Block ``B4`` Semantic Compiler."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

ValueKind = Literal[
    "MONEY",
    "PER_SHARE",
    "COUNT",
    "RATIO",
    "PERCENT",
    "MONEY_MEMO",
    "TEXT",
    "UNKNOWN",
]
VerificationLevel = Literal["V0", "V1", "V2", "V3", "V4"]
ColumnRole = Literal[
    "particulars",
    "note_ref",
    "account_code",
    "account_group",
    "amount_current",
    "amount_previous",
    "amount_period_n",
    "debit",
    "credit",
    "opening_debit",
    "opening_credit",
    "closing_debit",
    "closing_credit",
    "unknown",
]
RowType = Literal[
    "BLANK",
    "TITLE",
    "HEADER",
    "NOTE_HEADER",
    "SECTION",
    "GRAND_TOTAL",
    "SUBTOTAL",
    "MEMO",
    "RATIO",
    "CHECK_ROW",
    "LEDGER",
    "NOISE",
    "UNVERIFIED",
]
DocMode = Literal["TRIAL_BALANCE", "PUBLISHED_STATEMENT"]
DashPolicy = Literal["AUTO", "ALWAYS", "OFF"]
FlagSeverity = Literal["ERROR", "WARNING", "INFO"]

AMOUNT_ROLES: frozenset[ColumnRole] = frozenset(
    {
        "amount_current",
        "amount_previous",
        "amount_period_n",
        "debit",
        "credit",
        "opening_debit",
        "opening_credit",
        "closing_debit",
        "closing_credit",
    }
)
DEBIT_ROLES: frozenset[ColumnRole] = frozenset({"debit", "opening_debit", "closing_debit"})
CREDIT_ROLES: frozenset[ColumnRole] = frozenset({"credit", "opening_credit", "closing_credit"})


@runtime_checkable
class CellLike(Protocol):
    """Structural view of a ``B3`` ``NormalizedCell``."""

    @property
    def row(self) -> int: ...
    @property
    def col(self) -> int: ...
    @property
    def raw_text(self) -> str: ...
    @property
    def normalized_text(self) -> str: ...
    @property
    def source_rows(self) -> tuple[int, ...]: ...
    @property
    def is_header(self) -> bool: ...
    @property
    def bold(self) -> bool: ...
    @property
    def indent(self) -> int: ...
    @property
    def metadata(self) -> tuple[tuple[str, str], ...]: ...


@runtime_checkable
class GridLike(Protocol):
    """Structural view of a ``B3`` ``NormalizedGrid``."""

    @property
    def table_id(self) -> str: ...
    @property
    def blob_sha256(self) -> str: ...
    @property
    def sheet_or_page(self) -> str: ...
    @property
    def page(self) -> int | None: ...
    @property
    def title(self) -> str | None: ...
    @property
    def scale_hint(self) -> str | None: ...
    @property
    def header_rows(self) -> tuple[int, ...]: ...
    @property
    def composite_headers(self) -> tuple[str, ...]: ...
    @property
    def normalized_headers(self) -> tuple[str, ...]: ...
    @property
    def cells(self) -> tuple[CellLike, ...]: ...
    @property
    def metadata(self) -> tuple[tuple[str, str], ...]: ...


@runtime_checkable
class TextLineLike(Protocol):
    """Structural view of a ``B2`` non-table ``TextLine``."""

    @property
    def text(self) -> str: ...
    @property
    def page(self) -> int | None: ...
    @property
    def sheet(self) -> str | None: ...


@runtime_checkable
class OcrResolveClient(Protocol):
    """Data-only OCR resolve protocol injected into ``B4`` (never executes OCR models)."""

    def resolve(
        self,
        *,
        table_id: str,
        unresolved_cells: list[dict[str, Any]],
        round_num: int,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class CompilerFlag:
    code: str
    severity: FlagSeverity
    message: str
    sheet_or_page: str = ""
    row: int | None = None
    col: int | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "sheet_or_page": self.sheet_or_page,
            "row": self.row,
            "col": self.col,
            "details": self.details,
        }


@dataclass(frozen=True, slots=True)
class PeriodKey:
    period_start: date | None
    period_end: date | None
    duration_months: int | None
    is_interim: bool
    canonical_label: str
    needs_confirmation: bool
    raw_label: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "period_start": self.period_start.isoformat() if self.period_start else None,
            "period_end": self.period_end.isoformat() if self.period_end else None,
            "duration_months": self.duration_months,
            "is_interim": self.is_interim,
            "canonical_label": self.canonical_label,
            "needs_confirmation": self.needs_confirmation,
            "raw_label": self.raw_label,
        }


@dataclass(frozen=True, slots=True)
class ColumnAssignment:
    col: int
    role: ColumnRole
    header: str
    score: Decimal
    period_key: PeriodKey | None = None
    ambiguous: bool = False
    candidates: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "col": self.col,
            "role": self.role,
            "header": self.header,
            "score": str(self.score),
            "period_key": self.period_key.to_dict() if self.period_key else None,
            "ambiguous": self.ambiguous,
            "candidates": list(self.candidates),
        }


@dataclass(frozen=True, slots=True)
class ScaleDecision:
    level: int  # 1..6 (0 when XBRL R01 full-amount or unknown)
    source: str
    label: str
    scale_pow10: int
    decimals: int = 2
    exact: bool = False
    conflict: bool = False
    xbrl_decimals: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "source": self.source,
            "label": self.label,
            "scale_pow10": self.scale_pow10,
            "decimals": self.decimals,
            "exact": self.exact,
            "conflict": self.conflict,
            "xbrl_decimals": self.xbrl_decimals,
        }


@dataclass(frozen=True, slots=True)
class TypedCell:
    cell_id: str
    col: int
    role: ColumnRole
    raw_text: str
    value_kind: ValueKind
    parsed_decimal: Decimal | None = None
    amount_minor: int | None = None
    quantum_minor: int = 0
    had_subpaise: bool = False
    null_reason: str | None = None
    resolved_as: str | None = None
    policy_id: str | None = None
    policy_version: str | None = None
    scale_pow10: int = 0
    scale_level: int = 0
    scale_source: str = ""
    scale_unclear: bool = False
    verification_level: VerificationLevel = "V1"
    level_basis: str = "PARSED"
    side: str = "NONE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_id": self.cell_id,
            "col": self.col,
            "role": self.role,
            "raw_text": self.raw_text,
            "value_kind": self.value_kind,
            "parsed_decimal": str(self.parsed_decimal) if self.parsed_decimal is not None else None,
            "amount_minor": self.amount_minor,
            "quantum_minor": self.quantum_minor,
            "had_subpaise": self.had_subpaise,
            "null_reason": self.null_reason,
            "resolved_as": self.resolved_as,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "scale_pow10": self.scale_pow10,
            "scale_level": self.scale_level,
            "scale_source": self.scale_source,
            "scale_unclear": self.scale_unclear,
            "verification_level": self.verification_level,
            "level_basis": self.level_basis,
            "side": self.side,
        }


@dataclass(frozen=True, slots=True)
class TypedRow:
    row_id: str
    sheet_or_page: str
    row_num: int
    source_rows: tuple[int, ...]
    label: str
    row_type: RowType
    value_kind: ValueKind
    account_code: str | None = None
    account_group: str | None = None
    note_ref: str | None = None
    section: str | None = None
    cells: tuple[TypedCell, ...] = ()
    subtotal_verified: bool | None = None
    is_aggregatable: bool = False
    block_rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "sheet_or_page": self.sheet_or_page,
            "row_num": self.row_num,
            "source_rows": list(self.source_rows),
            "label": self.label,
            "row_type": self.row_type,
            "value_kind": self.value_kind,
            "account_code": self.account_code,
            "account_group": self.account_group,
            "note_ref": self.note_ref,
            "section": self.section,
            "cells": [c.to_dict() for c in self.cells],
            "subtotal_verified": self.subtotal_verified,
            "is_aggregatable": self.is_aggregatable,
            "block_rows": list(self.block_rows),
        }


@dataclass(frozen=True, slots=True)
class MemoFact:
    fact_id: str
    sheet_or_page: str
    row_num: int
    label: str
    value_kind: ValueKind
    raw_text: str
    period_label: str = ""
    unit_hint: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "sheet_or_page": self.sheet_or_page,
            "row_num": self.row_num,
            "label": self.label,
            "value_kind": self.value_kind,
            "raw_text": self.raw_text,
            "period_label": self.period_label,
            "unit_hint": self.unit_hint,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class CompiledConstraint:
    constraint_id: str
    kind: Literal["SUM", "COLSUM", "TIE", "CONTINUITY"]
    label: str
    terms: tuple[tuple[str, int], ...]
    expected_minor: int = 0
    tolerance_minor: int = 0
    hypothesis: bool = False
    deferred: bool = False
    deferred_reason: str | None = None
    satisfies: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "constraint_id": self.constraint_id,
            "kind": self.kind,
            "label": self.label,
            "terms": [[k, c] for k, c in self.terms],
            "expected_minor": self.expected_minor,
            "tolerance_minor": self.tolerance_minor,
            "hypothesis": self.hypothesis,
            "deferred": self.deferred,
            "deferred_reason": self.deferred_reason,
            "satisfies": self.satisfies,
        }


@dataclass(frozen=True, slots=True)
class NullPolicySummary:
    policy_id: str
    policy_version: str
    mode: str
    applied_count: int
    zero_balance_rows: int
    missing_count: int
    ambiguous_count: int
    convention_stat: Decimal
    sample_rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "mode": self.mode,
            "applied_count": self.applied_count,
            "zero_balance_rows": self.zero_balance_rows,
            "missing_count": self.missing_count,
            "ambiguous_count": self.ambiguous_count,
            "convention_stat": str(self.convention_stat),
            "sample_rows": list(self.sample_rows),
        }


@dataclass(frozen=True, slots=True)
class TallyCalibrationResult:
    convention: Literal["STANDARD_POSITIVE_DEBIT", "TALLY_NEGATIVE_DEBIT", "AMBIGUOUS"]
    confidence: Decimal
    verified: bool
    anchor_a_score: int
    anchor_b_score: int
    deemed_positive_agreement: int
    evidence: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "convention": self.convention,
            "confidence": str(self.confidence),
            "verified": self.verified,
            "anchor_a_score": self.anchor_a_score,
            "anchor_b_score": self.anchor_b_score,
            "deemed_positive_agreement": self.deemed_positive_agreement,
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class CompiledTable:
    table_id: str
    sheet_or_page: str
    doc_mode: DocMode
    mode_confidence: Decimal
    scale_decision: ScaleDecision | None
    column_assignments: tuple[ColumnAssignment, ...]
    typed_rows: tuple[TypedRow, ...]
    memo_facts: tuple[MemoFact, ...]
    constraints: tuple[CompiledConstraint, ...]
    flags: tuple[CompilerFlag, ...]
    null_policy_summary: NullPolicySummary | None = None
    tally_calibration: TallyCalibrationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "sheet_or_page": self.sheet_or_page,
            "doc_mode": self.doc_mode,
            "mode_confidence": str(self.mode_confidence),
            "scale_decision": self.scale_decision.to_dict() if self.scale_decision else None,
            "column_assignments": [c.to_dict() for c in self.column_assignments],
            "typed_rows": [r.to_dict() for r in self.typed_rows],
            "memo_facts": [m.to_dict() for m in self.memo_facts],
            "constraints": [k.to_dict() for k in self.constraints],
            "flags": [f.to_dict() for f in self.flags],
            "null_policy_summary": (
                self.null_policy_summary.to_dict() if self.null_policy_summary else None
            ),
            "tally_calibration": (
                self.tally_calibration.to_dict() if self.tally_calibration else None
            ),
        }


@dataclass(frozen=True, slots=True)
class CompiledDocument:
    doc_mode: DocMode
    mode_confidence: Decimal
    tables: tuple[CompiledTable, ...]
    period_columns: tuple[ColumnAssignment, ...]
    typed_rows: tuple[TypedRow, ...]
    memo_facts: tuple[MemoFact, ...]
    constraints: tuple[CompiledConstraint, ...]
    flags: tuple[CompilerFlag, ...]
    null_policy_summary: tuple[NullPolicySummary, ...]
    tally_calibration: TallyCalibrationResult | None
    preflight_required: bool
    resolve_rounds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_mode": self.doc_mode,
            "mode_confidence": str(self.mode_confidence),
            "tables": [t.to_dict() for t in self.tables],
            "period_columns": [p.to_dict() for p in self.period_columns],
            "typed_rows": [r.to_dict() for r in self.typed_rows],
            "memo_facts": [m.to_dict() for m in self.memo_facts],
            "constraints": [k.to_dict() for k in self.constraints],
            "flags": [f.to_dict() for f in self.flags],
            "null_policy_summary": [n.to_dict() for n in self.null_policy_summary],
            "tally_calibration": (
                self.tally_calibration.to_dict() if self.tally_calibration else None
            ),
            "preflight_required": self.preflight_required,
            "resolve_rounds": self.resolve_rounds,
        }
