"""FastAPI orchestration layer for projects, trial balance runs, and exports."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request as StarletteRequest
from starlette.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND

from balanciv.api.serialization import to_json_value
from balanciv.compiler import DashPolicy, SemanticCompiler
from balanciv.db import Database
from balanciv.db.database import ProjectRecord, RunRecord
from balanciv.engine.export import export_xlsx
from balanciv.engine.ingest import (
    SUPPORTED_EXTENSIONS,
    UNSUPPORTED_EXT_MSG,
    MergedSourceFile,
    MergeValidationError,
    ingest_document,
    ingest_merged_files,
)
from balanciv.engine.mapping import (
    ACCOUNT_ALIASES,
    CANONICAL_LINE_ITEMS,
    AccountingFrameworkMaps,
    MappingAllocation,
    format_allocation_pct,
    map_account_to_line,
    map_ledger_rows,
)
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    CheckResult,
    LedgerRow,
    Severity,
    Statement,
)
from balanciv.engine.money import Scale
from balanciv.engine.ratios import RatioResult, compute_ratios
from balanciv.engine.statements import build_statements
from balanciv.errors import error_payload
from balanciv.exports import (
    ExportBundleRequest,
    ExportConfig,
    ExportContext,
    PowerBIOptions,
    build_custom_excel_bytes,
    build_powerbi_zip_bytes,
)
from balanciv.extractors import extract_document
from balanciv.governor import ResourceGovernor
from balanciv.grid import normalize_grids
from balanciv.jobs import JobNotFoundError, JobRunner
from balanciv.kernel.ids import sha256_bytes
from balanciv.rescue import (
    GridRescueService,
    RescueDocumentNotFoundError,
    RescueSaveRequest,
)
from balanciv.trust import BlobStore
from balanciv_ocr import (
    LocalOcrClient,
    OcrHealthSummary,
    OcrRequest,
    check_ocr_health,
    confirm_manual_entry,
    evaluate_constraints_live,
    get_workbench_payload,
    save_manual_table,
)


class ProjectCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    entity_name: str = Field(min_length=1, max_length=200)
    default_framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    entity_name: str | None = Field(default=None, min_length=1, max_length=200)
    default_framework: AccountingFramework | None = None

    @field_validator("name", "entity_name", "default_framework", mode="before")
    @classmethod
    def reject_null_updates(cls, value: object) -> object:
        if value is None:
            raise ValueError("Project fields cannot be set to null.")
        return value

    @model_validator(mode="after")
    def require_update_field(self) -> ProjectUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one project field must be supplied.")
        return self


class FrameworkUpdate(BaseModel):
    framework: AccountingFramework


class MappingAllocationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canonical_key: str | None = None
    canonical_code: str | None = None
    percentage: str | int | Decimal

    @field_validator("percentage", mode="before")
    @classmethod
    def reject_float_or_bool_percentage(cls, value: object) -> object:
        if isinstance(value, (bool, float)):
            raise ValueError("Allocation percentage must be a decimal string or integer.")
        return value

    @model_validator(mode="after")
    def validate_entry(self) -> MappingAllocationInput:
        code = (self.canonical_key or self.canonical_code or "").strip()
        if not code:
            raise ValueError("Each allocation requires canonical_key or canonical_code.")
        try:
            dec = self.percentage if isinstance(self.percentage, Decimal) else Decimal(
                str(self.percentage).strip()
            )
        except InvalidOperation as exc:
            raise ValueError(f"Invalid allocation percentage: {self.percentage!r}.") from exc
        if not dec.is_finite() or dec < Decimal("0"):
            raise ValueError("Allocation percentage must be a finite non-negative Decimal.")
        self.canonical_key = code
        self.canonical_code = code
        self.percentage = dec
        return self


class MappingOverrideItem(BaseModel):
    source_account_name: str = Field(min_length=1, max_length=300)
    canonical_code: str = Field(min_length=1, max_length=100)


class MappingUpdate(BaseModel):
    overrides: dict[str, str] | list[MappingOverrideItem] | None = None
    mappings: dict[str, str] | list[MappingOverrideItem] | None = None
    allocations: dict[str, list[MappingAllocationInput]] | list[MappingAllocationInput] | None = (
        None
    )
    source_account_name: str | None = None
    canonical_code: str | None = None

    @field_validator("overrides", "mappings")
    @classmethod
    def normalize_override_keys(
        cls, value: dict[str, str] | list[MappingOverrideItem] | None
    ) -> dict[str, str] | list[MappingOverrideItem] | None:
        if value is None:
            return None
        if isinstance(value, dict):
            cleaned = {name.strip(): code.strip() for name, code in value.items()}
            if any(not name or not code for name, code in cleaned.items()):
                raise ValueError("Mapping names and canonical codes must be non-empty.")
            return cleaned
        return value


@dataclass(frozen=True, slots=True)
class PipelineResult:
    ledger_rows: tuple[LedgerRow, ...]
    statements: tuple[Statement, ...]
    checks: tuple[CheckResult, ...]
    ratios: tuple[RatioResult, ...]
    audit_exceptions: tuple[AuditException, ...]
    mappings: tuple[dict[str, Any], ...]
    unmapped_items: tuple[dict[str, Any], ...]
    source_format: str = "CSV"
    document_mode: str = "TRIAL_BALANCE"
    detected_scale: str = "UNITS"
    status: str = "COMPLETED"
    ingestion_error_count: int = 0


def _canonical_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for alias in ACCOUNT_ALIASES:
        if alias.isdigit():
            continue
        canonical, _confidence, _balance = map_account_to_line(alias, None)
        if canonical is not None:
            aliases.setdefault(canonical, alias)
    return aliases


_CANONICAL_ALIASES = _canonical_aliases()
_SUPPORTED_OVERRIDE_CODES = frozenset(_CANONICAL_ALIASES)


def _raise_upload_unprocessable(exc: Exception, *, prefix: str) -> None:
    """Convert upload/merge exceptions to HTTP 422, keeping structured OCR error codes."""
    message = str(exc)
    for code in ("SCANNED_PDF_UNSUPPORTED", "OCR_NO_FINANCIAL_TABLES"):
        if code in message:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail={"code": code, "message": message},
            ) from exc
    raise HTTPException(
        HTTPStatus.UNPROCESSABLE_ENTITY,
        detail=f"{prefix}: {message}",
    ) from exc


def _filename_from_upload(upload_name: str | None) -> str:
    if upload_name is None or not upload_name.strip():
        raise HTTPException(HTTP_400_BAD_REQUEST, detail="An uploaded filename is required.")
    # Browsers may send either Windows or POSIX separators, regardless of server OS.
    filename = upload_name.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
    if filename in {"", ".", ".."}:
        raise HTTPException(HTTP_400_BAD_REQUEST, detail="The uploaded filename is invalid.")
    if Path(filename).suffix.casefold() not in SUPPORTED_EXTENSIONS:
        raise HTTPException(HTTP_400_BAD_REQUEST, detail=UNSUPPORTED_EXT_MSG)
    return filename


def _apply_overrides(
    rows: tuple[LedgerRow, ...], overrides: dict[str, str]
) -> tuple[LedgerRow, ...]:
    rewritten: list[LedgerRow] = []
    for index, row in enumerate(rows):
        canonical = overrides.get(row.account_name)
        if canonical is None:
            rewritten.append(row)
            continue
        alias = _CANONICAL_ALIASES.get(canonical)
        if alias is None:
            raise ValueError(f"Canonical code {canonical!r} cannot map a source account.")
        rewritten.append(
            replace(row, account_code=f"MANUAL-{index}", account_name=alias)
        )
    return tuple(rewritten)


def _allocations_from_db(
    raw: dict[str, list[dict[str, str]]],
) -> dict[str, tuple[MappingAllocation, ...]]:
    converted: dict[str, tuple[MappingAllocation, ...]] = {}
    for source_name, items in raw.items():
        converted[source_name] = tuple(
            MappingAllocation(
                canonical_code=item["canonical_code"],
                percentage=Decimal(item["percentage"]),
            )
            for item in items
        )
    return converted


def _allocations_to_db(
    allocations: dict[str, tuple[MappingAllocation, ...]],
) -> dict[str, list[dict[str, str]]]:
    return {
        source_name: [
            {
                "canonical_code": item.canonical_code,
                "percentage": format_allocation_pct(item.percentage),
            }
            for item in items
        ]
        for source_name, items in allocations.items()
    }


def _safe_download_stem(filename: str) -> str:
    raw = Path(filename).stem if Path(filename).suffix else filename
    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in raw.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-_") or "balanciv-run"


def _pack_merged_archive(files: list[MergedSourceFile]) -> bytes:
    """Persist multiple source files deterministically inside one SQLite BLOB archive."""
    manifest_entries: list[dict[str, str]] = []
    buffer = BytesIO()
    with ZipFile(buffer, mode="w", compression=ZIP_DEFLATED) as archive:
        for index, source in enumerate(files):
            archive_name = f"files/{index:03d}_{source.filename}"
            archive.writestr(archive_name, source.content)
            manifest_entries.append(
                {"filename": source.filename, "archive_name": archive_name}
            )
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"format": "balanciv-merged-v1", "files": manifest_entries},
                ensure_ascii=False,
            ).encode("utf-8"),
        )
    return buffer.getvalue()


def _unpack_merged_archive(raw_bytes: bytes) -> list[MergedSourceFile]:
    """Reconstruct ordered MergedSourceFile entries from a persisted merged run BLOB."""
    with ZipFile(BytesIO(raw_bytes), mode="r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        entries = manifest.get("files", [])
        return [
            MergedSourceFile(
                filename=str(entry["filename"]),
                content=archive.read(str(entry["archive_name"])),
            )
            for entry in entries
        ]


def _merged_source_filenames(record: RunRecord) -> list[str]:
    if record["file_type"] != "merged":
        return [record["source_filename"]]
    try:
        return [entry.filename for entry in _unpack_merged_archive(record["raw_input_bytes"])]
    except (BadZipFile, KeyError, json.JSONDecodeError):
        return [record["source_filename"]]


def _process_run(
    raw_input_bytes: bytes,
    *,
    source_filename: str,
    framework: AccountingFramework,
    overrides: dict[str, str],
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
    source_files: list[MergedSourceFile] | None = None,
) -> PipelineResult:
    """Run ingestion, mapping, statements, checks, and ratios through the engine."""
    if source_files is not None:
        merged = ingest_merged_files(source_files)
        ingested_rows = list(merged.rows)
        ingestion_exceptions = list(merged.exceptions)
        source_format = "MERGED"
        document_mode = merged.document_mode
        detected_scale = merged.scale.value
    else:
        with tempfile.TemporaryDirectory(prefix="balanciv-run-") as temporary_directory:
            input_path = Path(temporary_directory) / source_filename
            input_path.write_bytes(raw_input_bytes)
            ingested = ingest_document(input_path)
            ingested_rows = list(ingested.rows)
            ingestion_exceptions = list(ingested.exceptions)
            source_format = ingested.source_format
            document_mode = ingested.document_mode
            detected_scale = ingested.detected_scale.value

    original_rows = tuple(ingested_rows)
    if not original_rows:
        raise ValueError("The uploaded file did not contain any trial balance rows.")
    effective_allocations: dict[str, tuple[MappingAllocation, ...]] = (
        dict(allocations) if allocations is not None else {}
    )
    for name, code in overrides.items():
        effective_allocations.setdefault(
            name, (MappingAllocation(canonical_code=code, percentage=Decimal("100")),)
        )
    known_names = {row.account_name for row in original_rows}
    unknown_names = sorted(set(effective_allocations) - known_names)
    if unknown_names:
        joined_names = ", ".join(unknown_names)
        raise ValueError(f"Mapping override account names were not found: {joined_names}")
    periods = sorted({row.period for row in original_rows})
    if not periods:
        raise ValueError("The uploaded file did not contain a reporting period.")

    invalid_value_errors: list[AuditException] = []
    for candidate_exc in (
        *ingestion_exceptions,
        *(exc for row in original_rows for exc in row.exceptions),
    ):
        if candidate_exc.code == "INVALID_VALUE" and candidate_exc not in invalid_value_errors:
            invalid_value_errors.append(candidate_exc)
    missing_amount_cols = all(
        row.debit.value is None and row.credit.value is None for row in original_rows
    )
    nonzero_numeric_rows = sum(
        1
        for row in original_rows
        if (row.debit.value is not None and row.debit.value.amount != 0)
        or (row.credit.value is not None and row.credit.value.amount != 0)
    )
    failure_reasons: list[str] = []
    if invalid_value_errors:
        failure_reasons.append(
            f"{len(invalid_value_errors)} unparseable amount token(s) (INVALID_VALUE)"
        )
    if missing_amount_cols:
        failure_reasons.append("missing amount columns (no debit or credit values present)")
    elif nonzero_numeric_rows == 0:
        failure_reasons.append("zero non-zero numeric trial balance rows were parsed")
    ingestion_failed = bool(failure_reasons)
    run_status = "INGESTION_FAILED" if ingestion_failed else "COMPLETED"
    is_single_period = len(periods) == 1

    statements: list[Statement] = []
    checks: list[CheckResult] = []
    seen_ledger_checks: set[str] = set()
    exceptions: list[AuditException] = list(ingestion_exceptions)
    if ingestion_failed:
        exceptions.append(
            AuditException(
                code="INGESTION_FAILED",
                severity=Severity.ERROR,
                message=(
                    "Ingestion failed: "
                    + "; ".join(failure_reasons)
                    + ". Run marked INGESTION_FAILED and exports are blocked."
                ),
            )
        )
    prior_balance_sheet: Statement | None = None
    ratios: list[RatioResult] = []
    for period in periods:
        pnl, balance_sheet, cash_flow, period_checks, period_exceptions = build_statements(
            original_rows,
            framework=framework,
            period=period,
            allocations=effective_allocations,
            document_mode=document_mode,
            ingestion_failed=ingestion_failed,
            is_single_period=is_single_period,
        )
        statements.extend((pnl, balance_sheet, cash_flow))
        for check in period_checks:
            if check.code in {"BS_TALLY", "CF_TIEOUT"}:
                annotated = (
                    replace(check, message=f"[{period}] {check.message}")
                    if len(periods) > 1 and not check.message.startswith(f"[{period}] ")
                    else check
                )
                checks.append(annotated)
            elif check.code not in seen_ledger_checks:
                seen_ledger_checks.add(check.code)
                checks.append(check)
            elif not check.passed and check not in checks:
                checks.append(check)
        for exception in period_exceptions:
            if exception not in exceptions:
                exceptions.append(exception)
        ratios.extend(compute_ratios(pnl, balance_sheet, cash_flow, prior_balance_sheet))
        prior_balance_sheet = balance_sheet

    mapped_rows, mapping_exceptions = map_ledger_rows(
        original_rows, framework=framework, allocations=effective_allocations
    )
    del mapped_rows
    for exception in mapping_exceptions:
        if exception not in exceptions:
            exceptions.append(exception)

    mappings: list[dict[str, Any]] = []
    unmapped_items: list[dict[str, Any]] = []
    for original_row in original_rows:
        explicit = effective_allocations.get(original_row.account_name)
        if explicit is not None:
            active_allocs = [item for item in explicit if item.percentage > Decimal("0")]
            alloc_payload = [
                {
                    "canonical_code": item.canonical_code,
                    "canonical_key": item.canonical_code,
                    "label": AccountingFrameworkMaps.get_label(framework, item.canonical_code),
                    "section": AccountingFrameworkMaps.section_for_code(
                        item.canonical_code, framework
                    ),
                    "percentage": format_allocation_pct(item.percentage),
                }
                for item in active_allocs
            ]
            primary = active_allocs[0].canonical_code if active_allocs else None
            status = "OVERRIDDEN" if active_allocs else "UNMAPPED"
            normal_balance = None
            if primary is not None:
                _c, _conf, nb = map_account_to_line(
                    _CANONICAL_ALIASES.get(primary, primary), None, framework=framework
                )
                normal_balance = None if nb is None else nb.value
            item_dict: dict[str, Any] = {
                "source_account_name": original_row.account_name,
                "source_account_code": original_row.account_code,
                "period": original_row.period,
                "canonical_code": primary,
                "label": (
                    AccountingFrameworkMaps.get_label(framework, primary)
                    if primary is not None
                    else None
                ),
                "section": (
                    AccountingFrameworkMaps.section_for_code(primary, framework)
                    if primary is not None
                    else None
                ),
                "normal_balance": normal_balance,
                "confidence": "1.0" if active_allocs else "0.0",
                "status": status,
                "allocations": alloc_payload,
            }
            mappings.append(item_dict)
            if not active_allocs:
                unmapped_items.append(item_dict)
            continue

        canonical, confidence, opt_normal_balance = map_account_to_line(
            original_row.account_name,
            original_row.account_code,
            framework=framework,
            account_group=original_row.account_group,
        )
        is_suspense = (
            original_row.account_code.strip().casefold() == "s-999"
            or "suspense" in original_row.account_name.casefold()
        )
        needs_review = (canonical is None and is_suspense) or (
            canonical is not None and confidence < 0.7
        )
        mapping_status = (
            "NEEDS_REVIEW"
            if needs_review
            else ("MAPPED" if canonical is not None else "UNMAPPED")
        )
        auto_allocs = (
            [
                {
                    "canonical_code": canonical,
                    "canonical_key": canonical,
                    "label": AccountingFrameworkMaps.get_label(framework, canonical),
                    "section": AccountingFrameworkMaps.section_for_code(canonical, framework),
                    "percentage": "100",
                }
            ]
            if canonical is not None
            else []
        )
        item_dict = {
            "source_account_name": original_row.account_name,
            "source_account_code": original_row.account_code,
            "period": original_row.period,
            "account_group": original_row.account_group,
            "canonical_code": canonical,
            "label": (
                AccountingFrameworkMaps.get_label(framework, canonical)
                if canonical is not None
                else None
            ),
            "section": (
                AccountingFrameworkMaps.section_for_code(canonical, framework)
                if canonical is not None
                else None
            ),
            "normal_balance": None if opt_normal_balance is None else opt_normal_balance.value,
            "confidence": str(confidence),
            "status": mapping_status,
            "review_status": (
                "NEEDS_REVIEW"
                if needs_review
                else ("UNMAPPED" if canonical is None else "OK")
            ),
            "allocations": auto_allocs,
        }
        mappings.append(item_dict)
        if canonical is None:
            unmapped_items.append(item_dict)

    return PipelineResult(
        ledger_rows=original_rows,
        statements=tuple(statements),
        checks=tuple(checks),
        ratios=tuple(ratios),
        audit_exceptions=tuple(exceptions),
        mappings=tuple(mappings),
        unmapped_items=tuple(unmapped_items),
        source_format=source_format,
        document_mode=document_mode,
        detected_scale=detected_scale,
        status=run_status,
        ingestion_error_count=len(invalid_value_errors),
    )


def _statement_json(statement: Statement) -> dict[str, Any]:
    result = to_json_value(statement)
    for line in result["lines"]:
        line["section"] = AccountingFrameworkMaps.section_for_code(
            line["code"], statement.framework
        )
    return result


def _scale_label(scale_value: str) -> str:
    try:
        return Scale(scale_value).label
    except ValueError:
        return scale_value.title() if scale_value else "Units"


def _result_json(result: PipelineResult, *, framework: AccountingFramework) -> str:
    payload = {
        "framework": framework.value,
        "status": result.status,
        "ingestion_error_count": result.ingestion_error_count,
        "source_format": result.source_format,
        "document_mode": result.document_mode,
        "detected_scale": result.detected_scale,
        "detected_scale_label": _scale_label(result.detected_scale),
        "statements": [_statement_json(statement) for statement in result.statements],
        "checks": to_json_value(result.checks),
        "ratios": to_json_value(result.ratios),
        "mappings": list(result.mappings),
        "unmapped_items": list(result.unmapped_items),
        "audit_exceptions": to_json_value(result.audit_exceptions),
        "trial_balance": to_json_value(result.ledger_rows),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _process_run_record(
    record: RunRecord,
    *,
    framework: AccountingFramework,
    allocations: dict[str, tuple[MappingAllocation, ...]],
) -> PipelineResult:
    source_files = (
        _unpack_merged_archive(record["raw_input_bytes"])
        if record["file_type"] == "merged"
        else None
    )
    return _process_run(
        record["raw_input_bytes"],
        source_filename=record["source_filename"],
        framework=framework,
        overrides={},
        allocations=allocations,
        source_files=source_files,
    )


def _public_run(record: RunRecord) -> dict[str, Any]:
    snapshot = json.loads(record["result_json"])
    default_format = (
        "MERGED"
        if record["file_type"] == "merged"
        else ("TALLY_XML" if record["file_type"] == "xml" else record["file_type"].upper())
    )
    detected_scale_value = str(snapshot.get("detected_scale", "UNITS"))
    snapshot["run"] = {
        "id": record["id"],
        "project_id": record["project_id"],
        "source_filename": record["source_filename"],
        "source_filenames": _merged_source_filenames(record),
        "file_type": record["file_type"],
        "framework": record["framework"],
        "status": snapshot.get("status", "COMPLETED"),
        "ingestion_error_count": int(snapshot.get("ingestion_error_count", 0)),
        "source_format": snapshot.get("source_format", default_format),
        "document_mode": snapshot.get("document_mode", "TRIAL_BALANCE"),
        "detected_scale": detected_scale_value,
        "detected_scale_label": str(
            snapshot.get("detected_scale_label") or _scale_label(detected_scale_value)
        ),
        "created_at": record["created_at"],
    }
    return snapshot


def _project_json(project: ProjectRecord) -> dict[str, Any]:
    return dict(project)


def _mapping_payload(payload: MappingUpdate) -> dict[str, str]:
    supplied = payload.overrides if payload.overrides is not None else payload.mappings
    if isinstance(supplied, dict):
        return supplied
    if isinstance(supplied, list):
        return {
            item.source_account_name.strip(): item.canonical_code.strip() for item in supplied
        }
    if payload.source_account_name is not None and payload.canonical_code is not None:
        return {payload.source_account_name.strip(): payload.canonical_code.strip()}
    raise HTTPException(
        HTTPStatus.UNPROCESSABLE_ENTITY,
        detail="Provide overrides as a mapping or a source_account_name/canonical_code pair.",
    )


def _allocation_payload(
    payload: MappingUpdate,
) -> dict[str, tuple[MappingAllocation, ...]]:
    if isinstance(payload.allocations, dict):
        result: dict[str, tuple[MappingAllocation, ...]] = {}
        for source_name, items in payload.allocations.items():
            name = source_name.strip()
            if not name:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY, detail="Account name is required."
                )
            result[name] = tuple(
                MappingAllocation(
                    canonical_code=str(item.canonical_key),
                    percentage=(
                        item.percentage
                        if isinstance(item.percentage, Decimal)
                        else Decimal(str(item.percentage))
                    ),
                )
                for item in items
            )
        return result
    if isinstance(payload.allocations, list) and payload.source_account_name is not None:
        name = payload.source_account_name.strip()
        if not name:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY, detail="Account name is required."
            )
        return {
            name: tuple(
                MappingAllocation(
                    canonical_code=str(item.canonical_key),
                    percentage=(
                        item.percentage
                        if isinstance(item.percentage, Decimal)
                        else Decimal(str(item.percentage))
                    ),
                )
                for item in payload.allocations
            )
        }
    legacy = _mapping_payload(payload)
    return {
        name: (MappingAllocation(canonical_code=code, percentage=Decimal("100")),)
        for name, code in legacy.items()
    }


def _validate_allocations(
    allocations: dict[str, tuple[MappingAllocation, ...]],
) -> None:
    for source_name, items in allocations.items():
        if not source_name.strip():
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY, detail="Account name is required."
            )
        seen_codes: set[str] = set()
        for item in items:
            code = item.canonical_code
            if code not in CANONICAL_LINE_ITEMS or code not in _SUPPORTED_OVERRIDE_CODES:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail=f"Unsupported canonical account code: {code!r}.",
                )
            if code in seen_codes:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail=f"Duplicate canonical allocation {code!r} for {source_name!r}.",
                )
            seen_codes.add(code)


def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Create an API app with an isolated configurable SQLite database."""
    app = FastAPI(title="Balanciv API", version="0.1.0")
    database = Database(db_path)
    governor = ResourceGovernor()
    job_runner = JobRunner(database, governor)
    blob_store = BlobStore(database.path.parent / "blobs")
    rescue_service = GridRescueService(database, blob_store)
    ocr_client = LocalOcrClient(
        database.path,
        database.path.parent / "ocr",
        governor=governor,
    )
    app.state.database = database
    app.state.governor = governor
    app.state.job_runner = job_runner
    app.state.blob_store = blob_store
    app.state.rescue_service = rescue_service
    app.state.ocr_client = ocr_client
    app.state.ocr_health_cache = None
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        _request: StarletteRequest, exception: StarletteHTTPException
    ) -> JSONResponse:
        detail = exception.detail
        code = "http_error"
        if isinstance(detail, dict):
            code = str(detail.get("code", code))
            message = str(detail.get("message", detail))
        else:
            message = str(detail)
        return JSONResponse(
            status_code=exception.status_code,
            content={"error": {"code": code, "message": message}},
            headers=exception.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: StarletteRequest, exception: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {"location": list(error["loc"]), "message": error["msg"], "type": error["type"]}
            for error in exception.errors()
        ]
        return JSONResponse(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Request validation failed.",
                },
                "details": errors,
            },
        )

    @app.exception_handler(Exception)
    async def unexpected_error_handler(
        _request: StarletteRequest, _exception: Exception
    ) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"error": error_payload("ERR-014")},
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "balanciv-api"}

    @app.get("/api/system/resources")
    def system_resources(request: Request) -> dict[str, Any]:
        """Return current Resource Governor profile, host telemetry, and active JobBudget."""
        active_governor: ResourceGovernor = request.app.state.governor
        return active_governor.status_payload()

    @app.get("/api/system/ocr-health")
    def system_ocr_health(
        request: Request,
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        """Return cached or freshly probed isolated O0 OCR engine health status."""
        cached: OcrHealthSummary | None = request.app.state.ocr_health_cache
        if cached is None or refresh:
            active_governor: ResourceGovernor = request.app.state.governor
            cached = check_ocr_health(active_governor)
            request.app.state.ocr_health_cache = cached
        return cached.model_dump()

    def _job_not_found_response(job_id: str) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_404_NOT_FOUND,
            content={
                "error": error_payload(
                    "ERR-014",
                    message=f"Job {job_id!r} was not found.",
                    next_actions=("Verify the job ID and retry.",),
                )
            },
        )

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, request: Request) -> Response:
        """Return persisted job status and unit checkpoints."""
        runner: JobRunner = request.app.state.job_runner
        try:
            return JSONResponse(content=runner.get_status(job_id))
        except JobNotFoundError:
            return _job_not_found_response(job_id)

    @app.post("/api/jobs/{job_id}/pause")
    def pause_job(job_id: str, request: Request) -> Response:
        """Request cooperative pause on a persisted job."""
        runner: JobRunner = request.app.state.job_runner
        try:
            return JSONResponse(content=runner.pause(job_id))
        except JobNotFoundError:
            return _job_not_found_response(job_id)

    @app.post("/api/jobs/{job_id}/resume")
    def resume_job(job_id: str, request: Request) -> Response:
        """Re-queue a paused or failed-safe persisted job for resumption."""
        runner: JobRunner = request.app.state.job_runner
        try:
            return JSONResponse(content=runner.resume(job_id))
        except JobNotFoundError:
            return _job_not_found_response(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, request: Request) -> Response:
        """Cancel a non-terminal persisted job while preserving completed units."""
        runner: JobRunner = request.app.state.job_runner
        try:
            return JSONResponse(content=runner.cancel(job_id))
        except JobNotFoundError:
            return _job_not_found_response(job_id)

    def _rescue_not_found_response(document_id: str) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_404_NOT_FOUND,
            content={
                "error": error_payload(
                    "ERR-014",
                    message=f"Rescue document {document_id!r} was not found.",
                    next_actions=("Verify the document ID and retry.",),
                )
            },
        )

    @app.get("/api/rescue/{document_id}/grid")
    def get_rescue_grid(document_id: str, request: Request) -> Response:
        """Return latest normalized grid rows for manual Grid Rescue inspection."""
        service: GridRescueService = request.app.state.rescue_service
        try:
            return JSONResponse(content=service.load_grid(document_id))
        except RescueDocumentNotFoundError:
            return _rescue_not_found_response(document_id)

    @app.post("/api/rescue/{document_id}/save")
    def save_rescue_grid(
        document_id: str,
        payload: RescueSaveRequest,
        request: Request,
    ) -> Response:
        """Save Grid Rescue edits as a new ``statement_version`` without mutating blobs."""
        service: GridRescueService = request.app.state.rescue_service
        try:
            return JSONResponse(content=service.save_grid(document_id, payload))
        except RescueDocumentNotFoundError:
            return _rescue_not_found_response(document_id)

    @app.post("/api/compile/preflight")
    async def compile_preflight(
        file: Annotated[UploadFile, File()],
        fy_start_month: Annotated[int, Form(ge=1, le=12)] = 4,
        dash_policy: Annotated[DashPolicy, Form()] = "AUTO",
    ) -> JSONResponse:
        """Run non-mutating B1->B2->B3->B4 semantic compiler preflight on an upload."""
        filename = _filename_from_upload(file.filename)
        raw_bytes = await file.read()
        if not raw_bytes:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-001", message="Uploaded file is empty.")},
            )
        extracted = extract_document(filename, raw_bytes)
        grids = normalize_grids(extracted.tables)
        compiler = SemanticCompiler(fy_start_month=fy_start_month, dash_policy=dash_policy)
        compiled = compiler.compile(grids, extracted.text_lines)
        return JSONResponse(content=compiled.to_dict())

    def _ocr_not_found(message: str) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_404_NOT_FOUND,
            content={
                "error": error_payload(
                    "ERR-014",
                    message=message,
                    next_actions=("Verify the OCR identifier and retry.",),
                )
            },
        )

    @app.post("/api/ocr/jobs", status_code=201)
    async def create_ocr_job(
        request: Request,
        file: Annotated[UploadFile, File()],
        document_id: Annotated[str | None, Form()] = None,
        dpi: Annotated[int, Form(ge=72, le=400)] = 200,
        materiality_minor: Annotated[int, Form(ge=0)] = 100_000_00,
        suppress_watermarks: Annotated[bool, Form()] = False,
    ) -> JSONResponse:
        filename = _filename_from_upload(file.filename)
        raw_bytes = await file.read()
        if not raw_bytes:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-001", message="Uploaded file is empty.")},
            )
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        digest = sha256_bytes(raw_bytes)
        doc_id = (document_id or f"doc_{digest[:16]}").strip()
        req = OcrRequest(
            document_id=doc_id,
            filename=filename,
            blob_sha256=digest,
            dpi=dpi,
            materiality_minor=materiality_minor,
            suppress_watermarks=suppress_watermarks,
        )
        status = active_ocr.submit(req, raw_bytes)
        return JSONResponse(status_code=201, content=status.model_dump())

    @app.get("/api/ocr/jobs/{job_id}")
    def get_ocr_job(job_id: str, request: Request) -> Response:
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        try:
            st = active_ocr.status(job_id)
            res = active_ocr.result(job_id)
            return JSONResponse(
                content={
                    **st.model_dump(),
                    "report": res.report.model_dump(),
                }
            )
        except LookupError:
            return _ocr_not_found(f"OCR job {job_id!r} was not found.")

    @app.get("/api/ocr/jobs/{job_id}/pages/{page_no}/image")
    def get_ocr_page_image(job_id: str, page_no: int, request: Request) -> Response:
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        try:
            png = active_ocr.get_page_image_bytes(job_id, page_no)
            return Response(content=png, media_type="image/png")
        except LookupError:
            return _ocr_not_found(
                f"Prepared image for OCR job {job_id!r} page {page_no} was not found."
            )

    @app.get("/api/ocr/jobs/{job_id}/workbench")
    def get_ocr_workbench(job_id: str, request: Request) -> Response:
        db: Database = request.app.state.database
        try:
            with db._connection() as con:
                payload = get_workbench_payload(con, job_id)
            return JSONResponse(content=payload)
        except LookupError:
            return _ocr_not_found(f"OCR job {job_id!r} was not found.")

    @app.post("/api/ocr/jobs/{job_id}/pages/{page_no}/manual-table")
    def post_ocr_manual_table(
        job_id: str,
        page_no: int,
        payload: dict[str, Any],
        request: Request,
    ) -> Response:
        db: Database = request.app.state.database
        rows = payload.get("rows")
        if not isinstance(rows, list) or not rows:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-001", message="Manual rows are required.")},
            )
        user = str(payload.get("user") or "user")
        constraints = payload.get("constraints")
        materiality = int(payload.get("materiality_minor", 100_000_00))
        with db._connection() as con:
            exists = con.execute("SELECT 1 FROM ocr_job WHERE id = ?", (job_id,)).fetchone()
            if exists is None:
                return _ocr_not_found(f"OCR job {job_id!r} was not found.")
            saved = save_manual_table(
                con,
                job_id=job_id,
                page_no=page_no,
                rows=rows,
                constraints=constraints if isinstance(constraints, list) else None,
                user=user,
                materiality_minor=materiality,
            )
        return JSONResponse(content=saved)

    @app.post("/api/ocr/flags/{flag_id}/manual")
    def post_ocr_flag_manual(
        flag_id: str,
        payload: dict[str, Any],
        request: Request,
    ) -> Response:
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        value_text = str(payload.get("value_text", ""))
        user = str(payload.get("user") or "user")
        materiality = int(payload.get("materiality_minor", 100_000_00))
        try:
            res = active_ocr.apply_manual(
                flag_id,
                value_text,
                user=user,
                materiality_minor=materiality,
            )
            return JSONResponse(content=res)
        except LookupError:
            return _ocr_not_found(f"OCR flag {flag_id!r} was not found.")

    @app.post("/api/ocr/manual-entries/{entry_id}/confirm")
    def post_ocr_manual_confirm(
        entry_id: str,
        payload: dict[str, Any],
        request: Request,
    ) -> Response:
        db: Database = request.app.state.database
        confirmer = str(payload.get("confirmer") or "").strip()
        if not confirmer:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-001", message="confirmer is required.")},
            )
        try:
            with db._connection() as con:
                res = confirm_manual_entry(
                    con,
                    entry_id=entry_id,
                    confirmer=confirmer,
                    retyped_value=(
                        str(payload["retyped_value"])
                        if payload.get("retyped_value") is not None
                        else None
                    ),
                    single_user_blind_retype=bool(
                        payload.get("single_user_blind_retype", False)
                    ),
                )
            return JSONResponse(content=res)
        except LookupError:
            return _ocr_not_found(f"Manual entry {entry_id!r} was not found.")
        except PermissionError as exc:
            return JSONResponse(
                status_code=HTTPStatus.FORBIDDEN,
                content={"error": error_payload("ERR-010", message=str(exc))},
            )
        except ValueError as exc:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-006", message=str(exc))},
            )

    @app.post("/api/ocr/tables/{table_id}/live-delta")
    def post_ocr_live_delta(
        table_id: str,
        payload: dict[str, Any],
        request: Request,
    ) -> Response:
        db: Database = request.app.state.database
        overrides_raw = payload.get("overrides") or {}
        overrides = (
            {str(k): str(v) for k, v in overrides_raw.items()}
            if isinstance(overrides_raw, dict)
            else {}
        )
        with db._connection() as con:
            exists = con.execute("SELECT 1 FROM ocr_table WHERE id = ?", (table_id,)).fetchone()
            if exists is None:
                return _ocr_not_found(f"OCR table {table_id!r} was not found.")
            deltas = evaluate_constraints_live(con, table_id, overrides=overrides)
        return JSONResponse(content={"table_id": table_id, "constraints": deltas})

    # P6 Prompt 6.7 /ocr/jobs idempotent alias endpoints (no raw tracebacks).
    @app.post("/ocr/jobs", status_code=201)
    async def p6_create_ocr_job(
        request: Request,
        file: Annotated[UploadFile, File()],
        document_id: Annotated[str | None, Form()] = None,
        idempotency_key: Annotated[str | None, Form()] = None,
        dpi: Annotated[int, Form(ge=72, le=400)] = 200,
    ) -> JSONResponse:
        filename = _filename_from_upload(file.filename)
        raw_bytes = await file.read()
        if not raw_bytes:
            return JSONResponse(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                content={"error": error_payload("ERR-001", message="Uploaded file is empty.")},
            )
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        db: Database = request.app.state.database
        digest = sha256_bytes(raw_bytes)
        key = (idempotency_key or digest).strip()
        with db._connection() as con:
            existing = con.execute(
                "SELECT id FROM ocr_job WHERE cache_key = ? ORDER BY created_at DESC LIMIT 1",
                (key,),
            ).fetchone()
            if existing is not None:
                return JSONResponse(
                    status_code=200,
                    content=active_ocr.status(str(existing[0])).model_dump(),
                )
        req = OcrRequest(
            document_id=(document_id or f"doc_{digest[:16]}").strip(),
            filename=filename,
            blob_sha256=key,
            dpi=dpi,
        )
        return JSONResponse(status_code=201, content=active_ocr.submit(req, raw_bytes).model_dump())

    @app.get("/ocr/jobs/{job_id}")
    def p6_get_ocr_job(job_id: str, request: Request) -> Response:
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        try:
            return JSONResponse(content=active_ocr.status(job_id).model_dump())
        except LookupError:
            return _ocr_not_found(f"OCR job {job_id!r} was not found.")

    @app.post("/ocr/jobs/{job_id}/pause")
    def p6_pause_ocr_job(job_id: str, request: Request) -> Response:
        db: Database = request.app.state.database
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        with db._connection() as con:
            row = con.execute("SELECT state FROM ocr_job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return _ocr_not_found(f"OCR job {job_id!r} was not found.")
            if str(row[0]) not in {"COMPLETE", "FAILED_SAFE"}:
                con.execute(
                    "UPDATE ocr_job SET state = 'PAUSED_BY_USER' WHERE id = ?", (job_id,)
                )
        return JSONResponse(content=active_ocr.status(job_id).model_dump())

    @app.post("/ocr/jobs/{job_id}/resume")
    def p6_resume_ocr_job(job_id: str, request: Request) -> Response:
        db: Database = request.app.state.database
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        with db._connection() as con:
            row = con.execute("SELECT state FROM ocr_job WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return _ocr_not_found(f"OCR job {job_id!r} was not found.")
            if str(row[0]) in {"PAUSED_BY_USER", "PAUSED_LOW_MEMORY"}:
                con.execute("UPDATE ocr_job SET state = 'QUEUED' WHERE id = ?", (job_id,))
        return JSONResponse(content=active_ocr.status(job_id).model_dump())

    @app.post("/ocr/jobs/{job_id}/cancel")
    def p6_cancel_ocr_job(job_id: str, request: Request) -> Response:
        active_ocr: LocalOcrClient = request.app.state.ocr_client
        try:
            return JSONResponse(content=active_ocr.cancel(job_id).model_dump())
        except LookupError:
            return _ocr_not_found(f"OCR job {job_id!r} was not found.")

    @app.get("/api/taxonomy/canonical-codes")
    def canonical_codes() -> dict[str, list[str]]:
        """Return canonical codes accepted by the mapping override endpoint."""
        return {"canonical_codes": sorted(_SUPPORTED_OVERRIDE_CODES)}

    @app.post("/api/projects", status_code=201)
    def create_project(payload: ProjectCreate, request: Request) -> dict[str, Any]:
        database: Database = request.app.state.database
        project = database.create_project(
            name=payload.name,
            entity_name=payload.entity_name,
            default_framework=payload.default_framework.value,
        )
        return _project_json(project)

    @app.get("/api/projects")
    def list_projects(request: Request) -> dict[str, list[dict[str, Any]]]:
        database: Database = request.app.state.database
        return {"projects": [_project_json(project) for project in database.list_projects()]}

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str, request: Request) -> dict[str, Any]:
        database: Database = request.app.state.database
        project = database.get_project(project_id)
        if project is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Project {project_id!r} was not found.")
        return _project_json(project)

    @app.patch("/api/projects/{project_id}")
    def update_project(
        project_id: str, payload: ProjectUpdate, request: Request
    ) -> dict[str, Any]:
        database: Database = request.app.state.database
        values = payload.model_dump(exclude_unset=True)
        if "default_framework" in values:
            framework = values["default_framework"]
            if isinstance(framework, AccountingFramework):
                values["default_framework"] = framework.value
        project = database.update_project(project_id, **values)
        if project is None:
            raise HTTPException(
                HTTP_404_NOT_FOUND, detail=f"Project {project_id!r} was not found."
            )
        return _project_json(project)

    @app.delete("/api/projects/{project_id}", status_code=204)
    def delete_project(project_id: str, request: Request) -> Response:
        database: Database = request.app.state.database
        if not database.delete_project(project_id):
            raise HTTPException(
                HTTP_404_NOT_FOUND, detail=f"Project {project_id!r} was not found."
            )
        return Response(status_code=204)

    @app.post("/api/projects/{project_id}/runs", status_code=201)
    async def upload_run(
        project_id: str,
        request: Request,
        file: Annotated[UploadFile, File()],
        framework: Annotated[AccountingFramework | None, Form()] = None,
    ) -> dict[str, Any]:
        database: Database = request.app.state.database
        project = database.get_project(project_id)
        if project is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Project {project_id!r} was not found.")
        filename = _filename_from_upload(file.filename)
        raw_input_bytes = await file.read()
        if not raw_input_bytes:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY, detail="The uploaded file is empty."
            )
        selected_framework = framework or AccountingFramework(project["default_framework"])
        try:
            result = _process_run(
                raw_input_bytes,
                source_filename=filename,
                framework=selected_framework,
                overrides={},
            )
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            _raise_upload_unprocessable(exc, prefix="Could not process file")
        snapshot = _result_json(result, framework=selected_framework)
        record = database.create_run(
            project_id=project_id,
            source_filename=filename,
            file_type=Path(filename).suffix.casefold()[1:],
            framework=selected_framework.value,
            raw_input_bytes=raw_input_bytes,
            result_json=snapshot,
        )
        return _public_run(record)

    @app.post("/api/projects/{project_id}/runs/merged", status_code=201)
    async def upload_merged_run(
        project_id: str,
        request: Request,
        files: Annotated[list[UploadFile], File()],
        framework: Annotated[AccountingFramework | None, Form()] = None,
        run_name: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        database: Database = request.app.state.database
        project = database.get_project(project_id)
        if project is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Project {project_id!r} was not found.")
        if len(files) < 2:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail="At least 2 trial balance files are required for a merged report.",
            )
        merged_sources: list[MergedSourceFile] = []
        for upload in files:
            raw_name = (upload.filename or "").replace("\\", "/").rsplit("/", maxsplit=1)[-1]
            if raw_name.strip() in {"", ".", ".."}:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail="Each uploaded file must have a valid filename.",
                )
            ext = Path(raw_name).suffix.casefold()
            if ext not in SUPPORTED_EXTENSIONS:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail=f"Unsupported file extension for {raw_name!r}. {UNSUPPORTED_EXT_MSG}",
                )
            content = await upload.read()
            if not content:
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail=f"Uploaded file {raw_name!r} is empty.",
                )
            merged_sources.append(MergedSourceFile(filename=raw_name, content=content))

        selected_framework = framework or AccountingFramework(project["default_framework"])
        cleaned_name = (run_name or "").strip()[:160]
        if not cleaned_name:
            if len(merged_sources) == 2:
                cleaned_name = (
                    f"{Path(merged_sources[0].filename).stem} + "
                    f"{Path(merged_sources[1].filename).stem}"
                )
            else:
                cleaned_name = (
                    f"{Path(merged_sources[0].filename).stem} + "
                    f"{len(merged_sources) - 1} more"
                )
        packed_bytes = _pack_merged_archive(merged_sources)
        try:
            result = _process_run(
                packed_bytes,
                source_filename=cleaned_name,
                framework=selected_framework,
                overrides={},
                source_files=merged_sources,
            )
        except (
            MergeValidationError,
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            _raise_upload_unprocessable(exc, prefix="Could not merge financial documents")

        snapshot = _result_json(result, framework=selected_framework)
        record = database.create_run(
            project_id=project_id,
            source_filename=cleaned_name,
            file_type="merged",
            framework=selected_framework.value,
            raw_input_bytes=packed_bytes,
            result_json=snapshot,
        )
        return _public_run(record)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, request: Request) -> dict[str, Any]:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        return _public_run(record)

    @app.patch("/api/runs/{run_id}/mappings")
    def update_mappings(
        run_id: str, payload: MappingUpdate, request: Request
    ) -> dict[str, Any]:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        requested = _allocation_payload(payload)
        _validate_allocations(requested)
        allocations = _allocations_from_db(database.get_mapping_allocations(run_id))
        allocations.update(requested)
        framework = AccountingFramework(record["framework"])
        try:
            result = _process_run_record(
                record,
                framework=framework,
                allocations=allocations,
            )
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not recompute run: {exc}",
            ) from exc
        snapshot = _result_json(result, framework=framework)
        database.update_run_mapping_allocations(
            run_id,
            allocations=_allocations_to_db(requested),
            framework=framework.value,
            result_json=snapshot,
        )
        updated = database.get_run(run_id)
        if updated is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        return _public_run(updated)

    @app.patch("/api/runs/{run_id}/framework")
    def update_framework(
        run_id: str, payload: FrameworkUpdate, request: Request
    ) -> dict[str, Any]:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        allocations = _allocations_from_db(database.get_mapping_allocations(run_id))
        try:
            result = _process_run_record(
                record,
                framework=payload.framework,
                allocations=allocations,
            )
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not recompute run: {exc}",
            ) from exc
        snapshot = _result_json(result, framework=payload.framework)
        database.update_run_result(run_id, framework=payload.framework.value, result_json=snapshot)
        updated = database.get_run(run_id)
        if updated is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        return _public_run(updated)

    def _ingestion_failure_message(
        snapshot: dict[str, Any] | None,
        result: PipelineResult | None,
    ) -> str:
        if result is not None:
            for exc in result.audit_exceptions:
                if exc.code == "INGESTION_FAILED":
                    return f"Exports are blocked: {exc.message}"
        if snapshot is not None:
            raw_exceptions = snapshot.get("audit_exceptions", [])
            if isinstance(raw_exceptions, list):
                for exc in raw_exceptions:
                    if isinstance(exc, dict) and exc.get("code") == "INGESTION_FAILED":
                        return f"Exports are blocked: {exc.get('message')}"
        return (
            "Exports are blocked because this run failed ingestion "
            "(critical amount parse errors or zero non-zero numeric rows)."
        )

    def _ensure_run_exportable(record: RunRecord, result: PipelineResult | None = None) -> None:
        if result is not None and result.status == "INGESTION_FAILED":
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail={
                    "code": "INGESTION_FAILED",
                    "message": _ingestion_failure_message(None, result),
                },
            )
        if result is None:
            snapshot = json.loads(record["result_json"])
            if snapshot.get("status") == "INGESTION_FAILED":
                raise HTTPException(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    detail={
                        "code": "INGESTION_FAILED",
                        "message": _ingestion_failure_message(snapshot, None),
                    },
                )

    @app.get("/api/runs/{run_id}/export/xlsx")
    def export_run(run_id: str, request: Request) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        _ensure_run_exportable(record)
        framework = AccountingFramework(record["framework"])
        allocations = _allocations_from_db(database.get_mapping_allocations(run_id))
        try:
            result = _process_run_record(
                record,
                framework=framework,
                allocations=allocations,
            )
            _ensure_run_exportable(record, result)
            with tempfile.TemporaryDirectory(prefix="balanciv-export-") as temporary_directory:
                output_path = Path(temporary_directory) / "balanciv-report.xlsx"
                export_xlsx(
                    output_path,
                    ledger_rows=result.ledger_rows,
                    statements=result.statements,
                    ratios=result.ratios,
                    checks=result.checks,
                )
                workbook_bytes = output_path.read_bytes()
        except HTTPException:
            raise
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not export run: {exc}",
            ) from exc
        return StreamingResponse(
            BytesIO(workbook_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": (
                    "attachment; filename=\""
                    f"{_safe_download_stem(record['source_filename'])}-report.xlsx\""
                )
            },
        )

    def _build_export_context(
        database: Database,
        record: RunRecord,
        framework: AccountingFramework,
    ) -> ExportContext:
        _ensure_run_exportable(record)
        allocations = _allocations_from_db(database.get_mapping_allocations(record["id"]))
        project = database.get_project(record["project_id"])
        result = _process_run_record(
            record,
            framework=framework,
            allocations=allocations,
        )
        _ensure_run_exportable(record, result)
        try:
            detected_scale = Scale(result.detected_scale)
        except ValueError:
            detected_scale = Scale.UNITS
        return ExportContext(
            project_name=project["name"] if project is not None else "Balanciv Project",
            entity_name=project["entity_name"] if project is not None else "Entity",
            source_filename=record["source_filename"],
            framework=framework,
            ledger_rows=result.ledger_rows,
            statements=result.statements,
            checks=result.checks,
            ratios=result.ratios,
            audit_exceptions=result.audit_exceptions,
            mappings=result.mappings,
            detected_scale=detected_scale,
            run_status=result.status,
        )

    @app.post("/api/runs/{run_id}/export/excel")
    def export_run_excel_custom(
        run_id: str, config: ExportConfig, request: Request
    ) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        framework = config.resolved_framework()
        try:
            context = _build_export_context(database, record, framework)
            workbook_bytes = build_custom_excel_bytes(context, config)
        except HTTPException:
            raise
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not export custom Excel workbook: {exc}",
            ) from exc
        stem = _safe_download_stem(record["source_filename"])
        return StreamingResponse(
            BytesIO(workbook_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}-custom.xlsx"'
            },
        )

    @app.post("/api/runs/{run_id}/export/powerbi")
    def export_run_powerbi_pack(
        run_id: str, config: ExportConfig, request: Request
    ) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        framework = config.resolved_framework()
        try:
            context = _build_export_context(database, record, framework)
            zip_bytes = build_powerbi_zip_bytes(context, config)
        except HTTPException:
            raise
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not export Power BI pack: {exc}",
            ) from exc
        stem = _safe_download_stem(record["source_filename"])
        return StreamingResponse(
            BytesIO(zip_bytes),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}-powerbi.zip"'
            },
        )

    @app.post("/api/runs/{run_id}/export/powerbi-pro")
    def export_run_powerbi_pro_pack(
        run_id: str,
        request: Request,
        fy_start_month: int = Query(default=4, ge=1, le=12),
        include_report: bool = Query(default=False),
        config: ExportConfig | None = None,
    ) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        query_has_fy = "fy_start_month" in request.query_params
        query_has_report = "include_report" in request.query_params
        if config is None:
            resolved_framework = AccountingFramework.IND_AS_SCH_III
            resolved_fy_month = fy_start_month
            resolved_include_report = include_report
        else:
            resolved_framework = config.resolved_framework()
            resolved_fy_month = (
                fy_start_month if query_has_fy else config.powerbi_options.fy_start_month
            )
            resolved_include_report = (
                include_report if query_has_report else config.powerbi_options.include_report
            )
        try:
            context = _build_export_context(database, record, resolved_framework)
            if config is None:
                periods = sorted({stmt.period for stmt in context.statements})
                effective_config = ExportConfig(
                    target="powerbi",
                    periods=periods,
                    powerbi_options=PowerBIOptions(
                        include_semantic_model_tmdl=True,
                        include_report=resolved_include_report,
                        fy_start_month=resolved_fy_month,
                    ),
                )
            else:
                effective_config = config.model_copy(
                    update={
                        "target": "powerbi",
                        "powerbi_options": config.powerbi_options.model_copy(
                            update={
                                "include_semantic_model_tmdl": True,
                                "include_report": resolved_include_report,
                                "fy_start_month": resolved_fy_month,
                            }
                        ),
                    }
                )
            zip_bytes = build_powerbi_zip_bytes(context, effective_config)
        except HTTPException:
            raise
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not export Power BI Pro pack: {exc}",
            ) from exc
        stem = _safe_download_stem(record["source_filename"])
        return StreamingResponse(
            BytesIO(zip_bytes),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}-powerbi-pro.zip"'
            },
        )

    @app.post("/api/runs/{run_id}/export/bundle")
    def export_run_bundle(
        run_id: str, payload: ExportBundleRequest, request: Request
    ) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        excel_cfg = payload.excel.to_export_config()
        pbi_cfg = payload.powerbi.to_export_config()
        if payload.framework is not None:
            excel_cfg = excel_cfg.model_copy(update={"framework": payload.framework})
            pbi_cfg = pbi_cfg.model_copy(update={"framework": payload.framework})
        try:
            excel_context = _build_export_context(
                database, record, excel_cfg.resolved_framework()
            )
            excel_bytes = build_custom_excel_bytes(excel_context, excel_cfg)
            pbi_context = _build_export_context(
                database, record, pbi_cfg.resolved_framework()
            )
            pbi_zip_bytes = build_powerbi_zip_bytes(pbi_context, pbi_cfg)
        except HTTPException:
            raise
        except (
            ValueError,
            OSError,
            KeyError,
            BadZipFile,
            InvalidFileException,
            ElementTree.ParseError,
        ) as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not export combined bundle: {exc}",
            ) from exc

        stem = _safe_download_stem(record["source_filename"])
        safe_entity = "".join(
            ch if ch.isalnum() or ch in {"-", "_"} else "_"
            for ch in excel_context.entity_name.strip()
        ).strip("_") or "balanciv"
        bundle_buf = BytesIO()
        with ZipFile(bundle_buf, mode="w", compression=ZIP_DEFLATED) as bundle:
            bundle.writestr(f"excel/{safe_entity}_{stem}_report.xlsx", excel_bytes)
            with ZipFile(BytesIO(pbi_zip_bytes), mode="r") as pbi_archive:
                for member in pbi_archive.namelist():
                    bundle.writestr(f"powerbi/{member}", pbi_archive.read(member))
        return StreamingResponse(
            BytesIO(bundle_buf.getvalue()),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}-bundle.zip"'
            },
        )

    return app


app = create_app()

