"""P8.5 materiality-sorted mapping review queue with bulk preview, undo & RBAC."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QueueItem:
    ledger_id: str
    ledger_name: str
    abs_amount_minor: int
    ambiguous: bool
    proposed_node_key: str | None
    pattern_key: str


class MappingReviewQueue:
    """In-session review queue enforcing preparer vs reviewer RBAC and preview==applied."""

    def __init__(self, items: Sequence[QueueItem]) -> None:
        self._items: dict[str, QueueItem] = {i.ledger_id: i for i in items}
        self._decisions: dict[str, tuple[str, str]] = {}  # ledger_id -> (node_key, actor)
        self._history: list[list[tuple[str, tuple[str, str] | None]]] = []

    def ordered(self) -> list[QueueItem]:
        """Sort by materiality (amount descending) then ambiguity."""
        return sorted(
            self._items.values(),
            key=lambda i: (-i.abs_amount_minor, 0 if i.ambiguous else 1, i.ledger_name),
        )

    def preview_bulk_approve(self, pattern_key: str) -> list[str]:
        return sorted(
            i.ledger_id
            for i in self._items.values()
            if i.pattern_key == pattern_key and i.proposed_node_key is not None
        )

    def apply_bulk_approve(
        self,
        *,
        pattern_key: str,
        actor: str,
        role: str,
        reason: str,
    ) -> list[str]:
        if role not in {"reviewer", "approver"}:
            raise PermissionError("Only reviewer or approver may approve mappings.")
        if not reason.strip():
            raise ValueError("Bulk approve requires a non-empty reason.")
        targets = self.preview_bulk_approve(pattern_key)
        snapshot: list[tuple[str, tuple[str, str] | None]] = []
        for lid in targets:
            snapshot.append((lid, self._decisions.get(lid)))
            nk = self._items[lid].proposed_node_key
            assert nk is not None
            self._decisions[lid] = (nk, actor)
        self._history.append(snapshot)
        return targets

    def undo_last(self) -> list[str]:
        if not self._history:
            return []
        snapshot = self._history.pop()
        restored: list[str] = []
        for lid, prev in snapshot:
            if prev is None:
                self._decisions.pop(lid, None)
            else:
                self._decisions[lid] = prev
            restored.append(lid)
        return restored

    @property
    def decisions(self) -> dict[str, tuple[str, str]]:
        return dict(self._decisions)
