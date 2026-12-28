"""P9.5 B9 assurance: RBAC, Ed25519 signed manifests, version locks & audit query lifecycle."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from balanciv.kernel.ids import canonical_json, sha256_text

Role = Literal["preparer", "reviewer", "approver", "read_only"]
QueryState = Literal["OPEN", "ASSIGNED", "RESPONDED", "CLOSED"]

_ROLE_PERMS: dict[Role, frozenset[str]] = {
    "preparer": frozenset({"read", "edit", "submit"}),
    "reviewer": frozenset({"read", "review", "query"}),
    "approver": frozenset({"read", "review", "approve", "lock", "export"}),
    "read_only": frozenset({"read"}),
}


def check_permission(
    role: Role,
    action: str,
    *,
    actor: str = "",
    last_editor: str = "",
) -> bool:
    """Enforce RBAC + separation of duties (reviewer/approver cannot approve own edits)."""
    if action not in _ROLE_PERMS.get(role, frozenset()):
        return False
    if action in {"approve", "review"} and actor and last_editor and actor == last_editor:
        return False
    return True


@dataclass(frozen=True, slots=True)
class SignedManifest:
    payload_json: str
    payload_sha256: str
    signature_b64: str
    public_key_b64: str
    signed_at: str


def sign_manifest(
    *,
    source_hash: str,
    rule_pack_version: str,
    check_summary: dict[str, object],
    private_key: Ed25519PrivateKey | None = None,
) -> SignedManifest:
    key = private_key or Ed25519PrivateKey.generate()
    payload = canonical_json(
        {
            "source_hash": source_hash,
            "rule_pack_version": rule_pack_version,
            "check_summary": check_summary,
        }
    )
    sig = key.sign(payload.encode("utf-8"))
    pub_raw = key.public_key().public_bytes_raw()
    return SignedManifest(
        payload_json=payload,
        payload_sha256=sha256_text(payload),
        signature_b64=base64.b64encode(sig).decode("ascii"),
        public_key_b64=base64.b64encode(pub_raw).decode("ascii"),
        signed_at=datetime.now(UTC).isoformat(),
    )


def verify_manifest_signature(manifest: SignedManifest) -> bool:
    try:
        if sha256_text(manifest.payload_json) != manifest.payload_sha256:
            return False
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(manifest.public_key_b64))
        pub.verify(base64.b64decode(manifest.signature_b64), manifest.payload_json.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class AuditQuery:
    query_id: str
    cell_ref: str
    question: str
    state: QueryState
    assignee: str | None = None
    response: str | None = None
    history: tuple[str, ...] = ()


class AuditQueryManager:
    def __init__(self) -> None:
        self._queries: dict[str, AuditQuery] = {}

    def raise_query(self, query_id: str, cell_ref: str, question: str) -> AuditQuery:
        q_obj = AuditQuery(query_id, cell_ref, question, "OPEN", history=("OPEN",))
        self._queries[query_id] = q_obj
        return q_obj

    def assign(self, query_id: str, assignee: str) -> AuditQuery:
        curr = self._queries[query_id]
        nxt = AuditQuery(
            curr.query_id,
            curr.cell_ref,
            curr.question,
            "ASSIGNED",
            assignee=assignee,
            response=curr.response,
            history=(*curr.history, f"ASSIGNED:{assignee}"),
        )
        self._queries[query_id] = nxt
        return nxt

    def respond(self, query_id: str, response: str) -> AuditQuery:
        curr = self._queries[query_id]
        nxt = AuditQuery(
            curr.query_id,
            curr.cell_ref,
            curr.question,
            "RESPONDED",
            assignee=curr.assignee,
            response=response,
            history=(*curr.history, "RESPONDED"),
        )
        self._queries[query_id] = nxt
        return nxt

    def close(self, query_id: str) -> AuditQuery:
        curr = self._queries[query_id]
        nxt = AuditQuery(
            curr.query_id,
            curr.cell_ref,
            curr.question,
            "CLOSED",
            assignee=curr.assignee,
            response=curr.response,
            history=(*curr.history, "CLOSED"),
        )
        self._queries[query_id] = nxt
        return nxt
