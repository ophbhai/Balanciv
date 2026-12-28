"""Deterministic seed of every flat canonical code into ``canonical_node``."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Final

from balanciv.catalog_v2.rollup import V2_BY_CODE
from balanciv.engine.mapping import (
    CANONICAL_LINE_ITEMS,
    IND_AS_SCH_III_LABELS,
    _normal_balance_for_code,
)
from balanciv.exports.powerbi_pro import STATEMENT_LAYOUT_ROWS

TAXONOMY_VERSION: Final[str] = "2026.1-sch3-indas118"


@dataclass(frozen=True, slots=True)
class CanonicalNodeSeed:
    node_key: str
    taxonomy_path: str
    taxonomy_version: str
    label: str
    statement: str
    section: str
    node_type: str
    normal_balance: str
    divisions: str
    indas118_category: str
    cf_category: str
    ratio_roles: str
    xbrl_candidates: str
    tally_groups: str
    status: str = "ACTIVE"
    superseded_by: str | None = None


# Explicit dotted Schedule III / Ind AS 118 taxonomy paths for every flat code in the repo.
# Every path is unique, lowercase dotted hierarchy, and tree-valid.
_EXPLICIT_PATHS: dict[str, tuple[str, str, str, str, str, str, tuple[str, ...]]] = {
    # (taxonomy_path, statement, section, node_type, indas118_category, cf_category, tally_groups)
    # --- P&L ---
    "REVENUE": (
        "pnl.income.operating.revenue",
        "PROFIT_AND_LOSS",
        "Income",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Sales Accounts", "Direct Incomes"),
    ),
    "OTHER_INCOME": (
        "pnl.income.other.other_income",
        "PROFIT_AND_LOSS",
        "Income",
        "LEAF",
        "INVESTING",
        "NONE",
        ("Indirect Incomes",),
    ),
    "COST_OF_GOODS_SOLD": (
        "pnl.expense.direct.cogs",
        "PROFIT_AND_LOSS",
        "Expenses",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Purchase Accounts", "Direct Expenses"),
    ),
    "GROSS_PROFIT": (
        "pnl.subtotal.gross_profit",
        "PROFIT_AND_LOSS",
        "Subtotals",
        "SUBTOTAL",
        "OPERATING",
        "NONE",
        (),
    ),
    "EMPLOYEE_BENEFITS": (
        "pnl.expense.operating.employee_benefits",
        "PROFIT_AND_LOSS",
        "Expenses",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Indirect Expenses",),
    ),
    "DEPRECIATION_AMORTIZATION": (
        "pnl.expense.operating.depreciation_amortization",
        "PROFIT_AND_LOSS",
        "Expenses",
        "LEAF",
        "OPERATING",
        "OPERATING_NONCASH",
        ("Indirect Expenses",),
    ),
    "OPERATING_EXPENSES": (
        "pnl.expense.operating.general",
        "PROFIT_AND_LOSS",
        "Expenses",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Indirect Expenses",),
    ),
    "OTHER_OPERATING_EXPENSES": (
        "pnl.expense.operating.other",
        "PROFIT_AND_LOSS",
        "Expenses",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Indirect Expenses",),
    ),
    "EBITDA": (
        "pnl.subtotal.ebitda",
        "PROFIT_AND_LOSS",
        "Subtotals",
        "SUBTOTAL",
        "OPERATING",
        "NONE",
        (),
    ),
    "INTEREST_EXPENSE": (
        "pnl.expense.finance.interest",
        "PROFIT_AND_LOSS",
        "Finance Costs",
        "LEAF",
        "FINANCING",
        "FINANCING",
        ("Indirect Expenses",),
    ),
    "SHARE_OF_JV_ASSOCIATES": (
        "pnl.income.associates.share_of_jv",
        "PROFIT_AND_LOSS",
        "Share of JV/Associates",
        "LEAF",
        "INVESTING",
        "NONE",
        ("Indirect Incomes",),
    ),
    "EXCEPTIONAL_ITEMS": (
        "pnl.expense.exceptional.items",
        "PROFIT_AND_LOSS",
        "Exceptional Items",
        "LEAF",
        "OPERATING",
        "NONE",
        ("Indirect Expenses",),
    ),
    "PROFIT_BEFORE_TAX": (
        "pnl.subtotal.pbt",
        "PROFIT_AND_LOSS",
        "Subtotals",
        "SUBTOTAL",
        "OPERATING",
        "NONE",
        (),
    ),
    "TAX_EXPENSE": (
        "pnl.tax.income_tax",
        "PROFIT_AND_LOSS",
        "Tax Expense",
        "LEAF",
        "TAX",
        "OPERATING",
        ("Duties & Taxes",),
    ),
    "PROFIT_AFTER_TAX": (
        "pnl.subtotal.pat",
        "PROFIT_AND_LOSS",
        "Subtotals",
        "SUBTOTAL",
        "TOTAL",
        "NONE",
        (),
    ),
    "MINORITY_INTEREST": (
        "pnl.allocation.minority_interest",
        "PROFIT_AND_LOSS",
        "Allocations",
        "LEAF",
        "TOTAL",
        "NONE",
        (),
    ),
    "NET_PROFIT": (
        "pnl.total.net_profit",
        "PROFIT_AND_LOSS",
        "Bottom Line",
        "TOTAL",
        "TOTAL",
        "OPERATING",
        (),
    ),
    # --- Balance Sheet: Assets ---
    "CASH_AND_CASH_EQUIVALENTS": (
        "bs.asset.current.cash_and_equivalents",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "CASH",
        ("Cash-in-Hand", "Bank Accounts"),
    ),
    "CURRENT_INVESTMENTS": (
        "bs.asset.current.investments",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "INVESTING",
        ("Investments",),
    ),
    "TRADE_RECEIVABLES": (
        "bs.asset.current.trade_receivables",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Sundry Debtors",),
    ),
    "OTHER_RECEIVABLES": (
        "bs.asset.current.other_receivables",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Loans & Advances (Asset)",),
    ),
    "INVENTORIES": (
        "bs.asset.current.inventories",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Stock-in-Hand",),
    ),
    "PREPAID_EXPENSES": (
        "bs.asset.current.prepaid_expenses",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Current Assets",),
    ),
    "OTHER_CURRENT_ASSETS": (
        "bs.asset.current.other",
        "BALANCE_SHEET",
        "Current Assets",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Current Assets",),
    ),
    "CURRENT_ASSETS": (
        "bs.asset.current.total",
        "BALANCE_SHEET",
        "Current Assets",
        "SUBTOTAL",
        "BS",
        "NONE",
        (),
    ),
    "FIXED_ASSETS_PPE": (
        "bs.asset.non_current.ppe",
        "BALANCE_SHEET",
        "Non-Current Assets",
        "LEAF",
        "BS",
        "INVESTING",
        ("Fixed Assets",),
    ),
    "INTANGIBLE_ASSETS": (
        "bs.asset.non_current.intangibles",
        "BALANCE_SHEET",
        "Non-Current Assets",
        "LEAF",
        "BS",
        "INVESTING",
        ("Fixed Assets",),
    ),
    "NON_CURRENT_INVESTMENTS": (
        "bs.asset.non_current.investments",
        "BALANCE_SHEET",
        "Non-Current Assets",
        "LEAF",
        "BS",
        "INVESTING",
        ("Investments",),
    ),
    "DEFERRED_TAX_ASSETS": (
        "bs.asset.non_current.deferred_tax",
        "BALANCE_SHEET",
        "Non-Current Assets",
        "LEAF",
        "BS",
        "NONE",
        ("Current Assets",),
    ),
    "OTHER_NON_CURRENT_ASSETS": (
        "bs.asset.non_current.other",
        "BALANCE_SHEET",
        "Non-Current Assets",
        "LEAF",
        "BS",
        "NONE",
        ("Misc. Expenses (ASSET)",),
    ),
    "TOTAL_ASSETS": (
        "bs.asset.total",
        "BALANCE_SHEET",
        "Total Assets",
        "TOTAL",
        "BS",
        "NONE",
        (),
    ),
    # --- Balance Sheet: Liabilities ---
    "TRADE_PAYABLES": (
        "bs.liability.current.trade_payables",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Sundry Creditors",),
    ),
    "ACCRUED_EXPENSES": (
        "bs.liability.current.accrued_expenses",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Current Liabilities",),
    ),
    "CURRENT_BORROWINGS": (
        "bs.liability.current.borrowings",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "FINANCING",
        ("Secured Loans", "Unsecured Loans"),
    ),
    "CURRENT_LEASE_LIABILITIES": (
        "bs.liability.current.lease_liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "FINANCING",
        ("Current Liabilities",),
    ),
    "CURRENT_TAX_LIABILITIES": (
        "bs.liability.current.tax_liabilities",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Duties & Taxes",),
    ),
    "CURRENT_UNEARNED_REVENUE": (
        "bs.liability.current.unearned_revenue",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Current Liabilities",),
    ),
    "OTHER_CURRENT_LIABILITIES": (
        "bs.liability.current.other",
        "BALANCE_SHEET",
        "Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Current Liabilities", "Provisions"),
    ),
    "CURRENT_LIABILITIES": (
        "bs.liability.current.total",
        "BALANCE_SHEET",
        "Current Liabilities",
        "SUBTOTAL",
        "BS",
        "NONE",
        (),
    ),
    "BORROWINGS": (
        "bs.liability.non_current.borrowings",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "FINANCING",
        ("Loans (Liability)", "Secured Loans", "Unsecured Loans"),
    ),
    "NON_CURRENT_LEASE_LIABILITIES": (
        "bs.liability.non_current.lease_liabilities",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "FINANCING",
        ("Loans (Liability)",),
    ),
    "NON_CURRENT_UNEARNED_REVENUE": (
        "bs.liability.non_current.unearned_revenue",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Provisions",),
    ),
    "EMPLOYEE_BENEFIT_OBLIGATIONS": (
        "bs.liability.non_current.employee_obligations",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "OPERATING_WC",
        ("Provisions",),
    ),
    "DEFERRED_TAX_LIABILITIES": (
        "bs.liability.non_current.deferred_tax",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "NONE",
        ("Duties & Taxes",),
    ),
    "OTHER_NON_CURRENT_LIABILITIES": (
        "bs.liability.non_current.other",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "LEAF",
        "BS",
        "NONE",
        ("Provisions",),
    ),
    "LONG_TERM_LIABILITIES": (
        "bs.liability.non_current.total",
        "BALANCE_SHEET",
        "Non-Current Liabilities",
        "SUBTOTAL",
        "BS",
        "NONE",
        (),
    ),
    "TOTAL_LIABILITIES": (
        "bs.liability.total",
        "BALANCE_SHEET",
        "Total Liabilities",
        "TOTAL",
        "BS",
        "NONE",
        (),
    ),
    # --- Balance Sheet: Equity ---
    "SHARE_CAPITAL": (
        "bs.equity.share_capital",
        "BALANCE_SHEET",
        "Equity",
        "LEAF",
        "BS",
        "FINANCING",
        ("Capital Account",),
    ),
    "RETAINED_EARNINGS": (
        "bs.equity.retained_earnings",
        "BALANCE_SHEET",
        "Equity",
        "LEAF",
        "BS",
        "NONE",
        ("Reserves & Surplus",),
    ),
    "CURRENT_PERIOD_PROFIT": (
        "bs.equity.current_period_profit",
        "BALANCE_SHEET",
        "Equity",
        "LEAF",
        "BS",
        "NONE",
        (),
    ),
    "EQUITY_TOTAL": (
        "bs.equity.total",
        "BALANCE_SHEET",
        "Total Equity",
        "TOTAL",
        "BS",
        "NONE",
        (),
    ),
    # --- Cash Flow ---
    "CF_NET_PROFIT": (
        "cf.operating.net_profit",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_DEPRECIATION_ADD_BACK": (
        "cf.operating.depreciation_add_back",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_INTEREST_ADD_BACK": (
        "cf.operating.interest_add_back",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_GAIN_LOSS_ON_ASSET_SALE": (
        "cf.operating.gain_loss_asset_sale",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_OTHER_OPERATING_ADJUSTMENTS": (
        "cf.operating.other_adjustments",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_CHANGE_RECEIVABLES": (
        "cf.operating.wc.receivables",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_CHANGE_INVENTORIES": (
        "cf.operating.wc.inventories",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_CHANGE_PAYABLES": (
        "cf.operating.wc.payables",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_CHANGE_OTHER_OPERATING": (
        "cf.operating.wc.other",
        "CASH_FLOW",
        "Operating Activities",
        "LEAF",
        "NONE",
        "OPERATING",
        (),
    ),
    "CASH_FROM_OPERATIONS": (
        "cf.operating.total",
        "CASH_FLOW",
        "Operating Activities",
        "SUBTOTAL",
        "NONE",
        "OPERATING",
        (),
    ),
    "CF_CAPEX_PPE": (
        "cf.investing.capex_ppe",
        "CASH_FLOW",
        "Investing Activities",
        "LEAF",
        "NONE",
        "INVESTING",
        (),
    ),
    "CF_CAPEX_INTANGIBLES": (
        "cf.investing.capex_intangibles",
        "CASH_FLOW",
        "Investing Activities",
        "LEAF",
        "NONE",
        "INVESTING",
        (),
    ),
    "CF_INVESTMENTS_NET": (
        "cf.investing.securities_net",
        "CASH_FLOW",
        "Investing Activities",
        "LEAF",
        "NONE",
        "INVESTING",
        (),
    ),
    "CF_SALE_OF_REAL_ESTATE": (
        "cf.investing.sale_real_estate",
        "CASH_FLOW",
        "Investing Activities",
        "LEAF",
        "NONE",
        "INVESTING",
        (),
    ),
    "CF_OTHER_INVESTING": (
        "cf.investing.other",
        "CASH_FLOW",
        "Investing Activities",
        "LEAF",
        "NONE",
        "INVESTING",
        (),
    ),
    "CASH_FROM_INVESTING": (
        "cf.investing.total_inflow",
        "CASH_FLOW",
        "Investing Activities",
        "SUBTOTAL",
        "NONE",
        "INVESTING",
        (),
    ),
    "CASH_USED_INVESTING": (
        "cf.investing.total",
        "CASH_FLOW",
        "Investing Activities",
        "SUBTOTAL",
        "NONE",
        "INVESTING",
        (),
    ),
    "CF_BORROWINGS_CHANGE": (
        "cf.financing.borrowings_change",
        "CASH_FLOW",
        "Financing Activities",
        "LEAF",
        "NONE",
        "FINANCING",
        (),
    ),
    "CF_SHARE_CAPITAL_CHANGE": (
        "cf.financing.share_capital_change",
        "CASH_FLOW",
        "Financing Activities",
        "LEAF",
        "NONE",
        "FINANCING",
        (),
    ),
    "CF_DIVIDENDS_PAID": (
        "cf.financing.dividends_paid",
        "CASH_FLOW",
        "Financing Activities",
        "LEAF",
        "NONE",
        "FINANCING",
        (),
    ),
    "CF_INTEREST_PAID": (
        "cf.financing.interest_paid",
        "CASH_FLOW",
        "Financing Activities",
        "LEAF",
        "NONE",
        "FINANCING",
        (),
    ),
    "CF_OTHER_FINANCING": (
        "cf.financing.other",
        "CASH_FLOW",
        "Financing Activities",
        "LEAF",
        "NONE",
        "FINANCING",
        (),
    ),
    "CASH_FROM_FINANCING": (
        "cf.financing.total",
        "CASH_FLOW",
        "Financing Activities",
        "SUBTOTAL",
        "NONE",
        "FINANCING",
        (),
    ),
    "NET_CHANGE_IN_CASH": (
        "cf.summary.net_change_in_cash",
        "CASH_FLOW",
        "Cash Reconciliation",
        "SUBTOTAL",
        "NONE",
        "CASH",
        (),
    ),
    "OPENING_CASH": (
        "cf.summary.opening_cash",
        "CASH_FLOW",
        "Cash Reconciliation",
        "LEAF",
        "NONE",
        "CASH",
        (),
    ),
    "CLOSING_CASH": (
        "cf.summary.closing_cash",
        "CASH_FLOW",
        "Cash Reconciliation",
        "TOTAL",
        "NONE",
        "CASH",
        (),
    ),
}

_RATIO_ROLES: dict[str, tuple[str, ...]] = {
    "REVENUE": ("GROSS_MARGIN", "NET_PROFIT_MARGIN", "ASSET_TURNOVER", "RECEIVABLES_TURNOVER"),
    "COST_OF_GOODS_SOLD": ("GROSS_MARGIN", "INVENTORY_TURNOVER"),
    "GROSS_PROFIT": ("GROSS_MARGIN",),
    "NET_PROFIT": ("NET_PROFIT_MARGIN", "ROA", "ROE"),
    "CURRENT_ASSETS": ("CURRENT_RATIO", "QUICK_RATIO"),
    "CURRENT_LIABILITIES": ("CURRENT_RATIO", "QUICK_RATIO", "CASH_RATIO"),
    "CASH_AND_CASH_EQUIVALENTS": ("CASH_RATIO", "NET_DEBT"),
    "INVENTORIES": ("QUICK_RATIO", "INVENTORY_TURNOVER"),
    "TRADE_RECEIVABLES": ("RECEIVABLES_TURNOVER", "DSO"),
    "TRADE_PAYABLES": ("DPO",),
    "BORROWINGS": ("DEBT_TO_EQUITY", "DEBT_TO_ASSETS", "NET_DEBT"),
    "CURRENT_BORROWINGS": ("DEBT_TO_EQUITY", "DEBT_TO_ASSETS", "NET_DEBT"),
    "NON_CURRENT_LEASE_LIABILITIES": ("DEBT_TO_EQUITY", "DEBT_TO_ASSETS", "NET_DEBT"),
    "CURRENT_LEASE_LIABILITIES": ("DEBT_TO_EQUITY", "DEBT_TO_ASSETS", "NET_DEBT"),
    "TOTAL_ASSETS": ("ROA", "DEBT_TO_ASSETS", "ASSET_TURNOVER"),
    "EQUITY_TOTAL": ("ROE", "DEBT_TO_EQUITY"),
    "CASH_FROM_OPERATIONS": ("OPERATING_CASH_FLOW_MARGIN", "FCF"),
    "CF_CAPEX_PPE": ("FCF",),
    "CF_CAPEX_INTANGIBLES": ("FCF",),
}


def build_canonical_node_seeds(
    taxonomy_version: str = TAXONOMY_VERSION,
) -> list[CanonicalNodeSeed]:
    """Build deterministic seed rows covering every flat code in the repository."""
    layout_labels = {row.line_key: row.display_label for row in STATEMENT_LAYOUT_ROWS}
    all_codes = sorted(set(CANONICAL_LINE_ITEMS) | set(layout_labels))
    seeds: list[CanonicalNodeSeed] = []
    for code in all_codes:
        meta = _EXPLICIT_PATHS.get(code)
        if meta is None:
            v2_entry = V2_BY_CODE.get(code)
            if v2_entry is None:
                raise ValueError(
                    f"Canonical code {code!r} is missing an explicit taxonomy_path entry."
                )
            stmt_name = {
                "PL": "PROFIT_AND_LOSS",
                "BS": "BALANCE_SHEET",
                "CF": "CASH_FLOW",
            }[v2_entry.statement]
            stmt_slug = {"PL": "pnl", "BS": "bs", "CF": "cf"}[v2_entry.statement]
            path = (
                f"{stmt_slug}.v2.{v2_entry.family.lower()}."
                f"{v2_entry.parent.lower()}.{v2_entry.code.lower()}"
            )
            node_type = "SUBTOTAL" if v2_entry.derived else "LEAF"
            cf_low = v2_entry.cashflow_bucket.casefold()
            if "investing" in cf_low:
                cf_cat = "INVESTING"
                indas118_cat = "INVESTING"
            elif "financing" in cf_low:
                cf_cat = "FINANCING"
                indas118_cat = "FINANCING"
            elif "non-cash" in cf_low:
                cf_cat = "OPERATING_NONCASH"
                indas118_cat = "OPERATING"
            elif "operating" in cf_low:
                cf_cat = "OPERATING"
                indas118_cat = "OPERATING"
            else:
                cf_cat = "NONE"
                indas118_cat = "NONE"
            meta = (
                path,
                stmt_name,
                v2_entry.section.replace("_", " ").title(),
                node_type,
                indas118_cat,
                cf_cat,
                tuple(v2_entry.tally_groups),
            )
        path, statement, section, node_type, indas118_cat, cf_cat, tally_groups = meta
        label = IND_AS_SCH_III_LABELS.get(code) or layout_labels.get(code) or code
        nb = _normal_balance_for_code(code).value
        roles = _RATIO_ROLES.get(code, ())
        seeds.append(
            CanonicalNodeSeed(
                node_key=code,
                taxonomy_path=path,
                taxonomy_version=taxonomy_version,
                label=label,
                statement=statement,
                section=section,
                node_type=node_type,
                normal_balance=nb,
                divisions=json.dumps(["DIV_II", "IND_AS"]),
                indas118_category=indas118_cat,
                cf_category=cf_cat,
                ratio_roles=json.dumps(list(roles)),
                xbrl_candidates=json.dumps([]),
                tally_groups=json.dumps(list(tally_groups)),
            )
        )
    return seeds


def seed_canonical_nodes(
    connection: sqlite3.Connection,
    *,
    taxonomy_version: str = TAXONOMY_VERSION,
) -> int:
    """Idempotently upsert every canonical node seed into SQLite."""
    seeds = build_canonical_node_seeds(taxonomy_version=taxonomy_version)
    for seed in seeds:
        connection.execute(
            "INSERT INTO canonical_node ("
            "node_key, taxonomy_path, taxonomy_version, label, statement, section, "
            "node_type, normal_balance, divisions, indas118_category, cf_category, "
            "ratio_roles, xbrl_candidates, tally_groups, status, superseded_by"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(node_key) DO UPDATE SET "
            "taxonomy_path = excluded.taxonomy_path, "
            "taxonomy_version = excluded.taxonomy_version, "
            "label = excluded.label, "
            "statement = excluded.statement, "
            "section = excluded.section, "
            "node_type = excluded.node_type, "
            "normal_balance = excluded.normal_balance, "
            "divisions = excluded.divisions, "
            "indas118_category = excluded.indas118_category, "
            "cf_category = excluded.cf_category, "
            "ratio_roles = excluded.ratio_roles, "
            "xbrl_candidates = excluded.xbrl_candidates, "
            "tally_groups = excluded.tally_groups, "
            "status = excluded.status, "
            "superseded_by = excluded.superseded_by",
            (
                seed.node_key,
                seed.taxonomy_path,
                seed.taxonomy_version,
                seed.label,
                seed.statement,
                seed.section,
                seed.node_type,
                seed.normal_balance,
                seed.divisions,
                seed.indas118_category,
                seed.cf_category,
                seed.ratio_roles,
                seed.xbrl_candidates,
                seed.tally_groups,
                seed.status,
                seed.superseded_by,
            ),
        )
    return len(seeds)
