"""F2 Security controls: SEC-002 archive guards, SEC-003 macro scan, SEC-005 sandbox & SEC-010."""

from __future__ import annotations

import hmac
import io
import secrets
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath


class SecurityPolicyError(PermissionError):
    """Raised when a security control (SEC-001..SEC-010) rejects a request or archive."""


# --- SEC-002: Archive limits (compression ratio, total size, file count, path traversal) ---


def validate_archive_safety(
    archive_bytes: bytes,
    *,
    max_ratio: int = 50,
    max_total_bytes: int = 50 * 1024 * 1024,
    max_files: int = 500,
) -> dict[str, int]:
    """Validate ZIP/XLSX archive safety before extraction or parsing."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise SecurityPolicyError(f"SEC-002: Archive file count {len(infos)} > {max_files}.")
        total_uncompressed = 0
        for info in infos:
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in PurePosixPath(norm).parts or ":" in norm:
                raise SecurityPolicyError(
                    f"SEC-002: Unsafe path traversal entry {info.filename!r}."
                )
            total_uncompressed += info.file_size
            if total_uncompressed > max_total_bytes:
                raise SecurityPolicyError(
                    f"SEC-002: Uncompressed size {total_uncompressed} > {max_total_bytes}."
                )
            if info.compress_size > 0 and (info.file_size / info.compress_size) > max_ratio:
                raise SecurityPolicyError(
                    f"SEC-002: Compression ratio exceeds {max_ratio} on {info.filename!r}."
                )
        return {"file_count": len(infos), "total_uncompressed_bytes": total_uncompressed}


# --- SEC-003: Macros & external links detection (never executed) ---


def detect_xlsx_macros_and_links(xlsx_bytes: bytes) -> dict[str, object]:
    """Detect VBA macros and external workbook links inside OOXML/XLSX archives."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        names = zf.namelist()
    macros = sorted(
        n for n in names if "vbaproject" in n.casefold() or n.casefold().endswith(".bin")
    )
    ext_links = sorted(n for n in names if "externallinks/" in n.casefold())
    return {
        "has_macros": bool(macros),
        "has_external_links": bool(ext_links),
        "macro_entries": macros,
        "external_link_entries": ext_links,
        "executed": False,
    }


# --- SEC-005: Sandboxed conversion descriptor (no network, explicit limits) ---


@dataclass(frozen=True, slots=True)
class SubprocessSandboxPolicy:
    timeout_s: float = 30.0
    max_memory_mb: int = 512
    allow_network: bool = False  # Always False.


def build_sandbox_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip proxy/network variables and mark offline conversion mode."""
    env = dict(base_env or {})
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    env["BALANCIV_SANDBOX_NO_NETWORK"] = "1"
    return env


# --- SEC-010: Local web surface hardening ---


@dataclass(frozen=True, slots=True)
class LocalWebSecurityPolicy:
    bind_host: str = "127.0.0.1"
    allowed_origins: tuple[str, ...] = ("http://127.0.0.1:5173", "http://localhost:5173")
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "testserver")
    session_token: str = ""
    web_root: str = ""
    upload_root: str = ""

    @classmethod
    def create_default(cls) -> LocalWebSecurityPolicy:
        return cls(session_token=secrets.token_urlsafe(32))

    def validate_request(
        self,
        *,
        method: str,
        host: str,
        origin: str | None,
        token: str | None,
        csrf_token: str | None = None,
        expected_csrf: str | None = None,
    ) -> None:
        bare_host = host.split(":", 1)[0].casefold()
        if bare_host not in {h.casefold() for h in self.allowed_hosts}:
            raise SecurityPolicyError(f"SEC-010: Disallowed Host header {host!r}.")
        if self.session_token and (
            token is None or not hmac.compare_digest(token, self.session_token)
        ):
            raise SecurityPolicyError("SEC-010: Missing or invalid per-install session token.")
        if origin is not None and origin not in self.allowed_origins:
            raise SecurityPolicyError(f"SEC-010: Origin {origin!r} not allowed by CORS policy.")
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"} and expected_csrf:
            if csrf_token is None or not hmac.compare_digest(csrf_token, expected_csrf):
                raise SecurityPolicyError("SEC-010: CSRF token check failed.")

    @staticmethod
    def security_headers() -> dict[str, str]:
        return {
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
        }
