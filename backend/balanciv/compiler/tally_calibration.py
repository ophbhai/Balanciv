"""Anchor-based Tally sign calibration (``TB-016``, R02 — never relies on Dr==Cr alone)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from balanciv.compiler.models import (
    CompilerFlag,
    TallyCalibrationResult,
    TypedRow,
)

_DEBIT_ANCHORS = (
    "cash-in-hand",
    "cash in hand",
    "sundry debtors",
    "trade receivables",
    "fixed assets",
    "property plant",
    "purchase accounts",
    "purchases",
    "bank accounts",
    "bank oc",
    "direct expenses",
    "indirect expenses",
    "stock-in-hand",
    "inventories",
)
_CREDIT_ANCHORS = (
    "capital account",
    "share capital",
    "sundry creditors",
    "trade payables",
    "sales accounts",
    "sales",
    "reserves & surplus",
    "reserves and surplus",
    "duties & taxes",
    "secured loans",
    "unsecured loans",
    "loans (liability)",
)


def _match_anchor(text: str) -> str | None:
    low = text.casefold()
    for tok in _DEBIT_ANCHORS:
        if tok in low:
            return "DEBIT"
    for tok in _CREDIT_ANCHORS:
        if tok in low:
            return "CREDIT"
    return None


def calibrate_tally_signs(
    rows: Sequence[TypedRow],
    *,
    deemed_positive_map: dict[int, str] | None = None,
    sheet_or_page: str = "",
) -> tuple[TallyCalibrationResult, list[CompilerFlag]]:
    """Determine Convention A (positive debit) vs Convention B (Tally negative debit)."""
    flags: list[CompilerFlag] = []
    score_a = 0  # Standard positive debit / negative credit.
    score_b = 0  # Tally negative debit / positive credit.
    deemed_agree = 0
    evidence: list[str] = []

    for row in rows:
        if row.row_type != "LEDGER":
            continue
        anchor_text = f"{row.account_group or ''} {row.label}".strip()
        expected = _match_anchor(anchor_text)
        if expected is None:
            continue
        signed_val: int | None = None
        for cell in row.cells:
            if cell.amount_minor is not None and cell.amount_minor != 0:
                signed_val = cell.amount_minor
                break
        if signed_val is None:
            continue

        if expected == "DEBIT":
            if signed_val > 0:
                score_a += 1
                evidence.append(f"R{row.row_num}:{row.label}=+{signed_val}(A)")
            else:
                score_b += 1
                evidence.append(f"R{row.row_num}:{row.label}={signed_val}(B)")
        else:
            if signed_val < 0:
                score_a += 1
                evidence.append(f"R{row.row_num}:{row.label}={signed_val}(A)")
            else:
                score_b += 1
                evidence.append(f"R{row.row_num}:{row.label}=+{signed_val}(B)")

        # Cross-check IsDeemedPositive when supplied by Tally XML.
        if deemed_positive_map and row.row_num in deemed_positive_map:
            flag_yes = deemed_positive_map[row.row_num].strip().casefold() == "yes"
            if (expected == "DEBIT" and flag_yes) or (expected == "CREDIT" and not flag_yes):
                deemed_agree += 1
                if signed_val < 0 and expected == "DEBIT":
                    score_b += 1
                elif signed_val > 0 and expected == "CREDIT":
                    score_b += 1

    total = score_a + score_b
    if total == 0 or score_a == score_b or max(score_a, score_b) < 2:
        result = TallyCalibrationResult(
            convention="AMBIGUOUS",
            confidence=Decimal("0.00") if total == 0 else Decimal("0.50"),
            verified=False,
            anchor_a_score=score_a,
            anchor_b_score=score_b,
            deemed_positive_agreement=deemed_agree,
            evidence=tuple(evidence[:10]),
        )
        flags.append(
            CompilerFlag(
                code="TB-016",
                severity="WARNING",
                message=(
                    "Tally sign convention could not be verified unambiguously from anchor "
                    "ledgers; marked UNVERIFIED pending user confirmation."
                ),
                sheet_or_page=sheet_or_page,
                details=result.to_dict(),
            )
        )
        return result, flags

    winner: Literal["STANDARD_POSITIVE_DEBIT", "TALLY_NEGATIVE_DEBIT"] = (
        "STANDARD_POSITIVE_DEBIT" if score_a > score_b else "TALLY_NEGATIVE_DEBIT"
    )
    win_score = max(score_a, score_b)
    confidence = (Decimal(win_score) / Decimal(total)).quantize(Decimal("0.01"))
    verified = confidence >= Decimal("0.75")
    result = TallyCalibrationResult(
        convention=winner if verified else "AMBIGUOUS",
        confidence=confidence,
        verified=verified,
        anchor_a_score=score_a,
        anchor_b_score=score_b,
        deemed_positive_agreement=deemed_agree,
        evidence=tuple(evidence[:10]),
    )
    if not verified:
        flags.append(
            CompilerFlag(
                code="TB-016",
                severity="WARNING",
                message=(
                    f"Tally anchor scores are inconclusive (A={score_a}, B={score_b}); "
                    "confirm sign convention before exporting."
                ),
                sheet_or_page=sheet_or_page,
                details=result.to_dict(),
            )
        )
    return result, flags
