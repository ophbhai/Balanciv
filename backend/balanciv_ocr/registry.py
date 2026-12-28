"""Pluggable ``EngineProvider`` interface, ``EngineResult``, and ``EngineRegistry``."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from balanciv.kernel.schemas import ModelManifestEntry
from balanciv_ocr.health import GOLDEN_CROP_TEXT, EngineHealth, render_golden_crop


class EngineResult(BaseModel):
    """Structured non-throwing result returned by every wrapped OCR engine call."""

    model_config = ConfigDict(frozen=True)

    engine: str
    text: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    char_confidences: tuple[float, ...] = ()
    n_best: tuple[tuple[str, float], ...] = ()
    seconds: float = Field(default=0.0, ge=0.0)
    error: str | None = None
    independent: bool = True


@runtime_checkable
class EngineProvider(Protocol):
    """Pluggable OCR engine contract (v2.1 Addendum section 1)."""

    name: str
    version: str
    license_spdx: str
    manifest: tuple[ModelManifestEntry, ...]

    def selftest(self, crop_png: bytes | None = None) -> EngineHealth: ...


class EngineRegistry:
    """Thread-safe registry holding pluggable OCR engines and cached ``EngineHealth``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._providers: dict[str, EngineProvider] = {}
        self._health: dict[str, EngineHealth] = {}
        self._selftest_fns: dict[str, Callable[[], EngineHealth]] = {}

    def register(
        self,
        provider: EngineProvider,
        *,
        selftest_fn: Callable[[], EngineHealth] | None = None,
    ) -> None:
        with self._lock:
            self._providers[provider.name] = provider
            if selftest_fn is not None:
                self._selftest_fns[provider.name] = selftest_fn

    def list_engines(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._providers))

    def get(self, name: str) -> EngineProvider | None:
        with self._lock:
            return self._providers.get(name)

    def run_selftest(self, name: str) -> EngineHealth:
        """Execute one engine's self-test safely (never raises into caller)."""
        checked_at = datetime.now(UTC).isoformat()
        with self._lock:
            provider = self._providers.get(name)
            custom_fn = self._selftest_fns.get(name)
        if provider is None:
            return EngineHealth(
                engine=name,
                present=False,
                version=None,
                license_ok=False,
                selftest_ok=False,
                selftest_ms=0,
                detail=f"Engine {name!r} is not registered.",
                checked_at=checked_at,
            )

        t0 = time.perf_counter()
        try:
            if custom_fn is not None:
                health = custom_fn()
            else:
                from io import BytesIO

                buf = BytesIO()
                img = render_golden_crop(GOLDEN_CROP_TEXT)
                img.save(buf, format="PNG")
                health = provider.selftest(buf.getvalue())
        except Exception as exc:
            health = EngineHealth(
                engine=provider.name,
                present=True,
                version=provider.version,
                license_ok=all(m.commercial_ok for m in provider.manifest),
                selftest_ok=False,
                selftest_ms=int((time.perf_counter() - t0) * 1000),
                detail=f"Self-test raised {type(exc).__name__}: {exc}",
                checked_at=checked_at,
            )
        with self._lock:
            self._health[name] = health
        return health

    def run_all_selftests(self) -> list[EngineHealth]:
        return [self.run_selftest(name) for name in self.list_engines()]

    def get_health(self, name: str | None = None) -> list[EngineHealth]:
        with self._lock:
            if name is not None:
                h = self._health.get(name)
                return [h] if h is not None else []
            return [self._health[k] for k in sorted(self._health)]

    def second_opinion_warning(self, *, cells_needing_review: int = 0) -> str | None:
        with self._lock:
            tess = self._health.get("tesseract")
        if tess is None or not tess.present or not tess.license_ok or not tess.selftest_ok:
            if cells_needing_review > 0:
                return (
                    f"Second-opinion engine unavailable: "
                    f"{cells_needing_review} more cells need review"
                )
            return (
                "second-opinion engine unavailable: "
                "unconstrained material cells will require review"
            )
        return None
