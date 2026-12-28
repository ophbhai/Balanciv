"""``O10`` content-addressed OCR render/page cache with SHA-256 poisoning guard."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from balanciv.kernel.ids import canonical_json, sha256_bytes, sha256_text


def compute_ocr_cache_key(
    *,
    page_bytes: bytes,
    engine_versions: dict[str, str],
    params: dict[str, object],
    profile_class: str,
) -> str:
    """Build deterministic cache key from page bytes, versions, params, and profile."""
    page_sha = sha256_bytes(page_bytes)
    payload = canonical_json(
        {
            "page_sha256": page_sha,
            "engine_versions": engine_versions,
            "params": params,
            "profile": profile_class,
        }
    )
    return sha256_text(payload)


class OcrCache:
    """SQLite-indexed filesystem cache verifying SHA-256 checksum on every read."""

    def __init__(self, cache_dir: str | Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def put(self, con: sqlite3.Connection, key: str, payload: bytes) -> str:
        checksum = sha256_bytes(payload)
        rel_ref = f"{key[:2]}/{key}.bin"
        target = self.cache_dir / rel_ref
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        now = datetime.now(UTC).isoformat()
        con.execute(
            "INSERT INTO ocr_cache (key, payload_blob_ref, checksum, created_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
            "payload_blob_ref = excluded.payload_blob_ref, checksum = excluded.checksum, "
            "created_at = excluded.created_at",
            (key, rel_ref, checksum, now),
        )
        return checksum

    def get(self, con: sqlite3.Connection, key: str) -> bytes | None:
        """Read cached payload if checksum matches; invalidate immediately on tampering."""
        row = con.execute(
            "SELECT payload_blob_ref, checksum FROM ocr_cache WHERE key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        rel_ref = str(row[0])
        expected_checksum = str(row[1])
        target = (self.cache_dir / rel_ref).resolve()
        try:
            target.relative_to(self.cache_dir.resolve())
        except ValueError:
            self.invalidate(con, key)
            return None
        if not target.is_file():
            self.invalidate(con, key)
            return None
        payload = target.read_bytes()
        if sha256_bytes(payload) != expected_checksum:
            # Cache poisoning guard: drop corrupted entry so caller recomputes cleanly.
            self.invalidate(con, key)
            return None
        return payload

    def invalidate(self, con: sqlite3.Connection, key: str) -> None:
        row = con.execute(
            "SELECT payload_blob_ref FROM ocr_cache WHERE key = ?",
            (key,),
        ).fetchone()
        if row is not None:
            target = self.cache_dir / str(row[0])
            target.unlink(missing_ok=True)
        con.execute("DELETE FROM ocr_cache WHERE key = ?", (key,))
