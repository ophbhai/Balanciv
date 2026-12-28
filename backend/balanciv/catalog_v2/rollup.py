"""Deterministic Catalog v2.0 rollup helpers (232 selectable + 20 derived lines).

Pure, stateless, zero-I/O metadata layer shared by ``engine/mapping``,
``engine/statements``, ``engine/ratios``, ``exports/*``, and ``api/app.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from balanciv.catalog_v2.data import (
    CATALOG_BY_CODE,
    DERIVED_LINES_V2,
    SELECTABLE_CATALOG_V2,
    CatalogEntryV2,
)

RollupBucket = Literal[
    # Profit & Loss
    "revenue",
    "other_income",
    "cogs",
    "employee_benefits",
    "depreciation_amortisation",
    "impairment",
    "finance_costs",
    "operating_expenses",
    "jv_share",
    "exceptional",
    "tax",
    "oci",
    # Balance Sheet
    "current_asset",
    "non_current_asset",
    "current_liability",
    "non_current_liability",
    "equity_capital",
    "equity_retained",
    "equity_other",
    # Cash Flow
    "cf_operating",
    "cf_investing",
    "cf_financing",
    "cf_reconciliation",
    # Derived (read-only)
    "derived",
]

SELECTABLE_CODES_V2: frozenset[str] = frozenset(e.code for e in SELECTABLE_CATALOG_V2)
DERIVED_CODES_V2: frozenset[str] = frozenset(e.code for e in DERIVED_LINES_V2)
ALL_CODES_V2: frozenset[str] = SELECTABLE_CODES_V2 | DERIVED_CODES_V2
V2_BY_CODE: Mapping[str, CatalogEntryV2] = CATALOG_BY_CODE

# Explicit debt / cash / working-capital / add-back code sets derived from v2.0 metadata.
V2_CASH_CODES: frozenset[str] = frozenset({"CASH_AND_CASH_EQUIVALENTS"})
V2_SHORT_TERM_DEBT_CODES: frozenset[str] = frozenset(
    {
        "SHORT_TERM_BORROWINGS",
        "CURRENT_DEBT_SECURITIES",
        "CURRENT_DEPOSITS",
        "CURRENT_SUBORDINATED_LIABILITIES",
        "CURRENT_BORROWINGS",
    }
)
V2_LONG_TERM_DEBT_CODES: frozenset[str] = frozenset(
    {
        "LONG_TERM_BORROWINGS",
        "NONCURRENT_DEBT_SECURITIES",
        "NONCURRENT_DEPOSITS",
        "SUBORDINATED_LIABILITIES",
        "BORROWINGS",
    }
)
V2_LEASE_LIABILITY_CODES: frozenset[str] = frozenset(
    {
        "CURRENT_LEASE_LIABILITIES",
        "NONCURRENT_LEASE_LIABILITIES",
        "NON_CURRENT_LEASE_LIABILITIES",
    }
)
V2_ALL_DEBT_CODES: frozenset[str] = (
    V2_SHORT_TERM_DEBT_CODES | V2_LONG_TERM_DEBT_CODES | V2_LEASE_LIABILITY_CODES
)
V2_INVENTORY_CODES: frozenset[str] = frozenset(
    {
        e.code
        for e in SELECTABLE_CATALOG_V2
        if e.family == "current_assets" and e.parent == "INVENTORIES"
    }
    | {"INVENTORIES"}
)
V2_RECEIVABLE_CODES: frozenset[str] = frozenset(
    {
        e.code
        for e in SELECTABLE_CATALOG_V2
        if e.family == "current_assets" and e.parent == "TRADE_RECEIVABLES"
    }
)
V2_PAYABLE_CODES: frozenset[str] = frozenset(
    {
        e.code
        for e in SELECTABLE_CATALOG_V2
        if e.family == "current_liabilities" and e.parent in {"MSME", "OTHERS"}
    }
    | {"TRADE_PAYABLES"}
)
V2_OCI_CODES: frozenset[str] = frozenset(
    e.code for e in SELECTABLE_CATALOG_V2 if e.family == "equity" and e.parent == "OCI"
)
V2_CAPEX_CODES: frozenset[str] = frozenset(
    {
        "CF_PURCHASE_PPE",
        "CF_PURCHASE_INTANGIBLES",
        "CF_TELECOM_SPECTRUM_PAYMENT",
        "CF_CAPEX_PPE",
        "CF_CAPEX_INTANGIBLES",
    }
)
_DA_KEYWORDS = ("DEPRECIATION", "AMORTIS", "AMORTIZ")
_IMPAIR_KEYWORDS = ("IMPAIRMENT",)
_FINANCE_COST_KEYWORDS = ("FINANCE_COST", "INTEREST_EXPENSE")
_COGS_PARENTS = frozenset({"COST_OF_GOODS_SOLD", "COGS", "COST_OF_MATERIALS"})
_COGS_CODES = frozenset(
    {
        "COST_OF_GOODS_SOLD",
        "COST_OF_MATERIALS_CONSUMED",
        "PURCHASES_STOCK_IN_TRADE",
        "CHANGES_IN_INVENTORIES",
        "DIRECT_COSTS",
    }
)
_EMPLOYEE_CODES = frozenset(
    {
        "EMPLOYEE_BENEFITS",
        "EMPLOYEE_BENEFITS_SALARIES",
        "EMPLOYEE_BENEFITS_PF",
        "EMPLOYEE_BENEFITS_GRATUITY",
        "EMPLOYEE_BENEFITS_ESOP",
        "EMPLOYEE_BENEFITS_WELFARE",
    }
)


def v2_is_selectable(code: str) -> bool:
    """Return True iff ``code`` is one of the 232 selectable Catalog v2.0 codes."""
    return code in SELECTABLE_CODES_V2


def v2_is_derived(code: str) -> bool:
    """Return True iff ``code`` is one of the 20 read-only derived Catalog v2.0 lines."""
    return code in DERIVED_CODES_V2


def v2_statement_of(code: str) -> str | None:
    """Return ``'BS'``, ``'PL'``, or ``'CF'`` for any Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    return entry.statement if entry is not None else None


