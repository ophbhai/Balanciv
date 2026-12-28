"""System resource telemetry behind an injectable provider interface."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

import psutil  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

_CONSERVATIVE_FALLBACK_RAM_MB = 8192
_CONSERVATIVE_FALLBACK_AVAILABLE_MB = 2048
_CONSERVATIVE_FALLBACK_CORES = 2
_CONSERVATIVE_FALLBACK_DISK_MB = 1024


class SystemMetrics(BaseModel):
    """Point-in-time host hardware metrics used for Resource Governor decisions."""

    model_config = ConfigDict(frozen=True)

    total_ram_mb: int = Field(ge=1)
    available_ram_mb: int = Field(ge=0)
    cpu_cores: int = Field(ge=1)
    disk_free_mb: int = Field(ge=0)
    fallback: bool = False
    warning: str | None = None


@runtime_checkable
class MetricsProvider(Protocol):
    """Injectable telemetry source enabling deterministic Resource Governor tests."""

    def read(self) -> SystemMetrics: ...


def _conservative_fallback(reason: str) -> SystemMetrics:
    message = f"System metrics unavailable ({reason}); falling back to conservative standard caps."
    logger.warning(message)
    return SystemMetrics(
        total_ram_mb=_CONSERVATIVE_FALLBACK_RAM_MB,
        available_ram_mb=_CONSERVATIVE_FALLBACK_AVAILABLE_MB,
        cpu_cores=_CONSERVATIVE_FALLBACK_CORES,
        disk_free_mb=_CONSERVATIVE_FALLBACK_DISK_MB,
        fallback=True,
        warning=message,
    )


class PsutilMetricsProvider:
    """Default telemetry provider backed by ``psutil``."""

    def __init__(self, disk_path: str | Path | None = None) -> None:
        self._disk_path = str(disk_path or Path.cwd())

    def read(self) -> SystemMetrics:
        vm = psutil.virtual_memory()
        cores = psutil.cpu_count(logical=True) or _CONSERVATIVE_FALLBACK_CORES
        disk = psutil.disk_usage(self._disk_path)
        return SystemMetrics(
            total_ram_mb=max(1, int(vm.total // (1024 * 1024))),
            available_ram_mb=max(0, int(vm.available // (1024 * 1024))),
            cpu_cores=max(1, int(cores)),
            disk_free_mb=max(0, int(disk.free // (1024 * 1024))),
        )


def read_system_metrics(provider: MetricsProvider | None = None) -> SystemMetrics:
    """Read host telemetry safely, falling back to conservative caps on any failure."""
    active_provider = provider if provider is not None else PsutilMetricsProvider()
    try:
        return active_provider.read()
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return _conservative_fallback(f"{type(exc).__name__}: {exc}")
