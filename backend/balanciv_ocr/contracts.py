"""Canonical ``S-OCR`` contracts (``V2.2``, ``V2.8`` flags, ``V1.4`` states & Protocol)."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from balanciv.kernel.schemas import TableBlock

OcrJobState = Literal[
    "QUEUED",
    "RUNNING",
    "PAUSED_LOW_MEMORY",
    "PAUSED_BY_USER",
    "PARTIAL_NEEDS_HUMAN",
    "COMPLETE",
    "FAILED_SAFE",
]

OcrPageState = Literal[
    "PAGE_PENDING",
    "PAGE_TRIAGED",
    "PAGE_PREPARED",
    "PAGE_RECOGNIZED",
    "PAGE_RESOLVED_WITH_FLAGS",
    "PAGE_RESOLVED",
    "PAGE_DEFERRED",
    "PAGE_FAILED_RETRY_LITE",
    "PAGE_NEEDS_HUMAN",
]

OcrFlagCode = Literal[
    "LOW_CONF",
    "ENGINE_CONFLICT",
    "MISSING",
    "AMBIGUOUS_FIX",
    "UNSATISFIABLE",
    "FORMAT_AMBIGUOUS",
    "SUBTOTAL_MISMATCH",
    "STRUCTURE_FAILED",
    "SCALE_UNCLEAR",
    "COLUMN_ROLE_AMBIGUOUS",
    "QUALITY_TOO_LOW",
    "BUDGET_EXCEEDED",
    "NO_TABLE_FOUND",
    "UNREADABLE",
    "UNRESOLVED_AT_APPROVAL",
]

OCR_FLAG_CODES: tuple[OcrFlagCode, ...] = (
    "LOW_CONF",
    "ENGINE_CONFLICT",
    "MISSING",
    "AMBIGUOUS_FIX",
    "UNSATISFIABLE",
    "FORMAT_AMBIGUOUS",
    "SUBTOTAL_MISMATCH",
    "STRUCTURE_FAILED",
    "SCALE_UNCLEAR",
    "COLUMN_ROLE_AMBIGUOUS",
    "QUALITY_TOO_LOW",
    "BUDGET_EXCEEDED",
    "NO_TABLE_FOUND",
    "UNREADABLE",
    "UNRESOLVED_AT_APPROVAL",
)

VerificationLevel = Literal["V0", "V1", "V2", "V3", "M"]


class ConsentRecord(BaseModel):
    """Explicit consent attestation before processing sensitive/external documents."""

    model_config = ConfigDict(frozen=True)

    actor: str
    mode: Literal["LOCAL_ONLY", "EXTERNAL_APPROVED"] = "LOCAL_ONLY"
    recorded_at: str
    note: str = ""


class OcrRequest(BaseModel):
    """Submission request for an ``S-OCR`` job."""

    model_config = ConfigDict(frozen=True)

    document_id: str
    filename: str
    blob_sha256: str
    page_numbers: tuple[int, ...] = ()
    priority: Literal["interactive", "background"] = "interactive"
    dpi: int = Field(default=200, ge=72, le=400)
    materiality_minor: int = Field(default=100_000_00, ge=0)  # Default Rs 1,00,000 in paise
    suppress_watermarks: bool = False
    consent: ConsentRecord | None = None


class OcrCellCandidate(BaseModel):
    """Ranked recognition candidate for one OCR cell."""

    model_config = ConfigDict(frozen=True)

    engine: str
    text: str
    confidence: float = Field(ge=0.0, le=1.0)


class OcrCell(BaseModel):
    """Persisted OCR cell with provenance bbox, candidates, and verification level."""

    model_config = ConfigDict(frozen=True)

    table_id: str
    cell_id: str
    row: int = Field(ge=1)
    col: int = Field(ge=1)
    bbox: tuple[int, int, int, int] | None = None
    text_top1: str | None = None
    conf_top1: float | None = None
    candidates: tuple[OcrCellCandidate, ...] = ()
    verification_level: VerificationLevel = "V0"
    final_text: str | None = None
    final_source: str | None = None


class OcrTextLine(BaseModel):
    """Non-table text line packaged alongside extracted OCR tables."""

    model_config = ConfigDict(frozen=True)

    line_id: str
    page_no: int = Field(ge=1)
    text: str
    bbox: tuple[int, int, int, int] | None = None


class OcrFlag(BaseModel):
    """Open or resolved ``V2.8`` OCR review flag."""

    model_config = ConfigDict(frozen=True)

    id: str
    job_id: str
    scope: Literal["JOB", "PAGE", "TABLE", "CELL", "CONSTRAINT"]
    target_id: str
    code: OcrFlagCode
    severity: Literal["ERROR", "WARNING", "INFO"]
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    state: Literal["OPEN", "RESOLVED", "WAIVED"] = "OPEN"
    resolved_by: str | None = None
    resolution: dict[str, Any] | None = None


class OcrJobStatus(BaseModel):
    """Live status snapshot for an ``S-OCR`` job."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    document_id: str
    state: OcrJobState
    profile: str
    priority: str
    pages: dict[int, OcrPageState] = Field(default_factory=dict)
    open_flag_count: int = 0
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    warning: str | None = None


class OcrReport(BaseModel):
    """Summary counts by verification level and telemetry (no raw financial text)."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    total_pages: int = 0
    resolved_pages: int = 0
    needs_human_pages: int = 0
    v0_count: int = 0
    v1_count: int = 0
    v2_count: int = 0
    v3_count: int = 0
    m_count: int = 0
    open_flags: int = 0
    cache_hits: int = 0


class OcrResult(BaseModel):
    """Deterministic packaged output emitted by ``O9``."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    job_id: str
    document_id: str
    state: OcrJobState
    tables: tuple[TableBlock, ...] = ()
    text_lines: tuple[OcrTextLine, ...] = ()
    flags: tuple[OcrFlag, ...] = ()
    report: OcrReport


@runtime_checkable
class OcrClient(Protocol):
    """Canonical ``S-OCR`` service boundary protocol (``V2.2``)."""

    def submit(self, request: OcrRequest, data: bytes) -> OcrJobStatus: ...
    def status(self, job_id: str) -> OcrJobStatus: ...
    def result(self, job_id: str) -> OcrResult: ...
    def resolve(
        self,
        job_id: str,
        constraints: list[dict[str, Any]],
        *,
        round_num: int = 1,
    ) -> OcrResult: ...
    def apply_manual(
        self,
        flag_id: str,
        value_text: str,
        *,
        user: str,
        materiality_minor: int = 100_000_00,
    ) -> dict[str, Any]: ...
    def cancel(self, job_id: str) -> OcrJobStatus: ...
