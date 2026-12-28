"""P13.1 SEC-006/SEC-007 AI Gateway & safety envelope (proposals only, zero money fields)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json, sha256_text
from balanciv.ocr_offload.egress_gate import CloudEgressGate, redact_sensitive_text

_FORBIDDEN_MONEY_KEYS = re.compile(
    r"(^|_)(amount|amt|balance|value|total|debit|credit|price|cost|revenue|income|"
    r"expense|profit|loss|tax|salary|wage|rupee|rupees|inr|usd|eur|jpy|paise|money|currency)($|_)",
    re.IGNORECASE,
)

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"system\s*:\s*", re.IGNORECASE),
    re.compile(r"<\s*/?\s*(system|assistant|tool_call|instructions)\s*>", re.IGNORECASE),
    re.compile(r"```(?:json|sql|python)?", re.IGNORECASE),
)


class AiSafetyError(ValueError):
    """Raised when an AI output or call violates SEC-006 / SEC-007 guardrails."""


def strip_prompt_injections(document_text: str) -> str:
    """Wrap untrusted document text as passive data and neutralize instruction phrases."""
    cleaned = document_text
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("[FILTERED]", cleaned)
    return f"<DOCUMENT_DATA>\n{cleaned}\n</DOCUMENT_DATA>"


def validate_no_money_fields(obj: Any, *, path: str = "$") -> None:
    """Recursively reject ANY field named as a monetary amount or containing floats."""
    if isinstance(obj, float):
        raise AiSafetyError(f"SEC-007: Float value forbidden in AI proposal at {path}.")
    if isinstance(obj, Mapping):
        for key, val in obj.items():
            key_str = str(key)
            if _FORBIDDEN_MONEY_KEYS.search(key_str):
                raise AiSafetyError(f"SEC-007: Forbidden money/amount field {key_str!r} at {path}.")
            validate_no_money_fields(val, path=f"{path}.{key_str}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            validate_no_money_fields(item, path=f"{path}[{idx}]")


@dataclass(frozen=True, slots=True)
class AiResponseEnvelope:
    source: str  # Always "AI"
    model_id: str
    prompt_version: str
    response_sha256: str
    passage_ids: tuple[str, ...]
    data: dict[str, Any]
    can_write_state: bool = False  # Always False


@dataclass
class AiGateway:
    """Single mandatory gateway for all AI calls (local-only default, zero write path)."""

    model_id: str = "local-llm-unconfigured"
    prompt_version: str = "v1.0"
    local_only: bool = True
    max_input_chars: int = 16000
    enabled_entities: set[str] = field(default_factory=set)
    egress_gate: CloudEgressGate | None = None
    audit_conn: sqlite3.Connection | None = None
    audit_log: list[dict[str, Any]] = field(default_factory=list)

    def invoke(
        self,
        *,
        entity_id: str,
        document_text: str,
        required_keys: frozenset[str],
        provider_fn: Callable[[str], dict[str, Any]],
        passage_ids: tuple[str, ...] = (),
        use_cloud: bool = False,
        cloud_endpoint_url: str = "",
        cloud_provider: str = "",
        cloud_region: str = "",
    ) -> AiResponseEnvelope:
        if entity_id not in self.enabled_entities:
            raise AiSafetyError(f"SEC-007: AI disabled for entity {entity_id!r}.")
        if use_cloud and self.local_only:
            raise AiSafetyError("SEC-006: Cloud AI blocked while local_only=True.")

        redacted = redact_sensitive_text(document_text[: self.max_input_chars]).redacted_text
        safe_prompt = strip_prompt_injections(redacted)

        if use_cloud:
            if self.egress_gate is None:
                raise AiSafetyError("SEC-006: Cloud AI requires a configured CloudEgressGate.")
            raw_holder: list[dict[str, Any]] = []

            def _send(payload: bytes) -> bytes:
                out = provider_fn(payload.decode("utf-8"))
                raw_holder.append(out)
                return canonical_json(out).encode("utf-8")

            self.egress_gate.check_and_send(
                entity_id=entity_id,
                provider=cloud_provider,
                region=cloud_region,
                endpoint_url=cloud_endpoint_url,
                payload_bytes=safe_prompt.encode("utf-8"),
                sender_fn=_send,
            )
            raw_output = raw_holder[0]
        else:
            raw_output = provider_fn(safe_prompt)

        if not isinstance(raw_output, dict):
            raise AiSafetyError("SEC-007: AI output must be a JSON object.")
        # Enforce strict money-field ban and schema keys.
        validate_no_money_fields(raw_output)
        missing = sorted(required_keys - set(raw_output.keys()))
        if missing:
            raise AiSafetyError(f"SEC-007: AI output missing required keys: {missing}.")

        resp_hash = sha256_text(canonical_json(raw_output))
        audit_payload = {
            "source": "AI",
            "model_id": self.model_id,
            "prompt_version": self.prompt_version,
            "passage_ids": list(passage_ids),
            "response_sha256": resp_hash,
            "use_cloud": use_cloud,
        }
        self.audit_log.append(audit_payload)
        if self.audit_conn is not None:
            append_event(
                self.audit_conn,
                actor="ai_gateway",
                event_type="AI_PROPOSAL_GENERATED",
                entity_type="entity",
                entity_id=entity_id,
                payload=audit_payload,
            )
        return AiResponseEnvelope(
            source="AI",
            model_id=self.model_id,
            prompt_version=self.prompt_version,
            response_sha256=resp_hash,
            passage_ids=passage_ids,
            data=raw_output,
            can_write_state=False,
        )
