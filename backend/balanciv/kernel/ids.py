"""Deterministic SHA-256 and canonical identifier helpers for Shared Kernel ``K``."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Return lowercase hex SHA-256 digest of UTF-8 encoded text."""
    return sha256_bytes(text.encode("utf-8"))


def canonical_json(payload: Any) -> str:
    """Serialize ``payload`` deterministically (sorted keys, compact separators)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def evidence_id(blob_sha256: str, location: str, raw_text: str = "") -> str:
    """Build a deterministic SHA-256 identifier for one source evidence anchor."""
    digest = sha256_text(canonical_json([blob_sha256, location, raw_text]))
    return f"ev_{digest[:24]}"


def cell_id(doc_sha256: str, sheet_or_page: str, row: int, col: int) -> str:
    """Build a deterministic SHA-256 identifier for one extracted grid cell."""
    digest = sha256_text(canonical_json([doc_sha256, sheet_or_page, row, col]))
    return f"cell_{digest[:24]}"
