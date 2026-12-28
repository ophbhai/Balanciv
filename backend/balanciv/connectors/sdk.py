"""P11.1 Connector SDK, Runner, idempotency, circuit breaker, rate limiter & contract runner."""

from __future__ import annotations

import hashlib
import random
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json, sha256_bytes, sha256_text
from balanciv.kernel.schemas import TableBlock

ConnectorKind = Literal["local", "cloud"]
AuditEventName = Literal["FEED_REQUESTED", "FEED_RECEIVED", "FEED_PARSED", "FEED_REJECTED"]

_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|authorization|api[_-]?key|cookie|credential|refresh[_-]?token)",
    re.IGNORECASE,
)


def scrub_secrets(data: Any) -> Any:
    """Recursively scrub credential-like keys before logging or auditing."""
    if isinstance(data, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _SECRET_KEY_RE.search(key_str):
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = scrub_secrets(v)
        return cleaned
    if isinstance(data, list):
        return [scrub_secrets(item) for item in data]
    if isinstance(data, tuple):
        return tuple(scrub_secrets(item) for item in data)
    return data


@dataclass(frozen=True, slots=True)
class ConsentRecord:
    """Per-entity consent required before any cloud connector executes."""

    entity_id: str
    connector_id: str
    granted_by: str
    granted_at: str
    scope: str
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class ConnectorManifest:
    connector_id: str
    display_name: str
    version: str
    kind: ConnectorKind
    host: str
    rate_limit_per_min: int = 60
    max_retries: int = 3
    base_backoff_s: float = 0.25
    circuit_failure_threshold: int = 3
    circuit_reset_s: float = 30.0
    required_scopes: tuple[str, ...] = ()
    can_write_postings: bool = False  # Always False; enforced by Runner.

    def __post_init__(self) -> None:
        if self.can_write_postings:
            raise ValueError("Connectors are forbidden from writing postings directly.")


@dataclass(frozen=True, slots=True)
class EntityRef:
    entity_id: str
    external_org_id: str = ""
    display_name: str = ""


@dataclass(frozen=True, slots=True)
class PullRequest:
    connector_id: str
    entity: EntityRef
    data_kind: str
    period_label: str
    params: dict[str, str] = field(default_factory=dict)

    def fingerprint(self) -> str:
        return sha256_text(canonical_json(self.params))


@dataclass(frozen=True, slots=True)
class RawEnvelope:
    connector_id: str
    entity_id: str
    data_kind: str
    period_label: str
    payload: bytes
    content_type: str
    fetched_at: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def payload_sha256(self) -> str:
        return sha256_bytes(self.payload)


class ConnectorError(RuntimeError):
    """Structured connector error with plain-language message and next actions."""

    def __init__(
        self,
        code: str,
        user_message: str,
        *,
        retryable: bool = False,
        preserved: bool = False,
        next_actions: tuple[str, ...] = (),
    ) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message
        self.retryable = retryable
        self.preserved = preserved
        self.next_actions = next_actions


class Connector(Protocol):
    manifest: ConnectorManifest

    def pull(self, request: PullRequest) -> RawEnvelope:
        """Fetch raw data envelope from the upstream source (never writes postings)."""


class Adapter(Protocol):
    def adapt(self, envelope: RawEnvelope) -> list[TableBlock]:
        """Convert ``RawEnvelope`` into ``TableBlock[]`` drafts for ``B3-B7``."""


def compute_idempotency_key(request: PullRequest, payload_sha256: str) -> str:
    raw = "|".join(
        [
            request.connector_id,
            request.entity.entity_id,
            request.data_kind,
            request.period_label,
            request.fingerprint(),
            payload_sha256,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_backoff_schedule(
    max_retries: int,
    base_backoff_s: float,
    *,
    rng: random.Random | None = None,
) -> list[float]:
    """Exponential backoff with bounded positive jitter (deterministic when seeded)."""
    gen = rng or random.Random(0)
    delays: list[float] = []
    for attempt in range(max_retries):
        base = base_backoff_s * (2**attempt)
        jitter = base * gen.uniform(0.0, 0.25)
        delays.append(round(base + jitter, 6))
    return delays


class _TokenBucket:
    def __init__(self, rate_per_min: int, clock: Callable[[], float]) -> None:
        self._capacity = max(1, rate_per_min)
        self._rate_per_s = self._capacity / 60.0
        self._tokens = float(self._capacity)
        self._clock = clock
        self._last = clock()

    def try_consume(self) -> bool:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(float(self._capacity), self._tokens + elapsed * self._rate_per_s)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


class _CircuitBreaker:
    def __init__(self, threshold: int, reset_s: float, clock: Callable[[], float]) -> None:
        self._threshold = max(1, threshold)
        self._reset_s = reset_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    def is_open(self) -> bool:
        if self._opened_at is None:
            return False
        if self._clock() - self._opened_at >= self._reset_s:
            self._opened_at = None
            self._failures = 0
            return False
        return True

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self._threshold:
            self._opened_at = self._clock()


@dataclass(frozen=True, slots=True)
class DeadLetterEntry:
    entry_id: str
    connector_id: str
    entity_id: str
    error_code: str
    error_message: str
    request_fingerprint: str
    created_at: str


@dataclass(frozen=True, slots=True)
class RunOutcome:
    status: Literal["PARSED", "DUPLICATE_NOOP", "REJECTED"]
    idempotency_key: str
    tables: tuple[TableBlock, ...] = ()
    error_code: str | None = None
    attempts: int = 1
    audit_events: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ContractFixture:
    """VCR-style recorded fixture + optional malformed response check."""

    name: str
    envelope: RawEnvelope
    expect_error: bool = False


class Runner:
    """Executes connectors with idempotency, retries, circuit breaker, consent & audit."""

    def __init__(
        self,
        *,
        audit_conn: sqlite3.Connection | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = lambda _s: None,
        rng: random.Random | None = None,
    ) -> None:
        self._audit_conn = audit_conn
        self._clock = clock
        self._sleeper = sleeper
        self._rng = rng or random.Random(42)
        self._seen_keys: dict[str, tuple[TableBlock, ...]] = {}
        self._dead_letters: list[DeadLetterEntry] = []
        self._buckets: dict[str, _TokenBucket] = {}
        self._breakers: dict[str, _CircuitBreaker] = {}
        self._consents: dict[tuple[str, str], ConsentRecord] = {}
        self._contract_passed: set[str] = set()
        self.events_log: list[dict[str, Any]] = []

    @property
    def dead_letters(self) -> tuple[DeadLetterEntry, ...]:
        return tuple(self._dead_letters)

    def grant_consent(self, consent: ConsentRecord) -> None:
        self._consents[(consent.entity_id, consent.connector_id)] = consent

    def mark_contract_passed(self, connector_id: str) -> None:
        self._contract_passed.add(connector_id)

    def run_contract_tests(
        self,
        connector_id: str,
        adapter: Adapter,
        fixtures: Sequence[ContractFixture],
    ) -> tuple[bool, list[str]]:
        errors: list[str] = []
        if not fixtures:
            return False, ["At least one contract fixture is required."]
        has_malformed = any(f.expect_error for f in fixtures)
        if not has_malformed:
            errors.append("Contract suite must include at least one malformed-response fixture.")
        for fix in fixtures:
            try:
                tables = adapter.adapt(fix.envelope)
                if fix.expect_error:
                    errors.append(f"Malformed fixture {fix.name!r} unexpectedly succeeded.")
                elif not isinstance(tables, list):
                    errors.append(f"Fixture {fix.name!r} did not return list[TableBlock].")
            except Exception as exc:
                if not fix.expect_error:
                    errors.append(f"Valid fixture {fix.name!r} failed: {exc}")
        ok = not errors
        if ok:
            self._contract_passed.add(connector_id)
        return ok, errors

    def _emit(
        self,
        actor: str,
        event_type: AuditEventName,
        entity_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        safe_payload = scrub_secrets(dict(payload))
        entry = {
            "actor": actor,
            "event_type": event_type,
            "entity_id": entity_id,
            "payload": safe_payload,
        }
        self.events_log.append(entry)
        if self._audit_conn is not None:
            append_event(
                self._audit_conn,
                actor=actor,
                event_type=event_type,
                entity_type="connector_feed",
                entity_id=entity_id,
                payload=safe_payload,
            )

    def execute(
        self,
        connector: Connector,
        adapter: Adapter,
        request: PullRequest,
        *,
        actor: str = "system",
        require_contract_gate: bool = False,
    ) -> RunOutcome:
        manifest = connector.manifest
        emitted: list[str] = []

        if manifest.can_write_postings:
            raise PermissionError("Connectors cannot write postings directly.")

        if require_contract_gate and manifest.connector_id not in self._contract_passed:
            self._emit(
                actor,
                "FEED_REJECTED",
                request.entity.entity_id,
                {"connector_id": manifest.connector_id, "reason": "CONTRACT_TESTS_NOT_PASSED"},
            )
            emitted.append("FEED_REJECTED")
            return RunOutcome(
                "REJECTED", "", error_code="CONTRACT_TESTS_REQUIRED", audit_events=tuple(emitted)
            )

        # Cloud connector consent gate.
        if manifest.kind == "cloud":
            rec = self._consents.get((request.entity.entity_id, manifest.connector_id))
            if rec is None or rec.revoked:
                self._emit(
                    actor,
                    "FEED_REJECTED",
                    request.entity.entity_id,
                    {"connector_id": manifest.connector_id, "reason": "CONSENT_REQUIRED"},
                )
                emitted.append("FEED_REJECTED")
                return RunOutcome(
                    "REJECTED", "", error_code="CONSENT_REQUIRED", audit_events=tuple(emitted)
                )

        bucket = self._buckets.setdefault(
            manifest.connector_id,
            _TokenBucket(manifest.rate_limit_per_min, self._clock),
        )
        if not bucket.try_consume():
            self._emit(
                actor,
                "FEED_REJECTED",
                request.entity.entity_id,
                {"connector_id": manifest.connector_id, "reason": "RATE_LIMITED"},
            )
            emitted.append("FEED_REJECTED")
            return RunOutcome(
                "REJECTED", "", error_code="RATE_LIMITED", audit_events=tuple(emitted)
            )

        breaker = self._breakers.setdefault(
            manifest.host,
            _CircuitBreaker(
                manifest.circuit_failure_threshold, manifest.circuit_reset_s, self._clock
            ),
        )
        if breaker.is_open():
            self._emit(
                actor,
                "FEED_REJECTED",
                request.entity.entity_id,
                {
                    "connector_id": manifest.connector_id,
                    "reason": "CIRCUIT_OPEN",
                    "host": manifest.host,
                },
            )
            emitted.append("FEED_REJECTED")
            return RunOutcome(
                "REJECTED", "", error_code="CIRCUIT_OPEN", audit_events=tuple(emitted)
            )

        self._emit(
            actor,
            "FEED_REQUESTED",
            request.entity.entity_id,
            {
                "connector_id": manifest.connector_id,
                "data_kind": request.data_kind,
                "period_label": request.period_label,
                "params": request.params,
            },
        )
        emitted.append("FEED_REQUESTED")

        backoff = compute_backoff_schedule(
            manifest.max_retries, manifest.base_backoff_s, rng=self._rng
        )
        attempts = 0
        last_err: ConnectorError | None = None
        envelope: RawEnvelope | None = None

        for attempt in range(manifest.max_retries + 1):
            attempts = attempt + 1
            try:
                envelope = connector.pull(request)
                breaker.record_success()
                break
            except ConnectorError as exc:
                last_err = exc
                breaker.record_failure()
                if not exc.retryable or attempt >= manifest.max_retries:
                    break
                self._sleeper(backoff[attempt])
            except Exception as exc:
                last_err = ConnectorError("CONNECTOR_ERROR", str(exc), retryable=False)
                breaker.record_failure()
                break

        if envelope is None:
            err = last_err or ConnectorError("UNKNOWN", "Connector failed without error details.")
            self._dead_letters.append(
                DeadLetterEntry(
                    entry_id=sha256_text(
                        f"{manifest.connector_id}:{request.fingerprint()}:{len(self._dead_letters)}"
                    )[:16],
                    connector_id=manifest.connector_id,
                    entity_id=request.entity.entity_id,
                    error_code=err.code,
                    error_message=str(scrub_secrets({"msg": err.user_message})["msg"]),
                    request_fingerprint=request.fingerprint(),
                    created_at=datetime.now(UTC).isoformat(),
                )
            )
            self._emit(
                actor,
                "FEED_REJECTED",
                request.entity.entity_id,
                {
                    "connector_id": manifest.connector_id,
                    "error_code": err.code,
                    "attempts": attempts,
                },
            )
            emitted.append("FEED_REJECTED")
            return RunOutcome(
                "REJECTED",
                "",
                error_code=err.code,
                attempts=attempts,
                audit_events=tuple(emitted),
            )

        idem_key = compute_idempotency_key(request, envelope.payload_sha256)
        self._emit(
            actor,
            "FEED_RECEIVED",
            request.entity.entity_id,
            {
                "connector_id": manifest.connector_id,
                "idempotency_key": idem_key,
                "payload_sha256": envelope.payload_sha256,
                "bytes": len(envelope.payload),
            },
        )
        emitted.append("FEED_RECEIVED")

        if idem_key in self._seen_keys:
            return RunOutcome(
                "DUPLICATE_NOOP",
                idem_key,
                tables=(),
                attempts=attempts,
                audit_events=tuple(emitted),
            )

        try:
            tables = adapter.adapt(envelope)
        except Exception as exc:
            self._dead_letters.append(
                DeadLetterEntry(
                    entry_id=sha256_text(f"adapt:{idem_key}")[:16],
                    connector_id=manifest.connector_id,
                    entity_id=request.entity.entity_id,
                    error_code="ADAPT_ERROR",
                    error_message=str(exc),
                    request_fingerprint=request.fingerprint(),
                    created_at=datetime.now(UTC).isoformat(),
                )
            )
            self._emit(
                actor,
                "FEED_REJECTED",
                request.entity.entity_id,
                {
                    "connector_id": manifest.connector_id,
                    "error_code": "ADAPT_ERROR",
                    "idempotency_key": idem_key,
                },
            )
            emitted.append("FEED_REJECTED")
            return RunOutcome(
                "REJECTED",
                idem_key,
                error_code="ADAPT_ERROR",
                attempts=attempts,
                audit_events=tuple(emitted),
            )

        self._seen_keys[idem_key] = tuple(tables)
        self._emit(
            actor,
            "FEED_PARSED",
            request.entity.entity_id,
            {
                "connector_id": manifest.connector_id,
                "idempotency_key": idem_key,
                "table_count": len(tables),
            },
        )
        emitted.append("FEED_PARSED")
        return RunOutcome(
            "PARSED",
            idem_key,
            tables=tuple(tables),
            attempts=attempts,
            audit_events=tuple(emitted),
        )
