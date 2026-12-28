"""SQLite schema migration v7: Canonical Mapping Catalog v2.0 tables, constraints & triggers."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from balanciv.catalog_v2.data import ALL_CATALOG_V2, CATALOG_BY_CODE
from balanciv.kernel.money import D

CATALOG_V2_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS canonical_code (
    code TEXT PRIMARY KEY NOT NULL CHECK (length(trim(code)) > 0),
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'deprecated', 'retired')),
    statement TEXT NOT NULL CHECK (statement IN ('BS', 'PL', 'CF')),
    section TEXT NOT NULL,
    family TEXT NOT NULL,
    parent TEXT,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
    normal_balance TEXT NOT NULL CHECK (normal_balance IN ('debit', 'credit')),
    selectable INTEGER NOT NULL CHECK (selectable IN (0, 1)),
    derived INTEGER NOT NULL CHECK (derived IN (0, 1)),
    report_line_id TEXT NOT NULL,
    report_order INTEGER NOT NULL,
    schedule_iii_json TEXT NOT NULL,
    tally_groups_json TEXT NOT NULL,
    xbrl_concept TEXT NOT NULL,
    xbrl_fallback TEXT NOT NULL,
    taxonomy_version TEXT NOT NULL,
    period_type TEXT NOT NULL CHECK (period_type IN ('instant', 'duration')),
    sign_multiplier INTEGER NOT NULL CHECK (sign_multiplier IN (-1, 1)),
    cashflow_bucket TEXT NOT NULL,
    cashflow_direction TEXT NOT NULL,
    financial INTEGER NOT NULL CHECK (financial IN (0, 1)),
    industry_json TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    description TEXT NOT NULL,
    calculation TEXT NOT NULL DEFAULT '',
    popular INTEGER NOT NULL DEFAULT 0 CHECK (popular IN (0, 1)),
    CHECK (derived = 0 OR selectable = 0)
);
CREATE TRIGGER IF NOT EXISTS canonical_code_immutable_pk
BEFORE UPDATE OF code ON canonical_code
WHEN NEW.code != OLD.code
BEGIN
    SELECT RAISE(ABORT, 'canonical_code.code is immutable after creation');
END;
CREATE TABLE IF NOT EXISTS ledger_mapping_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ledger_id TEXT NOT NULL CHECK (length(trim(ledger_id)) > 0),
    period_id TEXT NOT NULL DEFAULT 'default' CHECK (length(trim(period_id)) > 0),
    entity_id TEXT NOT NULL DEFAULT 'default',
    code TEXT NOT NULL CHECK (length(trim(code)) > 0) REFERENCES canonical_code(code),
    confidence TEXT NOT NULL DEFAULT '1.00',
    confidence_bp INTEGER NOT NULL DEFAULT 10000
        CHECK (confidence_bp >= 0 AND confidence_bp <= 10000),
    reason TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT 'user',
    updated_at TEXT NOT NULL,
    UNIQUE(ledger_id, period_id)
);
CREATE TRIGGER IF NOT EXISTS ledger_mapping_v2_no_derived_insert
BEFORE INSERT ON ledger_mapping_v2
WHEN EXISTS (
    SELECT 1 FROM canonical_code
    WHERE code = NEW.code AND (derived = 1 OR selectable = 0)
)
BEGIN
    SELECT RAISE(ABORT, 'C2: cannot map ledger to derived or non-selectable canonical code');
END;
CREATE TRIGGER IF NOT EXISTS ledger_mapping_v2_no_derived_update
BEFORE UPDATE OF code ON ledger_mapping_v2
WHEN EXISTS (
    SELECT 1 FROM canonical_code
    WHERE code = NEW.code AND (derived = 1 OR selectable = 0)
)
BEGIN
    SELECT RAISE(ABORT, 'C2: cannot map ledger to derived or non-selectable canonical code');
END;
CREATE TABLE IF NOT EXISTS mapping_audit_log_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ledger_id TEXT NOT NULL,
    period_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    old_code TEXT,
    new_code TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    ts_utc TEXT NOT NULL
);
"""


