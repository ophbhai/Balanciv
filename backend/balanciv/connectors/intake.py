"""P11.8 Intake connectors: debounced watchdog folder watcher, email & Drive/OneDrive."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from balanciv.connectors.sdk import ConsentRecord
from balanciv.kernel.ids import sha256_bytes

IntakeStatus = Literal["QUEUED_DRAFT", "DUPLICATE_SKIPPED", "REJECTED_POLICY"]


@dataclass(frozen=True, slots=True)
class IntakeReceipt:
    status: IntakeStatus
    source: str
    filename: str
    sha256: str
    auto_approved: bool = False  # Always False; zero auto-approval.
    reason: str = ""


class DuplicateRegistry:
    """Tracks ingested SHA-256 hashes (B0 duplicate detection)."""

    def __init__(self) -> None:
        self._hashes: set[str] = set()

    def register(self, content: bytes) -> tuple[str, bool]:
        digest = sha256_bytes(content)
        is_dup = digest in self._hashes
        self._hashes.add(digest)
        return digest, is_dup


def wait_for_stable_file(path: Path, *, interval_s: float = 0.05, checks: int = 2) -> bool:
    """Confirm a file's byte size stayed unchanged across ``checks`` intervals."""
    if not path.exists() or not path.is_file():
        return False
    prev = path.stat().st_size
    for _ in range(checks):
        time.sleep(interval_s)
        if not path.exists():
            return False
        curr = path.stat().st_size
        if curr != prev:
            return False
        prev = curr
    return True


class _DebouncedHandler(FileSystemEventHandler):
    def __init__(
        self,
        callback: Callable[[Path], None],
        *,
        debounce_s: float = 0.2,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._callback = callback
        self._debounce_s = debounce_s
        self._clock = clock
        self._last_seen: dict[str, float] = {}

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        self._handle(Path(str(event.src_path)))

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        self._handle(Path(str(event.src_path)))

    def _handle(self, path: Path) -> None:
        now = self._clock()
        key = str(path.resolve())
        prev = self._last_seen.get(key)
        if prev is not None and (now - prev) < self._debounce_s:
            return
        self._last_seen[key] = now
        self._callback(path)


class FolderIntakeWatcher:
    """Debounced ``watchdog`` folder monitor emitting draft receipts (zero auto-approval)."""

    def __init__(
        self,
        folder: Path,
        duplicates: DuplicateRegistry,
        *,
        debounce_s: float = 0.2,
    ) -> None:
        self.folder = folder
        self.duplicates = duplicates
        self.debounce_s = debounce_s
        self.receipts: list[IntakeReceipt] = []
        self._observer = Observer()

    def ingest_path(self, path: Path) -> IntakeReceipt:
        raw = path.read_bytes()
        digest, is_dup = self.duplicates.register(raw)
        receipt = IntakeReceipt(
            status="DUPLICATE_SKIPPED" if is_dup else "QUEUED_DRAFT",
            source="folder_watcher",
            filename=path.name,
            sha256=digest,
            auto_approved=False,
            reason="Duplicate content hash" if is_dup else "Queued into B0 as draft",
        )
        self.receipts.append(receipt)
        return receipt

    def start(self) -> None:
        def _on_path(p: Path) -> None:
            if wait_for_stable_file(p, interval_s=0.01, checks=1):
                self.ingest_path(p)

        handler = _DebouncedHandler(_on_path, debounce_s=self.debounce_s)
        self._observer.schedule(handler, str(self.folder), recursive=False)
        self._observer.start()

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join(timeout=2.0)


def ingest_email_attachment(
    *,
    sender: str,
    filename: str,
    content: bytes,
    allowed_senders: frozenset[str],
    consent: ConsentRecord | None,
    duplicates: DuplicateRegistry,
) -> IntakeReceipt:
    """Email attachment intake gated by explicit consent + sender allow-list."""
    if consent is None or consent.revoked:
        return IntakeReceipt(
            "REJECTED_POLICY",
            "email",
            filename,
            sha256_bytes(content),
            reason="CONSENT_REQUIRED",
        )
    if sender.casefold() not in {s.casefold() for s in allowed_senders}:
        return IntakeReceipt(
            "REJECTED_POLICY",
            "email",
            filename,
            sha256_bytes(content),
            reason="SENDER_NOT_ALLOWED",
        )
    digest, is_dup = duplicates.register(content)
    return IntakeReceipt(
        "DUPLICATE_SKIPPED" if is_dup else "QUEUED_DRAFT",
        "email",
        filename,
        digest,
        auto_approved=False,
        reason="Duplicate content hash" if is_dup else "Queued into B0 as draft",
    )


def ingest_cloud_drive_file(
    *,
    provider: Literal["google_drive", "onedrive"],
    filename: str,
    content: bytes,
    consent: ConsentRecord | None,
    duplicates: DuplicateRegistry,
) -> IntakeReceipt:
    """Drive/OneDrive OAuth pull intake gated by consent and duplicate detection."""
    if consent is None or consent.revoked:
        return IntakeReceipt(
            "REJECTED_POLICY",
            provider,
            filename,
            sha256_bytes(content),
            reason="CONSENT_REQUIRED",
        )
    digest, is_dup = duplicates.register(content)
    return IntakeReceipt(
        "DUPLICATE_SKIPPED" if is_dup else "QUEUED_DRAFT",
        provider,
        filename,
        digest,
        auto_approved=False,
        reason="Duplicate content hash" if is_dup else "Queued into B0 as draft",
    )
