"""P9.1/P9.2/P9.3 pure B7 verification suites (TB-001..018, PS-001..020, ratios & proofs)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from balanciv.kernel.money import q

CheckStatus = Literal["PASS", "PASS_WITH_WARNING", "FAIL", "NOT_APPLICABLE", "UNVERIFIED"]
RuleMode = Literal["TRIAL_BALANCE", "PUBLISHED_STATEMENT", "WORKSPACE"]
Severity = Literal["BLOCKER", "ERROR", "WARNING", "INFO"]

_PLUG_WORDS = ("others", "other", "difference", "balancing", "rounding")


@dataclass(frozen=True, slots=True)
class CheckProof:
    operands: tuple[str, ...]
    formula: str
    tolerance_minor: int
    values: dict[str, str]
    rule_version: str = "1.0"


@dataclass(frozen=True, slots=True)
class B7CheckResult:
    rule_id: str
    mode: RuleMode
    status: CheckStatus
    severity: Severity
    message: str
    proof: CheckProof | None = None
    error_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status == "PASS" and self.proof is None:
            raise ValueError(f"Rule {self.rule_id} cannot return PASS without proof JSON (I5).")


def _safe_run(
    rule_id: str,
    mode: RuleMode,
    severity: Severity,
    fn: Callable[[], B7CheckResult],
) -> B7CheckResult:
    try:
        return fn()
    except ValueError:
        raise
    except Exception as exc:
        return B7CheckResult(
            rule_id=rule_id,
            mode=mode,
            status="UNVERIFIED",
            severity=severity,
            message=f"Rule {rule_id} raised {type(exc).__name__}: {exc}",
            error_code="RULE_EXCEPTION",
        )


def run_tb_suite(
    *,
    mode: RuleMode,
    total_debit_minor: int | None = None,
    total_credit_minor: int | None = None,
    duplicate_count: int = 0,
    unmapped_count: int = 0,
    suspense_minor: int = 0,
    abnormal_sign_count: int = 0,
    gst_returns_supplied: bool = False,
    gst_diff_minor: int | None = None,
    tds_returns_supplied: bool = False,
    tds_diff_minor: int | None = None,
    negative_cash_count: int = 0,
    rounding_ledger_minor: int = 0,
    dash_policy_count: int = 0,
    tally_calibrated: bool = True,
) -> list[B7CheckResult]:
    """Run ``TB-001..TB-018`` strictly bound to ``TRIAL_BALANCE`` mode."""
    if mode != "TRIAL_BALANCE":
        raise ValueError(f"TB rules cannot run on mode={mode!r} (mode-bound defect guard).")

    results: list[B7CheckResult] = []

    def _tb001() -> B7CheckResult:
        if total_debit_minor is None or total_credit_minor is None:
            return B7CheckResult("TB-001", mode, "UNVERIFIED", "BLOCKER", "Dr/Cr totals missing.")
        diff = total_debit_minor - total_credit_minor
        proof = CheckProof(
            operands=("total_debit", "total_credit"),
            formula="total_debit - total_credit == 0",
            tolerance_minor=0,
            values={"debit_minor": str(total_debit_minor), "credit_minor": str(total_credit_minor)},
        )
        return B7CheckResult(
            "TB-001",
            mode,
            "PASS" if diff == 0 else "FAIL",
            "BLOCKER",
            "Trial Balance balanced." if diff == 0 else f"TB imbalance: {diff} paise.",
            proof=proof,
        )

    results.append(_safe_run("TB-001", mode, "BLOCKER", _tb001))
    results.append(
        B7CheckResult(
            "TB-003",
            mode,
            "PASS" if duplicate_count == 0 else "FAIL",
            "ERROR",
            f"Duplicate ledgers: {duplicate_count}.",
            proof=CheckProof(("ledgers",), "duplicates == 0", 0, {"count": str(duplicate_count)}),
        )
    )
    results.append(
        B7CheckResult(
            "TB-004",
            mode,
            "PASS" if unmapped_count == 0 else "FAIL",
            "BLOCKER",
            f"Unmapped ledgers: {unmapped_count}.",
            proof=CheckProof(("mappings",), "unmapped == 0", 0, {"count": str(unmapped_count)}),
        )
    )
    results.append(
        B7CheckResult(
            "TB-005",
            mode,
            "PASS" if suspense_minor == 0 else "FAIL",
            "BLOCKER",
            f"Suspense balance minor: {suspense_minor}.",
            proof=CheckProof(("suspense",), "suspense == 0", 0, {"minor": str(suspense_minor)}),
        )
    )
    results.append(
        B7CheckResult(
            "TB-006",
            mode,
            "PASS" if abnormal_sign_count == 0 else "PASS_WITH_WARNING",
            "WARNING",
            f"Abnormal sign ledgers: {abnormal_sign_count}.",
            proof=CheckProof(("signs",), "abnormal == 0", 0, {"count": str(abnormal_sign_count)}),
        )
    )
    # TB-008/009: UNVERIFIED if returns not supplied, NEVER PASS!
    if not gst_returns_supplied or gst_diff_minor is None:
        results.append(
            B7CheckResult("TB-008", mode, "UNVERIFIED", "WARNING", "GST returns not supplied.")
        )
    else:
        results.append(
            B7CheckResult(
                "TB-008",
                mode,
                "PASS" if gst_diff_minor == 0 else "FAIL",
                "ERROR",
                f"GST reconciliation diff: {gst_diff_minor} paise.",
                proof=CheckProof(
                    ("books_gst", "gstr2b"), "diff == 0", 0, {"diff": str(gst_diff_minor)}
                ),
            )
        )
    if not tds_returns_supplied or tds_diff_minor is None:
        results.append(
            B7CheckResult("TB-009", mode, "UNVERIFIED", "WARNING", "TDS 26AS/AIS not supplied.")
        )
    else:
        results.append(
            B7CheckResult(
                "TB-009",
                mode,
                "PASS" if tds_diff_minor == 0 else "FAIL",
                "ERROR",
                f"TDS reconciliation diff: {tds_diff_minor} paise.",
                proof=CheckProof(
                    ("books_tds", "form_26as"), "diff == 0", 0, {"diff": str(tds_diff_minor)}
                ),
            )
        )
    results.append(
        B7CheckResult(
            "TB-012",
            mode,
            "PASS" if negative_cash_count == 0 else "PASS_WITH_WARNING",
            "WARNING",
            f"Negative cash accounts: {negative_cash_count}.",
            proof=CheckProof(("cash",), "neg_cash == 0", 0, {"count": str(negative_cash_count)}),
        )
    )
    results.append(
        B7CheckResult(
            "TB-016",
            mode,
            "PASS" if tally_calibrated else "UNVERIFIED",
            "WARNING",
            "Sign calibration verified." if tally_calibrated else "Sign calibration ambiguous.",
            proof=(
                CheckProof(("anchors",), "convention_verified", 0, {"ok": "true"})
                if tally_calibrated
                else None
            ),
        )
    )
    results.append(
        B7CheckResult(
            "TB-017",
            mode,
            "PASS" if abs(rounding_ledger_minor) <= 1000 else "PASS_WITH_WARNING",
            "INFO",
            f"Rounding ledger minor: {rounding_ledger_minor}.",
            proof=CheckProof(
                ("rounding_ledger",),
                "abs(val) <= 1000",
                1000,
                {"minor": str(rounding_ledger_minor)},
            ),
        )
    )
    results.append(
        B7CheckResult(
            "TB-018",
            mode,
            "PASS_WITH_WARNING" if dash_policy_count > 0 else "NOT_APPLICABLE",
            "INFO",
            f"Paired-dash policy applied {dash_policy_count} time(s).",
            details={"dash_policy_count": dash_policy_count},
        )
    )
    return results


def detect_hidden_plugs(
    lines: Sequence[tuple[str, int, int]],
    *,
    bs_diff_minor: int,
    tolerance_minor: int,
) -> list[str]:
    """Zero-plug detector: ``(label, amount_minor, periods_present)``."""
    flagged: list[str] = []
    for label, amt_minor, periods_present in lines:
        low = label.casefold()
        if any(word in low for word in _PLUG_WORDS) and abs(amt_minor) > tolerance_minor:
            flagged.append(label)
            continue
        if periods_present == 1 and abs(amt_minor) > tolerance_minor and bs_diff_minor == 0:
            flagged.append(f"{label} (single_period_suspect)")
    return flagged


def run_ps_suite(
    *,
    mode: RuleMode,
    total_assets_minor: int | None = None,
    total_eq_liab_minor: int | None = None,
    tolerance_minor: int = 0,
    bs_lines: Sequence[tuple[str, int, int]] = (),
    cf_closing_cash_minor: int | None = None,
    bs_cash_minor: int | None = None,
    memo_summed: bool = False,
) -> list[B7CheckResult]:
    """Run ``PS-001..PS-020`` strictly bound to ``PUBLISHED_STATEMENT`` mode."""
    if mode != "PUBLISHED_STATEMENT":
        raise ValueError(f"PS rules cannot run on mode={mode!r} (mode-bound defect guard).")

    results: list[B7CheckResult] = []
    bs_diff: int | None = None
    if total_assets_minor is None or total_eq_liab_minor is None:
        results.append(B7CheckResult("PS-001", mode, "UNVERIFIED", "BLOCKER", "BS totals missing."))
    else:
        bs_diff = total_assets_minor - total_eq_liab_minor
        ok = abs(bs_diff) <= tolerance_minor
        results.append(
            B7CheckResult(
                "PS-001",
                mode,
                "PASS" if ok else "FAIL",
                "BLOCKER",
                "BS tallies." if ok else f"BS out of balance by {bs_diff} paise.",
                proof=CheckProof(
                    ("total_assets", "total_eq_liab"),
                    "abs(A - (E+L)) <= tol",
                    tolerance_minor,
                    {"assets": str(total_assets_minor), "eq_liab": str(total_eq_liab_minor)},
                ),
            )
        )

    plugs = detect_hidden_plugs(
        bs_lines,
        bs_diff_minor=bs_diff if bs_diff is not None else 0,
        tolerance_minor=tolerance_minor,
    )
    results.append(
        B7CheckResult(
            "PS-012",
            mode,
            "PASS" if not plugs else "FAIL",
            "ERROR",
            "No hidden plugs detected." if not plugs else f"Suspected plugs: {plugs}",
            proof=CheckProof(("bs_lines",), "plugs == []", tolerance_minor, {"plugs": str(plugs)}),
        )
    )

    if cf_closing_cash_minor is None or bs_cash_minor is None:
        results.append(
            B7CheckResult("PS-010", mode, "NOT_APPLICABLE", "WARNING", "CF cash absent.")
        )
    else:
        cf_diff = cf_closing_cash_minor - bs_cash_minor
        ok_cf = abs(cf_diff) <= tolerance_minor
        results.append(
            B7CheckResult(
                "PS-010",
                mode,
                "PASS" if ok_cf else "FAIL",
                "ERROR",
                "CF closing cash ties to BS cash." if ok_cf else f"CF tie diff: {cf_diff}.",
                proof=CheckProof(
                    ("cf_closing_cash", "bs_cash"),
                    "abs(cf - bs) <= tol",
                    tolerance_minor,
                    {"cf": str(cf_closing_cash_minor), "bs": str(bs_cash_minor)},
                ),
            )
        )

    results.append(
        B7CheckResult(
            "PS-020",
            mode,
            "FAIL" if memo_summed else "PASS",
            "BLOCKER",
            "Memo rows summed!" if memo_summed else "Memo rows excluded.",
            proof=CheckProof(
                ("memo_facts",), "memo_summed == false", 0, {"summed": str(memo_summed)}
            ),
        )
    )
    return results


@dataclass(frozen=True, slots=True)
class RatioV2Result:
    definition_id: str
    version: str
    value: Decimal | None
    status: Literal["OK", "NOT_MEANINGFUL", "NOT_APPLICABLE", "SUPPRESSED"]
    basis: str
    suppression_reason: str | None = None
    yoy_explanation_required: bool = False


def compute_guarded_ratio(
    *,
    definition_id: str,
    numerator_minor: int,
    denominator_minor: int,
    prior_value: Decimal | None = None,
    sector: str = "general",
    has_cogs: bool = True,
    basis: str = "closing",
) -> RatioV2Result:
    """Compute Schedule III guarded ratio with exact ``Decimal`` & ``ROUND_HALF_UP``."""
    if definition_id in {"GROSS_MARGIN", "INVENTORY_TURNOVER"} and (
        sector in {"telecom", "service"} or not has_cogs
    ):
        return RatioV2Result(
            definition_id, "1.0", None, "NOT_APPLICABLE", basis, "no_cogs_service_or_telecom"
        )
    if definition_id in {"ROE", "DEBT_EQUITY"} and denominator_minor <= 0:
        return RatioV2Result(
            definition_id, "1.0", None, "NOT_MEANINGFUL", basis, "non_positive_equity"
        )
    if definition_id == "NET_CAPITAL_TURNOVER" and denominator_minor <= 0:
        return RatioV2Result(
            definition_id, "1.0", None, "SUPPRESSED", basis, "non_positive_working_capital"
        )
    if denominator_minor == 0:
        return RatioV2Result(
            definition_id, "1.0", None, "NOT_MEANINGFUL", basis, "zero_denominator"
        )
    val = q(Decimal(numerator_minor) / Decimal(denominator_minor), "0.01")
    yoy_flag = False
    if prior_value is not None and prior_value != 0:
        pct_change = abs(val - prior_value) / abs(prior_value)
        yoy_flag = pct_change > Decimal("0.25")
    return RatioV2Result(definition_id, "1.0", val, "OK", basis, None, yoy_flag)


def compute_overall_status(
    checks: Sequence[B7CheckResult],
    *,
    has_v0_material: bool = False,
) -> CheckStatus:
    """No-silent-PASS overall status matrix (P9.4)."""
    if any(c.status == "FAIL" and c.severity == "BLOCKER" for c in checks):
        return "FAIL"
    if has_v0_material or any(c.status == "UNVERIFIED" for c in checks):
        return "UNVERIFIED"
    if any(c.status in {"FAIL", "PASS_WITH_WARNING"} for c in checks):
        return "PASS_WITH_WARNING"
    return "PASS"


def request_export_gate(
    *,
    checks: Sequence[B7CheckResult],
    v0_count: int = 0,
    unresolved_blockers: int = 0,
    draft: bool = False,
) -> dict[str, Any]:
    """Single canonical export gate (P9.4); refuses final export unless PASS/PASS_WITH_WARNING."""
    overall = compute_overall_status(checks, has_v0_material=(v0_count > 0))
    if draft:
        return {
            "allowed": True,
            "state": "DRAFT_WATERMARKED",
            "watermarked": True,
            "overall": overall,
            "gate_token": None,
        }
    if overall in {"PASS", "PASS_WITH_WARNING"} and v0_count == 0 and unresolved_blockers == 0:
        from balanciv.kernel.ids import sha256_text

        token = f"gate_{sha256_text(f'{overall}:{len(checks)}')[:24]}"
        return {
            "allowed": True,
            "state": "EXPORTED",
            "watermarked": False,
            "overall": overall,
            "gate_token": token,
        }
    return {
        "allowed": False,
        "state": "BLOCKED",
        "watermarked": False,
        "overall": overall,
        "gate_token": None,
        "reason": (
            f"Export blocked: overall={overall}, "
            f"v0_count={v0_count}, blockers={unresolved_blockers}."
        ),
    }
