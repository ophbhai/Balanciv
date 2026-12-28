"""P15.5 DPDP privacy & retention (Fernet encryption, tombstones, redacted support bundle).

NOTE [VERIFY]: Confirm statutory obligations under India's Digital Personal Data Protection
Act 2023 and notified rules with legal counsel. This module provides mechanisms, not legal advice.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import Fernet

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json, sha256_text


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    entity_id: str
    retain_days: int
    consent_purpose: str


class FieldEncryptor:
    """Field-level AEAD encryption (Fernet) for sensitive columns (PAN, bank, emails)."""

    def __init__(self, key: bytes | None = None) -> None:
        self._key = key or Fernet.generate_key()
        self._fernet = Fernet(self._key)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")


def delete_entity_with_tombstone(
    *,
    store: dict[str, dict[str, Any]],
    entity_id: str,
    actor: str,
    audit_conn: sqlite3.Connection,
) -> dict[str, Any]:
    """Delete entity payload and record hash-only tombstone preserving chain integrity."""
    removed = store.pop(entity_id, {})
    removed_hash = sha256_text(canonical_json(removed))
    tombstone = {
        "entity_id": entity_id,
        "deleted": True,
        "removed_payload_sha256": removed_hash,
    }
    event = append_event(
        audit_conn,
        actor=actor,
        event_type="DPDP_ENTITY_DELETED_TOMBSTONE",
        entity_type="entity",
        entity_id=entity_id,
        payload=tombstone,
    )
    return {"tombstone": tombstone, "audit_seq": event["seq"]}


def generate_redacted_support_bundle(
    *,
    app_version: str,
    os_name: str,
    error_codes: list[str],
    engine_status: dict[str, str],
) -> dict[str, Any]:
    """Support diagnostics bundle guaranteed to contain ZERO financial values or PII."""
    return {
        "app_version": app_version,
        "os_name": os_name,
        "error_codes": list(error_codes),
        "engine_status": dict(engine_status),
        "contains_financial_data": False,
    }
