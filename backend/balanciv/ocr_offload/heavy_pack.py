"""P12.4 Optional heavy OCR/layout pack gate (Plus pack, >= 8 GB RAM, manifest-verified)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class HeavyPackDecision:
    allowed: bool
    reason: str
    fallback_to_baseline: bool = True


def check_heavy_pack_eligibility(
    *,
    pack_installed: bool,
    available_ram_mb: int,
    manifest_entries: Mapping[str, Mapping[str, Any]],
    required_models: tuple[str, ...],
    min_ram_mb: int = 8192,
) -> HeavyPackDecision:
    """Gate optional Docling/PP-Structure Plus pack without affecting baseline."""
    if not pack_installed:
        return HeavyPackDecision(False, "HEAVY_PACK_ABSENT", fallback_to_baseline=True)
    for model_name in required_models:
        entry = manifest_entries.get(model_name)
        if entry is None:
            return HeavyPackDecision(
                False, f"MODEL_NOT_IN_MANIFEST:{model_name}", fallback_to_baseline=True
            )
        if not bool(entry.get("commercial_ok", False)):
            return HeavyPackDecision(
                False, f"MODEL_NOT_COMMERCIAL_OK:{model_name}", fallback_to_baseline=True
            )
    if available_ram_mb < min_ram_mb:
        return HeavyPackDecision(
            False,
            f"LOW_RAM:{available_ram_mb}MB<{min_ram_mb}MB",
            fallback_to_baseline=True,
        )
    return HeavyPackDecision(True, "ELIGIBLE", fallback_to_baseline=False)
