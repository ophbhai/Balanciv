"""Hash-chained immutable ``audit_event`` log and checkpoint verifier."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

from balanciv.kernel.ids import canonical_json, sha256_text

GENESIS_HASH = "0" * 64

AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_event (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    this_hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_event_no_update
BEFORE UPDATE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'immutable');
END;
CREATE TRIGGER IF NOT EXISTS audit_event_no_delete
BEFORE DELETE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'immutable');
END;
CREATE TABLE IF NOT EXISTS audit_checkpoint (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_seq INTEGER NOT NULL REFERENCES audit_event(seq),
    event_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _compute_event_hash(
    *,
    prev_hash: str,
    ts_utc: str,
    actor: str,
    event_type: str,
    entity_type: str,
    entity_id: str,
    payload_sha256: str,
) -> str:
    body = canonical_json(
        [prev_hash, ts_utc, actor, event_type, entity_type, entity_id, payload_sha256]
    )
    return sha256_text(body)


def append_event(
    con: sqlite3.Connection,
    *,
    actor: str,
    event_type: str,
    entity_type: str,
    entity_id: str,
    payload: Any,
    ts_utc: str | None = None,
) -> dict[str, Any]:
    """Append one immutable hash-chained event serialized via ``BEGIN IMMEDIATE``."""
    timestamp = ts_utc or datetime.now(UTC).isoformat()
    payload_json = canonical_json(payload)
    payload_sha256 = sha256_text(payload_json)
    started_tx = not con.in_transaction
    if started_tx:
        con.execute("BEGIN IMMEDIATE")
    try:
        prev_row = con.execute(
            "SELECT this_hash FROM audit_event ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(prev_row[0]) if prev_row is not None else GENESIS_HASH
        this_hash = _compute_event_hash(
            prev_hash=prev_hash,
            ts_utc=timestamp,
            actor=actor,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            payload_sha256=payload_sha256,
        )
        cursor = con.execute(
            "INSERT INTO audit_event "
            "(ts_utc, actor, event_type, entity_type, entity_id, payload_json, "
            "payload_sha256, prev_hash, this_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                timestamp,
                actor,
                event_type,
                entity_type,
                entity_id,
                payload_json,
                payload_sha256,
                prev_hash,
                this_hash,
            ),
        )
        seq = int(cursor.lastrowid or 0)
        if started_tx:
            con.commit()
    except Exception:
        if started_tx:
            con.rollback()
        raise
    return {
        "seq": seq,
        "ts_utc": timestamp,
        "actor": actor,
        "event_type": event_type,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "payload_sha256": payload_sha256,
        "prev_hash": prev_hash,
        "this_hash": this_hash,
    }


def verify_chain(con: sqlite3.Connection) -> int | None:
    """Verify every stored event hash and link. Returns first bad ``seq`` or ``None``."""
    rows = con.execute(
        "SELECT seq, ts_utc, actor, event_type, entity_type, entity_id, "
        "payload_json, payload_sha256, prev_hash, this_hash "
        "FROM audit_event ORDER BY seq ASC"
    ).fetchall()
    expected_prev = GENESIS_HASH
    for row in rows:
        seq = int(row[0])
        ts_utc = str(row[1])
        actor = str(row[2])
        event_type = str(row[3])
        entity_type = str(row[4])
        entity_id = str(row[5])
        payload_json = str(row[6])
        payload_sha256 = str(row[7])
        prev_hash = str(row[8])
        this_hash = str(row[9])

        if prev_hash != expected_prev:
            return seq
        if sha256_text(payload_json) != payload_sha256:
            return seq
        recomputed = _compute_event_hash(
            prev_hash=prev_hash,
            ts_utc=ts_utc,
            actor=actor,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            payload_sha256=payload_sha256,
        )
        if recomputed != this_hash:
            return seq
        expected_prev = this_hash
    return None


def create_checkpoint(con: sqlite3.Connection) -> dict[str, Any]:
    """Persist a checkpoint anchored to the latest ``audit_event`` hash."""
    row = con.execute(
        "SELECT seq, this_hash FROM audit_event ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise ValueError("Cannot create audit_checkpoint when audit_event is empty.")
    event_seq = int(row[0])
    event_hash = str(row[1])
    created_at = datetime.now(UTC).isoformat()
    cursor = con.execute(
        "INSERT INTO audit_checkpoint (event_seq, event_hash, created_at) VALUES (?, ?, ?)",
        (event_seq, event_hash, created_at),
    )
    return {
        "id": int(cursor.lastrowid or 0),
        "event_seq": event_seq,
        "event_hash": event_hash,
        "created_at": created_at,
    }
