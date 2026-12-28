"""Crash-safe SQLite-persisted job runner with Resource Governor gating."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from balanciv.db.audit import append_event
from balanciv.db.database import Database
from balanciv.governor import ResourceGovernor
from balanciv.kernel.ids import canonical_json, sha256_text

JOB_STATES: tuple[str, ...] = (
    "QUEUED",
    "RUNNING",
    "PAUSED_LOW_MEMORY",
    "PAUSED_BY_USER",
    "PARTIAL_NEEDS_HUMAN",
    "COMPLETE",
    "FAILED_SAFE",
    "CANCELLED",
)

_TERMINAL_STATES = frozenset({"COMPLETE", "CANCELLED"})


class JobNotFoundError(LookupError):
    """Raised when a requested job ID does not exist in SQLite."""


class UnitNeedsHumanError(RuntimeError):
    """Domain signal marking a single job unit as requiring human review."""


UnitHandler = Callable[[str, dict[str, Any]], Any]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _serialize_job_row(row: sqlite3.Row, units: list[sqlite3.Row]) -> dict[str, Any]:
    error_raw = row["error_json"]
    return {
        "id": str(row["id"]),
        "kind": str(row["kind"]),
        "state": str(row["state"]),
        "profile": str(row["profile"]),
        "priority": str(row["priority"]),
        "progress": json.loads(str(row["progress_json"])),
        "payload": json.loads(str(row["payload_json"])),
        "checkpoint": json.loads(str(row["checkpoint_json"])),
        "error": json.loads(str(error_raw)) if error_raw is not None else None,
        "attempts": int(row["attempts"]),
        "created_at": str(row["created_at"]),
        "started_at": str(row["started_at"]) if row["started_at"] is not None else None,
        "updated_at": str(row["updated_at"]),
        "finished_at": str(row["finished_at"]) if row["finished_at"] is not None else None,
        "units": [
            {
                "unit_key": str(u["unit_key"]),
                "state": str(u["state"]),
                "attempts": int(u["attempts"]),
                "result": json.loads(str(u["result_json"]))
                if u["result_json"] is not None
                else None,
                "updated_at": str(u["updated_at"]),
            }
            for u in units
        ],
    }


def _progress_dict(total: int, completed: int, needs_human: int, failed: int) -> dict[str, Any]:
    return {
        "total_units": total,
        "completed_units": completed,
        "needs_human_units": needs_human,
        "failed_units": failed,
        "pending_units": max(0, total - completed - needs_human - failed),
    }


class JobRunner:
    """Persisted unit-checkpointed job runner coordinated by ``ResourceGovernor``."""

    def __init__(self, database: Database, governor: ResourceGovernor) -> None:
        self._database = database
        self._governor = governor

    def _fetch_status_in_con(self, con: sqlite3.Connection, job_id: str) -> dict[str, Any]:
        row = con.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise JobNotFoundError(f"Job {job_id!r} was not found.")
        units = con.execute(
            "SELECT * FROM job_unit WHERE job_id = ? ORDER BY rowid ASC",
            (job_id,),
        ).fetchall()
        return _serialize_job_row(row, units)

    def get_status(self, job_id: str) -> dict[str, Any]:
        """Return persisted job status and unit states for ``job_id``."""
        with self._database._connection() as con:
            return self._fetch_status_in_con(con, job_id)

    def submit(
        self,
        *,
        kind: str,
        unit_keys: Sequence[str],
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        priority: str = "interactive",
        cache_version: str = "v1",
        profile: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Idempotently enqueue a persisted multi-unit job and log ``JOB_CREATED``."""
        deduped_units = list(dict.fromkeys(str(key) for key in unit_keys))
        if idempotency_key is not None:
            job_id = f"job-{sha256_text(f'{kind}:{idempotency_key}')[:24]}"
        else:
            job_id = f"job-{uuid.uuid4().hex[:24]}"

        _, budget = self._governor.snapshot()
        resolved_profile = profile or budget.profile
        now = _utc_now()
        payload_data = payload or {}
        checkpoint: dict[str, Any] = {
            "cache_version": cache_version,
            "completed_units": [],
            "last_unit_key": None,
        }
        progress = _progress_dict(len(deduped_units), 0, 0, 0)

        with self._database._connection() as con:
            existing = con.execute("SELECT id FROM job WHERE id = ?", (job_id,)).fetchone()
            if existing is not None:
                return self._fetch_status_in_con(con, job_id)

            con.execute(
                "INSERT INTO job ("
                "id, kind, state, profile, priority, progress_json, payload_json, "
                "checkpoint_json, error_json, attempts, created_at, started_at, "
                "updated_at, finished_at"
                ") VALUES (?, ?, 'QUEUED', ?, ?, ?, ?, ?, NULL, 0, ?, NULL, ?, NULL)",
                (
                    job_id,
                    kind,
                    resolved_profile,
                    priority,
                    canonical_json(progress),
                    canonical_json(payload_data),
                    canonical_json(checkpoint),
                    now,
                    now,
                ),
            )
            for unit_key in deduped_units:
                con.execute(
                    "INSERT INTO job_unit (job_id, unit_key, state, attempts, result_json, "
                    "updated_at) VALUES (?, ?, 'PENDING', 0, NULL, ?)",
                    (job_id, unit_key, now),
                )
            append_event(
                con,
                actor=actor,
                event_type="JOB_CREATED",
                entity_type="job",
                entity_id=job_id,
                payload={
                    "kind": kind,
                    "profile": resolved_profile,
                    "unit_count": len(deduped_units),
                    "cache_version": cache_version,
                },
                ts_utc=now,
            )
            return self._fetch_status_in_con(con, job_id)

    def _recompute_progress(
        self, con: sqlite3.Connection, job_id: str, cache_version: str, last_unit: str | None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        rows = con.execute(
            "SELECT unit_key, state FROM job_unit WHERE job_id = ? ORDER BY rowid ASC",
            (job_id,),
        ).fetchall()
        completed_keys = [str(r["unit_key"]) for r in rows if str(r["state"]) == "COMPLETE"]
        needs_human = sum(1 for r in rows if str(r["state"]) == "NEEDS_HUMAN")
        failed = sum(1 for r in rows if str(r["state"]) == "FAILED")
        progress = _progress_dict(len(rows), len(completed_keys), needs_human, failed)
        checkpoint = {
            "cache_version": cache_version,
            "completed_units": completed_keys,
            "last_unit_key": last_unit,
        }
        return progress, checkpoint

    def run(
        self,
        job_id: str,
        handler: UnitHandler,
        *,
        heavy: bool = False,
        cache_version: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Execute remaining units, checkpointing each unit before advancing."""
        status = self.get_status(job_id)
        if status["state"] in _TERMINAL_STATES or status["state"] == "PAUSED_BY_USER":
            return status

        was_paused_low_mem = status["state"] == "PAUSED_LOW_MEMORY"
        decision = (
            self._governor.acquire_heavy_slot(job_id)
            if heavy
            else self._governor.check_admission(job_id, heavy=False)
        )
        if not decision.allowed:
            if decision.state == "PAUSED_LOW_MEMORY":
                now = _utc_now()
                with self._database._connection() as con:
                    con.execute(
                        "UPDATE job SET state = 'PAUSED_LOW_MEMORY', updated_at = ?, "
                        "error_json = ? WHERE id = ?",
                        (
                            now,
                            canonical_json(
                                {"state": decision.state, "reason": decision.reason}
                            ),
                            job_id,
                        ),
                    )
                    if not was_paused_low_mem:
                        append_event(
                            con,
                            actor=actor,
                            event_type="JOB_PAUSED",
                            entity_type="job",
                            entity_id=job_id,
                            payload={"reason": decision.reason, "state": "PAUSED_LOW_MEMORY"},
                            ts_utc=now,
                        )
                    return self._fetch_status_in_con(con, job_id)
            return status

        try:
            now = _utc_now()
            checkpoint = dict(status["checkpoint"])
            stored_cache_version = str(checkpoint.get("cache_version", "v1"))
            active_cache_version = cache_version or stored_cache_version
            payload_data = dict(status["payload"])

            with self._database._connection() as con:
                if active_cache_version != stored_cache_version:
                    con.execute(
                        "UPDATE job_unit SET state = 'PENDING', result_json = NULL, updated_at = ? "
                        "WHERE job_id = ?",
                        (now, job_id),
                    )
                if was_paused_low_mem:
                    append_event(
                        con,
                        actor=actor,
                        event_type="JOB_RESUMED",
                        entity_type="job",
                        entity_id=job_id,
                        payload={"previous_state": "PAUSED_LOW_MEMORY"},
                        ts_utc=now,
                    )
                started_at = status["started_at"] or now
                progress, new_checkpoint = self._recompute_progress(
                    con, job_id, active_cache_version, checkpoint.get("last_unit_key")
                )
                con.execute(
                    "UPDATE job SET state = 'RUNNING', attempts = attempts + 1, "
                    "started_at = ?, updated_at = ?, error_json = NULL, "
                    "progress_json = ?, checkpoint_json = ? WHERE id = ?",
                    (
                        started_at,
                        now,
                        canonical_json(progress),
                        canonical_json(new_checkpoint),
                        job_id,
                    ),
                )
                unit_rows = con.execute(
                    "SELECT unit_key, state FROM job_unit WHERE job_id = ? ORDER BY rowid ASC",
                    (job_id,),
                ).fetchall()

            last_unit_key: str | None = new_checkpoint.get("last_unit_key")
            had_needs_human = False

            for unit_row in unit_rows:
                unit_key = str(unit_row["unit_key"])
                unit_state = str(unit_row["state"])
                if unit_state == "COMPLETE":
                    continue

                # Cooperative pause / cancel check before each unit.
                current = self.get_status(job_id)
                if current["state"] in {"CANCELLED", "PAUSED_BY_USER"}:
                    return current

                adm = self._governor.check_admission(job_id, heavy=heavy)
                if not adm.allowed and adm.state == "PAUSED_LOW_MEMORY":
                    pause_ts = _utc_now()
                    with self._database._connection() as con:
                        progress, ckpt = self._recompute_progress(
                            con, job_id, active_cache_version, last_unit_key
                        )
                        con.execute(
                            "UPDATE job SET state = 'PAUSED_LOW_MEMORY', updated_at = ?, "
                            "progress_json = ?, checkpoint_json = ?, error_json = ? WHERE id = ?",
                            (
                                pause_ts,
                                canonical_json(progress),
                                canonical_json(ckpt),
                                canonical_json({"state": adm.state, "reason": adm.reason}),
                                job_id,
                            ),
                        )
                        append_event(
                            con,
                            actor=actor,
                            event_type="JOB_PAUSED",
                            entity_type="job",
                            entity_id=job_id,
                            payload={"reason": adm.reason, "state": "PAUSED_LOW_MEMORY"},
                            ts_utc=pause_ts,
                        )
                        return self._fetch_status_in_con(con, job_id)

                start_unit_ts = _utc_now()
                with self._database._connection() as con:
                    con.execute(
                        "UPDATE job_unit SET state = 'RUNNING', attempts = attempts + 1, "
                        "updated_at = ? WHERE job_id = ? AND unit_key = ?",
                        (start_unit_ts, job_id, unit_key),
                    )

                try:
                    result = handler(
                        unit_key,
                        {
                            "job_id": job_id,
                            "payload": payload_data,
                            "cache_version": active_cache_version,
                        },
                    )
                except UnitNeedsHumanError as exc:
                    had_needs_human = True
                    unit_ts = _utc_now()
                    last_unit_key = unit_key
                    with self._database._connection() as con:
                        con.execute(
                            "UPDATE job_unit SET state = 'NEEDS_HUMAN', result_json = ?, "
                            "updated_at = ? WHERE job_id = ? AND unit_key = ?",
                            (canonical_json({"reason": str(exc)}), unit_ts, job_id, unit_key),
                        )
                        progress, ckpt = self._recompute_progress(
                            con, job_id, active_cache_version, last_unit_key
                        )
                        con.execute(
                            "UPDATE job SET progress_json = ?, checkpoint_json = ?, updated_at = ? "
                            "WHERE id = ?",
                            (canonical_json(progress), canonical_json(ckpt), unit_ts, job_id),
                        )
                    continue
                except Exception as exc:
                    fail_ts = _utc_now()
                    err = {"unit_key": unit_key, "type": type(exc).__name__, "message": str(exc)}
                    with self._database._connection() as con:
                        con.execute(
                            "UPDATE job_unit SET state = 'FAILED', result_json = ?, updated_at = ? "
                            "WHERE job_id = ? AND unit_key = ?",
                            (canonical_json(err), fail_ts, job_id, unit_key),
                        )
                        progress, ckpt = self._recompute_progress(
                            con, job_id, active_cache_version, last_unit_key
                        )
                        con.execute(
                            "UPDATE job SET state = 'FAILED_SAFE', error_json = ?, "
                            "progress_json = ?, checkpoint_json = ?, updated_at = ?, "
                            "finished_at = ? WHERE id = ?",
                            (
                                canonical_json(err),
                                canonical_json(progress),
                                canonical_json(ckpt),
                                fail_ts,
                                fail_ts,
                                job_id,
                            ),
                        )
                        append_event(
                            con,
                            actor=actor,
                            event_type="JOB_FAILED",
                            entity_type="job",
                            entity_id=job_id,
                            payload=err,
                            ts_utc=fail_ts,
                        )
                        return self._fetch_status_in_con(con, job_id)

                # Persist unit completion + job checkpoint BEFORE advancing to next unit.
                done_ts = _utc_now()
                last_unit_key = unit_key
                with self._database._connection() as con:
                    con.execute(
                        "UPDATE job_unit SET state = 'COMPLETE', result_json = ?, updated_at = ? "
                        "WHERE job_id = ? AND unit_key = ?",
                        (canonical_json(result), done_ts, job_id, unit_key),
                    )
                    progress, ckpt = self._recompute_progress(
                        con, job_id, active_cache_version, last_unit_key
                    )
                    con.execute(
                        "UPDATE job SET progress_json = ?, checkpoint_json = ?, updated_at = ? "
                        "WHERE id = ?",
                        (canonical_json(progress), canonical_json(ckpt), done_ts, job_id),
                    )

            finish_ts = _utc_now()
            with self._database._connection() as con:
                progress, ckpt = self._recompute_progress(
                    con, job_id, active_cache_version, last_unit_key
                )
                has_needs_human = had_needs_human or int(progress["needs_human_units"]) > 0
                final_state = "PARTIAL_NEEDS_HUMAN" if has_needs_human else "COMPLETE"
                con.execute(
                    "UPDATE job SET state = ?, progress_json = ?, checkpoint_json = ?, "
                    "updated_at = ?, finished_at = ? WHERE id = ?",
                    (
                        final_state,
                        canonical_json(progress),
                        canonical_json(ckpt),
                        finish_ts,
                        finish_ts,
                        job_id,
                    ),
                )
                append_event(
                    con,
                    actor=actor,
                    event_type="JOB_COMPLETED",
                    entity_type="job",
                    entity_id=job_id,
                    payload={"state": final_state, "progress": progress},
                    ts_utc=finish_ts,
                )
                return self._fetch_status_in_con(con, job_id)
        finally:
            if heavy:
                self._governor.release_heavy_slot(job_id)

    def pause(self, job_id: str, *, actor: str = "user") -> dict[str, Any]:
        """Pause a queued, running, or low-memory-paused job."""
        now = _utc_now()
        with self._database._connection() as con:
            current = self._fetch_status_in_con(con, job_id)
            if current["state"] in _TERMINAL_STATES:
                return current
            if current["state"] == "PAUSED_BY_USER":
                return current
            con.execute(
                "UPDATE job SET state = 'PAUSED_BY_USER', updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            append_event(
                con,
                actor=actor,
                event_type="JOB_PAUSED",
                entity_type="job",
                entity_id=job_id,
                payload={"previous_state": current["state"], "state": "PAUSED_BY_USER"},
                ts_utc=now,
            )
            return self._fetch_status_in_con(con, job_id)

    def resume(self, job_id: str, *, actor: str = "user") -> dict[str, Any]:
        """Move a paused or failed-safe job back to ``QUEUED`` for resumable execution."""
        now = _utc_now()
        with self._database._connection() as con:
            current = self._fetch_status_in_con(con, job_id)
            if current["state"] in _TERMINAL_STATES or current["state"] == "QUEUED":
                return current
            con.execute(
                "UPDATE job SET state = 'QUEUED', updated_at = ?, finished_at = NULL WHERE id = ?",
                (now, job_id),
            )
            append_event(
                con,
                actor=actor,
                event_type="JOB_RESUMED",
                entity_type="job",
                entity_id=job_id,
                payload={"previous_state": current["state"], "state": "QUEUED"},
                ts_utc=now,
            )
            return self._fetch_status_in_con(con, job_id)

    def cancel(self, job_id: str, *, actor: str = "user") -> dict[str, Any]:
        """Cancel a non-terminal job cleanly while preserving completed unit checkpoints."""
        now = _utc_now()
        with self._database._connection() as con:
            current = self._fetch_status_in_con(con, job_id)
            if current["state"] in _TERMINAL_STATES:
                return current
            con.execute(
                "UPDATE job SET state = 'CANCELLED', updated_at = ?, finished_at = ? WHERE id = ?",
                (now, now, job_id),
            )
            append_event(
                con,
                actor=actor,
                event_type="JOB_CANCELLED",
                entity_type="job",
                entity_id=job_id,
                payload={"previous_state": current["state"], "state": "CANCELLED"},
                ts_utc=now,
            )
            return self._fetch_status_in_con(con, job_id)
