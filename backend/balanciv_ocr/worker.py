"""Spawned subprocess OCR worker with 250ms RSS watchdog, retry-lite & crash-safe resume."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import psutil  # type: ignore[import-untyped]

from balanciv.db.audit import append_event
from balanciv.governor import ResourceGovernor, RssWatchdog
from balanciv.kernel.ids import canonical_json
from balanciv_ocr.contracts import OcrJobStatus, OcrPageState

MSG_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    """Resource Governor caps for the spawned OCR worker."""

    rss_cap_mb: int = 1500
    floor_ram_mb: int = 1000
    hysteresis_mb: int = 300
    page_timeout_s: float = 45.0
    restart_every_pages: int = 25
    watchdog_interval_s: float = 0.25
    lite_dpi: int = 150
    standard_dpi: int = 200
    idle_unload_s: float = 60.0


def _lower_process_priority() -> None:
    try:
        proc = psutil.Process(os.getpid())
        if os.name == "nt":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)
    except Exception:
        pass


def _worker_main(conn: Connection, mode: str) -> None:
    """Spawned child entrypoint communicating strictly via versioned JSON over pipe."""
    _lower_process_priority()
    try:
        while True:
            if not conn.poll(timeout=1.0):
                conn.send(
                    {
                        "schema_version": MSG_SCHEMA_VERSION,
                        "type": "heartbeat",
                        "ts": time.time(),
                    }
                )
                continue
            raw_msg = conn.recv()
            msg = json.loads(raw_msg) if isinstance(raw_msg, str) else raw_msg
            cmd = msg.get("cmd")
            if cmd == "shutdown":
                conn.send({"schema_version": MSG_SCHEMA_VERSION, "type": "bye"})
                return
            if cmd == "ping":
                conn.send({"schema_version": MSG_SCHEMA_VERSION, "type": "pong", "mode": mode})
                continue
            if cmd == "process_page":
                page_no = int(msg["page_no"])
                dpi = int(msg.get("dpi", 200))
                if mode == "fake_oom":
                    # Deterministically allocate memory beyond tight test cap.
                    _ = bytearray(int(msg.get("alloc_mb", 64)) * 1024 * 1024)
                    time.sleep(0.6)
                elif mode == "fake_hang":
                    time.sleep(float(msg.get("sleep_s", 10.0)))
                elif mode == "fake_crash":
                    os._exit(9)
                conn.send(
                    json.dumps(
                        {
                            "schema_version": MSG_SCHEMA_VERSION,
                            "type": "page_done",
                            "page_no": page_no,
                            "dpi": dpi,
                            "page_type": "OTHER",
                            "quality_score": 0.9,
                            "state": "PAGE_NEEDS_HUMAN",
                        }
                    )
                )
    except EOFError:
        return
    except Exception as exc:
        try:
            conn.send(
                json.dumps(
                    {
                        "schema_version": MSG_SCHEMA_VERSION,
                        "type": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            )
        except Exception:
            pass
    finally:
        conn.close()


class SpawnedOcrWorkerRunner:
    """Supervises a ``spawn`` OCR worker enforcing RSS cap, timeout, restart & crash-safe resume."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        config: WorkerConfig | None = None,
        governor: ResourceGovernor | None = None,
        worker_mode: str = "fake_ok",
    ) -> None:
        self._db_path = Path(db_path)
        self.config = config if config is not None else WorkerConfig()
        self._governor = (
            governor
            if governor is not None
            else ResourceGovernor(
                floor_mb=self.config.floor_ram_mb,
                hysteresis_mb=self.config.hysteresis_mb,
            )
        )
        self._worker_mode = worker_mode
        self._ctx = mp.get_context("spawn")
        self._proc: mp.process.BaseProcess | None = None
        self._parent_conn: Any = None
        self._pages_since_start = 0
        self.restart_count = 0

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._db_path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout = 10000")
        con.execute("PRAGMA foreign_keys = ON")
        return con

    def _start_worker(self) -> None:
        self._stop_worker()
        parent_conn, child_conn = self._ctx.Pipe(duplex=True)
        proc = self._ctx.Process(
            target=_worker_main,
            args=(child_conn, self._worker_mode),
            daemon=True,
        )
        proc.start()
        child_conn.close()
        self._proc = proc
        self._parent_conn = parent_conn
        self._pages_since_start = 0
        self.restart_count += 1

    def _stop_worker(self) -> None:
        if self._parent_conn is not None:
            try:
                self._parent_conn.send(json.dumps({"cmd": "shutdown"}))
            except Exception:
                pass
            try:
                self._parent_conn.close()
            except Exception:
                pass
            self._parent_conn = None
        if self._proc is not None:
            if self._proc.is_alive():
                self._proc.terminate()
                self._proc.join(timeout=2.0)
            if self._proc.is_alive() and self._proc.pid is not None:
                try:
                    psutil.Process(self._proc.pid).kill()
                except psutil.NoSuchProcess:
                    pass
            self._proc = None

    def run_job(
        self,
        job_id: str,
        *,
        alloc_mb: int = 0,
        sleep_s: float = 0.0,
    ) -> OcrJobStatus:
        """Process all pending pages crash-safely with watchdog & admission control."""
        cfg = self.config
        try:
            con = self._connect()
            try:
                pending = [
                    (int(r[0]), str(r[1]), int(r[2]))
                    for r in con.execute(
                        "SELECT page_no, state, attempts FROM ocr_page WHERE job_id = ? "
                        "AND state IN ('PAGE_PENDING', 'PAGE_FAILED_RETRY_LITE') "
                        "ORDER BY page_no ASC",
                        (job_id,),
                    ).fetchall()
                ]
                con.execute(
                    "UPDATE ocr_job SET state = 'RUNNING', "
                    "started_at = COALESCE(started_at, ?) WHERE id = ?",
                    (datetime.now(UTC).isoformat(), job_id),
                )
                con.commit()
            finally:
                con.close()

            for page_no, page_state, attempts in pending:
                adm = self._governor.check_admission(job_id, heavy=False)
                if not adm.allowed and adm.state == "PAUSED_LOW_MEMORY":
                    con = self._connect()
                    try:
                        con.execute(
                            "UPDATE ocr_job SET state = 'PAUSED_LOW_MEMORY' WHERE id = ?",
                            (job_id,),
                        )
                        con.commit()
                    finally:
                        con.close()
                    return self._read_status(job_id)

                if self._proc is None or not self._proc.is_alive() or (
                    self._pages_since_start >= cfg.restart_every_pages
                ):
                    self._start_worker()

                dpi = cfg.lite_dpi if page_state == "PAGE_FAILED_RETRY_LITE" else cfg.standard_dpi
                ok, reason, peak_mb = self._execute_single_page(
                    page_no=page_no, dpi=dpi, alloc_mb=alloc_mb, sleep_s=sleep_s
                )
                con = self._connect()
                try:
                    if ok:
                        con.execute(
                            "UPDATE ocr_page SET state = 'PAGE_NEEDS_HUMAN', "
                            "attempts = attempts + 1, peak_rss_mb = ? "
                            "WHERE job_id = ? AND page_no = ?",
                            (int(round(peak_mb)), job_id, page_no),
                        )
                        self._pages_since_start += 1
                    elif attempts == 0 and page_state == "PAGE_PENDING":
                        # First failure -> mark retry-lite and retry once cleanly.
                        con.execute(
                            "UPDATE ocr_page SET state = 'PAGE_FAILED_RETRY_LITE', "
                            "attempts = attempts + 1, peak_rss_mb = ? "
                            "WHERE job_id = ? AND page_no = ?",
                            (int(round(peak_mb)), job_id, page_no),
                        )
                        con.commit()
                        self._start_worker()
                        ok2, reason2, peak2 = self._execute_single_page(
                            page_no=page_no,
                            dpi=cfg.lite_dpi,
                            alloc_mb=alloc_mb,
                            sleep_s=sleep_s,
                        )
                        if ok2:
                            con.execute(
                                "UPDATE ocr_page SET state = 'PAGE_NEEDS_HUMAN', "
                                "attempts = attempts + 1, peak_rss_mb = ? "
                                "WHERE job_id = ? AND page_no = ?",
                                (int(round(peak2)), job_id, page_no),
                            )
                        else:
                            self._mark_budget_exceeded(con, job_id, page_no, reason2, peak2)
                    else:
                        self._mark_budget_exceeded(con, job_id, page_no, reason, peak_mb)
                    con.commit()
                finally:
                    con.close()

            con = self._connect()
            try:
                states = [
                    str(r[0])
                    for r in con.execute(
                        "SELECT state FROM ocr_page WHERE job_id = ?", (job_id,)
                    ).fetchall()
                ]
                final_state = (
                    "COMPLETE"
                    if (states and all(s == "PAGE_RESOLVED" for s in states))
                    else "PARTIAL_NEEDS_HUMAN"
                )
                con.execute(
                    "UPDATE ocr_job SET state = ?, finished_at = ? WHERE id = ?",
                    (final_state, datetime.now(UTC).isoformat(), job_id),
                )
                con.commit()
            finally:
                con.close()
            return self._read_status(job_id)
        finally:
            self._stop_worker()

    def _execute_single_page(
        self,
        *,
        page_no: int,
        dpi: int,
        alloc_mb: int,
        sleep_s: float,
    ) -> tuple[bool, str, float]:
        assert self._proc is not None and self._parent_conn is not None
        pid = self._proc.pid
        assert pid is not None
        exceeded_flag: list[float] = []

        def _kill_on_cap(rss_mb: float) -> None:
            exceeded_flag.append(rss_mb)
            try:
                psutil.Process(pid).terminate()
            except psutil.NoSuchProcess:
                pass

        with RssWatchdog(
            rss_cap_mb=self.config.rss_cap_mb,
            pid=pid,
            interval_s=self.config.watchdog_interval_s,
            on_exceeded=_kill_on_cap,
        ) as dog:
            try:
                self._parent_conn.send(
                    json.dumps(
                        {
                            "schema_version": MSG_SCHEMA_VERSION,
                            "cmd": "process_page",
                            "page_no": page_no,
                            "dpi": dpi,
                            "alloc_mb": alloc_mb,
                            "sleep_s": sleep_s,
                        }
                    )
                )
                deadline = time.monotonic() + self.config.page_timeout_s
                while time.monotonic() < deadline:
                    if exceeded_flag:
                        self._stop_worker()
                        return (
                            False,
                            f"RSS cap exceeded ({exceeded_flag[0]:.1f} MB)",
                            dog.peak_rss_mb,
                        )
                    if not self._proc.is_alive():
                        self._stop_worker()
                        return False, "Worker process exited unexpectedly", dog.peak_rss_mb
                    if self._parent_conn.poll(timeout=0.1):
                        raw = self._parent_conn.recv()
                        payload = json.loads(raw) if isinstance(raw, str) else raw
                        if payload.get("type") == "heartbeat":
                            continue
                        if payload.get("type") == "page_done":
                            return True, "ok", dog.peak_rss_mb
                        return False, str(payload.get("error", "worker_error")), dog.peak_rss_mb
                self._stop_worker()
                return False, f"Per-page timeout ({self.config.page_timeout_s}s)", dog.peak_rss_mb
            except (EOFError, OSError, BrokenPipeError) as exc:
                self._stop_worker()
                return False, f"Worker pipe failed: {type(exc).__name__}", dog.peak_rss_mb

    def _mark_budget_exceeded(
        self,
        con: sqlite3.Connection,
        job_id: str,
        page_no: int,
        reason: str,
        peak_mb: float,
    ) -> None:
        con.execute(
            "UPDATE ocr_page SET state = 'PAGE_NEEDS_HUMAN', attempts = attempts + 1, "
            "peak_rss_mb = ? WHERE job_id = ? AND page_no = ?",
            (int(round(peak_mb)), job_id, page_no),
        )
        now = datetime.now(UTC).isoformat()
        con.execute(
            "INSERT INTO ocr_flag ("
            "id, job_id, scope, target_id, code, severity, detail_json, created_at, state"
            ") VALUES (?, ?, 'PAGE', ?, 'BUDGET_EXCEEDED', 'ERROR', ?, ?, 'OPEN')",
            (
                f"flg_{uuid.uuid4().hex[:20]}",
                job_id,
                str(page_no),
                canonical_json({"reason": reason, "peak_rss_mb": round(peak_mb, 1)}),
                now,
            ),
        )
        append_event(
            con,
            actor="watchdog",
            event_type="OCR_BUDGET_EXCEEDED",
            entity_type="ocr_job",
            entity_id=job_id,
            payload={"page_no": page_no, "reason": reason, "peak_rss_mb": round(peak_mb, 1)},
            ts_utc=now,
        )

    def _read_status(self, job_id: str) -> OcrJobStatus:
        con = self._connect()
        try:
            jrow = con.execute(
                "SELECT id, document_id, state, profile, priority, created_at, "
                "started_at, finished_at FROM ocr_job WHERE id = ?",
                (job_id,),
            ).fetchone()
            p_rows = con.execute(
                "SELECT page_no, state FROM ocr_page WHERE job_id = ? ORDER BY page_no ASC",
                (job_id,),
            ).fetchall()
            open_flags = int(
                con.execute(
                    "SELECT COUNT(*) FROM ocr_flag WHERE job_id = ? AND state = 'OPEN'",
                    (job_id,),
                ).fetchone()[0]
            )
        finally:
            con.close()
        pages: dict[int, OcrPageState] = {int(r[0]): str(r[1]) for r in p_rows}  # type: ignore[misc]
        return OcrJobStatus(
            job_id=str(jrow[0]),
            document_id=str(jrow[1]),
            state=str(jrow[2]),  # type: ignore[arg-type]
            profile=str(jrow[3]),
            priority=str(jrow[4]),
            pages=pages,
            open_flag_count=open_flags,
            created_at=str(jrow[5]),
            started_at=str(jrow[6]) if jrow[6] is not None else None,
            finished_at=str(jrow[7]) if jrow[7] is not None else None,
        )
