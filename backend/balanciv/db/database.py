"""Small sqlite3 repository for project, run, and mapping persistence."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TypedDict, cast

from balanciv.catalog_v2.schema import (
    CATALOG_V2_SCHEMA_SQL,
    persist_mapping_confirmation,
    seed_catalog_v2,
)
from balanciv.db.audit import AUDIT_SCHEMA_SQL, verify_chain
from balanciv.db.state_machine import build_state_machine_schema_sql


class ProjectRecord(TypedDict):
    id: str
    name: str
    entity_name: str
    default_framework: str
    created_at: str


class RunRecord(TypedDict):
    id: str
    project_id: str
    source_filename: str
    file_type: str
    framework: str
    raw_input_bytes: bytes
    result_json: str
    created_at: str


class DatabaseNotFoundError(LookupError):
    """Raised when a requested project or run does not exist."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_name TEXT NOT NULL,
    default_framework TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_filename TEXT NOT NULL,
    file_type TEXT NOT NULL,
    framework TEXT NOT NULL,
    raw_input_bytes BLOB NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_project_id_idx ON runs(project_id);
CREATE TABLE IF NOT EXISTS mapping_overrides (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_account_name TEXT NOT NULL,
    canonical_code TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, source_account_name)
);
CREATE TABLE IF NOT EXISTS mapping_allocations (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_account_name TEXT NOT NULL,
    allocations_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, source_account_name)
);
"""


_P1_MIGRATION_SQL = (
    """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blob (
    sha256 TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    storage_rel_path TEXT NOT NULL,
    status TEXT NOT NULL,
    findings_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS canonical_node (
    node_key TEXT PRIMARY KEY,
    taxonomy_path TEXT NOT NULL,
    taxonomy_version TEXT NOT NULL,
    label TEXT NOT NULL,
    statement TEXT NOT NULL,
    section TEXT NOT NULL,
    node_type TEXT NOT NULL,
    normal_balance TEXT NOT NULL,
    divisions TEXT NOT NULL,
    indas118_category TEXT NOT NULL,
    cf_category TEXT NOT NULL,
    ratio_roles TEXT NOT NULL,
    xbrl_candidates TEXT NOT NULL,
    tally_groups TEXT NOT NULL,
    status TEXT NOT NULL,
    superseded_by TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_path_version
    ON canonical_node(taxonomy_version, taxonomy_path);
CREATE TABLE IF NOT EXISTS node_split (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_node_key TEXT NOT NULL REFERENCES canonical_node(node_key),
    to_node_key TEXT NOT NULL REFERENCES canonical_node(node_key),
    effective_version TEXT NOT NULL,
    notes TEXT NOT NULL,
    UNIQUE(from_node_key, to_node_key, effective_version)
);
"""
    + AUDIT_SCHEMA_SQL
    + build_state_machine_schema_sql()
)


_P2_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN (
            'QUEUED',
            'RUNNING',
            'PAUSED_LOW_MEMORY',
            'PAUSED_BY_USER',
            'PARTIAL_NEEDS_HUMAN',
            'COMPLETE',
            'FAILED_SAFE',
            'CANCELLED'
        )
    ),
    profile TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'interactive',
    progress_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL,
    error_json TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS job_state_idx ON job(state);
CREATE TABLE IF NOT EXISTS job_unit (
    job_id TEXT NOT NULL REFERENCES job(id) ON DELETE CASCADE,
    unit_key TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, unit_key)
);
"""


_P3_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS statement_version (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    parent_version_id TEXT REFERENCES statement_version(id),
    source_kind TEXT NOT NULL,
    header_rows_json TEXT NOT NULL,
    column_hints_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS statement_version_doc_idx ON statement_version(document_id);
CREATE TABLE IF NOT EXISTS table_block (
    id TEXT PRIMARY KEY,
    statement_version_id TEXT NOT NULL REFERENCES statement_version(id) ON DELETE CASCADE,
    sheet_or_page TEXT NOT NULL,
    table_index INTEGER NOT NULL,
    title TEXT,
    scale_hint TEXT,
    headers_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS normalized_cell (
    id TEXT PRIMARY KEY,
    table_block_id TEXT NOT NULL REFERENCES table_block(id) ON DELETE CASCADE,
    row_num INTEGER NOT NULL,
    col_num INTEGER NOT NULL,
    raw_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    source_rows_json TEXT NOT NULL,
    bold INTEGER NOT NULL DEFAULT 0,
    indent INTEGER NOT NULL DEFAULT 0,
    is_header INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL
);
"""


_P4_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS period_column (
    id TEXT PRIMARY KEY,
    statement_version_id TEXT NOT NULL REFERENCES statement_version(id) ON DELETE CASCADE,
    sheet_or_page TEXT NOT NULL,
    col_num INTEGER NOT NULL,
    role TEXT NOT NULL,
    header_text TEXT NOT NULL,
    period_start TEXT,
    period_end TEXT,
    duration_months INTEGER,
    is_interim INTEGER NOT NULL DEFAULT 0,
    canonical_label TEXT,
    needs_confirmation INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS period_column_sv_idx ON period_column(statement_version_id);
CREATE TABLE IF NOT EXISTS typed_row (
    id TEXT PRIMARY KEY,
    statement_version_id TEXT NOT NULL REFERENCES statement_version(id) ON DELETE CASCADE,
    sheet_or_page TEXT NOT NULL,
    row_num INTEGER NOT NULL,
    source_rows_json TEXT NOT NULL,
    label TEXT NOT NULL,
    row_type TEXT NOT NULL,
    value_kind TEXT NOT NULL,
    account_code TEXT,
    account_group TEXT,
    note_ref TEXT,
    section TEXT,
    subtotal_verified INTEGER,
    is_aggregatable INTEGER NOT NULL DEFAULT 0,
    cells_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS typed_row_sv_idx ON typed_row(statement_version_id);
CREATE TABLE IF NOT EXISTS memo_fact (
    id TEXT PRIMARY KEY,
    statement_version_id TEXT NOT NULL REFERENCES statement_version(id) ON DELETE CASCADE,
    sheet_or_page TEXT NOT NULL,
    row_num INTEGER NOT NULL,
    label TEXT NOT NULL,
    value_kind TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    period_label TEXT NOT NULL DEFAULT '',
    unit_hint TEXT,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS memo_fact_sv_idx ON memo_fact(statement_version_id);
"""


_P5_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS ocr_job (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN (
            'QUEUED',
            'RUNNING',
            'PAUSED_LOW_MEMORY',
            'PAUSED_BY_USER',
            'PARTIAL_NEEDS_HUMAN',
            'COMPLETE',
            'FAILED_SAFE'
        )
    ),
    profile TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'interactive',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    cache_key TEXT,
    engine_set_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ocr_job_doc_idx ON ocr_job(document_id);
CREATE TABLE IF NOT EXISTS ocr_page (
    job_id TEXT NOT NULL REFERENCES ocr_job(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    route TEXT NOT NULL,
    page_type TEXT,
    quality_score REAL,
    state TEXT NOT NULL CHECK (
        state IN (
            'PAGE_PENDING',
            'PAGE_TRIAGED',
            'PAGE_PREPARED',
            'PAGE_RECOGNIZED',
            'PAGE_RESOLVED_WITH_FLAGS',
            'PAGE_RESOLVED',
            'PAGE_DEFERRED',
            'PAGE_FAILED_RETRY_LITE',
            'PAGE_NEEDS_HUMAN'
        )
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    peak_rss_mb INTEGER,
    seconds REAL,
    image_sha256 TEXT,
    transform_json TEXT,
    PRIMARY KEY (job_id, page_no)
);
CREATE TABLE IF NOT EXISTS ocr_table (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES ocr_job(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    bbox_json TEXT,
    structure_confidence REAL,
    round INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS ocr_cell (
    table_id TEXT NOT NULL REFERENCES ocr_table(id) ON DELETE CASCADE,
    cell_id TEXT NOT NULL,
    row INTEGER NOT NULL,
    col INTEGER NOT NULL,
    bbox_json TEXT,
    text_top1 TEXT,
    conf_top1 REAL,
    candidates_json TEXT NOT NULL,
    verification_level TEXT NOT NULL DEFAULT 'V0',
    final_text TEXT,
    final_source TEXT,
    PRIMARY KEY (table_id, cell_id)
);
CREATE TABLE IF NOT EXISTS ocr_constraint (
    id TEXT PRIMARY KEY,
    table_id TEXT NOT NULL REFERENCES ocr_table(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    lhs_json TEXT NOT NULL,
    rhs_json TEXT NOT NULL,
    tolerance INTEGER NOT NULL DEFAULT 0,
    hypothesis INTEGER NOT NULL DEFAULT 0,
    round INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ocr_flag (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES ocr_job(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    target_id TEXT NOT NULL,
    code TEXT NOT NULL,
    severity TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'OPEN',
    resolved_by TEXT,
    resolution_json TEXT
);
CREATE INDEX IF NOT EXISTS ocr_flag_job_idx ON ocr_flag(job_id);
CREATE TABLE IF NOT EXISTS manual_entry (
    id TEXT PRIMARY KEY,
    flag_id TEXT NOT NULL REFERENCES ocr_flag(id) ON DELETE CASCADE,
    table_id TEXT,
    cell_id TEXT,
    value_text TEXT NOT NULL,
    original_text TEXT,
    candidates_json TEXT,
    user TEXT NOT NULL,
    ts TEXT NOT NULL,
    crop_sha256 TEXT,
    materiality_exceeded INTEGER NOT NULL DEFAULT 0,
    second_confirm_by TEXT,
    second_confirm_ts TEXT
);
CREATE TABLE IF NOT EXISTS ocr_cache (
    key TEXT PRIMARY KEY,
    payload_blob_ref TEXT NOT NULL,
    checksum TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


_P6_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS workspace (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    state TEXT NOT NULL,
    ws_hash TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ws_slot (
    workspace_id TEXT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
    fy_label TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY (workspace_id, fy_label)
);
CREATE TABLE IF NOT EXISTS ws_binding (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
    fy_label TEXT NOT NULL,
    statement_version_id TEXT NOT NULL,
    role TEXT NOT NULL,
    basis TEXT NOT NULL,
    version_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ws_boundary (
    workspace_id TEXT NOT NULL,
    fy_label TEXT NOT NULL,
    closing_hash TEXT NOT NULL,
    opening_hash TEXT NOT NULL,
    PRIMARY KEY (workspace_id, fy_label)
);
CREATE TABLE IF NOT EXISTS ws_slot_approval (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    fy_label TEXT NOT NULL,
    dep_hash TEXT NOT NULL,
    approver TEXT NOT NULL,
    approved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_version (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    ws_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_link (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    prior_ledger TEXT,
    curr_ledger TEXT,
    status TEXT NOT NULL,
    approved_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_query (
    id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    cell_ref TEXT NOT NULL,
    question TEXT NOT NULL,
    state TEXT NOT NULL,
    assignee TEXT,
    response TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signed_manifest (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    signature_b64 TEXT NOT NULL,
    public_key_b64 TEXT NOT NULL,
    signed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS export_gate_token (
    token TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    overall_status TEXT NOT NULL,
    issued_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _project_record(row: sqlite3.Row) -> ProjectRecord:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "entity_name": str(row["entity_name"]),
        "default_framework": str(row["default_framework"]),
        "created_at": str(row["created_at"]),
    }


def _run_record(row: sqlite3.Row) -> RunRecord:
    return {
        "id": str(row["id"]),
        "project_id": str(row["project_id"]),
        "source_filename": str(row["source_filename"]),
        "file_type": str(row["file_type"]),
        "framework": str(row["framework"]),
        "raw_input_bytes": cast(bytes, row["raw_input_bytes"]),
        "result_json": str(row["result_json"]),
        "created_at": str(row["created_at"]),
    }


class Database:
    """Open short-lived SQLite connections around explicit repository methods."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        configured_path = db_path or os.environ.get("BALANCIV_DB_PATH")
        if configured_path is None:
            configured_path = Path(__file__).resolve().parents[3] / "data" / "balanciv.sqlite3"
        self.path = Path(configured_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create or upgrade the database schema idempotently and run integrity checks."""
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            integrity_row = connection.execute("PRAGMA integrity_check").fetchone()
            integrity = str(integrity_row[0]) if integrity_row is not None else "unknown"
            if integrity.casefold() != "ok":
                raise RuntimeError(f"SQLite integrity_check failed: {integrity}")
            connection.executescript(_SCHEMA)
            connection.executescript(_P1_MIGRATION_SQL)
            existing_v1 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 1"
            ).fetchone()
            if existing_v1 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (1, "p1_foundation", _now()),
                )
            connection.executescript(_P2_MIGRATION_SQL)
            existing_v2 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 2"
            ).fetchone()
            if existing_v2 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (2, "p2_jobs", _now()),
                )
            connection.executescript(_P3_MIGRATION_SQL)
            existing_v3 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 3"
            ).fetchone()
            if existing_v3 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (3, "p3_grid_rescue", _now()),
                )
            connection.executescript(_P4_MIGRATION_SQL)
            existing_v4 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 4"
            ).fetchone()
            if existing_v4 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (4, "p4_semantic_compiler", _now()),
                )
            connection.executescript(_P5_MIGRATION_SQL)
            existing_v5 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone()
            if existing_v5 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (5, "p5_ocr_v0", _now()),
                )
            connection.executescript(_P6_MIGRATION_SQL)
            existing_v6 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 6"
            ).fetchone()
            if existing_v6 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (6, "p9_workspace_assurance", _now()),
                )
            connection.executescript(CATALOG_V2_SCHEMA_SQL)
            seed_catalog_v2(connection)
            existing_v7 = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 7"
            ).fetchone()
            if existing_v7 is None:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (7, "catalog_v2", _now()),
                )
            bad_seq = verify_chain(connection)
            if bad_seq is not None:
                raise RuntimeError(
                    f"ERR-011: audit_event hash chain integrity failed at seq={bad_seq}"
                )

    def create_project(
        self, *, name: str, entity_name: str, default_framework: str
    ) -> ProjectRecord:
        project: ProjectRecord = {
            "id": str(uuid.uuid4()),
            "name": name,
            "entity_name": entity_name,
            "default_framework": default_framework,
            "created_at": _now(),
        }
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO projects (id, name, entity_name, default_framework, created_at) "
                "VALUES (:id, :name, :entity_name, :default_framework, :created_at)",
                project,
            )
        return project

    def list_projects(self) -> list[ProjectRecord]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT id, name, entity_name, default_framework, created_at "
                "FROM projects ORDER BY created_at, id"
            ).fetchall()
        return [_project_record(row) for row in rows]

    def get_project(self, project_id: str) -> ProjectRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT id, name, entity_name, default_framework, created_at "
                "FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
        return None if row is None else _project_record(row)

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        entity_name: str | None = None,
        default_framework: str | None = None,
    ) -> ProjectRecord | None:
        """Update supplied project fields and return the persisted project."""
        updates = {
            key: value
            for key, value in (
                ("name", name),
                ("entity_name", entity_name),
                ("default_framework", default_framework),
            )
            if value is not None
        }
        if not updates:
            raise ValueError("At least one project field must be supplied.")
        assignments = ", ".join(f"{column} = ?" for column in updates)
        with self._connection() as connection:
            cursor = connection.execute(
                f"UPDATE projects SET {assignments} WHERE id = ?",
                (*updates.values(), project_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT id, name, entity_name, default_framework, created_at "
                "FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
        return None if row is None else _project_record(row)

    def delete_project(self, project_id: str) -> bool:
        """Delete a project and its runs and mapping overrides via SQLite cascades."""
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cursor.rowcount > 0

    def create_run(
        self,
        *,
        project_id: str,
        source_filename: str,
        file_type: str,
        framework: str,
        raw_input_bytes: bytes,
        result_json: str,
    ) -> RunRecord:
        run: RunRecord = {
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "source_filename": source_filename,
            "file_type": file_type,
            "framework": framework,
            "raw_input_bytes": raw_input_bytes,
            "result_json": result_json,
            "created_at": _now(),
        }
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO runs (id, project_id, source_filename, file_type, framework, "
                "raw_input_bytes, result_json, created_at) "
                "VALUES (:id, :project_id, :source_filename, :file_type, :framework, "
                ":raw_input_bytes, :result_json, :created_at)",
                run,
            )
        return run

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT id, project_id, source_filename, file_type, framework, "
                "raw_input_bytes, result_json, created_at FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return None if row is None else _run_record(row)

    def get_mapping_overrides(self, run_id: str) -> dict[str, str]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT source_account_name, canonical_code FROM mapping_overrides "
                "WHERE run_id = ? ORDER BY source_account_name",
                (run_id,),
            ).fetchall()
        return {str(row["source_account_name"]): str(row["canonical_code"]) for row in rows}

    def get_mapping_allocations(self, run_id: str) -> dict[str, list[dict[str, str]]]:
        """Return merged single legacy overrides and multi-target percentage allocations."""
        result: dict[str, list[dict[str, str]]] = {}
        with self._connection() as connection:
            legacy_rows = connection.execute(
                "SELECT source_account_name, canonical_code FROM mapping_overrides "
                "WHERE run_id = ? ORDER BY source_account_name",
                (run_id,),
            ).fetchall()
            for row in legacy_rows:
                result[str(row["source_account_name"])] = [
                    {"canonical_code": str(row["canonical_code"]), "percentage": "100"}
                ]
            split_rows = connection.execute(
                "SELECT source_account_name, allocations_json FROM mapping_allocations "
                "WHERE run_id = ? ORDER BY source_account_name",
                (run_id,),
            ).fetchall()
            for row in split_rows:
                parsed = json.loads(str(row["allocations_json"]))
                if isinstance(parsed, list):
                    result[str(row["source_account_name"])] = [
                        {
                            "canonical_code": str(item["canonical_code"]),
                            "percentage": str(item["percentage"]),
                        }
                        for item in parsed
                        if isinstance(item, dict)
                        and "canonical_code" in item
                        and "percentage" in item
                    ]
        return result

    def update_run_mapping_allocations(
        self,
        run_id: str,
        *,
        allocations: Mapping[str, list[dict[str, str]]],
        framework: str,
        result_json: str,
    ) -> None:
        """Atomically persist single/multi-target allocations and recomputed snapshot."""
        updated_at = _now()
        with self._connection() as connection:
            for source_name, items in allocations.items():
                if len(items) == 1 and items[0]["percentage"] == "100":
                    connection.execute(
                        "DELETE FROM mapping_allocations "
                        "WHERE run_id = ? AND source_account_name = ?",
                        (run_id, source_name),
                    )
                    connection.execute(
                        "INSERT INTO mapping_overrides "
                        "(run_id, source_account_name, canonical_code, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT(run_id, source_account_name) "
                        "DO UPDATE SET canonical_code = excluded.canonical_code, "
                        "updated_at = excluded.updated_at",
                        (run_id, source_name, items[0]["canonical_code"], updated_at),
                    )
                else:
                    connection.execute(
                        "DELETE FROM mapping_overrides "
                        "WHERE run_id = ? AND source_account_name = ?",
                        (run_id, source_name),
                    )
                    connection.execute(
                        "INSERT INTO mapping_allocations "
                        "(run_id, source_account_name, allocations_json, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT(run_id, source_account_name) "
                        "DO UPDATE SET allocations_json = excluded.allocations_json, "
                        "updated_at = excluded.updated_at",
                        (run_id, source_name, json.dumps(items), updated_at),
                    )
            cursor = connection.execute(
                "UPDATE runs SET framework = ?, result_json = ? WHERE id = ?",
                (framework, result_json, run_id),
            )
            if cursor.rowcount == 0:
                raise DatabaseNotFoundError(f"Run {run_id!r} was not found.")

    def update_run_mapping_results(
        self,
        run_id: str,
        *,
        overrides: Mapping[str, str],
        framework: str,
        result_json: str,
    ) -> None:
        """Atomically persist override changes and their recomputed run snapshot."""
        updated_at = _now()
        with self._connection() as connection:
            for source_name, canonical_code in overrides.items():
                connection.execute(
                    "INSERT INTO mapping_overrides "
                    "(run_id, source_account_name, canonical_code, updated_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(run_id, source_account_name) "
                    "DO UPDATE SET canonical_code = excluded.canonical_code, "
                    "updated_at = excluded.updated_at",
                    (run_id, source_name, canonical_code, updated_at),
                )
            cursor = connection.execute(
                "UPDATE runs SET framework = ?, result_json = ? WHERE id = ?",
                (framework, result_json, run_id),
            )
            if cursor.rowcount == 0:
                raise DatabaseNotFoundError(f"Run {run_id!r} was not found.")

    def update_run_result(self, run_id: str, *, framework: str, result_json: str) -> None:
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE runs SET framework = ?, result_json = ? WHERE id = ?",
                (framework, result_json, run_id),
            )
            if cursor.rowcount == 0:
                raise DatabaseNotFoundError(f"Run {run_id!r} was not found.")

    def confirm_mapping_v2(
        self,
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
        """Persist one validated Catalog v2.0 mapping row inside ``ledger_mapping_v2``."""
        with self._connection() as connection:
            return persist_mapping_confirmation(
                connection,
                ledger_id=ledger_id,
                period_id=period_id,
                entity_id=entity_id,
                code=code,
                confidence=confidence,
                actor=actor,
                reason=reason,
                allow_remap=allow_remap,
            )

