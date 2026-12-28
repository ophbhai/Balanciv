"""P15.1-P15.4 Audit workflow add-ons, credit pack, trend/QoE analytics & notes builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from balanciv.ai.proposals import render_note_template
from balanciv.kernel.money import D, q

StatusFlag = Literal["PASS", "WARNING", "FAIL", "UNVERIFIED"]

# --- P15.1 Audit workflow add-ons ---


@dataclass(frozen=True, slots=True)
class AgeingBucket:
    label: str
    amount_minor: int


@dataclass(frozen=True, slots=True)
class AuditScheduleCheck:
    check_id: str
    status: StatusFlag
    message: str


def check_ageing_tie(
    buckets: Sequence[AgeingBucket], face_total_minor: int | None, check_id: str
) -> AuditScheduleCheck:
    """WARNING/UNVERIFIED-aware ageing reconciliation (never PASS without data)."""
    if not buckets or face_total_minor is None:
        return AuditScheduleCheck(check_id, "UNVERIFIED", "Ageing buckets or face total missing.")
    total = sum(b.amount_minor for b in buckets)
    if total != face_total_minor:
        return AuditScheduleCheck(
            check_id, "FAIL", f"Ageing total {total} != face {face_total_minor}."
        )
    return AuditScheduleCheck(check_id, "PASS", f"Ageing reconciled to {face_total_minor}.")


def check_caro_checklist(items: Mapping[str, str | None]) -> AuditScheduleCheck:
    """[VERIFY] Exact CARO 2020 clause list against current statutory notification."""
    if not items:
        return AuditScheduleCheck("CARO-2020", "UNVERIFIED", "No CARO evidence items supplied.")
    missing = sorted(k for k, v in items.items() if not v)
    if missing:
        return AuditScheduleCheck(
            "CARO-2020", "WARNING", f"Pending evidence for clauses: {missing}."
        )
    return AuditScheduleCheck("CARO-2020", "PASS", "All supplied CARO evidence items attached.")


def going_concern_status(
    *,
    net_worth_minor: int | None,
    covenant_breached: bool | None,
    liquidity_months: Decimal | None,
) -> AuditScheduleCheck:
    if net_worth_minor is None or liquidity_months is None:
        return AuditScheduleCheck(
            "GOING-CONCERN", "UNVERIFIED", "Insufficient data for going-concern dashboard."
        )
    if net_worth_minor < 0 or covenant_breached is True or liquidity_months < Decimal("3"):
        return AuditScheduleCheck(
            "GOING-CONCERN", "WARNING", "Going-concern stress indicator detected."
        )
    return AuditScheduleCheck(
        "GOING-CONCERN", "PASS", "Liquidity and net worth indicators satisfactory."
    )


# --- P15.2 Credit pack ---


@dataclass(frozen=True, slots=True)
class CreditMetrics:
    dscr: Decimal | None
    interest_cover: Decimal | None
    tol_tnw: Decimal | None
    covenant_breaches: tuple[str, ...]
    early_warning_flags: tuple[str, ...]


def compute_credit_pack(
    *,
    ebitda: Decimal,
    debt_service: Decimal,
    ebit: Decimal,
    interest_expense: Decimal,
    total_outside_liabilities: Decimal,
    tangible_net_worth: Decimal,
    cfo: Decimal,
    min_dscr: Decimal = Decimal("1.25"),
    max_tol_tnw: Decimal = Decimal("3.00"),
) -> CreditMetrics:
    dscr = q(D(ebitda) / D(debt_service)) if D(debt_service) > 0 else None
    icr = q(D(ebit) / D(interest_expense)) if D(interest_expense) > 0 else None
    tol_tnw = (
        q(D(total_outside_liabilities) / D(tangible_net_worth))
        if D(tangible_net_worth) > 0
        else None
    )

    breaches: list[str] = []
    if dscr is not None and dscr < min_dscr:
        breaches.append(f"DSCR_BREACH:{dscr}<{min_dscr}")
    if tol_tnw is not None and tol_tnw > max_tol_tnw:
        breaches.append(f"TOL_TNW_BREACH:{tol_tnw}>{max_tol_tnw}")

    warnings: list[str] = []
    if D(cfo) < 0:
        warnings.append("NEGATIVE_CFO")
    return CreditMetrics(dscr, icr, tol_tnw, tuple(breaches), tuple(warnings))


def sensitivity_ebitda(
    revenue: Decimal, margin_pct: Decimal, rate_bps_delta: int, debt: Decimal
) -> Decimal:
    """Deterministic sensitivity table calculation in Decimal."""
    ebitda = q(D(revenue) * D(margin_pct) / Decimal("100"))
    extra_interest = q(D(debt) * Decimal(rate_bps_delta) / Decimal("10000"))
    return q(ebitda - extra_interest)


def build_credit_memo(template: str, approved_amounts: Mapping[tuple[str, str], Decimal]) -> str:
    """Guarantee credit memo contains zero unapproved literal numbers."""
    return render_note_template(template, approved_amounts)


# --- P15.3 Trend & QoE analytics + user-supplied peer percentiles ---


def quality_of_earnings_flags(
    *,
    other_income: Decimal,
    pbt: Decimal,
    receivables_growth_pct: Decimal,
    revenue_growth_pct: Decimal,
    cfo: Decimal,
    pat: Decimal,
) -> list[str]:
    flags: list[str] = []
    if D(pbt) > 0 and D(other_income) / D(pbt) > Decimal("0.25"):
        flags.append("OTHER_INCOME_DEPENDENCE")
    if D(receivables_growth_pct) > D(revenue_growth_pct) + Decimal("15"):
        flags.append("RECEIVABLE_GROWTH_OUTPACING_REVENUE")
    if D(pat) > 0 and D(cfo) < D(pat) * Decimal("0.5"):
        flags.append("LOW_CFO_TO_PAT_CONVERSION")
    return flags


def peer_percentile(
    value: Decimal, peers: Sequence[Decimal], *, source: str, as_of: str
) -> dict[str, str]:
    if not peers or not source or not as_of:
        return {"status": "UNVERIFIED", "percentile": ""}
    ordered = sorted(D(p) for p in peers)
    below = sum(1 for p in ordered if p <= D(value))
    pct = q(Decimal(below) * Decimal("100") / Decimal(len(ordered)))
    return {"status": "OK", "percentile": format(pct, "f"), "source": source, "as_of": as_of}


# --- P15.4 Notes builder ---


@dataclass(frozen=True, slots=True)
class NoteSchedule:
    note_number: int
    node_key: str
    title: str
    amount_minor: int | None
    face_amount_minor: int | None
    status: StatusFlag


def build_notes_schedule(
    canonical_order: Sequence[tuple[str, str]],
    note_totals_minor: Mapping[str, int],
    face_totals_minor: Mapping[str, int],
) -> list[NoteSchedule]:
    """Stable numbering; ties note totals to face statements; missing -> UNVERIFIED."""
    schedules: list[NoteSchedule] = []
    for idx, (node_key, title) in enumerate(canonical_order, start=1):
        n_val = note_totals_minor.get(node_key)
        f_val = face_totals_minor.get(node_key)
        if n_val is None or f_val is None:
            status: StatusFlag = "UNVERIFIED"
        elif n_val == f_val:
            status = "PASS"
        else:
            status = "FAIL"
        schedules.append(NoteSchedule(idx, node_key, title, n_val, f_val, status))
    return schedules
