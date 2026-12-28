"""Safety scanner (``SEC-001..SEC-003``) for untrusted uploaded financial files."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal

DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
DEFAULT_MAX_ZIP_RATIO = 100
DEFAULT_MAX_ZIP_ENTRIES = 2000

_ZIP_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".zip"})
_ALLOWED_EXTENSIONS = frozenset(
    {".csv", ".tsv", ".xlsx", ".xlsm", ".xls", ".xml", ".xbrl", ".xhtml", ".pdf"}
)
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt\b")


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Deterministic outcome of scanning raw uploaded bytes before ingestion."""

    safe: bool
    status: Literal["OK", "QUARANTINED"]
    findings: tuple[str, ...]
    error_code: str | None = None
    macros_detected: bool = False
    external_links_detected: bool = False
    password_protected: bool = False
    next_actions: tuple[str, ...] = ()


def _is_unsafe_zip_member(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_LETTER_RE.match(normalized):
        return True
    parts = PurePosixPath(normalized).parts
    return ".." in parts


def scan_upload_bytes(
    filename: str,
    data: bytes,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_zip_ratio: int = DEFAULT_MAX_ZIP_RATIO,
    max_zip_entries: int = DEFAULT_MAX_ZIP_ENTRIES,
) -> ScanResult:
    """Run ``SEC-001`` (size/type), ``SEC-002`` (zip bomb/traversal), ``SEC-003`` (macros/crypto).

    Never executes macros, links, or embedded scripts, and never stores passwords.
    """
    findings: list[str] = []
    macros_detected = False
    external_links_detected = False
    ext = Path(filename).suffix.casefold()

    # SEC-001: Empty check, size cap, and extension / magic-byte sniff.
    if not data:
        return ScanResult(
            safe=False,
            status="QUARANTINED",
            findings=("SEC-001: Uploaded file is empty.",),
            error_code="ERR-001",
            next_actions=("Upload a non-empty financial document.",),
        )
    if len(data) > max_file_bytes:
        return ScanResult(
            safe=False,
            status="QUARANTINED",
            findings=(
                f"SEC-001: File size {len(data)} bytes exceeds limit {max_file_bytes} bytes.",
            ),
            error_code="ERR-005",
            next_actions=("Split the file into smaller parts and re-upload.",),
        )
    if ext not in _ALLOWED_EXTENSIONS:
        return ScanResult(
            safe=False,
            status="QUARANTINED",
            findings=(f"SEC-001: Unsupported extension {ext!r}.",),
            error_code="ERR-002",
            next_actions=("Convert the file to CSV, TSV, XLSX, XLS, XML, XBRL, or PDF.",),
        )

    # SEC-003: Password-protected PDF detection (never stores password).
    if ext == ".pdf":
        if not data.lstrip().startswith(b"%PDF-"):
            findings.append("SEC-001: File extension is .pdf but PDF magic header is missing.")
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=tuple(findings),
                error_code="ERR-001",
                next_actions=("Re-export as a valid PDF and re-upload.",),
            )
        if _PDF_ENCRYPT_RE.search(data):
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=("SEC-003: Password-protected or encrypted PDF detected.",),
                error_code="ERR-003",
                password_protected=True,
                next_actions=("Remove PDF encryption/password and re-upload.",),
            )

    # SEC-003: Encrypted OOXML stored inside OLE Compound File (password-protected .xlsx).
    if ext in {".xlsx", ".xlsm"} and data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data or b"EncryptionInfo" in data:
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=("SEC-003: Password-protected XLSX workbook detected.",),
                error_code="ERR-003",
                password_protected=True,
                next_actions=("Remove workbook password in Excel and re-upload.",),
            )

    # SEC-003: Legacy .xls macro & encryption checks.
    if ext == ".xls" and data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data or b"EncryptionInfo" in data:
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=("SEC-003: Password-protected XLS workbook detected.",),
                error_code="ERR-003",
                password_protected=True,
                next_actions=("Remove workbook password in Excel and re-upload.",),
            )
        if b"_VBA_PROJECT" in data or b"Macros" in data:
            macros_detected = True
            findings.append(
                "SEC-003: Legacy XLS macro storage detected and flagged (not executed)."
            )
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=tuple(findings),
                error_code="ERR-004",
                macros_detected=True,
                next_actions=("Save a macro-free .xlsx copy and re-upload.",),
            )

    # SEC-002 & SEC-003: ZIP / XLSX archive checks.
    if ext in _ZIP_EXTENSIONS or data.startswith(_ZIP_MAGIC):
        if ext in {".xlsx", ".xlsm"} and not data.startswith(_ZIP_MAGIC):
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=(
                    "SEC-001: File extension is XLSX/XLSM but archive signature is invalid.",
                ),
                error_code="ERR-001",
                next_actions=("Re-save as a valid .xlsx workbook and re-upload.",),
            )
        try:
            with zipfile.ZipFile(BytesIO(data), mode="r") as zf:
                infos = zf.infolist()
                if len(infos) > max_zip_entries:
                    return ScanResult(
                        safe=False,
                        status="QUARANTINED",
                        findings=(
                            f"SEC-002: Archive contains {len(infos)} entries "
                            f"(limit {max_zip_entries}).",
                        ),
                        error_code="ERR-004",
                        next_actions=(
                            "Upload a standard workbook without excessive archive entries.",
                        ),
                    )
                total_uncompressed = 0
                for info in infos:
                    if _is_unsafe_zip_member(info.filename):
                        return ScanResult(
                            safe=False,
                            status="QUARANTINED",
                            findings=(
                                "SEC-002: Unsafe path traversal entry detected: "
                                f"{info.filename!r}.",
                            ),
                            error_code="ERR-004",
                            next_actions=("Remove suspicious archive paths and re-upload.",),
                        )
                    if info.flag_bits & 0x1:
                        return ScanResult(
                            safe=False,
                            status="QUARANTINED",
                            findings=("SEC-003: Encrypted ZIP/archive entry detected.",),
                            error_code="ERR-003",
                            password_protected=True,
                            next_actions=("Decrypt the archive externally and re-upload.",),
                        )
                    total_uncompressed += info.file_size
                    low_name = info.filename.casefold().replace("\\", "/")
                    if (
                        low_name.endswith("vbaproject.bin")
                        or "/macrosheets/" in low_name
                        or low_name.startswith("xl/macrosheets/")
                    ):
                        macros_detected = True
                        findings.append(
                            f"SEC-003: Macro payload detected ({info.filename!r}); never executed."
                        )
                    if "/externallinks/" in low_name or low_name.startswith("xl/externallinks/"):
                        external_links_detected = True
                        findings.append(
                            f"SEC-003: External link detected ({info.filename!r}); never fetched."
                        )
                    elif low_name.endswith(".rels"):
                        raw_rels = zf.read(info.filename)
                        if b'TargetMode="External"' in raw_rels:
                            external_links_detected = True
                            findings.append(
                                f"SEC-003: External relationship flagged in {info.filename!r}."
                            )

                if total_uncompressed > max_uncompressed_bytes:
                    return ScanResult(
                        safe=False,
                        status="QUARANTINED",
                        findings=(
                            f"SEC-002: Uncompressed archive size {total_uncompressed} bytes "
                            f"exceeds limit {max_uncompressed_bytes} bytes.",
                        ),
                        error_code="ERR-004",
                        next_actions=("Split the workbook into smaller files.",),
                    )
                compressed_base = max(len(data), 1)
                ratio = total_uncompressed / compressed_base
                if ratio > max_zip_ratio:
                    return ScanResult(
                        safe=False,
                        status="QUARANTINED",
                        findings=(
                            f"SEC-002: Suspicious compression ratio ({ratio:.1f}x > "
                            f"{max_zip_ratio}x); potential zip bomb.",
                        ),
                        error_code="ERR-004",
                        next_actions=(
                            "Re-save the workbook normally without extreme compression.",
                        ),
                    )
        except zipfile.BadZipFile:
            return ScanResult(
                safe=False,
                status="QUARANTINED",
                findings=("SEC-001: Corrupt or invalid ZIP/XLSX archive.",),
                error_code="ERR-001",
                next_actions=("Re-export the file and re-upload.",),
            )

    if macros_detected or external_links_detected:
        actions: list[str] = []
        if macros_detected:
            actions.append("Save a macro-free .xlsx copy without VBA macros.")
        if external_links_detected:
            actions.append("Break external workbook links and paste static values.")
        return ScanResult(
            safe=False,
            status="QUARANTINED",
            findings=tuple(findings),
            error_code="ERR-004",
            macros_detected=macros_detected,
            external_links_detected=external_links_detected,
            next_actions=tuple(actions),
        )

    return ScanResult(safe=True, status="OK", findings=tuple(findings))
