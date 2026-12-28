"""P12.1 LAN OCR offload server (FastAPI, pre-shared token, untrusted return, image cleanup)."""

from __future__ import annotations

import heapq
import hmac
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from balanciv.db.audit import append_event
from balanciv.kernel.ids import sha256_bytes
from balanciv_ocr.resolver import Resolution, ResolverCandidate, ResolverConstraint, resolve_cells


class LanPageRequest(BaseModel):
    page_sha256: str
    image_b64: str
    priority: int = 5
    entity_id: str = "unknown"


@dataclass(order=True)
class _QueuedItem:
    priority: int
    seq: int
    page_sha256: str = field(compare=False)
    entity_id: str = field(compare=False)
    byte_count: int = field(compare=False)


class LanOcrQueue:
    """In-memory priority queue (lower number = higher priority)."""

    def __init__(self) -> None:
        self._heap: list[_QueuedItem] = []
        self._seq = 0

    def push(self, priority: int, page_sha256: str, entity_id: str, byte_count: int) -> None:
        self._seq += 1
        heapq.heappush(
            self._heap, _QueuedItem(priority, self._seq, page_sha256, entity_id, byte_count)
        )

    def pop_order(self) -> list[str]:
        out: list[str] = []
        while self._heap:
            out.append(heapq.heappop(self._heap).page_sha256)
        return out


@dataclass(frozen=True, slots=True)
class LanOcrResult:
    page_sha256: str
    cells: dict[str, str]
    untrusted: bool = True  # Always True; must pass local O7 resolver + constraints.
    processed_by: str = "lan"
    image_deleted: bool = True


def create_lan_ocr_app(
    *,
    shared_token: str,
    process_fn: Callable[[bytes], dict[str, str]],
    audit_conn: sqlite3.Connection | None = None,
    max_image_bytes: int = 12 * 1024 * 1024,
) -> FastAPI:
    """Build standalone LAN OCR FastAPI service (no broadcast discovery, token auth)."""
    if not shared_token or len(shared_token) < 16:
        raise ValueError("LAN OCR shared_token must be at least 16 characters.")

    app = FastAPI(title="Balanciv LAN OCR Worker", version="1.0")
    queue = LanOcrQueue()
    app.state.queue = queue

    @app.post("/ocr/page")
    def submit_page(
        req: LanPageRequest,
        x_balanciv_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        import base64

        if x_balanciv_token is None or not hmac.compare_digest(x_balanciv_token, shared_token):
            raise HTTPException(status_code=401, detail="Invalid LAN OCR token.")
        try:
            img_bytes = base64.b64decode(req.image_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 image: {exc}") from exc
        if len(img_bytes) > max_image_bytes:
            raise HTTPException(status_code=413, detail="Page image exceeds size limit.")
        actual_sha = sha256_bytes(img_bytes)
        if actual_sha != req.page_sha256:
            raise HTTPException(status_code=400, detail="page_sha256 mismatch.")

        queue.push(req.priority, actual_sha, req.entity_id, len(img_bytes))

        # Write strictly to a temp file and unlink unconditionally after processing.
        tmp_path: Path | None = None
        image_deleted = False
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp_path = Path(tf.name)
                tf.write(img_bytes)
            cells = process_fn(tmp_path.read_bytes())
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            image_deleted = tmp_path is None or not tmp_path.exists()

        if audit_conn is not None:
            append_event(
                audit_conn,
                actor="lan_ocr_server",
                event_type="LAN_OCR_PAGE_PROCESSED",
                entity_type="ocr_page",
                entity_id=actual_sha,
                payload={
                    "entity_id": req.entity_id,
                    "bytes": len(img_bytes),
                    "image_deleted": image_deleted,
                },
            )
        return {
            "page_sha256": actual_sha,
            "cells": cells,
            "untrusted": True,
            "processed_by": "lan",
            "image_deleted": image_deleted,
        }

    return app


def fetch_with_local_fallback(
    *,
    image_bytes: bytes,
    remote_fn: Callable[[bytes], dict[str, str]],
    local_fn: Callable[[bytes], dict[str, str]],
) -> LanOcrResult:
    """Attempt LAN offload; fall back transparently to local profile on any failure."""
    digest = sha256_bytes(image_bytes)
    try:
        cells = remote_fn(image_bytes)
        return LanOcrResult(digest, cells, untrusted=True, processed_by="lan", image_deleted=True)
    except Exception:
        cells = local_fn(image_bytes)
        return LanOcrResult(
            digest, cells, untrusted=True, processed_by="local_fallback", image_deleted=True
        )


def verify_untrusted_ocr_locally(
    cells: dict[str, list[ResolverCandidate]],
    constraints: list[ResolverConstraint],
) -> dict[str, Resolution]:
    """Enforce that LAN/cloud OCR values NEVER reach V3 without local O7 verification."""
    return resolve_cells(cells, constraints)