def seed_catalog_v2(con: sqlite3.Connection) -> int:
    """Idempotently seed all 232 selectable + 20 derived v2 canonical codes."""
    rows = [
        (
            e.code,
            e.label,
            e.version,
            e.status,
            e.statement,
            e.section,
            e.family,
            e.parent,
            e.level,
            e.normal_balance,
            1 if e.selectable else 0,
            1 if e.derived else 0,
            e.report_line_id,
            e.report_order,
            json.dumps(e.schedule_iii, sort_keys=True),
            json.dumps(list(e.tally_groups)),
            e.xbrl_concept,
            e.xbrl_fallback,
            e.taxonomy_version,
            e.period_type,
            e.sign_multiplier,
            e.cashflow_bucket,
            e.cashflow_direction,
            1 if e.financial else 0,
            json.dumps(list(e.industry)),
            json.dumps(list(e.aliases)),
            json.dumps(list(e.keywords)),
            e.description,
            e.calculation,
            1 if e.popular else 0,
        )
        for e in ALL_CATALOG_V2
    ]
    con.executemany(
        "INSERT OR IGNORE INTO canonical_code ("
        "code, label, version, status, statement, section, family, parent, level, "
        "normal_balance, selectable, derived, report_line_id, report_order, "
        "schedule_iii_json, tally_groups_json, xbrl_concept, xbrl_fallback, "
        "taxonomy_version, period_type, sign_multiplier, cashflow_bucket, "
        "cashflow_direction, financial, industry_json, aliases_json, keywords_json, "
        "description, calculation, popular"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    return len(rows)


def persist_mapping_confirmation(
    con: sqlite3.Connection,
    *,
    ledger_id: str,
    period_id: str,
    entity_id: str,
    code: str,
    confidence: Decimal,
    actor: str,
    reason: str,
    allow_remap: bool = True,
) -> tuple[str | None, bool]:
    """Insert or remap a ``ledger_mapping_v2`` row with audit log & hash-chained event.

    Returns ``(old_code, is_duplicate_blocked)``.
    """
    if code not in CATALOG_BY_CODE:
        raise ValueError(f"Unknown canonical code: {code!r}")
    dec_conf = D(confidence).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    conf_bp = int((dec_conf * Decimal("10000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    now = datetime.now(UTC).isoformat()

    existing = con.execute(
        "SELECT code FROM ledger_mapping_v2 WHERE ledger_id = ? AND period_id = ?",
        (ledger_id, period_id),
    ).fetchone()
    old_code = str(existing[0]) if existing is not None else None
    if existing is not None and not allow_remap:
        return old_code, True

    if existing is None:
        con.execute(
            "INSERT INTO ledger_mapping_v2 "
            "(ledger_id, period_id, entity_id, code, confidence, confidence_bp, "
            "reason, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ledger_id,
                period_id,
                entity_id,
                code,
                format(dec_conf, "f"),
                conf_bp,
                reason,
                actor,
                now,
            ),
        )
    else:
        con.execute(
            "UPDATE ledger_mapping_v2 "
            "SET entity_id = ?, code = ?, confidence = ?, confidence_bp = ?, "
            "reason = ?, updated_by = ?, updated_at = ? "
            "WHERE ledger_id = ? AND period_id = ?",
            (
                entity_id,
                code,
                format(dec_conf, "f"),
                conf_bp,
                reason,
                actor,
                now,
                ledger_id,
                period_id,
            ),
        )

    con.execute(
        "INSERT INTO mapping_audit_log_v2 "
        "(ledger_id, period_id, entity_id, old_code, new_code, actor, reason, ts_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (ledger_id, period_id, entity_id, old_code, code, actor, reason, now),
    )
    from balanciv.db.audit import append_event

    append_event(
        con,
        actor=actor,
        event_type="MAPPING_V2_CONFIRMED",
        entity_type="ledger_mapping_v2",
        entity_id=f"{ledger_id}:{period_id}",
        payload={
            "old_code": old_code,
            "new_code": code,
            "entity_id": entity_id,
            "confidence": format(dec_conf, "f"),
            "reason": reason,
        },
        ts_utc=now,
    )
    return old_code, False
