"""C1-C12 accounting validation controls, legacy alias lookup & catalog tree builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from balanciv.catalog_v2.data import (
    CATALOG_BY_CODE,
    CATALOG_VERSION,
    DERIVED_LINES_V2,
    FAMILY_META,
    LEGACY_54_MAP,
    SELECTABLE_CATALOG_V2,
    CatalogEntryV2,
)
from balanciv.kernel.money import D

GuardStatus = Literal["PASS", "WARNING", "FAIL", "NOT_APPLICABLE"]


@dataclass(frozen=True, slots=True)
class GuardResult:
    control_id: str
    rule: str
    status: GuardStatus
    message: str
    blocking: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "control_id": self.control_id,
            "rule": self.rule,
            "status": self.status,
            "message": self.message,
            "blocking": self.blocking,
        }


def format_report_preview(entry: CatalogEntryV2) -> str:
    """Build plain-language pre-save destination preview for a canonical code."""
    stmt_label = {"BS": "Balance Sheet", "PL": "P&L", "CF": "Cash Flow"}[entry.statement]
    target = entry.schedule_iii.get("div2", entry.label)
    parts = [p.strip() for p in target.split(">") if p.strip()]
    if parts and parts[0].upper() in {"P&L", "CF", "BS"}:
        path = " > ".join([stmt_label, *parts[1:]])
    else:
        path = " > ".join([stmt_label, *parts])
    if entry.statement != "CF" and entry.cashflow_bucket not in {"", "derived"}:
        return f"{path}; CF > {entry.cashflow_bucket}"
    return path


def resolve_legacy_alias(code: str) -> tuple[str | None, str | None, str | None]:
    """Resolve a legacy 54-code string to ``(v2_code, verdict, note)``."""
    upper = code.strip().upper()
    if upper in CATALOG_BY_CODE:
        return upper, None, None
    meta = LEGACY_54_MAP.get(upper)
    if meta is None:
        return None, None, None
    verdict = str(meta["verdict"])
    targets = tuple(str(t) for t in meta["targets"])  # type: ignore[attr-defined]
    if verdict == "RETIRE":
        return (
            targets[0],
            "RETIRE",
            f"Legacy code {upper} is retired (computed total {targets[0]}).",
        )
    if verdict == "SPLIT":
        return (
            None,
            "SPLIT",
            f"Legacy code {upper} was split into {', '.join(targets)}; pick a specific v2 code.",
        )
    return targets[0], verdict, f"Legacy alias {upper} resolved to {targets[0]}."


def _normalize_industries(raw: Sequence[str] | None) -> tuple[str, ...]:
    enabled = {"general"}
    for item in raw or ():
        for part in item.split(","):
            cleaned = part.strip().casefold()
            if cleaned:
                enabled.add(cleaned)
    return tuple(sorted(enabled))


def build_catalog_response(
    *,
    industry: Sequence[str] | None = None,
    selectable: bool | None = True,
    search: str = "",
) -> dict[str, object]:
    """Build ``GET /api/catalog/v2`` response grouped by 8 families + read-only derived lines."""
    enabled = _normalize_industries(industry)
    q_text = search.strip().casefold()

    def _matches_search(entry: CatalogEntryV2) -> bool:
        if not q_text:
            return True
        hay = " ".join(
            [
                entry.code,
                entry.label,
                *entry.aliases,
                *entry.tally_groups,
                *entry.keywords,
                entry.schedule_iii.get("div2", ""),
            ]
        ).casefold()
        return q_text in hay

    def _matches_industry(entry: CatalogEntryV2) -> bool:
        return any(ind.casefold() in enabled for ind in entry.industry)

    # Per PDF p. 8 & C11: search finds telecom/NBFC codes even when pack is disabled!
    filtered_selectable: list[CatalogEntryV2] = []
    if selectable is None or selectable is True:
        for entry in SELECTABLE_CATALOG_V2:
            if not _matches_search(entry):
                continue
            if not q_text and not _matches_industry(entry):
                continue
            filtered_selectable.append(entry)

    families_out: list[dict[str, object]] = []
    for fam_id, fam_label, stmt in FAMILY_META:
        fam_items = [e for e in filtered_selectable if e.family == fam_id]
        sections_map: dict[str, list[dict[str, object]]] = {}
        for item in fam_items:
            payload = item.to_dict()
            payload["report_preview"] = format_report_preview(item)
            payload["industry_pack_enabled"] = _matches_industry(item)
            sections_map.setdefault(item.parent, []).append(payload)
        sections = [
            {"id": sec_id, "label": sec_id.replace("_", " ").title(), "items": items}
            for sec_id, items in sections_map.items()
        ]
        families_out.append(
            {
                "id": fam_id,
                "label": fam_label,
                "statement": stmt,
                "count": len(fam_items),
                "sections": sections,
            }
        )

    derived_out: list[dict[str, object]] = []
    if selectable is None or selectable is False:
        for entry in DERIVED_LINES_V2:
            if _matches_search(entry):
                d = entry.to_dict()
                d["report_preview"] = f"{entry.statement} > Derived (read-only) > {entry.label}"
                derived_out.append(d)

    legacy_out = [
        {
            "legacy_code": k,
            "verdict": v["verdict"],
            "targets": list(v["targets"]),  # type: ignore[call-overload]
        }
        for k, v in sorted(LEGACY_54_MAP.items())
    ]

    return {
        "version": CATALOG_VERSION,
        "count": len(filtered_selectable) if selectable is not False else len(derived_out),
        "selectable_count": len(SELECTABLE_CATALOG_V2),
        "derived_count": len(DERIVED_LINES_V2),
        "total_count": len(SELECTABLE_CATALOG_V2) + len(DERIVED_LINES_V2),
        "enabled_industries": list(enabled),
        "families": families_out,
        "derived_lines": derived_out,
        "legacy_54_map": legacy_out,
    }


def evaluate_c1_to_c12(
    *,
    code: str | None,
    amount: Decimal | None = None,
    enabled_industries: Sequence[str] | None = None,
    duplicate_exists: bool = False,
    unmapped_count: int = 0,
    bs_assets: Decimal | None = None,
    bs_liabilities_equity: Decimal | None = None,
    cf_closing: Decimal | None = None,
    bs_cash: Decimal | None = None,
    parent_split_diff: Decimal | None = None,
    msme_diff: Decimal | None = None,
    dta_dtl_offset_confirmed: bool = False,
    cf_tie_diff: Decimal | None = None,
    existing_codes: Mapping[str, str] | None = None,
) -> list[GuardResult]:
    """Evaluate all 12 controls (C1-C12) from Section 14 of Canonical Catalog v2.0."""
    enabled = set(_normalize_industries(enabled_industries))
    cleaned_code = (code or "").strip().upper()
    entry = CATALOG_BY_CODE.get(cleaned_code)
    guards: list[GuardResult] = []

    # C1 Completeness
    if not cleaned_code or entry is None or unmapped_count > 0:
        msg = "Blank or unknown canonical code." if not entry else f"{unmapped_count} unmapped."
        guards.append(GuardResult("C1", "Completeness", "FAIL", msg, blocking=True))
    else:
        guards.append(GuardResult("C1", "Completeness", "PASS", f"{cleaned_code} is non-null."))

    # C2 No derived mapping
    if entry is not None and (entry.derived or not entry.selectable):
        guards.append(
            GuardResult(
                "C2",
                "No derived mapping",
                "FAIL",
                f"{cleaned_code} is a read-only derived total and cannot be mapped.",
                blocking=True,
            )
        )
    else:
        guards.append(
            GuardResult("C2", "No derived mapping", "PASS", "Code is selectable (non-derived).")
        )

    # C3 Balance sheet
    if bs_assets is not None and bs_liabilities_equity is not None:
        diff = D(bs_assets) - D(bs_liabilities_equity)
        ok = abs(diff) < Decimal("1.00")
        guards.append(
            GuardResult(
                "C3",
                "Balance sheet",
                "PASS" if ok else "FAIL",
                f"Assets - (L+E) = {diff}.",
                blocking=not ok,
            )
        )
    else:
        guards.append(
            GuardResult("C3", "Balance sheet", "NOT_APPLICABLE", "Run totals not supplied.")
        )

    # C4 Cash reconciliation
    if cf_closing is not None and bs_cash is not None:
        diff = D(cf_closing) - D(bs_cash)
        ok = abs(diff) < Decimal("0.01")
        guards.append(
            GuardResult(
                "C4",
                "Cash reconciliation",
                "PASS" if ok else "FAIL",
                f"CF closing - BS cash = {diff}.",
                blocking=not ok,
            )
        )
    else:
        guards.append(
            GuardResult("C4", "Cash reconciliation", "NOT_APPLICABLE", "Cash totals not supplied.")
        )

    # C5 Current/non-current split
    if parent_split_diff is not None:
        ok = abs(D(parent_split_diff)) < Decimal("0.01")
        guards.append(
            GuardResult(
                "C5",
                "Current/non-current split",
                "PASS" if ok else "WARNING",
                f"Split reconciliation diff = {parent_split_diff}.",
            )
        )
    else:
        guards.append(
            GuardResult(
                "C5",
                "Current/non-current split",
                "NOT_APPLICABLE",
                "No split total supplied.",
            )
        )

    # C6 MSME split
    if msme_diff is not None:
        ok = abs(D(msme_diff)) < Decimal("0.01")
        guards.append(
            GuardResult(
                "C6",
                "MSME split",
                "PASS" if ok else "WARNING",
                f"Trade payables - (MSME + Others) = {msme_diff}.",
            )
        )
    else:
        guards.append(GuardResult("C6", "MSME split", "NOT_APPLICABLE", "MSME split not supplied."))

    # C7 DTA/DTL offset confirmation
    if entry is not None and entry.code in {"DEFERRED_TAX_ASSETS", "DEFERRED_TAX_LIABILITIES"}:
        guards.append(
            GuardResult(
                "C7",
                "DTA/DTL offset",
                "PASS" if dta_dtl_offset_confirmed else "WARNING",
                "Offset confirmed."
                if dta_dtl_offset_confirmed
                else "Entity-level legal DTA/DTL offset confirmation required.",
            )
        )
    else:
        guards.append(
            GuardResult("C7", "DTA/DTL offset", "NOT_APPLICABLE", "Non-deferred-tax code.")
        )

    # C8 Cash-flow tie
    if cf_tie_diff is not None:
        ok = abs(D(cf_tie_diff)) < Decimal("0.01")
        guards.append(
            GuardResult(
                "C8",
                "Cash-flow tie",
                "PASS" if ok else "FAIL",
                f"(OCF+ICF+FCF+FX) - net change = {cf_tie_diff}.",
                blocking=not ok,
            )
        )
    else:
        guards.append(GuardResult("C8", "Cash-flow tie", "NOT_APPLICABLE", "CF sections absent."))

    # C9 Sign integrity
    if entry is not None and amount is not None and amount != 0:
        d_amt = D(amount)
        contra = (entry.normal_balance == "debit" and d_amt < 0) or (
            entry.normal_balance == "credit" and d_amt > 0
        )
        guards.append(
            GuardResult(
                "C9",
                "Sign integrity",
                "WARNING" if contra else "PASS",
                f"Contra/unexpected sign for {entry.normal_balance}-normal code (review required)."
                if contra
                else "Balance sign aligns with normal balance.",
            )
        )
    else:
        guards.append(GuardResult("C9", "Sign integrity", "NOT_APPLICABLE", "No nonzero amount."))

    # C10 Duplicate mapping
    guards.append(
        GuardResult(
            "C10",
            "Duplicate mapping",
            "FAIL" if duplicate_exists else "PASS",
            "Ledger already mapped in this period."
            if duplicate_exists
            else "Unique per (ledger_id, period_id).",
            blocking=duplicate_exists,
        )
    )

    # C11 Industry pack gating
    if entry is not None and not any(i.casefold() in enabled for i in entry.industry):
        req_packs = ", ".join(entry.industry)
        guards.append(
            GuardResult(
                "C11",
                "Industry pack",
                "WARNING",
                f"{entry.code} belongs to industry pack [{req_packs}] (not enabled on entity).",
            )
        )
    else:
        guards.append(
            GuardResult("C11", "Industry pack", "PASS", "Code enabled for entity profile.")
        )

    # C12 XBRL readiness
    if entry is not None and (not entry.xbrl_concept or not entry.taxonomy_version):
        guards.append(
            GuardResult(
                "C12",
                "XBRL readiness",
                "WARNING",
                f"{entry.code} is missing XBRL concept or taxonomy version.",
            )
        )
    else:
        _ = existing_codes
        guards.append(
            GuardResult(
                "C12",
                "XBRL readiness",
                "PASS",
                "Indicative XBRL concept and taxonomy version present (validate before filing).",
            )
        )

    return guards