def v2_normal_balance(code: str) -> str | None:
    """Return ``'debit'`` or ``'credit'`` for any Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    return entry.normal_balance if entry is not None else None


def v2_label(code: str) -> str | None:
    """Return the canonical human label for any Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    return entry.label if entry is not None else None


def v2_report_order(code: str) -> int | None:
    """Return deterministic Schedule III report order for any Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    return entry.report_order if entry is not None else None


def v2_section_label(code: str) -> str | None:
    """Return the Schedule III Div II path/section for any Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    if entry is None:
        return None
    return entry.schedule_iii.get("div2") or entry.section.replace("_", " ").title()


def v2_sign_multiplier(code: str) -> int:
    """Return ``+1`` or ``-1`` presentation sign multiplier for a Catalog v2.0 code."""
    entry = CATALOG_BY_CODE.get(code)
    return entry.sign_multiplier if entry is not None else 1


def v2_rollup_bucket(code: str) -> RollupBucket | None:
    """Classify every single one of the 232 selectable v2.0 codes into its statutory bucket."""
    entry = CATALOG_BY_CODE.get(code)
    if entry is None:
        return None
    if entry.derived or not entry.selectable:
        return "derived"

    if entry.family == "current_assets":
        return "current_asset"
    if entry.family == "non_current_assets":
        return "non_current_asset"
    if entry.family == "current_liabilities":
        return "current_liability"
    if entry.family == "non_current_liabilities":
        return "non_current_liability"
    if entry.family == "equity":
        if entry.parent == "SHARE_CAPITAL":
            return "equity_capital"
        if entry.code == "RETAINED_EARNINGS":
            return "equity_retained"
        if entry.parent == "OCI":
            return "oci"
        return "equity_other"

    if entry.family == "revenue_and_income":
        if entry.parent == "OTHER_INCOME":
            return "other_income"
        if entry.code == "SHARE_OF_JV_ASSOCIATES":
            return "jv_share"
        if entry.code in {"EXCEPTIONAL_ITEMS", "EXTRAORDINARY_ITEMS", "DISCONTINUED_OPERATIONS"}:
            return "exceptional"
        return "revenue"

    if entry.family == "expenses":
        if entry.parent == "TAX_EXPENSE" or entry.code in {
            "TAX_EXPENSE",
            "CURRENT_TAX",
            "DEFERRED_TAX",
            "MAT_CREDIT",
        }:
            return "tax"
        if entry.code in _COGS_CODES or entry.parent in _COGS_PARENTS:
            return "cogs"
        if entry.code in _EMPLOYEE_CODES or "EMPLOYEE_BENEFIT" in entry.code:
            return "employee_benefits"
        if any(k in entry.code for k in _IMPAIR_KEYWORDS):
            return "impairment"
        if any(k in entry.code for k in _DA_KEYWORDS) or entry.parent in {
            "DEPRECIATION",
            "AMORTISATION",
            "DEPRECIATION_AMORTISATION",
        }:
            return "depreciation_amortisation"
        if any(k in entry.code for k in _FINANCE_COST_KEYWORDS) or entry.parent == "FINANCE_COSTS":
            return "finance_costs"
        return "operating_expenses"

    if entry.family == "cash_flow":
        bucket = entry.cashflow_bucket.casefold()
        if entry.parent == "RECONCILIATION" or "reconcil" in bucket:
            return "cf_reconciliation"
        if "investing" in bucket:
            return "cf_investing"
        if "financing" in bucket:
            return "cf_financing"
        return "cf_operating"

    return None


V2_DA_AND_IMPAIRMENT_CODES: frozenset[str] = frozenset(
    {
        e.code
        for e in SELECTABLE_CATALOG_V2
        if v2_rollup_bucket(e.code) in {"depreciation_amortisation", "impairment"}
    }
    | {"DEPRECIATION_AMORTIZATION"}
)
V2_FINANCE_COST_CODES: frozenset[str] = frozenset(
    {e.code for e in SELECTABLE_CATALOG_V2 if v2_rollup_bucket(e.code) == "finance_costs"}
    | {"INTEREST_EXPENSE"}
)
