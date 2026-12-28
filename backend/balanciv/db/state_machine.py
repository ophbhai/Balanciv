"""Document (V1.4) and Workspace (WS) lifecycle state machine + SQLite triggers."""

from __future__ import annotations

from collections.abc import Mapping

from balanciv.errors import BalancivError

DOCUMENT_STATES: tuple[str, ...] = (
    "RECEIVED",
    "ROUTED",
    "EXTRACTING",
    "EXTRACTED",
    "NORMALIZED",
    "CLASSIFIED",
    "MAPPED",
    "VALIDATED",
    "REVIEW_REQUIRED",
    "APPROVED",
    "EXPORTED",
    "SUPERSEDED",
    "QUARANTINED",
    "INGESTION_FAILED",
)

DOCUMENT_TRANSITIONS: Mapping[str, tuple[str, ...]] = {
    "RECEIVED": ("ROUTED", "QUARANTINED", "INGESTION_FAILED"),
    "ROUTED": ("EXTRACTING", "QUARANTINED", "INGESTION_FAILED"),
    "EXTRACTING": ("EXTRACTED", "INGESTION_FAILED", "QUARANTINED"),
    "EXTRACTED": ("NORMALIZED", "INGESTION_FAILED"),
    "NORMALIZED": ("CLASSIFIED", "INGESTION_FAILED"),
    "CLASSIFIED": ("MAPPED", "INGESTION_FAILED"),
    "MAPPED": ("VALIDATED", "REVIEW_REQUIRED"),
    "VALIDATED": ("REVIEW_REQUIRED", "APPROVED"),
    "REVIEW_REQUIRED": ("MAPPED", "VALIDATED", "APPROVED", "INGESTION_FAILED"),
    "APPROVED": ("EXPORTED", "SUPERSEDED"),
    "EXPORTED": ("SUPERSEDED",),
    "SUPERSEDED": (),
    "QUARANTINED": (),
    "INGESTION_FAILED": (),
}

WORKSPACE_STATES: tuple[str, ...] = (
    "WS_DRAFT",
    "WS_STITCHED",
    "WS_VALIDATED",
    "WS_REVIEW",
    "WS_APPROVED",
    "WS_EXPORTED",
    "WS_SUPERSEDED",
)

WORKSPACE_TRANSITIONS: Mapping[str, tuple[str, ...]] = {
    "WS_DRAFT": ("WS_STITCHED",),
    "WS_STITCHED": ("WS_VALIDATED", "WS_REVIEW"),
    "WS_VALIDATED": ("WS_REVIEW", "WS_APPROVED"),
    "WS_REVIEW": ("WS_STITCHED", "WS_VALIDATED", "WS_APPROVED"),
    "WS_APPROVED": ("WS_EXPORTED", "WS_SUPERSEDED"),
    "WS_EXPORTED": ("WS_SUPERSEDED",),
    "WS_SUPERSEDED": (),
}


def _transition_predicate(transitions: Mapping[str, tuple[str, ...]]) -> str:
    clauses = []
    for src, dsts in transitions.items():
        if not dsts:
            continue
        dst_list = ", ".join(f"'{dst}'" for dst in dsts)
        clauses.append(f"(OLD.state = '{src}' AND NEW.state IN ({dst_list}))")
    return " OR ".join(clauses)


def build_state_machine_schema_sql() -> str:
    doc_check = ", ".join(f"'{s}'" for s in DOCUMENT_STATES)
    ws_check = ", ".join(f"'{s}'" for s in WORKSPACE_STATES)
    doc_pred = _transition_predicate(DOCUMENT_TRANSITIONS)
    ws_pred = _transition_predicate(WORKSPACE_TRANSITIONS)
    return f"""
CREATE TABLE IF NOT EXISTS document_record (
    id TEXT PRIMARY KEY,
    blob_sha256 TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ({doc_check})),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS document_record_state_guard
BEFORE UPDATE OF state ON document_record
WHEN NEW.state != OLD.state AND NOT ({doc_pred})
BEGIN
    SELECT RAISE(ABORT, 'illegal document state transition');
END;
CREATE TABLE IF NOT EXISTS workspace_record (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK (state IN ({ws_check})),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS workspace_record_state_guard
BEFORE UPDATE OF state ON workspace_record
WHEN NEW.state != OLD.state AND NOT ({ws_pred})
BEGIN
    SELECT RAISE(ABORT, 'illegal workspace state transition');
END;
"""


def assert_draft_export_allowed(state: str) -> dict[str, object]:
    """Non-state-changing Draft Export gate (never transitions to ``EXPORTED``)."""
    if state in {"INGESTION_FAILED", "QUARANTINED"}:
        raise BalancivError(
            "ERR-012",
            message=f"Draft export blocked while document state is {state}.",
            extra={"state": state, "watermarked": True},
        )
    return {"allowed": True, "watermarked": True, "mutates_state": False, "state": state}
