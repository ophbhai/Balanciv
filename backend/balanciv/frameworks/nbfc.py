"""P14.4 NBFC Division III presentation, stage-wise ECL tie & MEMO-only regulatory metrics.

NOTE [VERIFY]: Verify against current Schedule III Division III and RBI master directions.
"""

from __future__ import annotations

from dataclasses import dataclass

MEMO_ONLY_NBFC_KEYS = frozenset({"CRAR", "TIER_1_RATIO", "GNPA_PCT", "NNPA_PCT"})


@dataclass(frozen=True, slots=True)
class NbfcStageBreakdown:
    stage1_minor: int
    stage2_minor: int
    stage3_minor: int
    reported_loan_book_minor: int

    @property
    def stages_total_minor(self) -> int:
        return self.stage1_minor + self.stage2_minor + self.stage3_minor

    @property
    def ties_to_loan_book(self) -> bool:
        return self.stages_total_minor == self.reported_loan_book_minor


def sum_nbfc_statement_lines(lines: dict[str, int]) -> int:
    """Sum numeric NBFC posting lines while strictly excluding MEMO regulatory KPIs."""
    return sum(val for key, val in lines.items() if key.upper() not in MEMO_ONLY_NBFC_KEYS)
