"""Small sqlite3 repository for project, run, and mapping persistence."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast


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
        """Create or upgrade the database schema idempotently."""
        with self._connection() as connection:
            connection.executescript(_SCHEMA)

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

