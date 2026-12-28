"""Immutable content-addressed SHA-256 blob store (``B0``)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from balanciv.errors import error_payload
from balanciv.kernel.ids import sha256_bytes
from balanciv.trust.scanner import ScanResult, scan_upload_bytes


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class BlobRecord:
    sha256: str
    filename: str
    size_bytes: int
    storage_rel_path: str
    status: str
    findings: tuple[str, ...]
    created_at: str


@dataclass(frozen=True, slots=True)
class StoreBlobResult:
    blob: BlobRecord
    is_duplicate: bool
    scan: ScanResult | None
    error: dict[str, Any] | None = None


def _row_to_blob(row: sqlite3.Row) -> BlobRecord:
    parsed = json.loads(str(row["findings_json"]))
    findings = tuple(str(item) for item in parsed) if isinstance(parsed, list) else ()
    return BlobRecord(
        sha256=str(row["sha256"]),
        filename=str(row["filename"]),
        size_bytes=int(row["size_bytes"]),
        storage_rel_path=str(row["storage_rel_path"]),
        status=str(row["status"]),
        findings=findings,
        created_at=str(row["created_at"]),
    )


class BlobStore:
    """Stores original uploads immutably on disk keyed by SHA-256 and indexed in SQLite."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, digest: str) -> Path:
        return self.root_dir / digest[:2] / digest

    def _write_readonly(self, digest: str, data: bytes) -> str:
        rel_path = f"{digest[:2]}/{digest}"
        target = self.root_dir / rel_path
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            try:
                os.chmod(target, stat.S_IREAD)
            except OSError:
                pass
        return rel_path

    def store(
        self,
        connection: sqlite3.Connection,
        *,
        filename: str,
        data: bytes,
    ) -> StoreBlobResult:
        """Scan, deduplicate by SHA-256, and immutably persist ``data``.

        - Duplicate SHA-256 returns ``is_duplicate=True`` with structured ``ERR-008``.
        - Unsafe files are preserved immutably with ``status='QUARANTINED'``.
        """
        digest = sha256_bytes(data)
        existing = connection.execute(
            "SELECT sha256, filename, size_bytes, storage_rel_path, status, findings_json, "
            "created_at FROM blob WHERE sha256 = ?",
            (digest,),
        ).fetchone()
        if existing is not None:
            record = _row_to_blob(existing)
            return StoreBlobResult(
                blob=record,
                is_duplicate=True,
                scan=None,
                error=error_payload(
                    "ERR-008",
                    message=(
                        f"Duplicate file detected (SHA-256 {digest[:12]}... matches "
                        f"{record.filename!r})."
                    ),
                    extra={"existing_sha256": digest, "existing_filename": record.filename},
                ),
            )

        scan = scan_upload_bytes(filename, data)
        rel_path = self._write_readonly(digest, data)
        status = "QUARANTINED" if not scan.safe else "OK"
        created_at = _now()
        connection.execute(
            "INSERT INTO blob (sha256, filename, size_bytes, storage_rel_path, status, "
            "findings_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                digest,
                filename,
                len(data),
                rel_path,
                status,
                json.dumps(list(scan.findings), ensure_ascii=False),
                created_at,
            ),
        )
        record = BlobRecord(
            sha256=digest,
            filename=filename,
            size_bytes=len(data),
            storage_rel_path=rel_path,
            status=status,
            findings=scan.findings,
            created_at=created_at,
        )
        err = (
            error_payload(
                scan.error_code or "ERR-004",
                message="; ".join(scan.findings) or None,
                preserved=True,
                next_actions=scan.next_actions or None,
                extra={"blob_sha256": digest, "blob_status": "QUARANTINED"},
            )
            if not scan.safe
            else None
        )
        return StoreBlobResult(blob=record, is_duplicate=False, scan=scan, error=err)

    def read_bytes(self, digest: str) -> bytes:
        return self._blob_path(digest).read_bytes()
