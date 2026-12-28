"""P12 OCR offload package (LAN server, scheduler, SEC-006 egress gate, heavy pack gate)."""

from balanciv.ocr_offload.egress_gate import (
    CloudEgressGate,
    EgressConsent,
    RedactionPreview,
    redact_sensitive_text,
)
from balanciv.ocr_offload.heavy_pack import HeavyPackDecision, check_heavy_pack_eligibility
from balanciv.ocr_offload.lan_server import (
    LanOcrQueue,
    LanOcrResult,
    LanPageRequest,
    create_lan_ocr_app,
    fetch_with_local_fallback,
    verify_untrusted_ocr_locally,
)
from balanciv.ocr_offload.scheduler import BackgroundOcrScheduler, QueueJobState, ScheduledOcrJob

__all__ = [
    "BackgroundOcrScheduler",
    "CloudEgressGate",
    "EgressConsent",
    "HeavyPackDecision",
    "LanOcrQueue",
    "LanOcrResult",
    "LanPageRequest",
    "QueueJobState",
    "RedactionPreview",
    "ScheduledOcrJob",
    "check_heavy_pack_eligibility",
    "create_lan_ocr_app",
    "fetch_with_local_fallback",
    "redact_sensitive_text",
    "verify_untrusted_ocr_locally",
]
