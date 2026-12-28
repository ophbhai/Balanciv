"""Tests for Resource Governor (RG), RssWatchdog, JobRunner, and operational API routes."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.db.audit import verify_chain
from balanciv.governor import (
    ResourceGovernor,
    RssWatchdog,
    SystemMetrics,
    build_budget,
    select_profile,
)
from balanciv.jobs import JobRunner, UnitNeedsHumanError


class _FakeMetricsProvider:
    def __init__(self, metrics: SystemMetrics | Exception) -> None:
        self.value = metrics

    def read(self) -> SystemMetrics:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def test_profiles_budget_and_metrics_fallback(caplog: pytest.LogCaptureFixture) -> None:
    lite_metrics = SystemMetrics(
        total_ram_mb=4096, available_ram_mb=2048, cpu_cores=4, disk_free_mb=10000
    )
    assert select_profile(lite_metrics) == "lite"
    lite_budget = build_budget(lite_metrics)
    assert lite_budget.workers == 1
    assert lite_budget.rss_cap_mb == 900
    assert lite_budget.onnx_threads == 2
    assert lite_budget.enable_cpu_mem_arena is False

    low_avail = SystemMetrics(
        total_ram_mb=16384, available_ram_mb=512, cpu_cores=8, disk_free_mb=10000
    )
    assert select_profile(low_avail) == "lite"

    std_metrics = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=4096, cpu_cores=6, disk_free_mb=10000
    )
    assert select_profile(std_metrics) == "standard"
    std_budget = build_budget(std_metrics)
    assert std_budget.workers == 1
    assert std_budget.rss_cap_mb == 1536
    assert std_budget.sequential_engines is True

    plus_metrics = SystemMetrics(
        total_ram_mb=32768, available_ram_mb=24000, cpu_cores=16, disk_free_mb=50000
    )
    assert select_profile(plus_metrics) == "plus"
    plus_budget = build_budget(plus_metrics)
    assert plus_budget.workers == 2
    assert plus_budget.rss_cap_mb == 4096

    server_budget = build_budget(
        plus_metrics, server_mode=True, server_workers=4, server_rss_cap_mb=8192
    )
    assert server_budget.profile == "server"
    assert server_budget.workers == 4
    assert server_budget.rss_cap_mb == 8192

    # Failing provider must warn and fall back to conservative standard caps.
    failing_gov = ResourceGovernor(metrics_provider=_FakeMetricsProvider(OSError("sensor failed")))
    with caplog.at_level("WARNING"):
        metrics, budget = failing_gov.snapshot()
    assert metrics.fallback is True
    assert budget.profile == "standard"
    assert budget.onnx_threads == 1
    assert "falling back" in (metrics.warning or "").lower()


def test_governor_hysteresis_engine_gate_and_heavy_job_mutex() -> None:
    provider = _FakeMetricsProvider(
        SystemMetrics(total_ram_mb=8192, available_ram_mb=1500, cpu_cores=8, disk_free_mb=10000)
    )
    gov = ResourceGovernor(metrics_provider=provider, floor_mb=1024, hysteresis_mb=256)

    assert gov.check_admission().allowed is True

    # Drop below floor -> PAUSED_LOW_MEMORY
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=900, cpu_cores=8, disk_free_mb=10000
    )
    paused = gov.check_admission()
    assert paused.allowed is False
    assert paused.state == "PAUSED_LOW_MEMORY"
    assert gov.paused_low_memory is True

    # Recover above floor (1024) but STILL below floor+hysteresis (1280) -> stays paused!
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=1200, cpu_cores=8, disk_free_mb=10000
    )
    still_paused = gov.check_admission()
    assert still_paused.allowed is False
    assert still_paused.state == "PAUSED_LOW_MEMORY"

    # Recover to >= 1280 -> resumes cleanly.
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=1280, cpu_cores=8, disk_free_mb=10000
    )
    resumed = gov.check_admission()
    assert resumed.allowed is True
    assert gov.paused_low_memory is False

    # Heavier engine 1.5x rule: engine needs 1000 MB -> requires 1500 MB free.
    assert gov.can_load_engine(1000).allowed is False
    assert gov.can_load_engine(1000).required_ram_mb == 1500
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=1500, cpu_cores=8, disk_free_mb=10000
    )
    assert gov.can_load_engine(1000).allowed is True

    # Standard profile allows max 1 heavy job at a time.
    assert gov.acquire_heavy_slot("job-a").allowed is True
    blocked = gov.acquire_heavy_slot("job-b")
    assert blocked.allowed is False
    assert blocked.state == "DEFERRED_BUSY"
    gov.release_heavy_slot("job-a")
    assert gov.acquire_heavy_slot("job-b").allowed is True
    gov.release_heavy_slot("job-b")


def test_rss_watchdog_invokes_callback_on_exceed() -> None:
    triggered = threading.Event()
    observed: list[float] = []
    samples = iter([100.0, 250.0, 1200.0, 1400.0])

    def _sample(_pid: int) -> float:
        return next(samples, 1400.0)

    def _on_exceeded(rss_mb: float) -> None:
        observed.append(rss_mb)
        triggered.set()

    with RssWatchdog(
        rss_cap_mb=900,
        interval_s=0.02,
        rss_sampler=_sample,
        on_exceeded=_on_exceeded,
    ) as dog:
        assert triggered.wait(timeout=1.5)
        time.sleep(0.05)

    assert dog.exceeded is True
    assert dog.exceeded_rss_mb == 1200.0
    assert observed == [1200.0]
    assert dog.peak_rss_mb >= 1200.0


def test_job_runner_idempotency_crash_resume_and_audit_chain(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db = Database(db_path)
    with db._connection() as con:
        mig = con.execute("SELECT name FROM schema_migrations WHERE version = 2").fetchone()
        assert mig is not None and str(mig["name"]) == "p2_jobs"

    provider = _FakeMetricsProvider(
        SystemMetrics(total_ram_mb=8192, available_ram_mb=4096, cpu_cores=8, disk_free_mb=10000)
    )
    gov = ResourceGovernor(metrics_provider=provider)
    runner = JobRunner(db, gov)

    # Idempotent submission returns identical job_id with zero duplicate audit rows.
    first = runner.submit(
        kind="ocr_batch",
        unit_keys=["p1", "p2", "p3"],
        payload={"doc": "annual.pdf"},
        idempotency_key="idem-123",
    )
    second = runner.submit(
        kind="ocr_batch",
        unit_keys=["p1", "p2", "p3"],
        payload={"doc": "annual.pdf"},
        idempotency_key="idem-123",
    )
    assert first["id"] == second["id"]

    executed: list[str] = []

    def _crash_on_p2(unit_key: str, _ctx: dict[str, Any]) -> dict[str, str]:
        executed.append(unit_key)
        if unit_key == "p2":
            raise RuntimeError("simulated worker crash")
        return {"page": unit_key}

    failed = runner.run(first["id"], _crash_on_p2, heavy=True)
    assert failed["state"] == "FAILED_SAFE"
    assert failed["checkpoint"]["completed_units"] == ["p1"]
    assert executed == ["p1", "p2"]

    # Simulate process restart with fresh Database + JobRunner instances.
    db_restarted = Database(db_path)
    runner_restarted = JobRunner(db_restarted, ResourceGovernor(metrics_provider=provider))
    executed.clear()

    def _succeed(unit_key: str, _ctx: dict[str, Any]) -> dict[str, str]:
        executed.append(unit_key)
        return {"page": unit_key}

    resumed = runner_restarted.resume(first["id"])
    assert resumed["state"] == "QUEUED"
    completed = runner_restarted.run(first["id"], _succeed, heavy=True)
    assert completed["state"] == "COMPLETE"
    # p1 MUST be skipped on resume (zero duplicate execution).
    assert executed == ["p2", "p3"]
    assert completed["progress"]["completed_units"] == 3

    # Cache version bump forces recomputation cleanly.
    executed.clear()
    rebuilt = runner_restarted.run(first["id"], _succeed, cache_version="v2")
    assert rebuilt["state"] == "COMPLETE"
    assert executed == []  # terminal COMPLETE job stays immutable unless explicitly reset

    # Partial needs human flow.
    partial_job = runner_restarted.submit(kind="ocr_review", unit_keys=["a", "b"])

    def _needs_human(unit_key: str, _ctx: dict[str, Any]) -> dict[str, str]:
        if unit_key == "b":
            raise UnitNeedsHumanError("BUDGET_EXCEEDED")
        return {"ok": unit_key}

    partial = runner_restarted.run(partial_job["id"], _needs_human)
    assert partial["state"] == "PARTIAL_NEEDS_HUMAN"
    assert partial["progress"]["needs_human_units"] == 1

    # Verify audit chain integrity and recorded event types.
    with db_restarted._connection() as con:
        assert verify_chain(con) is None
        event_types = {
            str(r[0])
            for r in con.execute(
                "SELECT event_type FROM audit_event WHERE entity_id = ?", (first["id"],)
            ).fetchall()
        }
    assert {"JOB_CREATED", "JOB_FAILED", "JOB_RESUMED", "JOB_COMPLETED"} <= event_types


def test_job_runner_low_memory_pause_resume_and_cancel(tmp_path: Path) -> None:
    db = Database(tmp_path / "mem.db")
    provider = _FakeMetricsProvider(
        SystemMetrics(total_ram_mb=8192, available_ram_mb=2048, cpu_cores=8, disk_free_mb=10000)
    )
    gov = ResourceGovernor(metrics_provider=provider, floor_mb=1024, hysteresis_mb=256)
    runner = JobRunner(db, gov)

    job = runner.submit(kind="ocr_pages", unit_keys=["u1", "u2", "u3"])
    seen: list[str] = []

    def _drop_ram(unit_key: str, _ctx: dict[str, Any]) -> dict[str, str]:
        seen.append(unit_key)
        if unit_key == "u1":
            provider.value = SystemMetrics(
                total_ram_mb=8192, available_ram_mb=800, cpu_cores=8, disk_free_mb=10000
            )
        return {"done": unit_key}

    paused = runner.run(job["id"], _drop_ram)
    assert paused["state"] == "PAUSED_LOW_MEMORY"
    assert paused["checkpoint"]["completed_units"] == ["u1"]
    assert seen == ["u1"]

    # Hysteresis: 1200 < 1024+256 stays paused.
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=1200, cpu_cores=8, disk_free_mb=10000
    )
    assert runner.run(job["id"], _drop_ram)["state"] == "PAUSED_LOW_MEMORY"

    # Recover RAM to 1500 -> finishes u2 and u3 without rerunning u1.
    provider.value = SystemMetrics(
        total_ram_mb=8192, available_ram_mb=1500, cpu_cores=8, disk_free_mb=10000
    )
    done = runner.run(job["id"], _drop_ram)
    assert done["state"] == "COMPLETE"
    assert seen == ["u1", "u2", "u3"]

    # Cancel flow on a new job.
    cjob = runner.submit(kind="cancel_test", unit_keys=["x1", "x2"])
    assert runner.pause(cjob["id"])["state"] == "PAUSED_BY_USER"
    assert runner.cancel(cjob["id"])["state"] == "CANCELLED"


def test_operational_api_endpoints(tmp_path: Path) -> None:
    app = create_app(tmp_path / "api_p2.db")
    runner: JobRunner = app.state.job_runner
    job = runner.submit(kind="api_smoke", unit_keys=["u1", "u2"])

    with TestClient(app) as client:
        res = client.get("/api/system/resources")
        assert res.status_code == 200
        body = res.json()
        assert body["profile"] in {"lite", "standard", "plus", "server"}
        assert body["budget"]["enable_cpu_mem_arena"] is False

        # Unknown job returns structured ERR-014 with HTTP 404.
        missing = client.get("/api/jobs/does-not-exist")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "ERR-014"
        assert client.post("/api/jobs/does-not-exist/pause").status_code == 404
        assert client.post("/api/jobs/does-not-exist/resume").status_code == 404
        assert client.post("/api/jobs/does-not-exist/cancel").status_code == 404

        # Lifecycle endpoints on a real job.
        assert client.get(f"/api/jobs/{job['id']}").json()["state"] == "QUEUED"
        assert client.post(f"/api/jobs/{job['id']}/pause").json()["state"] == "PAUSED_BY_USER"
        assert client.post(f"/api/jobs/{job['id']}/resume").json()["state"] == "QUEUED"
        assert client.post(f"/api/jobs/{job['id']}/cancel").json()["state"] == "CANCELLED"
