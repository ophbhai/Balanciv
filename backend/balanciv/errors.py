"""Structured error taxonomy (``ERR-001``..``ERR-014``) for Balanciv."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    code: str
    message: str
    retryable: bool
    preserved: bool
    next_actions: tuple[str, ...]
    http_status: int = 422


ERROR_CATALOG: dict[str, ErrorSpec] = {
    "ERR-001": ErrorSpec(
        code="ERR-001",
        message="The uploaded file is empty or unreadable.",
        retryable=False,
        preserved=False,
        next_actions=("Re-export the source document and upload again.",),
        http_status=422,
    ),
    "ERR-002": ErrorSpec(
        code="ERR-002",
        message="Unsupported file format.",
        retryable=False,
        preserved=False,
        next_actions=(
            "Convert the file to CSV, TSV, XLSX, XLS, Tally XML, XBRL, or PDF.",
        ),
        http_status=400,
    ),
    "ERR-003": ErrorSpec(
        code="ERR-003",
        message="The file is password-protected or encrypted. Passwords are never stored.",
        retryable=False,
        preserved=True,
        next_actions=(
            "Remove password protection in Excel or your PDF viewer and re-upload.",
        ),
        http_status=422,
    ),
    "ERR-004": ErrorSpec(
        code="ERR-004",
        message="File quarantined by the trust boundary safety scanner.",
        retryable=False,
        preserved=True,
        next_actions=(
            "Inspect the security findings and upload a sanitized copy.",
            "Original file bytes remain preserved immutably in quarantine.",
        ),
        http_status=422,
    ),
    "ERR-005": ErrorSpec(
        code="ERR-005",
        message="File exceeds the maximum permitted upload size.",
        retryable=False,
        preserved=False,
        next_actions=("Split the workbook/PDF into smaller parts and upload again.",),
        http_status=413,
    ),
    "ERR-006": ErrorSpec(
        code="ERR-006",
        message="Critical numeric parse error detected on one or more amount cells.",
        retryable=False,
        preserved=True,
        next_actions=("Fix malformed debit/credit values in the source file and re-upload.",),
        http_status=422,
    ),
    "ERR-007": ErrorSpec(
        code="ERR-007",
        message="Ingestion failed: zero non-zero numeric financial rows were extracted.",
        retryable=False,
        preserved=True,
        next_actions=("Verify table headers and numeric columns in the source file.",),
        http_status=422,
    ),
    "ERR-008": ErrorSpec(
        code="ERR-008",
        message="Duplicate file detected with identical SHA-256 content hash.",
        retryable=False,
        preserved=True,
        next_actions=("Open the existing preserved record instead of re-ingesting.",),
        http_status=409,
    ),
    "ERR-009": ErrorSpec(
        code="ERR-009",
        message="OCR extraction failed or returned no financial tables.",
        retryable=True,
        preserved=True,
        next_actions=("Upload a higher-DPI scan or a digital CSV/XLSX/PDF export.",),
        http_status=422,
    ),
    "ERR-010": ErrorSpec(
        code="ERR-010",
        message="Illegal document or workspace state transition requested.",
        retryable=False,
        preserved=True,
        next_actions=("Follow the valid lifecycle transition sequence.",),
        http_status=409,
    ),
    "ERR-011": ErrorSpec(
        code="ERR-011",
        message="Audit log hash chain integrity check failed.",
        retryable=False,
        preserved=True,
        next_actions=("Halt writes and inspect the first tampered audit_event seq.",),
        http_status=500,
    ),
    "ERR-012": ErrorSpec(
        code="ERR-012",
        message="One or more ledger accounts are unmapped or require manual review.",
        retryable=False,
        preserved=True,
        next_actions=("Review and classify flagged accounts in Ledger Mapping.",),
        http_status=422,
    ),
    "ERR-013": ErrorSpec(
        code="ERR-013",
        message="Export is blocked by the ingestion or quarantine gate.",
        retryable=False,
        preserved=True,
        next_actions=("Resolve ingestion/quarantine issues before exporting.",),
        http_status=422,
    ),
    "ERR-014": ErrorSpec(
        code="ERR-014",
        message="An unexpected internal error occurred. No sensitive details were exposed.",
        retryable=True,
        preserved=True,
        next_actions=("Retry the request or contact support with the request timestamp.",),
        http_status=500,
    ),
}


def error_payload(
    code: str,
    *,
    message: str | None = None,
    preserved: bool | None = None,
    next_actions: list[str] | tuple[str, ...] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical structured error object conforming to ``ERR-001..ERR-014``."""
    spec = ERROR_CATALOG.get(code, ERROR_CATALOG["ERR-014"])
    payload: dict[str, Any] = {
        "code": spec.code,
        "message": message or spec.message,
        "retryable": spec.retryable,
        "preserved": spec.preserved if preserved is None else preserved,
        "next_actions": list(spec.next_actions if next_actions is None else next_actions),
    }
    if extra:
        payload.update(extra)
    return payload


class BalancivError(Exception):
    """Structured domain exception carrying an ``ERR-001..ERR-014`` catalog code."""

    def __init__(
        self,
        code: str,
        *,
        message: str | None = None,
        preserved: bool | None = None,
        next_actions: list[str] | tuple[str, ...] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        spec = ERROR_CATALOG.get(code, ERROR_CATALOG["ERR-014"])
        self.code = spec.code
        self.http_status = spec.http_status
        self.payload = error_payload(
            spec.code,
            message=message,
            preserved=preserved,
            next_actions=next_actions,
            extra=extra,
        )
        super().__init__(str(self.payload["message"]))
