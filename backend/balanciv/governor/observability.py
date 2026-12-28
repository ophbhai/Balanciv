"""F8 Local structured observability (no financial content) & parser/exporter RG budget gate."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

_FORBIDDEN_LOG_KEYS = re.compile(
    r"(amount|amt|balance|debit|credit|name|entity_name|pan|gstin|account)",
    re.IGNORECASE,
)


@dataclass
class ObservabilityMetrics:
    """Local-only operational counters & structured JSON logs (zero financial values/names)."""

    counters: Counter[str] = field(default_factory=Counter)
    events: list[str] = field(default_factory=list)

    def log_event(
        self,
        *,
        document_id: str,
        block: str,
        parser_version: str,
        rule_pack_version: str,
        duration_ms: int,
        peak_rss_mb: int,
        status: str,
        extra: dict[str, Any] | None = None,
    ) -> str:
        safe_extra: dict[str, Any] = {}
        for k, v in (extra or {}).items():
            if _FORBIDDEN_LOG_KEYS.search(k):
                raise ValueError(f"Observability log forbids financial/PII key {k!r}.")
            safe_extra[k] = v
        record = {
            "document_id": document_id,
            "block": block,
            "parser_version": parser_version,
            "rule_pack_version": rule_pack_version,
            "duration_ms": duration_ms,
            "peak_rss_mb": peak_rss_mb,
            "status": status,
            **safe_extra,
        }
        line = json.dumps(record, sort_keys=True)
        self.events.append(line)
        self.counters[f"{block}:{status}"] += 1
        return line


def can_run_ocr_and_export_concurrently(
    *,
    profile: str,
    ocr_full_budget: bool,
    export_full_budget: bool,
) -> tuple[bool, str]:
    """Standard profile prevents OCR and export from holding full RAM budget concurrently."""
    if profile.casefold() == "standard" and ocr_full_budget and export_full_budget:
        return False, "QUEUE_EXPORT_OR_OCR_STANDARD_PROFILE"
    return True, "ADMITTED"


def build_health_payload(
    *,
    engines_ok: dict[str, bool],
    db_integrity_ok: bool,
    audit_chain_ok: bool,
    disk_free_mb: int,
    min_disk_mb: int = 250,
) -> dict[str, Any]:
    failing = sorted(name for name, ok in engines_ok.items() if not ok)
    overall = (
        "OK"
        if (not failing and db_integrity_ok and audit_chain_ok and disk_free_mb >= min_disk_mb)
        else "DEGRADED"
    )
    return {
        "status": overall,
        "failing_engines": failing,
        "db_integrity_ok": db_integrity_ok,
        "audit_chain_ok": audit_chain_ok,
        "disk_free_mb": disk_free_mb,
    }
