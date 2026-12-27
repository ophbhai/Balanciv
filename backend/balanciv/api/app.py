"""FastAPI orchestration layer for projects, trial balance runs, and exports."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, replace
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any
from xml.etree import ElementTree
from zipfile import BadZipFile

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request as StarletteRequest
from starlette.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND

from balanciv.api.serialization import to_json_value
from balanciv.db import Database
from balanciv.db.database import ProjectRecord, RunRecord
from balanciv.engine.export import export_xlsx
from balanciv.engine.ingest import ingest_file
from balanciv.engine.mapping import (
    ACCOUNT_ALIASES,
    CANONICAL_LINE_ITEMS,
    AccountingFrameworkMaps,
    map_account_to_line,
    map_ledger_rows,
)
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    CheckResult,
    LedgerRow,
    Statement,
)
from balanciv.engine.ratios import RatioResult, compute_ratios
from balanciv.engine.statements import build_statements
from balanciv.exports import (
    ExportConfig,
    ExportContext,
    build_custom_excel_bytes,
    build_powerbi_zip_bytes,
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


class MappingOverrideItem(BaseModel):
    source_account_name: str = Field(min_length=1, max_length=300)
    canonical_code: str = Field(min_length=1, max_length=100)


class MappingUpdate(BaseModel):
    overrides: dict[str, str] | list[MappingOverrideItem] | None = None
    mappings: dict[str, str] | list[MappingOverrideItem] | None = None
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


def _filename_from_upload(upload_name: str | None) -> str:
    if upload_name is None or not upload_name.strip():
        raise HTTPException(HTTP_400_BAD_REQUEST, detail="An uploaded filename is required.")
    # Browsers may send either Windows or POSIX separators, regardless of server OS.
    filename = upload_name.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
    if filename in {"", ".", ".."}:
        raise HTTPException(HTTP_400_BAD_REQUEST, detail="The uploaded filename is invalid.")
    if Path(filename).suffix.casefold() not in {".csv", ".xlsx", ".xml"}:
        raise HTTPException(
            HTTP_400_BAD_REQUEST,
            detail="Unsupported file extension. Supported extensions are .csv, .xlsx, and .xml.",
        )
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


def _process_run(
    raw_input_bytes: bytes,
    *,
    source_filename: str,
    framework: AccountingFramework,
    overrides: dict[str, str],
) -> PipelineResult:
    """Run ingestion, mapping, statements, checks, and ratios through the engine."""
    with tempfile.TemporaryDirectory(prefix="balanciv-run-") as temporary_directory:
        input_path = Path(temporary_directory) / source_filename
        input_path.write_bytes(raw_input_bytes)
        ingested_rows, ingestion_exceptions = ingest_file(input_path)

    original_rows = tuple(ingested_rows)
    if not original_rows:
        raise ValueError("The uploaded file did not contain any trial balance rows.")
    known_names = {row.account_name for row in original_rows}
    unknown_names = sorted(set(overrides) - known_names)
    if unknown_names:
        joined_names = ", ".join(unknown_names)
        raise ValueError(f"Mapping override account names were not found: {joined_names}")
    rows = _apply_overrides(original_rows, overrides)
    periods = sorted({row.period for row in rows})
    if not periods:
        raise ValueError("The uploaded file did not contain a reporting period.")

    statements: list[Statement] = []
    checks: list[CheckResult] = []
    seen_ledger_checks: set[str] = set()
    exceptions: list[AuditException] = list(ingestion_exceptions)
    prior_balance_sheet: Statement | None = None
    ratios: list[RatioResult] = []
    for period in periods:
        pnl, balance_sheet, cash_flow, period_checks, period_exceptions = build_statements(
            rows, framework=framework, period=period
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

    mapped_rows, mapping_exceptions = map_ledger_rows(rows, framework=framework)
    del mapped_rows
    for exception in mapping_exceptions:
        if exception not in exceptions:
            exceptions.append(exception)

    mappings: list[dict[str, Any]] = []
    unmapped_items: list[dict[str, Any]] = []
    for original_row, calculation_row in zip(original_rows, rows, strict=True):
        canonical, confidence, normal_balance = map_account_to_line(
            calculation_row.account_name, calculation_row.account_code, framework=framework
        )
        override_code = overrides.get(original_row.account_name)
        item: dict[str, Any] = {
            "source_account_name": original_row.account_name,
            "source_account_code": original_row.account_code,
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
            "normal_balance": None if normal_balance is None else normal_balance.value,
            "confidence": str(confidence),
            "status": "OVERRIDDEN" if override_code is not None else (
                "MAPPED" if canonical is not None else "UNMAPPED"
            ),
        }
        mappings.append(item)
        if canonical is None:
            unmapped_items.append(item)

    return PipelineResult(
        ledger_rows=original_rows,
        statements=tuple(statements),
        checks=tuple(checks),
        ratios=tuple(ratios),
        audit_exceptions=tuple(exceptions),
        mappings=tuple(mappings),
        unmapped_items=tuple(unmapped_items),
    )


def _statement_json(statement: Statement) -> dict[str, Any]:
    result = to_json_value(statement)
    for line in result["lines"]:
        line["section"] = AccountingFrameworkMaps.section_for_code(
            line["code"], statement.framework
        )
    return result


def _result_json(result: PipelineResult, *, framework: AccountingFramework) -> str:
    payload = {
        "framework": framework.value,
        "statements": [_statement_json(statement) for statement in result.statements],
        "checks": to_json_value(result.checks),
        "ratios": to_json_value(result.ratios),
        "mappings": list(result.mappings),
        "unmapped_items": list(result.unmapped_items),
        "audit_exceptions": to_json_value(result.audit_exceptions),
        "trial_balance": to_json_value(result.ledger_rows),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _public_run(record: RunRecord) -> dict[str, Any]:
    snapshot = json.loads(record["result_json"])
    snapshot["run"] = {
        "id": record["id"],
        "project_id": record["project_id"],
        "source_filename": record["source_filename"],
        "file_type": record["file_type"],
        "framework": record["framework"],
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


def _validate_overrides(overrides: dict[str, str]) -> None:
    for source_name, canonical_code in overrides.items():
        if not source_name.strip():
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY, detail="Account name is required."
            )
        if (
            canonical_code not in CANONICAL_LINE_ITEMS
            or canonical_code not in _SUPPORTED_OVERRIDE_CODES
        ):
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Unsupported canonical account code: {canonical_code!r}.",
            )


def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Create an API app with an isolated configurable SQLite database."""
    app = FastAPI(title="Balanciv API", version="0.1.0")
    app.state.database = Database(db_path)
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
            content={
                "error": {
                    "code": "internal_error",
                    "message": "The request could not be completed.",
                }
            },
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "balanciv-api"}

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
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                detail=f"Could not process trial balance: {exc}",
            ) from exc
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
        requested = _mapping_payload(payload)
        _validate_overrides(requested)
        overrides = database.get_mapping_overrides(run_id)
        overrides.update(requested)
        framework = AccountingFramework(record["framework"])
        try:
            result = _process_run(
                record["raw_input_bytes"],
                source_filename=record["source_filename"],
                framework=framework,
                overrides=overrides,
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
        database.update_run_mapping_results(
            run_id,
            overrides=requested,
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
        overrides = database.get_mapping_overrides(run_id)
        try:
            result = _process_run(
                record["raw_input_bytes"],
                source_filename=record["source_filename"],
                framework=payload.framework,
                overrides=overrides,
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

    @app.get("/api/runs/{run_id}/export/xlsx")
    def export_run(run_id: str, request: Request) -> StreamingResponse:
        database: Database = request.app.state.database
        record = database.get_run(run_id)
        if record is None:
            raise HTTPException(HTTP_404_NOT_FOUND, detail=f"Run {run_id!r} was not found.")
        framework = AccountingFramework(record["framework"])
        overrides = database.get_mapping_overrides(run_id)
        try:
            result = _process_run(
                record["raw_input_bytes"],
                source_filename=record["source_filename"],
                framework=framework,
                overrides=overrides,
            )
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
                    f"{Path(record['source_filename']).stem}-report.xlsx\""
                )
            },
        )

    def _build_export_context(
        database: Database,
        record: RunRecord,
        framework: AccountingFramework,
    ) -> ExportContext:
        overrides = database.get_mapping_overrides(record["id"])
        project = database.get_project(record["project_id"])
        result = _process_run(
            record["raw_input_bytes"],
            source_filename=record["source_filename"],
            framework=framework,
            overrides=overrides,
        )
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
        stem = Path(record["source_filename"]).stem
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
        stem = Path(record["source_filename"]).stem
        return StreamingResponse(
            BytesIO(zip_bytes),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}-powerbi.zip"'
            },
        )

    return app


app = create_app()

