"""Hardware resource profiles and canonical ``JobBudget`` construction."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from balanciv.governor.metrics import SystemMetrics

ProfileName = Literal["lite", "standard", "plus", "server"]

DEFAULT_FLOOR_MB = 1024
DEFAULT_HYSTERESIS_MB = 256
_LITE_TOTAL_RAM_THRESHOLD_MB = 6144
_PLUS_TOTAL_RAM_THRESHOLD_MB = 16384


class JobBudget(BaseModel):
    """Per-job resource cap passed to heavy extraction/OCR workers."""

    model_config = ConfigDict(frozen=True)

    profile: ProfileName
    workers: int = Field(ge=1)
    rss_cap_mb: int = Field(ge=256)
    floor_mb: int = Field(default=DEFAULT_FLOOR_MB, ge=128)
    hysteresis_mb: int = Field(default=DEFAULT_HYSTERESIS_MB, ge=0)
    page_timeout_s: int = Field(default=45, ge=1)
    worker_restart_every: int = Field(default=25, ge=1)
    idle_unload_s: int = Field(default=60, ge=1)
    onnx_threads: int = Field(ge=1)
    enable_cpu_mem_arena: bool = False
    max_batch_pixel_width: int = Field(default=1024, ge=256)
    max_heavy_jobs: int = Field(default=1, ge=1)
    sequential_engines: bool = True


def select_profile(
    metrics: SystemMetrics,
    *,
    server_mode: bool = False,
    floor_mb: int = DEFAULT_FLOOR_MB,
) -> ProfileName:
    """Select the safest hardware profile for the observed host metrics."""
    if metrics.fallback:
        return "standard"
    if server_mode:
        return "server"
    if metrics.total_ram_mb < _LITE_TOTAL_RAM_THRESHOLD_MB or metrics.available_ram_mb < floor_mb:
        return "lite"
    if metrics.total_ram_mb >= _PLUS_TOTAL_RAM_THRESHOLD_MB:
        return "plus"
    return "standard"


def build_budget(
    metrics: SystemMetrics,
    *,
    profile: ProfileName | None = None,
    server_mode: bool = False,
    server_workers: int = 2,
    server_rss_cap_mb: int = 4096,
    floor_mb: int = DEFAULT_FLOOR_MB,
    hysteresis_mb: int = DEFAULT_HYSTERESIS_MB,
) -> JobBudget:
    """Build a ``JobBudget`` tailored to the resolved or explicitly requested profile."""
    resolved: ProfileName = (
        profile
        if profile is not None
        else select_profile(metrics, server_mode=server_mode, floor_mb=floor_mb)
    )
    onnx_threads = max(1, min(2, metrics.cpu_cores - 2))

    if resolved == "lite":
        return JobBudget(
            profile="lite",
            workers=1,
            rss_cap_mb=900,
            floor_mb=floor_mb,
            hysteresis_mb=hysteresis_mb,
            onnx_threads=onnx_threads,
            max_heavy_jobs=1,
            sequential_engines=True,
        )
    if resolved == "plus":
        return JobBudget(
            profile="plus",
            workers=2,
            rss_cap_mb=4096,
            floor_mb=floor_mb,
            hysteresis_mb=hysteresis_mb,
            onnx_threads=onnx_threads,
            max_heavy_jobs=2,
            sequential_engines=False,
        )
    if resolved == "server":
        safe_workers = max(1, server_workers)
        return JobBudget(
            profile="server",
            workers=safe_workers,
            rss_cap_mb=max(256, server_rss_cap_mb),
            floor_mb=floor_mb,
            hysteresis_mb=hysteresis_mb,
            onnx_threads=onnx_threads,
            max_heavy_jobs=safe_workers,
            sequential_engines=False,
        )
    return JobBudget(
        profile="standard",
        workers=1,
        rss_cap_mb=1536,
        floor_mb=floor_mb,
        hysteresis_mb=hysteresis_mb,
        onnx_threads=onnx_threads,
        max_heavy_jobs=1,
        sequential_engines=True,
    )
