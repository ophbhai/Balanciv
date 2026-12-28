"""Per-process RSS watchdog polling a target PID and its recursive children."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from typing import Self

import psutil  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

DEFAULT_WATCHDOG_INTERVAL_S = 0.25


def sample_tree_rss_mb(pid: int) -> float:
    """Measure combined RSS (MB) for ``pid`` and all currently alive recursive children."""
    try:
        root = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0
    total_bytes = 0
    try:
        total_bytes += int(root.memory_info().rss)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0
    try:
        children = root.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    for child in children:
        try:
            total_bytes += int(child.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total_bytes / (1024 * 1024)


class RssWatchdog:
    """Background daemon watcher invoking ``on_exceeded`` when RSS exceeds ``rss_cap_mb``."""

    def __init__(
        self,
        *,
        rss_cap_mb: int | float,
        pid: int | None = None,
        interval_s: float = DEFAULT_WATCHDOG_INTERVAL_S,
        on_exceeded: Callable[[float], None] | None = None,
        rss_sampler: Callable[[int], float] | None = None,
    ) -> None:
        if rss_cap_mb <= 0:
            raise ValueError("rss_cap_mb must be positive.")
        if interval_s <= 0:
            raise ValueError("interval_s must be positive.")
        self.rss_cap_mb = float(rss_cap_mb)
        self.pid = os.getpid() if pid is None else pid
        self.interval_s = interval_s
        self._on_exceeded = on_exceeded
        self._rss_sampler = rss_sampler if rss_sampler is not None else sample_tree_rss_mb
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._peak_rss_mb = 0.0
        self._exceeded = False
        self._exceeded_rss_mb: float | None = None

    @property
    def peak_rss_mb(self) -> float:
        with self._lock:
            return self._peak_rss_mb

    @property
    def exceeded(self) -> bool:
        with self._lock:
            return self._exceeded

    @property
    def exceeded_rss_mb(self) -> float | None:
        with self._lock:
            return self._exceeded_rss_mb

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                rss_mb = self._rss_sampler(self.pid)
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("RssWatchdog sampler error on pid=%s: %s", self.pid, exc)
                self._stop_event.wait(self.interval_s)
                continue

            triggered = False
            with self._lock:
                self._peak_rss_mb = max(self._peak_rss_mb, rss_mb)
                if rss_mb > self.rss_cap_mb and not self._exceeded:
                    self._exceeded = True
                    self._exceeded_rss_mb = rss_mb
                    triggered = True

            if triggered:
                logger.warning(
                    "RssWatchdog exceeded cap: pid=%s rss=%.1f MB > cap=%.1f MB",
                    self.pid,
                    rss_mb,
                    self.rss_cap_mb,
                )
                if self._on_exceeded is not None:
                    self._on_exceeded(rss_mb)
                return

            self._stop_event.wait(self.interval_s)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"balanciv-rss-watchdog-{self.pid}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
            self._thread = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()
