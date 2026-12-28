"""F4 B10 opt-in anonymised learning loop (separate store, CI regression-gated promotion)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from balanciv.db.audit import append_event

ProposalKind = Literal["alias", "rule", "ocr_confusion"]

_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_GSTIN_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
_BANK_RE = re.compile(r"\b\d{9,18}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_AMOUNT_RE = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")


def anonymise_for_learning(raw_text: str, *, entity_names: Sequence[str] = ()) -> str:
    """Strip PII, entity names, PAN, GSTIN, bank numbers & amounts; keep token shape only."""
    out = raw_text
    for name in entity_names:
        if name:
            out = re.sub(re.escape(name), "<ENTITY>", out, flags=re.IGNORECASE)
    out = _GSTIN_RE.sub("<GSTIN>", out)
    out = _PAN_RE.sub("<PAN>", out)
    out = _EMAIL_RE.sub("<EMAIL>", out)
    out = _BANK_RE.sub("<BANK>", out)
    # Replace numeric amounts with digit-count shape tokens so zero amounts enter store.
    out = _AMOUNT_RE.sub(lambda m: f"<NUM_{len(m.group(0).replace(',', ''))}>", out)
    return out.strip()


@dataclass(frozen=True, slots=True)
class LearningProposal:
    proposal_id: str
    kind: ProposalKind
    anonymised_pattern: str
    target_node_key: str
    promoted: bool = False


@dataclass(frozen=True, slots=True)
class RulePackVersion:
    version: str
    proposals: tuple[LearningProposal, ...]


@dataclass
class LearningStore:
    """Separate B10 store capturing proposals strictly when entity opted in (default OFF)."""

    opted_in_entities: set[str] = field(default_factory=set)
    proposals: list[LearningProposal] = field(default_factory=list)
    pack_history: list[RulePackVersion] = field(default_factory=list)
    audit_conn: sqlite3.Connection | None = None

    def set_opt_in(self, entity_id: str, enabled: bool) -> None:
        if enabled:
            self.opted_in_entities.add(entity_id)
        else:
            self.opted_in_entities.discard(entity_id)

    def capture_correction(
        self,
        *,
        entity_id: str,
        proposal_id: str,
        kind: ProposalKind,
        raw_text: str,
        target_node_key: str,
        entity_names: Sequence[str] = (),
    ) -> LearningProposal | None:
        if entity_id not in self.opted_in_entities:
            return None  # Default OFF: capture nothing!
        anon = anonymise_for_learning(raw_text, entity_names=entity_names)
        prop = LearningProposal(proposal_id, kind, anon, target_node_key, promoted=False)
        self.proposals.append(prop)
        return prop

    def promote_pack(
        self,
        *,
        version: str,
        proposal_ids: Sequence[str],
        golden_passed: bool,
        mutation_passed: bool,
        actor: str,
    ) -> RulePackVersion:
        if not golden_passed or not mutation_passed:
            raise RuntimeError(
                "B10 promotion blocked: golden corpus and mutation suites must both PASS."
            )
        selected = tuple(
            LearningProposal(p.proposal_id, p.kind, p.anonymised_pattern, p.target_node_key, True)
            for p in self.proposals
            if p.proposal_id in set(proposal_ids)
        )
        pack = RulePackVersion(version=version, proposals=selected)
        self.pack_history.append(pack)
        if self.audit_conn is not None:
            append_event(
                self.audit_conn,
                actor=actor,
                event_type="B10_RULE_PACK_PROMOTED",
                entity_type="rule_pack",
                entity_id=version,
                payload={"proposal_ids": list(proposal_ids)},
            )
        return pack

    def rollback(self, *, actor: str) -> RulePackVersion | None:
        if len(self.pack_history) <= 1:
            return None
        removed = self.pack_history.pop()
        restored = self.pack_history[-1]
        if self.audit_conn is not None:
            append_event(
                self.audit_conn,
                actor=actor,
                event_type="B10_RULE_PACK_ROLLBACK",
                entity_type="rule_pack",
                entity_id=restored.version,
                payload={"rolled_back_from": removed.version},
            )
        return restored
