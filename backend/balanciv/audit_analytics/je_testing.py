"""F12 Audit analytics: journal-entry anomaly tests & reproducible sampling workbench."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class VoucherEntry:
    voucher_id: str
    posting_date: date
    entry_date: date
    user_id: str
    account: str
    amount_minor: int


@dataclass(frozen=True, slots=True)
class JeAnomalyFlag:
    voucher_id: str
    test_name: str
    detail: str
    indicator: str = "analytical"  # Always analytical, never alters postings.


def run_journal_entry_tests(
    entries: Sequence[VoucherEntry],
    *,
    holidays: frozenset[date] = frozenset(),
    period_end_date: date | None = None,
) -> list[JeAnomalyFlag]:
    flags: list[JeAnomalyFlag] = []
    user_counts = Counter(e.user_id for e in entries)
    seen_sigs: set[tuple[date, str, int]] = set()
    rare_threshold = max(1, len(entries) // 10) if len(entries) >= 10 else 0

    for e in entries:
        if e.posting_date.weekday() >= 5 or e.posting_date in holidays:
            flags.append(JeAnomalyFlag(e.voucher_id, "WEEKEND_OR_HOLIDAY", str(e.posting_date)))
        if period_end_date is not None and abs((period_end_date - e.posting_date).days) <= 2:
            flags.append(JeAnomalyFlag(e.voucher_id, "PERIOD_END_CLUSTER", str(e.posting_date)))
        if e.amount_minor != 0 and e.amount_minor % 100_000_00 == 0:
            flags.append(JeAnomalyFlag(e.voucher_id, "ROUND_AMOUNT", str(e.amount_minor)))
        if rare_threshold and user_counts[e.user_id] <= rare_threshold:
            flags.append(JeAnomalyFlag(e.voucher_id, "RARE_USER", e.user_id))
        if e.entry_date > e.posting_date and (e.entry_date - e.posting_date).days > 15:
            flags.append(
                JeAnomalyFlag(
                    e.voucher_id,
                    "BACKDATED_ENTRY",
                    f"posted={e.posting_date}, entered={e.entry_date}",
                )
            )
        sig = (e.posting_date, e.account, e.amount_minor)
        if sig in seen_sigs:
            flags.append(
                JeAnomalyFlag(e.voucher_id, "DUPLICATE_ENTRY", f"{e.account}:{e.amount_minor}")
            )
        seen_sigs.add(sig)
    return flags


def sample_random(entries: Sequence[VoucherEntry], sample_size: int, *, seed: int) -> list[str]:
    rng = random.Random(seed)
    k = min(max(sample_size, 0), len(entries))
    return [e.voucher_id for e in rng.sample(list(entries), k)]


def sample_systematic(
    entries: Sequence[VoucherEntry], interval: int, *, start: int = 0
) -> list[str]:
    step = max(1, interval)
    return [entries[idx].voucher_id for idx in range(start, len(entries), step)]


def sample_monetary_unit(
    entries: Sequence[VoucherEntry],
    sample_size: int,
    *,
    seed: int,
) -> list[str]:
    """Seeded probability-proportional-to-size Monetary Unit Sampling (MUS)."""
    positive = [e for e in entries if abs(e.amount_minor) > 0]
    total = sum(abs(e.amount_minor) for e in positive)
    if not positive or total == 0 or sample_size <= 0:
        return []
    step = Decimal(total) / Decimal(sample_size)
    offset = Decimal(random.Random(seed).randint(0, max(1, int(step) - 1)))
    chosen: list[str] = []
    cum = 0
    target_idx = 0
    target = offset
    for e in positive:
        cum += abs(e.amount_minor)
        while target_idx < sample_size and Decimal(cum) >= target:
            chosen.append(e.voucher_id)
            target_idx += 1
            target += step
    return chosen
