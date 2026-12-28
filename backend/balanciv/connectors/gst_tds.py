"""P11.7 GST (GSTR-2B/3B) and TDS (Form 26AS/AIS) import and Decimal reconciliation.

NOTE [VERIFY]: Confirm statutory rounding rules per tax head (CGST/SGST/IGST/TDS)
with Indian tax counsel before overriding ``RoundingPolicy`` defaults.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from balanciv.kernel.money import D, RoundingTolerance, allocate, q, reconcile


@dataclass(frozen=True, slots=True)
class TaxLineItem:
    invoice_or_deductor_id: str
    tax_head: str
    amount: Decimal
    tax_period: str = ""


@dataclass(frozen=True, slots=True)
class TaxReconResult:
    tax_head: str
    books_total: Decimal
    return_total: Decimal
    diff: Decimal
    status: str  # MATCHED | ROUNDING_DIFF | GENUINE_DIFF | UNVERIFIED
    itc_at_risk: tuple[str, ...] = ()
    unmatched_tds: tuple[str, ...] = ()
    duplicates_detected: tuple[str, ...] = ()
    allocated_diff: tuple[Decimal, ...] = ()


def parse_gstr_json(raw: bytes, *, tax_head: str = "IGST") -> tuple[list[TaxLineItem], list[str]]:
    """Parse GSTR-2B / GSTR-3B JSON with schema check and duplicate-invoice detection."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Malformed GST JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("GST JSON must be an object containing an 'items' list.")

    seen: set[str] = set()
    dups: list[str] = []
    items: list[TaxLineItem] = []
    for entry in data["items"]:
        inv_id = str(entry.get("invoice_id", "")).strip()
        if not inv_id:
            raise ValueError("GST item missing invoice_id.")
        if inv_id in seen:
            dups.append(inv_id)
        seen.add(inv_id)
        items.append(
            TaxLineItem(
                invoice_or_deductor_id=inv_id,
                tax_head=str(entry.get("tax_head", tax_head)),
                amount=q(D(str(entry.get("amount", "0")))),
                tax_period=str(entry.get("tax_period", "")),
            )
        )
    return items, dups


def parse_tds_json(raw: bytes) -> tuple[list[TaxLineItem], list[str]]:
    """Parse Form 26AS / AIS JSON entries."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Malformed TDS JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("TDS JSON must be an object containing an 'entries' list.")
    seen: set[str] = set()
    dups: list[str] = []
    items: list[TaxLineItem] = []
    for entry in data["entries"]:
        ded_id = str(entry.get("deductor_ref", "")).strip()
        if not ded_id:
            raise ValueError("TDS entry missing deductor_ref.")
        if ded_id in seen:
            dups.append(ded_id)
        seen.add(ded_id)
        items.append(
            TaxLineItem(
                invoice_or_deductor_id=ded_id,
                tax_head=str(entry.get("tax_head", "TDS")),
                amount=q(D(str(entry.get("amount", "0")))),
                tax_period=str(entry.get("tax_period", "")),
            )
        )
    return items, dups


def reconcile_gst(
    books: Sequence[TaxLineItem],
    gstr_2b: Sequence[TaxLineItem] | None,
    *,
    tax_head: str = "GST_INPUT",
    tol: RoundingTolerance | None = None,
    duplicates: Sequence[str] = (),
) -> TaxReconResult:
    """Reconcile books vs GSTR-2B (feeds ``TB-008``; ``UNVERIFIED`` if absent)."""
    if gstr_2b is None:
        b_tot = q(sum((i.amount for i in books), Decimal("0.00")))
        return TaxReconResult(tax_head, b_tot, Decimal("0.00"), b_tot, "UNVERIFIED")

    books_by_id: dict[str, Decimal] = {}
    for item in books:
        books_by_id[item.invoice_or_deductor_id] = (
            books_by_id.get(item.invoice_or_deductor_id, Decimal("0.00")) + item.amount
        )
    ret_by_id: dict[str, Decimal] = {}
    for item in gstr_2b:
        ret_by_id[item.invoice_or_deductor_id] = (
            ret_by_id.get(item.invoice_or_deductor_id, Decimal("0.00")) + item.amount
        )

    b_tot = q(sum(books_by_id.values(), Decimal("0.00")))
    r_tot = q(sum(ret_by_id.values(), Decimal("0.00")))
    within, diff = reconcile(b_tot, r_tot, tol=tol or RoundingTolerance(abs_tol=Decimal("1.00")))
    itc_at_risk = tuple(sorted(inv for inv in books_by_id if inv not in ret_by_id))

    if diff == Decimal("0.00") and not itc_at_risk:
        status = "MATCHED"
    elif within and not itc_at_risk:
        status = "ROUNDING_DIFF"
    else:
        status = "GENUINE_DIFF"

    alloc_weights: list[Decimal | int | str] = [abs(v) for v in books_by_id.values() if abs(v) > 0]
    allocated = tuple(allocate(diff, alloc_weights)) if (diff != 0 and alloc_weights) else ()
    return TaxReconResult(
        tax_head=tax_head,
        books_total=b_tot,
        return_total=r_tot,
        diff=q(diff),
        status=status,
        itc_at_risk=itc_at_risk,
        duplicates_detected=tuple(duplicates),
        allocated_diff=allocated,
    )


def reconcile_tds(
    books_receivable: Sequence[TaxLineItem],
    form_26as: Sequence[TaxLineItem] | None,
    *,
    tol: RoundingTolerance | None = None,
) -> TaxReconResult:
    """Reconcile TDS vs Form 26AS/AIS (never nets unmatched; feeds ``TB-009``)."""
    if form_26as is None:
        b_tot = q(sum((i.amount for i in books_receivable), Decimal("0.00")))
        return TaxReconResult("TDS_RECEIVABLE", b_tot, Decimal("0.00"), b_tot, "UNVERIFIED")

    books_ids = {i.invoice_or_deductor_id for i in books_receivable}
    ret_ids = {i.invoice_or_deductor_id for i in form_26as}
    unmatched = tuple(sorted(books_ids ^ ret_ids))
    b_tot = q(sum((i.amount for i in books_receivable), Decimal("0.00")))
    r_tot = q(sum((i.amount for i in form_26as), Decimal("0.00")))
    within, diff = reconcile(b_tot, r_tot, tol=tol or RoundingTolerance(abs_tol=Decimal("1.00")))
    status = (
        "MATCHED"
        if (diff == 0 and not unmatched)
        else ("ROUNDING_DIFF" if (within and not unmatched) else "GENUINE_DIFF")
    )
    return TaxReconResult(
        tax_head="TDS_RECEIVABLE",
        books_total=b_tot,
        return_total=r_tot,
        diff=q(diff),
        status=status,
        unmatched_tds=unmatched,
    )
