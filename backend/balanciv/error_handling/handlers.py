"""F3 In-app error handling helpers (zero tracebacks, incident_id, recovery actions)."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from balanciv.errors import ERROR_CATALOG, BalancivError, error_payload


def is_encrypted_payload(data: bytes, ext: str) -> bool:
    """Detect password-protected PDF or OLE-encrypted OOXML payloads without storing passwords."""
    low_ext = ext.casefold()
    if low_ext == ".pdf" and b"/Encrypt" in data:
        return True
    if low_ext in {".xlsx", ".xls"} and data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return b"EncryptedPackage" in data
    return False


def format_exception_response(
    exc: BaseException, *, incident_id: str | None = None
) -> dict[str, Any]:
    """Convert any exception to canonical structured error JSON (never exposes tracebacks)."""
    inc = incident_id or f"inc_{uuid.uuid4().hex[:12]}"
    if isinstance(exc, BalancivError):
        body = dict(exc.payload)
        body["incident_id"] = inc
        return body
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc).casefold()
        if "locked" in msg:
            return error_payload(
                "ERR-013",
                message="Database is temporarily locked; safe mode enabled.",
                next_actions=("Wait a moment and retry the operation.",),
                extra={"incident_id": inc, "safe_mode": True},
            )
        if "disk full" in msg or "database or disk is full" in msg:
            return error_payload(
                "ERR-013",
                message="Disk space is full; writes paused to preserve existing data.",
                next_actions=("Free disk space and restart Balanciv.",),
                extra={"incident_id": inc, "safe_mode": True},
            )
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return error_payload(
            "ERR-013",
            message="Disk full; no financial records were modified.",
            next_actions=("Free disk space and retry.",),
            extra={"incident_id": inc, "safe_mode": True},
        )
    return error_payload(
        "ERR-014",
        extra={"incident_id": inc},
    )


def duplicate_upload_error(existing_version_id: str, sha256: str) -> dict[str, Any]:
    return error_payload(
        "ERR-008",
        extra={"existing_version_id": existing_version_id, "sha256": sha256},
    )


def install_global_error_handlers(app: FastAPI) -> None:
    """Attach canonical zero-traceback exception handlers to a FastAPI app."""

    @app.exception_handler(BalancivError)
    async def _handle_balanciv(_request: Request, exc: BalancivError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=format_exception_response(exc))

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        payload = format_exception_response(exc)
        return JSONResponse(status_code=500, content=payload)


def all_err_codes_have_recovery_actions() -> bool:
    return all(
        spec.code.startswith("ERR-") and bool(spec.next_actions) and bool(spec.message)
        for spec in ERROR_CATALOG.values()
    )
