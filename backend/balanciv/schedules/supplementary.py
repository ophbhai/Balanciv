"""F5 Supplementary schedules for note-driven splits (debt, lease, MSME, ageing, EB, tax)."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json, sha256_text

ScheduleKind = Literal[
    "debt_maturity",
    "lease_maturity",
    "msme_payables",
    "receivable_payable_ageing",
    "employee_benefits",
    "deferred_revenue",
    "tax_netting",
]


@dataclass(frozen=True, slots=True)
class SupplementarySchedule:
    schedule_id: str
    kind: ScheduleKind
    parent_node_key: str
    face_amount_minor: int
    splits_minor: dict[str, int]  # target canonical node_key -> integer minor units
    tolerance_minor: int = 0
    evidence_ref: str = ""
    from_prior_year: bool = False  # Always proposal only when True.

    def idempotency_hash(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "id": self.schedule_id,
                    "kind": self.kind,
                    "parent": self.parent_node_key,
                    "face": self.face_amount_minor,
                    "splits": self.splits_minor,
                    "evidence": self.evidence_ref,
                }
            )
        )


@dataclass(frozen=True, slots=True)
class ScheduleApplicationResult:
    applied: bool
    status: Literal["APPLIED", "PROPOSAL_ONLY", "BLOCKED_MISMATCH", "MISSING_LEFT_COMBINED"]
    resulting_nodes_minor: dict[str, int]
    diff_minor: int
    flag: str | None = None
    idempotency_hash: str = ""


def apply_supplementary_schedule(
    *,
    parent_node_key: str,
    face_amount_minor: int,
    schedule: SupplementarySchedule | None,
    actor: str = "system",
    audit_conn: sqlite3.Connection | None = None,
) -> ScheduleApplicationResult:
    """Apply validated integer split schedule, never guessing when absent or mismatched."""
    if schedule is None:
        return ScheduleApplicationResult(
            applied=False,
            status="MISSING_LEFT_COMBINED",
            resulting_nodes_minor={parent_node_key: face_amount_minor},
            diff_minor=0,
            flag="SUPPLEMENTARY_SCHEDULE_MISSING",
        )
    split_sum = sum(schedule.splits_minor.values())
    diff = split_sum - face_amount_minor
    if abs(diff) > schedule.tolerance_minor:
        return ScheduleApplicationResult(
            applied=False,
            status="BLOCKED_MISMATCH",
            resulting_nodes_minor={parent_node_key: face_amount_minor},
            diff_minor=diff,
            flag=f"SCHEDULE_TOTAL_MISMATCH:{diff}",
            idempotency_hash=schedule.idempotency_hash(),
        )
    if schedule.from_prior_year:
        return ScheduleApplicationResult(
            applied=False,
            status="PROPOSAL_ONLY",
            resulting_nodes_minor=dict(schedule.splits_minor),
            diff_minor=diff,
            flag="PRIOR_YEAR_SCHEDULE_REQUIRES_CONFIRMATION",
            idempotency_hash=schedule.idempotency_hash(),
        )
    if audit_conn is not None:
        append_event(
            audit_conn,
            actor=actor,
            event_type="SUPPLEMENTARY_SCHEDULE_APPLIED",
            entity_type="schedule",
            entity_id=schedule.schedule_id,
            payload={
                "kind": schedule.kind,
                "parent_node_key": parent_node_key,
                "splits": dict(schedule.splits_minor),
                "evidence_ref": schedule.evidence_ref,
                "hash": schedule.idempotency_hash(),
            },
        )
    return ScheduleApplicationResult(
        applied=True,
        status="APPLIED",
        resulting_nodes_minor=dict(schedule.splits_minor),
        diff_minor=diff,
        idempotency_hash=schedule.idempotency_hash(),
    )


def apply_schedules_batch(
    face_balances: Mapping[str, int],
    schedules: Mapping[str, SupplementarySchedule],
) -> dict[str, ScheduleApplicationResult]:
    return {
        node: apply_supplementary_schedule(
            parent_node_key=node,
            face_amount_minor=amt,
            schedule=schedules.get(node),
        )
        for node, amt in face_balances.items()
    }
