"""P12.3 SEC-006 Mandatory Cloud Egress Gate (default OFF, consent, redaction, allow-list)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from balanciv.db.audit import append_event
from balanciv.kernel.ids import sha256_bytes

# Best-effort deterministic PII/identifier patterns masked before any cloud upload.
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_GSTIN_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
_BANK_ACCT_RE = re.compile(r"\b\d{9,18}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


@dataclass(frozen=True, slots=True)
class EgressConsent:
    entity_id: str
    provider: str
    region: str
    granted_by: str
    granted_at: str
    scope: str
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class RedactionPreview:
    redacted_text: str
    masked_items: tuple[str, ...]


def redact_sensitive_text(text: str, *, entity_names: tuple[str, ...] = ()) -> RedactionPreview:
    """Best-effort redaction masking PAN, GSTIN, bank numbers, emails & known names."""
    masked: list[str] = []
    out = text
    for label, pattern in (
        ("GSTIN", _GSTIN_RE),
        ("PAN", _PAN_RE),
        ("EMAIL", _EMAIL_RE),
        ("BANK_ACCT", _BANK_ACCT_RE),
    ):
        found = pattern.findall(out)
        if found:
            masked.extend(f"{label}:{len(f)}" for f in found)
            out = pattern.sub(f"[REDACTED_{label}]", out)
    for name in entity_names:
        if name and name in out:
            masked.append(f"NAME:{len(name)}")
            out = out.replace(name, "[REDACTED_NAME]")
    return RedactionPreview(redacted_text=out, masked_items=tuple(masked))


@dataclass
class CloudEgressGate:
    """Single enforcement point for SEC-006 cloud OCR / AI egress (default OFF)."""

    enabled: bool = False
    kill_switch_engaged: bool = False
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)
    max_bytes: int = 5 * 1024 * 1024
    consents: dict[tuple[str, str], EgressConsent] = field(default_factory=dict)
    audit_conn: sqlite3.Connection | None = None
    audit_log: list[dict[str, object]] = field(default_factory=list)

    def record_consent(self, consent: EgressConsent) -> None:
        self.consents[(consent.entity_id, consent.provider)] = consent

    def check_and_send(
        self,
        *,
        entity_id: str,
        provider: str,
        region: str,
        endpoint_url: str,
        payload_bytes: bytes,
        sender_fn: Callable[[bytes], bytes],
    ) -> bytes:
        if self.kill_switch_engaged:
            raise PermissionError("SEC-006: Cloud egress kill switch is engaged.")
        if not self.enabled:
            raise PermissionError("SEC-006: Cloud egress is disabled (local-only default).")
        consent = self.consents.get((entity_id, provider))
        if consent is None or consent.revoked:
            raise PermissionError(
                f"SEC-006: No active consent for entity={entity_id!r}, provider={provider!r}."
            )
        host = (urlparse(endpoint_url).hostname or "").casefold()
        if not host or host not in {h.casefold() for h in self.allowed_hosts}:
            raise PermissionError(f"SEC-006: Host {host!r} is not on the egress allow-list.")
        if len(payload_bytes) > self.max_bytes:
            raise ValueError(
                f"SEC-006: Payload size {len(payload_bytes)} exceeds cap {self.max_bytes}."
            )

        digest = sha256_bytes(payload_bytes)
        event_payload = {
            "provider": provider,
            "region": region,
            "host": host,
            "page_sha256": digest,
            "bytes": len(payload_bytes),
        }
        self.audit_log.append(event_payload)
        if self.audit_conn is not None:
            append_event(
                self.audit_conn,
                actor="egress_gate",
                event_type="CLOUD_EGRESS_CALL",
                entity_type="entity",
                entity_id=entity_id,
                payload=event_payload,
            )
        return sender_fn(payload_bytes)
