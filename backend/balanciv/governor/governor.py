"""Resource Governor admission control, hysteresis pause/resume, and heavy-job gating."""

from __future__ import annotations

import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from balanciv.governor.metrics import MetricsProvider, SystemMetrics, read_system_metrics
from balanciv.governor.profiles import (
    DEFAULT_FLOOR_MB,
    DEFAULT_HYSTERESIS_MB,
    JobBudget,
    ProfileName,
    build_budget,
)

AdmissionState = Literal[
    "ALLOWED",
    "PAUSED_LOW_MEMORY",
    "DEFERRED_BUSY",
    "ENGINE_RAM_INSUFFICIENT",
]


class AdmissionDecision(BaseModel):
    """Result of a Resource Governor admission or engine-loading check."""

    model_config = ConfigDict(frozen=True)

    allowed: bool
    state: AdmissionState
    reason: str
    available_ram_mb: int
    required_ram_mb: int
    profile: ProfileName


class ResourceGovernor:
    """Thread-safe RAM/CPU governor serving extraction, OCR, export, and job workers."""

    def __init__(
        self,
        *,
        metrics_provider: MetricsProvider | None = None,
        server_mode: bool = False,
        server_workers: int = 2,
        server_rss_cap_mb: int = 4096,
        floor_mb: int = DEFAULT_FLOOR_MB,
        hysteresis_mb: int = DEFAULT_HYSTERESIS_MB,
    ) -> None:
        self._metrics_provider = metrics_provider
        self._server_mode = server_mode
        self._server_workers = server_workers
        self._server_rss_cap_mb = server_rss_cap_mb
        self._floor_mb = floor_mb
        self._hysteresis_mb = hysteresis_mb
        self._lock = threading.Lock()
        self._paused_low_memory = False
        self._active_heavy_jobs: set[str] = set()

    @property
    def paused_low_memory(self) -> bool:
        with self._lock:
            return self._paused_low_memory

    @property
    def active_heavy_jobs(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._active_heavy_jobs)

    def snapshot(self) -> tuple[SystemMetrics, JobBudget]:
        """Return current telemetry and the corresponding resolved ``JobBudget``."""
        metrics = read_system_metrics(self._metrics_provider)
        budget = build_budget(
            metrics,
            server_mode=self._server_mode,
            server_workers=self._server_workers,
            server_rss_cap_mb=self._server_rss_cap_mb,
            floor_mb=self._floor_mb,
            hysteresis_mb=self._hysteresis_mb,
        )
        return metrics, budget

    def check_admission(
        self,
        job_id: str | None = None,
        *,
        heavy: bool = False,
    ) -> AdmissionDecision:
        """Evaluate low-memory hysteresis and heavy-job concurrency limits."""
        metrics, budget = self.snapshot()
        with self._lock:
            if self._paused_low_memory:
                resume_threshold = self._floor_mb + self._hysteresis_mb
                if metrics.available_ram_mb < resume_threshold:
                    return AdmissionDecision(
                        allowed=False,
                        state="PAUSED_LOW_MEMORY",
                        reason=(
                            f"Available RAM ({metrics.available_ram_mb} MB) is below "
                            f"resume threshold ({resume_threshold} MB)."
                        ),
                        available_ram_mb=metrics.available_ram_mb,
                        required_ram_mb=resume_threshold,
                        profile=budget.profile,
                    )
                self._paused_low_memory = False
            elif metrics.available_ram_mb < self._floor_mb:
                self._paused_low_memory = True
                return AdmissionDecision(
                    allowed=False,
                    state="PAUSED_LOW_MEMORY",
                    reason=(
                        f"Available RAM ({metrics.available_ram_mb} MB) is below "
                        f"safety floor ({self._floor_mb} MB)."
                    ),
                    available_ram_mb=metrics.available_ram_mb,
                    required_ram_mb=self._floor_mb,
                    profile=budget.profile,
                )

            if (
                heavy
                and (job_id is None or job_id not in self._active_heavy_jobs)
                and len(self._active_heavy_jobs) >= budget.max_heavy_jobs
            ):
                return AdmissionDecision(
                    allowed=False,
                    state="DEFERRED_BUSY",
                    reason=(
                        f"Heavy-job slot limit reached ({len(self._active_heavy_jobs)}/"
                        f"{budget.max_heavy_jobs}) for profile '{budget.profile}'."
                    ),
                    available_ram_mb=metrics.available_ram_mb,
                    required_ram_mb=self._floor_mb,
                    profile=budget.profile,
                )

        return AdmissionDecision(
            allowed=True,
            state="ALLOWED",
            reason="Resources within budget.",
            available_ram_mb=metrics.available_ram_mb,
            required_ram_mb=self._floor_mb,
            profile=budget.profile,
        )

    def can_load_engine(self, engine_requirement_mb: int) -> AdmissionDecision:
        """Gate heavier engines behind the ``1.5 * engine_requirement_mb`` free-RAM rule."""
        if engine_requirement_mb < 0:
            raise ValueError("engine_requirement_mb must be non-negative.")
        metrics, budget = self.snapshot()
        # Exact integer ceiling of 1.5 * engine_requirement_mb without float math.
        required_mb = (engine_requirement_mb * 3 + 1) // 2
        if metrics.available_ram_mb * 2 < engine_requirement_mb * 3:
            return AdmissionDecision(
                allowed=False,
                state="ENGINE_RAM_INSUFFICIENT",
                reason=(
                    f"Available RAM ({metrics.available_ram_mb} MB) is below "
                    f"1.5x engine requirement ({required_mb} MB)."
                ),
                available_ram_mb=metrics.available_ram_mb,
                required_ram_mb=required_mb,
                profile=budget.profile,
            )
        return AdmissionDecision(
            allowed=True,
            state="ALLOWED",
            reason="Sufficient RAM headroom to load engine.",
            available_ram_mb=metrics.available_ram_mb,
            required_ram_mb=required_mb,
            profile=budget.profile,
        )

    def acquire_heavy_slot(self, job_id: str) -> AdmissionDecision:
        """Atomically check admission and reserve a heavy-job slot for ``job_id``."""
        metrics, budget = self.snapshot()
        with self._lock:
            if self._paused_low_memory:
                resume_threshold = self._floor_mb + self._hysteresis_mb
                if metrics.available_ram_mb < resume_threshold:
                    return AdmissionDecision(
                        allowed=False,
                        state="PAUSED_LOW_MEMORY",
                        reason=(
                            f"Available RAM ({metrics.available_ram_mb} MB) is below "
                            f"resume threshold ({resume_threshold} MB)."
                        ),
                        available_ram_mb=metrics.available_ram_mb,
                        required_ram_mb=resume_threshold,
                        profile=budget.profile,
                    )
                self._paused_low_memory = False
            elif metrics.available_ram_mb < self._floor_mb:
                self._paused_low_memory = True
                return AdmissionDecision(
                    allowed=False,
                    state="PAUSED_LOW_MEMORY",
                    reason=(
                        f"Available RAM ({metrics.available_ram_mb} MB) is below "
                        f"safety floor ({self._floor_mb} MB)."
                    ),
                    available_ram_mb=metrics.available_ram_mb,
                    required_ram_mb=self._floor_mb,
                    profile=budget.profile,
                )

            if (
                job_id not in self._active_heavy_jobs
                and len(self._active_heavy_jobs) >= budget.max_heavy_jobs
            ):
                return AdmissionDecision(
                    allowed=False,
                    state="DEFERRED_BUSY",
                    reason=(
                        f"Heavy-job slot limit reached ({len(self._active_heavy_jobs)}/"
                        f"{budget.max_heavy_jobs}) for profile '{budget.profile}'."
                    ),
                    available_ram_mb=metrics.available_ram_mb,
                    required_ram_mb=self._floor_mb,
                    profile=budget.profile,
                )
            self._active_heavy_jobs.add(job_id)

        return AdmissionDecision(
            allowed=True,
            state="ALLOWED",
            reason="Heavy-job slot reserved.",
            available_ram_mb=metrics.available_ram_mb,
            required_ram_mb=self._floor_mb,
            profile=budget.profile,
        )

    def release_heavy_slot(self, job_id: str) -> None:
        """Release a previously reserved heavy-job slot (idempotent)."""
        with self._lock:
            self._active_heavy_jobs.discard(job_id)

    def status_payload(self) -> dict[str, Any]:
        """Serialize current resource status for ``GET /api/system/resources``."""
        metrics, budget = self.snapshot()
        with self._lock:
            paused = self._paused_low_memory
            active_heavy = sorted(self._active_heavy_jobs)
        return {
            "profile": budget.profile,
            "total_ram_mb": metrics.total_ram_mb,
            "available_ram_mb": metrics.available_ram_mb,
            "cpu_cores": metrics.cpu_cores,
            "disk_free_mb": metrics.disk_free_mb,
            "fallback": metrics.fallback,
            "warning": metrics.warning,
            "paused_low_memory": paused,
            "active_heavy_jobs": active_heavy,
            "budget": budget.model_dump(),
        }
