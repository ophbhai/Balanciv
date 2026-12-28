"""F13 Versioned read-only Public API (/api/v1), hashed scoped keys & HMAC signed webhooks."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Header, HTTPException

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


@dataclass
class ApiKeyRecord:
    key_id: str
    key_sha256: str
    scopes: frozenset[str]
    expires_at_iso: str
    rate_limit_per_min: int = 60
    revoked: bool = False
    hits: deque[float] = field(default_factory=deque)

    def is_expired(self, *, now: datetime | None = None) -> bool:
        return (now or datetime.now(UTC)) >= datetime.fromisoformat(self.expires_at_iso)

    def allow_hit(self, *, now_ts: float | None = None) -> bool:
        ts = now_ts if now_ts is not None else time.monotonic()
        while self.hits and (ts - self.hits[0]) >= 60.0:
            self.hits.popleft()
        if len(self.hits) >= self.rate_limit_per_min:
            return False
        self.hits.append(ts)
        return True


def sign_webhook_payload(
    secret: str, payload: dict[str, Any], *, timestamp_s: int
) -> tuple[str, bytes]:
    body = canonical_json(payload).encode("utf-8")
    msg = f"{timestamp_s}.".encode("ascii") + body
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"t={timestamp_s},v1={sig}", body


def verify_webhook_signature(
    secret: str,
    header_value: str,
    body: bytes,
    *,
    now_s: int | None = None,
    max_skew_s: int = 300,
) -> bool:
    """Verify HMAC-SHA256 webhook signature and reject stale/replayed timestamps."""
    parts = dict(item.split("=", 1) for item in header_value.split(",") if "=" in item)
    raw_ts = parts.get("t", "")
    sig = parts.get("v1", "")
    if not raw_ts.isdigit() or not sig:
        return False
    ts = int(raw_ts)
    current = now_s if now_s is not None else int(time.time())
    if abs(current - ts) > max_skew_s:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("ascii") + body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig, expected)


def create_public_api_router(
    *,
    enabled: bool = False,
    keys: dict[str, ApiKeyRecord],
    approved_store: dict[str, dict[str, Any]],
    audit_conn: sqlite3.Connection | None = None,
) -> APIRouter:
    """Read-only ``/api/v1`` router (OFF by default; approved versions only, zero drafts)."""
    router = APIRouter(prefix="/api/v1", tags=["public-v1"])

    def _auth(raw_key: str | None, required_scope: str) -> ApiKeyRecord:
        if not enabled:
            raise HTTPException(status_code=403, detail="Public API is disabled by default.")
        if not raw_key:
            raise HTTPException(status_code=401, detail="Missing X-API-Key header.")
        rec = keys.get(hash_api_key(raw_key))
        if rec is None or rec.revoked:
            raise HTTPException(status_code=401, detail="Invalid or revoked API key.")
        if rec.is_expired():
            raise HTTPException(status_code=401, detail="API key expired.")
        if required_scope not in rec.scopes:
            raise HTTPException(status_code=403, detail=f"Missing required scope: {required_scope}")
        if not rec.allow_hit():
            raise HTTPException(status_code=429, detail="API key rate limit exceeded.")
        return rec

    @router.get("/statements/{entity_id}")
    def get_approved_statements(
        entity_id: str,
        x_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        rec = _auth(x_api_key, "statements:read")
        doc = approved_store.get(entity_id)
        if doc is None or doc.get("status") != "APPROVED":
            raise HTTPException(status_code=404, detail="No APPROVED statement version available.")
        if audit_conn is not None:
            append_event(
                audit_conn,
                actor=f"api_key:{rec.key_id}",
                event_type="PUBLIC_API_READ",
                entity_type="entity",
                entity_id=entity_id,
                payload={"endpoint": "/api/v1/statements"},
            )
        return {"entity_id": entity_id, "status": "APPROVED", "data": doc["data"]}

    return router
