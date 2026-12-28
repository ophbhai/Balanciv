"""Deterministic, rule-based mapping from ledger accounts to canonical lines."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from balanciv.catalog_v2.rollup import (
    DERIVED_CODES_V2,
    SELECTABLE_CODES_V2,
    v2_label,
    v2_normal_balance,
    v2_statement_of,
)
from balanciv.engine.model import (
    EXCEPTION_CODES,
    AccountingFramework,
    AuditException,
    ComputationTrace,
    Figure,
    LedgerRow,
    NormalBalance,
    Severity,
    StatementLine,
)
from balanciv.engine.money import Money

CANONICAL_LINE_ITEMS: tuple[str, ...] = (
    "REVENUE",
    "OTHER_INCOME",
    "COST_OF_GOODS_SOLD",
    "GROSS_PROFIT",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "OPERATING_EXPENSES",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "SHARE_OF_JV_ASSOCIATES",
    "EXCEPTIONAL_ITEMS",
    "PROFIT_BEFORE_TAX",
    "TAX_EXPENSE",
    "PROFIT_AFTER_TAX",
    "MINORITY_INTEREST",
    "NET_PROFIT",
    "TOTAL_ASSETS",
    "FIXED_ASSETS_PPE",
    "INTANGIBLE_ASSETS",
    "NON_CURRENT_INVESTMENTS",
    "DEFERRED_TAX_ASSETS",
    "OTHER_NON_CURRENT_ASSETS",
    "CURRENT_ASSETS",
    "CURRENT_INVESTMENTS",
    "OTHER_RECEIVABLES",
    "PREPAID_EXPENSES",
    "OTHER_CURRENT_ASSETS",
    "CURRENT_LIABILITIES",
    "ACCRUED_EXPENSES",
    "CURRENT_BORROWINGS",
    "CURRENT_LEASE_LIABILITIES",
    "CURRENT_TAX_LIABILITIES",
    "CURRENT_UNEARNED_REVENUE",
    "OTHER_CURRENT_LIABILITIES",
    "LONG_TERM_LIABILITIES",
    "NON_CURRENT_LEASE_LIABILITIES",
    "NON_CURRENT_UNEARNED_REVENUE",
    "EMPLOYEE_BENEFIT_OBLIGATIONS",
    "DEFERRED_TAX_LIABILITIES",
    "OTHER_NON_CURRENT_LIABILITIES",
    "TOTAL_LIABILITIES",
    "SHARE_CAPITAL",
    "RETAINED_EARNINGS",
    "EQUITY_TOTAL",
    "BORROWINGS",
    "CASH_AND_CASH_EQUIVALENTS",
    "INVENTORIES",
    "TRADE_RECEIVABLES",
    "TRADE_PAYABLES",
    # Published Cash Flow line codes
    "CASH_FROM_OPERATIONS",
    "CASH_FROM_INVESTING",
    "CASH_FROM_FINANCING",
    "NET_CHANGE_IN_CASH",
    "CF_GAIN_LOSS_ON_ASSET_SALE",
    "CF_OTHER_OPERATING_ADJUSTMENTS",
    "CF_CHANGE_OTHER_OPERATING",
    "CF_INVESTMENTS_NET",
    "CF_SALE_OF_REAL_ESTATE",
    "CF_OTHER_INVESTING",
    "CF_SHARE_CAPITAL_CHANGE",
    "CF_OTHER_FINANCING",
)

ALL_SELECTABLE_CANONICAL_CODES: frozenset[str] = frozenset(
    (set(CANONICAL_LINE_ITEMS) - DERIVED_CODES_V2) | SELECTABLE_CODES_V2
)


@dataclass(frozen=True, slots=True)
class _Rule:
    canonical: str
    normal_balance: NormalBalance
    confidence: float = 1.0


def _rule(canonical: str, normal_balance: NormalBalance, confidence: float = 1.0) -> _Rule:
    return _Rule(canonical, normal_balance, confidence)


_ASSET = NormalBalance.DEBIT
_CREDIT = NormalBalance.CREDIT
_EXPENSE = NormalBalance.DEBIT
_RULES_BY_CODE: Mapping[str, _Rule] = {
    "1001": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "1101": _rule("TRADE_RECEIVABLES", _ASSET),
    "1201": _rule("INVENTORIES", _ASSET),
    "1501": _rule("FIXED_ASSETS_PPE", _ASSET),
    "2001": _rule("TRADE_PAYABLES", _CREDIT),
    "2101": _rule("BORROWINGS", _CREDIT),
    "3001": _rule("SHARE_CAPITAL", _CREDIT),
    "3101": _rule("RETAINED_EARNINGS", _CREDIT),
    "4001": _rule("REVENUE", _CREDIT),
    "5001": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "5101": _rule("EMPLOYEE_BENEFITS", _EXPENSE),
    "5201": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "5301": _rule("INTEREST_EXPENSE", _EXPENSE),
    "5401": _rule("TAX_EXPENSE", _EXPENSE),
    "5501": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE),
    "5601": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    # Schedule III / Telecom standardized codes
    "0020": _rule("NON_CURRENT_INVESTMENTS", _ASSET),
    "A-101": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "A-102": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "A-110": _rule("CURRENT_INVESTMENTS", _ASSET),
    "A-120": _rule("TRADE_RECEIVABLES", _ASSET),
    "A-121": _rule("OTHER_RECEIVABLES", _ASSET),
    "A-140": _rule("PREPAID_EXPENSES", _ASSET),
    "A-150": _rule("OTHER_CURRENT_ASSETS", _ASSET),
    "L-001": _rule("BORROWINGS", _CREDIT),
    "L-002": _rule("NON_CURRENT_LEASE_LIABILITIES", _CREDIT),
    "L-003": _rule("NON_CURRENT_UNEARNED_REVENUE", _CREDIT),
    "L-004": _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT),
    "L-005": _rule("DEFERRED_TAX_LIABILITIES", _CREDIT),
    "L-006": _rule("OTHER_NON_CURRENT_LIABILITIES", _CREDIT),
    "L-007": _rule("TRADE_PAYABLES", _CREDIT),
    "L-008": _rule("ACCRUED_EXPENSES", _CREDIT),
    "L-009": _rule("CURRENT_BORROWINGS", _CREDIT),
    "L-010": _rule("CURRENT_LEASE_LIABILITIES", _CREDIT),
    "L-011": _rule("CURRENT_TAX_LIABILITIES", _CREDIT),
    "L-012": _rule("CURRENT_UNEARNED_REVENUE", _CREDIT),
    "L-013": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT),
    "R-001": _rule("REVENUE", _CREDIT),
    "R-002": _rule("OTHER_INCOME", _CREDIT),
    "E-008": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "E-009": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "X-001": _rule("SHARE_OF_JV_ASSOCIATES", _CREDIT),
    "X-002": _rule("EXCEPTIONAL_ITEMS", _EXPENSE),
}

_RULES_BY_NAME: Mapping[str, _Rule] = {
    "cash and cash equivalents": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "cash and bank balances": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "cash in hand": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "petty cash": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "bank current accounts": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "current account": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET, 0.9),
    "bank balance": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET, 0.95),
    "cash": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET, 0.95),
    "trade receivables": _rule("TRADE_RECEIVABLES", _ASSET),
    "sundry debtors": _rule("TRADE_RECEIVABLES", _ASSET),
    "accounts receivable": _rule("TRADE_RECEIVABLES", _ASSET),
    "other receivables": _rule("OTHER_RECEIVABLES", _ASSET, 0.95),
    "other current receivables": _rule("OTHER_RECEIVABLES", _ASSET, 0.95),
    "trade and other current receivables": _rule("TRADE_RECEIVABLES", _ASSET, 0.95),
    "receivables others": _rule("OTHER_RECEIVABLES", _ASSET, 0.9),
    "prepaid expenses": _rule("PREPAID_EXPENSES", _ASSET, 0.95),
    "prepaids": _rule("PREPAID_EXPENSES", _ASSET, 0.9),
    "prepayments": _rule("PREPAID_EXPENSES", _ASSET, 0.9),
    "inventories": _rule("INVENTORIES", _ASSET),
    "inventory": _rule("INVENTORIES", _ASSET),
    "property plant and equipment": _rule("FIXED_ASSETS_PPE", _ASSET),
    "property plant equipment": _rule("FIXED_ASSETS_PPE", _ASSET),
    "right of use assets": _rule("FIXED_ASSETS_PPE", _ASSET, 0.9),
    "capital work in progress": _rule("FIXED_ASSETS_PPE", _ASSET, 0.9),
    "fixed assets": _rule("FIXED_ASSETS_PPE", _ASSET, 0.95),
    "investments": _rule("NON_CURRENT_INVESTMENTS", _ASSET, 0.85),
    "non current investments": _rule("NON_CURRENT_INVESTMENTS", _ASSET, 0.95),
    "long term investments": _rule("NON_CURRENT_INVESTMENTS", _ASSET, 0.9),
    "current investments": _rule("CURRENT_INVESTMENTS", _ASSET, 0.95),
    "short term investments": _rule("CURRENT_INVESTMENTS", _ASSET, 0.95),
    "deferred tax assets": _rule("DEFERRED_TAX_ASSETS", _ASSET, 0.95),
    "deferred charges": _rule("OTHER_NON_CURRENT_ASSETS", _ASSET, 0.85),
    "deferred expenditure": _rule("OTHER_NON_CURRENT_ASSETS", _ASSET, 0.85),
    "other non current assets": _rule("OTHER_NON_CURRENT_ASSETS", _ASSET, 0.9),
    "intangible assets": _rule("INTANGIBLE_ASSETS", _ASSET),
    "other financial assets": _rule("OTHER_CURRENT_ASSETS", _ASSET, 0.85),
    "other current assets": _rule("OTHER_CURRENT_ASSETS", _ASSET, 0.95),
    "trade payables": _rule("TRADE_PAYABLES", _CREDIT),
    "payables": _rule("TRADE_PAYABLES", _CREDIT, 0.9),
    "sundry creditors": _rule("TRADE_PAYABLES", _CREDIT),
    "accounts payable": _rule("TRADE_PAYABLES", _CREDIT),
    "accrued expenses": _rule("ACCRUED_EXPENSES", _CREDIT, 0.95),
    "expenses payable": _rule("ACCRUED_EXPENSES", _CREDIT, 0.9),
    "accruals": _rule("ACCRUED_EXPENSES", _CREDIT, 0.9),
    "unearned revenue": _rule("CURRENT_UNEARNED_REVENUE", _CREDIT, 0.9),
    "unearned revenue current": _rule("CURRENT_UNEARNED_REVENUE", _CREDIT, 0.95),
    "unearned revenue non current": _rule("NON_CURRENT_UNEARNED_REVENUE", _CREDIT, 0.95),
    "deferred revenue": _rule("CURRENT_UNEARNED_REVENUE", _CREDIT, 0.9),
    "contract liabilities": _rule("CURRENT_UNEARNED_REVENUE", _CREDIT, 0.9),
    "advance from customers": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.85),
    "provisions": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.85),
    "current provisions": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.85),
    "other financial liabilities": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.85),
    "other current liabilities": _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.95),
    "current tax liabilities": _rule("CURRENT_TAX_LIABILITIES", _CREDIT, 0.95),
    "borrowings": _rule("BORROWINGS", _CREDIT),
    "non current borrowings": _rule("BORROWINGS", _CREDIT, 0.95),
    "borrowings term loan": _rule("BORROWINGS", _CREDIT),
    "term loan": _rule("BORROWINGS", _CREDIT),
    "current debt": _rule("CURRENT_BORROWINGS", _CREDIT, 0.95),
    "current maturities of long term debt": _rule("CURRENT_BORROWINGS", _CREDIT, 0.95),
    "current maturities": _rule("CURRENT_BORROWINGS", _CREDIT, 0.95),
    "lease liabilities": _rule("NON_CURRENT_LEASE_LIABILITIES", _CREDIT, 0.9),
    "lease liability": _rule("NON_CURRENT_LEASE_LIABILITIES", _CREDIT, 0.9),
    "non current lease liabilities": _rule("NON_CURRENT_LEASE_LIABILITIES", _CREDIT, 0.95),
    "current lease liabilities": _rule("CURRENT_LEASE_LIABILITIES", _CREDIT, 0.95),
    "deferred tax liabilities": _rule("DEFERRED_TAX_LIABILITIES", _CREDIT, 0.95),
    "employee benefit obligations": _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT, 0.95),
    "employee benefit obligation": _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT, 0.95),
    "gratuity payable": _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT, 0.9),
    "leave encashment provision": _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT, 0.9),
    "deferred payment obligations": _rule("BORROWINGS", _CREDIT, 0.9),
    "non current provisions": _rule("OTHER_NON_CURRENT_LIABILITIES", _CREDIT, 0.85),
    "other non current liabilities": _rule("OTHER_NON_CURRENT_LIABILITIES", _CREDIT, 0.95),
    "share capital": _rule("SHARE_CAPITAL", _CREDIT),
    "equity share capital": _rule("SHARE_CAPITAL", _CREDIT),
    "retained earnings": _rule("RETAINED_EARNINGS", _CREDIT),
    "retained earnings opening balance": _rule("RETAINED_EARNINGS", _CREDIT, 0.95),
    "reserves and surplus": _rule("RETAINED_EARNINGS", _CREDIT),
    "securities premium": _rule("RETAINED_EARNINGS", _CREDIT, 0.95),
    "share premium": _rule("RETAINED_EARNINGS", _CREDIT, 0.95),
    "other reserves and comprehensive income": _rule("RETAINED_EARNINGS", _CREDIT, 0.9),
    "other comprehensive income": _rule("RETAINED_EARNINGS", _CREDIT, 0.9),
    "oci": _rule("RETAINED_EARNINGS", _CREDIT, 0.9),
    "other equity": _rule("RETAINED_EARNINGS", _CREDIT),
    "revenue": _rule("REVENUE", _CREDIT),
    "revenue from operations": _rule("REVENUE", _CREDIT),
    "other income": _rule("OTHER_INCOME", _CREDIT, 0.95),
    "sales": _rule("REVENUE", _CREDIT),
    "cost of goods sold": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "cost of materials consumed": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "cost of sales": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "employee benefits expense": _rule("EMPLOYEE_BENEFITS", _EXPENSE),
    "employee benefits": _rule("EMPLOYEE_BENEFITS", _EXPENSE),
    "salaries and wages": _rule("EMPLOYEE_BENEFITS", _EXPENSE, 0.95),
    "depreciation and amortization": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "depreciation and amortisation": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "depreciation on ppe and rou": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "amortisation of intangibles": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "amortization of intangibles": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "amortisation expense": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "amortization expense": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "amortisation": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.9),
    "amortization": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.9),
    "depreciation": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "interest expense": _rule("INTEREST_EXPENSE", _EXPENSE),
    "interest and finance charges": _rule("INTEREST_EXPENSE", _EXPENSE, 0.95),
    "finance costs": _rule("INTEREST_EXPENSE", _EXPENSE, 0.95),
    "finance cost": _rule("INTEREST_EXPENSE", _EXPENSE, 0.95),
    "share of jv and associates": _rule("SHARE_OF_JV_ASSOCIATES", _CREDIT, 0.95),
    "share of profit of associates": _rule("SHARE_OF_JV_ASSOCIATES", _CREDIT, 0.95),
    "share of profit loss of jv and associates": _rule("SHARE_OF_JV_ASSOCIATES", _CREDIT, 0.95),
    "income tax expense": _rule("TAX_EXPENSE", _EXPENSE),
    "deferred tax expense": _rule("TAX_EXPENSE", _EXPENSE, 0.95),
    "current tax expense": _rule("TAX_EXPENSE", _EXPENSE, 0.95),
    "tax expense": _rule("TAX_EXPENSE", _EXPENSE),
    "other expenses": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.9),
    "exceptional items": _rule("EXCEPTIONAL_ITEMS", _EXPENSE, 0.95),
    "exceptional item": _rule("EXCEPTIONAL_ITEMS", _EXPENSE, 0.95),
    "exceptional items net gain": _rule("EXCEPTIONAL_ITEMS", _EXPENSE, 0.95),
    "tax expense credit": _rule("TAX_EXPENSE", _EXPENSE, 0.95),
    "network expenses and it outsourcing cost": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    "license fees and spectrum usage charges": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    "roaming and access charges": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    "subscriber acquisition and servicing expenditure": _rule(
        "OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95
    ),
    "advertisement business promotion and content cost": _rule(
        "OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95
    ),
    "other expenses incl cost of trading goods": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    # Published Ind AS Cash Flow statement labels
    "net cash from operating activities a": _rule("CASH_FROM_OPERATIONS", _ASSET, 0.95),
    "net cash from operating activities": _rule("CASH_FROM_OPERATIONS", _ASSET, 0.95),
    "net cash from investing activities b": _rule("CASH_FROM_INVESTING", _ASSET, 0.95),
    "net cash from investing activities": _rule("CASH_FROM_INVESTING", _ASSET, 0.95),
    "net cash used in investing activities": _rule("CASH_FROM_INVESTING", _ASSET, 0.95),
    "net cash from financing activities c": _rule("CASH_FROM_FINANCING", _ASSET, 0.95),
    "net cash from financing activities": _rule("CASH_FROM_FINANCING", _ASSET, 0.95),
    "net increase decrease in cash a b c": _rule("NET_CHANGE_IN_CASH", _ASSET, 0.95),
    "net increase decrease in cash and cash equivalents": _rule("NET_CHANGE_IN_CASH", _ASSET, 0.95),
    "gain on sale of assets": _rule("CF_GAIN_LOSS_ON_ASSET_SALE", _ASSET, 0.9),
    "other non cash and operating adjustments": _rule(
        "CF_OTHER_OPERATING_ADJUSTMENTS", _ASSET, 0.9
    ),
    "change in other operating assets and liabilities": _rule(
        "CF_CHANGE_OTHER_OPERATING", _ASSET, 0.9
    ),
    "purchase sale of securities net": _rule("CF_INVESTMENTS_NET", _ASSET, 0.9),
    "sale of real estate": _rule("CF_SALE_OF_REAL_ESTATE", _ASSET, 0.9),
    "other investing activities": _rule("CF_OTHER_INVESTING", _ASSET, 0.9),
    "proceeds from issue of equity shares": _rule("CF_SHARE_CAPITAL_CHANGE", _ASSET, 0.95),
    "other financing flows not itemised": _rule("CF_OTHER_FINANCING", _ASSET, 0.9),
    "other operating expenses": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE),
    "repairs and maintenance": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.95),
    "operating expenses": _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.9),
    "current assets": _rule("CURRENT_ASSETS", _ASSET),
    "current liabilities": _rule("CURRENT_LIABILITIES", _CREDIT),
    "long term liabilities": _rule("LONG_TERM_LIABILITIES", _CREDIT),
    "total assets": _rule("TOTAL_ASSETS", _ASSET),
    "total liabilities": _rule("TOTAL_LIABILITIES", _CREDIT),
}


def _normalize_name(value: str) -> str:
    replaced = value.casefold().replace("&", " and ")
    return " ".join(re.findall(r"[a-z0-9]+", replaced))


IND_AS_SCH_III_LABELS: Mapping[str, str] = {
    "REVENUE": "Revenue from Operations",
    "OTHER_INCOME": "Other Income",
    "COST_OF_GOODS_SOLD": "Cost of Goods Sold",
    "GROSS_PROFIT": "Gross Profit",
    "EMPLOYEE_BENEFITS": "Employee Benefits Expense",
    "DEPRECIATION_AMORTIZATION": "Depreciation and Amortization",
    "OPERATING_EXPENSES": "Other Operating Expenses",
    "INTEREST_EXPENSE": "Finance Costs",
    "OTHER_OPERATING_EXPENSES": "Other Expenses",
    "SHARE_OF_JV_ASSOCIATES": "Share of Profit/(Loss) of JV and Associates",
    "EXCEPTIONAL_ITEMS": "Exceptional Items",
    "PROFIT_BEFORE_TAX": "Profit Before Tax",
    "TAX_EXPENSE": "Income Tax Expense",
    "PROFIT_AFTER_TAX": "Profit After Tax",
    "MINORITY_INTEREST": "Non-controlling Interests",
    "NET_PROFIT": "Profit for the Year",
    "TOTAL_ASSETS": "Total Assets",
    "FIXED_ASSETS_PPE": "Property, Plant and Equipment",
    "INTANGIBLE_ASSETS": "Intangible Assets",
    "NON_CURRENT_INVESTMENTS": "Non-current Investments",
    "DEFERRED_TAX_ASSETS": "Deferred Tax Assets",
    "OTHER_NON_CURRENT_ASSETS": "Other Non-current Assets",
    "CURRENT_ASSETS": "Current Assets",
    "CURRENT_INVESTMENTS": "Current Investments",
    "OTHER_RECEIVABLES": "Other Receivables",
    "PREPAID_EXPENSES": "Prepaid Expenses",
    "OTHER_CURRENT_ASSETS": "Other Current Assets",
    "CURRENT_LIABILITIES": "Current Liabilities",
    "ACCRUED_EXPENSES": "Accrued Expenses",
    "CURRENT_BORROWINGS": "Current Maturities of Long-term Debt",
    "CURRENT_LEASE_LIABILITIES": "Current Lease Liabilities",
    "CURRENT_TAX_LIABILITIES": "Current Tax Liabilities",
    "CURRENT_UNEARNED_REVENUE": "Unearned Revenue (Current)",
    "OTHER_CURRENT_LIABILITIES": "Other Current Liabilities",
    "LONG_TERM_LIABILITIES": "Non-current Liabilities",
    "NON_CURRENT_LEASE_LIABILITIES": "Non-current Lease Liabilities",
    "NON_CURRENT_UNEARNED_REVENUE": "Unearned Revenue (Non-current)",
    "EMPLOYEE_BENEFIT_OBLIGATIONS": "Employee Benefit Obligations",
    "DEFERRED_TAX_LIABILITIES": "Deferred Tax Liabilities",
    "OTHER_NON_CURRENT_LIABILITIES": "Other Non-current Liabilities",
    "TOTAL_LIABILITIES": "Total Liabilities",
    "SHARE_CAPITAL": "Share Capital",
    "RETAINED_EARNINGS": "Reserves and Surplus",
    "EQUITY_TOTAL": "Total Equity",
    "BORROWINGS": "Borrowings",
    "CASH_AND_CASH_EQUIVALENTS": "Cash and Cash Equivalents",
    "INVENTORIES": "Inventories",
    "TRADE_RECEIVABLES": "Trade Receivables",
    "TRADE_PAYABLES": "Trade Payables",
    "CASH_FROM_OPERATIONS": "Net Cash from Operating Activities",
    "CASH_FROM_INVESTING": "Net Cash from Investing Activities",
    "CASH_FROM_FINANCING": "Net Cash from Financing Activities",
    "NET_CHANGE_IN_CASH": "Net Increase/(Decrease) in Cash",
    "CF_GAIN_LOSS_ON_ASSET_SALE": "(Gain)/Loss on Sale of Assets",
    "CF_OTHER_OPERATING_ADJUSTMENTS": "Other Non-cash and Operating Adjustments",
    "CF_CHANGE_OTHER_OPERATING": "Change in Other Operating Assets and Liabilities",
    "CF_INVESTMENTS_NET": "(Purchase)/Sale of Securities (net)",
    "CF_SALE_OF_REAL_ESTATE": "Sale of Real Estate",
    "CF_OTHER_INVESTING": "Other Investing Activities",
    "CF_SHARE_CAPITAL_CHANGE": "Proceeds from Issue of Equity Shares",
    "CF_OTHER_FINANCING": "Other Financing Flows",
}

US_GAAP_LABELS: Mapping[str, str] = {
    **IND_AS_SCH_III_LABELS,
    "REVENUE": "Revenue",
    "EMPLOYEE_BENEFITS": "Employee Benefits",
    "INTEREST_EXPENSE": "Interest Expense",
    "OTHER_OPERATING_EXPENSES": "Other Operating Expenses",
    "PROFIT_BEFORE_TAX": "Income Before Tax",
    "PROFIT_AFTER_TAX": "Net Income",
    "NET_PROFIT": "Net Income",
    "SHARE_CAPITAL": "Common Stock",
    "RETAINED_EARNINGS": "Retained Earnings",
}

IFRS_LABELS: Mapping[str, str] = {
    **US_GAAP_LABELS,
    "REVENUE": "Revenue",
    "PROFIT_BEFORE_TAX": "Profit Before Tax",
    "PROFIT_AFTER_TAX": "Profit After Tax",
    "NET_PROFIT": "Profit for the Period",
    "LONG_TERM_LIABILITIES": "Non-current Liabilities",
}

_PNL_INCOME_CODES = frozenset({"REVENUE", "OTHER_INCOME", "SHARE_OF_JV_ASSOCIATES"})
_PNL_EXPENSE_CODES = frozenset(
    {
        "COST_OF_GOODS_SOLD",
        "EMPLOYEE_BENEFITS",
        "DEPRECIATION_AMORTIZATION",
        "OPERATING_EXPENSES",
        "INTEREST_EXPENSE",
        "OTHER_OPERATING_EXPENSES",
    }
)
_PNL_EXCEPTIONAL_CODES = frozenset({"EXCEPTIONAL_ITEMS"})
_PNL_TAX_CODES = frozenset({"TAX_EXPENSE"})
_PNL_CODES = (
    _PNL_INCOME_CODES
    | _PNL_EXPENSE_CODES
    | _PNL_EXCEPTIONAL_CODES
    | _PNL_TAX_CODES
    | frozenset(
        {
            "GROSS_PROFIT",
            "PROFIT_BEFORE_TAX",
            "PROFIT_AFTER_TAX",
            "MINORITY_INTEREST",
            "NET_PROFIT",
        }
    )
)
_BS_ASSET_CODES = frozenset(
    {
        "TOTAL_ASSETS",
        "FIXED_ASSETS_PPE",
        "INTANGIBLE_ASSETS",
        "NON_CURRENT_INVESTMENTS",
        "DEFERRED_TAX_ASSETS",
        "OTHER_NON_CURRENT_ASSETS",
        "CURRENT_ASSETS",
        "CURRENT_INVESTMENTS",
        "CASH_AND_CASH_EQUIVALENTS",
        "INVENTORIES",
        "TRADE_RECEIVABLES",
        "OTHER_RECEIVABLES",
        "PREPAID_EXPENSES",
        "OTHER_CURRENT_ASSETS",
    }
)
_BS_LIABILITY_CODES = frozenset(
    {
        "CURRENT_LIABILITIES",
        "TRADE_PAYABLES",
        "ACCRUED_EXPENSES",
        "CURRENT_BORROWINGS",
        "CURRENT_LEASE_LIABILITIES",
        "CURRENT_TAX_LIABILITIES",
        "CURRENT_UNEARNED_REVENUE",
        "OTHER_CURRENT_LIABILITIES",
        "LONG_TERM_LIABILITIES",
        "BORROWINGS",
        "NON_CURRENT_LEASE_LIABILITIES",
        "NON_CURRENT_UNEARNED_REVENUE",
        "EMPLOYEE_BENEFIT_OBLIGATIONS",
        "DEFERRED_TAX_LIABILITIES",
        "OTHER_NON_CURRENT_LIABILITIES",
        "TOTAL_LIABILITIES",
    }
)
_BS_EQUITY_CODES = frozenset({"SHARE_CAPITAL", "RETAINED_EARNINGS", "EQUITY_TOTAL"})
_BS_CODES = _BS_ASSET_CODES | _BS_LIABILITY_CODES | _BS_EQUITY_CODES
_SECTION_LABELS: Mapping[AccountingFramework, Mapping[str, str]] = {
    AccountingFramework.IND_AS_SCH_III: {
        "income_statement": "Statement of Profit and Loss",
        "balance_sheet": "Balance Sheet",
        "cash_flow": "Statement of Cash Flows",
    },
    AccountingFramework.US_GAAP: {
        "income_statement": "Income Statement",
        "balance_sheet": "Balance Sheet",
        "cash_flow": "Statement of Cash Flows",
    },
    AccountingFramework.IFRS: {
        "income_statement": "Statement of Profit or Loss",
        "balance_sheet": "Statement of Financial Position",
        "cash_flow": "Statement of Cash Flows",
    },
}


class AccountingFrameworkMaps:
    """Framework-specific display labels and statement section names."""

    LABEL_MAPS: Mapping[AccountingFramework, Mapping[str, str]] = {
        AccountingFramework.IND_AS_SCH_III: IND_AS_SCH_III_LABELS,
        AccountingFramework.US_GAAP: US_GAAP_LABELS,
        AccountingFramework.IFRS: IFRS_LABELS,
    }
    SECTION_MAPS: Mapping[AccountingFramework, Mapping[str, str]] = _SECTION_LABELS

    @classmethod
    def get_label(cls, framework: AccountingFramework, code: str) -> str:
        legacy = cls.LABEL_MAPS[framework].get(code)
        if legacy is not None:
            return legacy
        return v2_label(code) or code

    @classmethod
    def section_for_code(
        cls, code: str, framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III
    ) -> str:
        if code in _PNL_CODES:
            return cls.SECTION_MAPS[framework]["income_statement"]
        if code in _BS_CODES:
            return cls.SECTION_MAPS[framework]["balance_sheet"]
        if code in {
            "CASH_FROM_OPERATIONS",
            "CASH_FROM_INVESTING",
            "CASH_USED_INVESTING",
            "CASH_FROM_FINANCING",
            "NET_CHANGE_IN_CASH",
            "FREE_CASH_FLOW",
            "CF_GAIN_LOSS_ON_ASSET_SALE",
            "CF_OTHER_OPERATING_ADJUSTMENTS",
            "CF_CHANGE_OTHER_OPERATING",
            "CF_INVESTMENTS_NET",
            "CF_SALE_OF_REAL_ESTATE",
            "CF_OTHER_INVESTING",
            "CF_SHARE_CAPITAL_CHANGE",
            "CF_OTHER_FINANCING",
        }:
            return cls.SECTION_MAPS[framework]["cash_flow"]
        stmt = v2_statement_of(code)
        if stmt == "PL":
            return cls.SECTION_MAPS[framework]["income_statement"]
        if stmt == "BS":
            return cls.SECTION_MAPS[framework]["balance_sheet"]
        if stmt == "CF":
            return cls.SECTION_MAPS[framework]["cash_flow"]
        return "Other"


# Ordered deterministic keyword fallback (most specific phrases first).
_KEYWORD_RULES: tuple[tuple[tuple[str, ...], _Rule], ...] = (
    # Equity & Capital (before generic liability/asset phrases)
    (
        ("equity share capital", "share capital", "common stock", "issued capital"),
        _rule("SHARE_CAPITAL", _CREDIT, 0.9),
    ),
    (
        (
            "other equity",
            "retained earnings",
            "reserves and surplus",
            "securities premium",
            "share premium",
            "other reserves and comprehensive income",
            "other comprehensive income",
            "accumulated deficit",
        ),
        _rule("RETAINED_EARNINGS", _CREDIT, 0.9),
    ),
    # Share of JV / Associates (never force into Revenue)
    (
        (
            "share of jv",
            "share of profit of associate",
            "share of loss of associate",
            "share of profit loss of associate",
            "share of profit loss of jv",
            "share of associate",
        ),
        _rule("SHARE_OF_JV_ASSOCIATES", _CREDIT, 0.9),
    ),
    # Exceptional Items (never collapse into Other Operating Expenses)
    (
        ("exceptional item",),
        _rule("EXCEPTIONAL_ITEMS", _EXPENSE, 0.9),
    ),
    # P&L Tax Expense (before balance-sheet tax assets/liabilities)
    (
        (
            "deferred tax expense",
            "current tax expense",
            "income tax expense",
            "tax expense",
        ),
        _rule("TAX_EXPENSE", _EXPENSE, 0.9),
    ),
    # Balance-sheet tax items before generic tax keywords
    (
        ("deferred tax liabilit",),
        _rule("DEFERRED_TAX_LIABILITIES", _CREDIT, 0.9),
    ),
    (
        ("current tax liabilit",),
        _rule("CURRENT_TAX_LIABILITIES", _CREDIT, 0.9),
    ),
    (
        ("deferred tax asset", "current tax asset", "income tax asset"),
        _rule("DEFERRED_TAX_ASSETS", _ASSET, 0.9),
    ),
    # P&L Inventory change before Balance-sheet inventories
    (
        (
            "changes in inventor",
            "change in inventor",
            "cost of material",
            "cost of goods",
            "cost of sales",
            "cost of revenue",
            "purchases of stock",
            "purchase of stock",
            "direct expense",
        ),
        _rule("COST_OF_GOODS_SOLD", _EXPENSE, 0.85),
    ),
    # P&L Depreciation / Amortisation BEFORE PPE / RoU / Intangible asset keywords!
    (
        ("depreciation", "amortization", "amortisation", "depletion"),
        _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.9),
    ),
    # Liabilities (before assets and P&L so unearned revenue / obligations stay in BS)
    (
        (
            "unearned revenue non current",
            "non current unearned revenue",
            "deferred revenue non current",
        ),
        _rule("NON_CURRENT_UNEARNED_REVENUE", _CREDIT, 0.95),
    ),
    (
        (
            "unearned revenue",
            "deferred revenue",
            "contract liabilit",
        ),
        _rule("CURRENT_UNEARNED_REVENUE", _CREDIT, 0.9),
    ),
    (
        (
            "employee benefit obligation",
            "retirement benefit obligation",
            "gratuity payable",
            "leave encashment",
        ),
        _rule("EMPLOYEE_BENEFIT_OBLIGATIONS", _CREDIT, 0.9),
    ),
    (
        (
            "current lease liabilit",
        ),
        _rule("CURRENT_LEASE_LIABILITIES", _CREDIT, 0.95),
    ),
    (
        (
            "lease liabilit",
        ),
        _rule("NON_CURRENT_LEASE_LIABILITIES", _CREDIT, 0.9),
    ),
    (
        (
            "current debt",
            "current maturities of long term debt",
            "current maturities",
            "current borrowing",
            "short term borrowing",
        ),
        _rule("CURRENT_BORROWINGS", _CREDIT, 0.9),
    ),
    (
        (
            "deferred payment obligation",
            "deferred payment",
            "long term borrowing",
            "non current borrowing",
            "term loan",
            "debenture",
            "borrowing",
        ),
        _rule("BORROWINGS", _CREDIT, 0.85),
    ),
    (
        (
            "other non current financial liabilit",
            "other non current liabilit",
            "non current provision",
        ),
        _rule("OTHER_NON_CURRENT_LIABILITIES", _CREDIT, 0.85),
    ),
    (
        (
            "accrued expense",
            "expenses payable",
            "accrual",
        ),
        _rule("ACCRUED_EXPENSES", _CREDIT, 0.9),
    ),
    (
        (
            "trade payable",
            "accounts payable",
            "sundry creditor",
            "payable",
        ),
        _rule("TRADE_PAYABLES", _CREDIT, 0.85),
    ),
    (
        (
            "other financial liabilit",
            "other current financial liabilit",
            "other current liabilit",
            "advance from customer",
            "current provision",
            "provision",
        ),
        _rule("OTHER_CURRENT_LIABILITIES", _CREDIT, 0.85),
    ),
    # Assets
    (
        (
            "cash and cash",
            "cash and bank",
            "cash in hand",
            "petty cash",
            "bank current account",
            "current account",
            "bank balance",
        ),
        _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET, 0.9),
    ),
    (
        ("current investment", "short term investment"),
        _rule("CURRENT_INVESTMENTS", _ASSET, 0.9),
    ),
    (
        ("non current investment", "long term investment", "investment"),
        _rule("NON_CURRENT_INVESTMENTS", _ASSET, 0.85),
    ),
    (
        ("prepaid expense", "prepayment", "prepaid"),
        _rule("PREPAID_EXPENSES", _ASSET, 0.9),
    ),
    (
        ("other receivable", "other current receivable", "receivables other"),
        _rule("OTHER_RECEIVABLES", _ASSET, 0.9),
    ),
    (
        (
            "trade receivable",
            "trade and other current receivable",
            "accounts receivable",
            "sundry debtor",
        ),
        _rule("TRADE_RECEIVABLES", _ASSET, 0.85),
    ),
    (
        ("other financial asset", "other current asset", "loans", "loan"),
        _rule("OTHER_CURRENT_ASSETS", _ASSET, 0.85),
    ),
    (("inventor", "stock in trade"), _rule("INVENTORIES", _ASSET, 0.85)),
    (
        (
            "intangibles under development",
            "intangible assets under development",
            "intangible",
            "goodwill",
            "software",
        ),
        _rule("INTANGIBLE_ASSETS", _ASSET, 0.85),
    ),
    (
        (
            "deferred charge",
            "deferred expenditure",
            "other non current asset",
        ),
        _rule("OTHER_NON_CURRENT_ASSETS", _ASSET, 0.85),
    ),
    (
        (
            "right of use",
            "capital work in progress",
            "cwip",
            "property plant",
            "fixed asset",
        ),
        _rule("FIXED_ASSETS_PPE", _ASSET, 0.85),
    ),
    # P&L
    (
        (
            "interest and finance charge",
            "finance cost",
            "interest cost",
            "interest expense",
            "borrowing cost",
        ),
        _rule("INTEREST_EXPENSE", _EXPENSE, 0.85),
    ),
    (
        ("employee benefit", "salaries", "salary", "wages", "staff cost", "payroll"),
        _rule("EMPLOYEE_BENEFITS", _EXPENSE, 0.85),
    ),
    (
        ("current tax", "deferred tax", "income tax"),
        _rule("TAX_EXPENSE", _EXPENSE, 0.85),
    ),
    (
        ("other income",),
        _rule("OTHER_INCOME", _CREDIT, 0.9),
    ),
    (
        (
            "sale of services",
            "sale of goods",
            "revenue from operations",
            "revenue",
            "sales",
        ),
        _rule("REVENUE", _CREDIT, 0.85),
    ),
    (
        (
            "network",
            "operating expense",
            "power and fuel",
            "power fuel",
            "license fee",
            "licence fee",
            "license",
            "licence",
            "spectrum",
            "roaming",
            "access charge",
            "access",
            "interconnect",
            "marketing",
            "advertising",
            "selling and distribution",
            "selling",
            "administrative",
            "admin expense",
            "admin",
            "repairs",
            "maintenance",
            "rent expense",
            "other expense",
        ),
        _rule("OTHER_OPERATING_EXPENSES", _EXPENSE, 0.8),
    ),
)


_GROUP_ASSET_KEYWORDS: tuple[str, ...] = (
    "asset",
    "receivable",
    "inventor",
    "stock",
    "cash",
    "bank",
    "investment",
    "ppe",
    "fixed",
    "intangible",
    "debtor",
    "prepaid",
    "advance",
    "deposit",
)
_GROUP_LIABILITY_KEYWORDS: tuple[str, ...] = (
    "liabilit",
    "payable",
    "borrowing",
    "loan",
    "debt",
    "creditor",
    "provision",
    "obligation",
    "unearned",
    "deferred revenue",
    "lease",
)
_GROUP_EQUITY_KEYWORDS: tuple[str, ...] = (
    "equity",
    "capital",
    "reserve",
    "surplus",
    "retained",
    "oci",
)
_GROUP_EXCEPTIONAL_KEYWORDS: tuple[str, ...] = ("exceptional",)
_GROUP_TAX_KEYWORDS: tuple[str, ...] = ("tax",)
_GROUP_INCOME_KEYWORDS: tuple[str, ...] = (
    "income",
    "revenue",
    "sales",
    "turnover",
    "share of jv",
    "associate",
)
_GROUP_EXPENSE_KEYWORDS: tuple[str, ...] = (
    "expense",
    "cost",
    "expenditure",
    "depreciation",
    "amortisation",
    "amortization",
    "interest",
    "salary",
    "salaries",
    "wages",
    "employee",
)


def _group_nature(account_group: str | None) -> str | None:
    """Classify a TB Group strictly into one of the 7 accounting natures.

    Returns ``"ASSET"``, ``"LIABILITY"``, ``"EQUITY"``, ``"INCOME"``,
    ``"EXPENSE"``, ``"EXCEPTIONAL"``, ``"TAX"``, or ``None``.
    """
    if not account_group or not account_group.strip():
        return None
    norm = _normalize_name(account_group)
    if not norm:
        return None
    # Explicit BS groups take precedence over P&L words (e.g. "Tax Liabilities",
    # "Deferred Tax Assets", "Employee Benefit Obligations", "Unearned Revenue").
    if any(kw in norm for kw in _GROUP_LIABILITY_KEYWORDS):
        return "LIABILITY"
    if any(kw in norm for kw in _GROUP_ASSET_KEYWORDS):
        return "ASSET"
    if any(kw in norm for kw in _GROUP_EQUITY_KEYWORDS):
        return "EQUITY"
    if any(kw in norm for kw in _GROUP_EXCEPTIONAL_KEYWORDS):
        return "EXCEPTIONAL"
    if any(kw in norm for kw in _GROUP_TAX_KEYWORDS):
        return "TAX"
    if any(kw in norm for kw in _GROUP_INCOME_KEYWORDS):
        return "INCOME"
    if any(kw in norm for kw in _GROUP_EXPENSE_KEYWORDS):
        return "EXPENSE"
    return None


def _matches_group_nature(canonical: str, nature: str | None) -> bool:
    if nature is None:
        return True
    if nature == "ASSET":
        return canonical in _BS_ASSET_CODES
    if nature == "LIABILITY":
        return canonical in _BS_LIABILITY_CODES
    if nature == "EQUITY":
        return canonical in _BS_EQUITY_CODES
    if nature == "INCOME":
        return canonical in _PNL_INCOME_CODES
    if nature == "EXPENSE":
        return canonical in (_PNL_EXPENSE_CODES | _PNL_TAX_CODES | _PNL_EXCEPTIONAL_CODES)
    if nature == "EXCEPTIONAL":
        return canonical in _PNL_EXCEPTIONAL_CODES
    if nature == "TAX":
        return canonical in _PNL_TAX_CODES
    return True


def _is_suspense_account(account_name: str | None, account_code: str | None) -> bool:
    code = (account_code or "").strip().casefold()
    if code == "s-999":
        return True
    norm_name = _normalize_name(account_name or "")
    return bool(norm_name and re.search(r"\bsuspense\b", norm_name))


def map_account_to_line(
    account_name: str | None,
    account_code: str | None,
    *,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
    account_group: str | None = None,
) -> tuple[str | None, float, NormalBalance | None]:
    """Return the canonical code, confidence, and normal balance for an account.

    When ``account_group`` indicates a Balance Sheet or Profit & Loss nature,
    statement-nature boundaries are enforced strictly so Assets/Liabilities/Equity
    never map into P&L and Income/Expenses/Exceptional/Tax never map into BS.
    """
    del framework  # Framework affects presentation, never mapping decisions.
    if _is_suspense_account(account_name, account_code):
        return None, 0.0, None
    norm_name = _normalize_name(account_name or "")
    nature = _group_nature(account_group)
    code = (account_code or "").strip()

    def _allowed(candidate: _Rule | None) -> _Rule | None:
        if candidate is None:
            return None
        return candidate if _matches_group_nature(candidate.canonical, nature) else None

    match = _allowed(_RULES_BY_CODE.get(code))
    if match is None:
        exact_name_match = _RULES_BY_NAME.get(norm_name)
        if exact_name_match is not None:
            match = _allowed(exact_name_match)
        elif norm_name:
            if re.search(r"\boci\b", norm_name):
                match = _allowed(_rule("RETAINED_EARNINGS", _CREDIT, 0.9))
            else:
                for keywords, rule in _KEYWORD_RULES:
                    if any(kw in norm_name for kw in keywords):
                        # Stop on first (most specific) keyword match so BS tax/unearned
                        # revenue/obligations never fall through to generic P&L keywords.
                        match = _allowed(rule)
                        break
    if match is None:
        return None, 0.0, None
    return match.canonical, match.confidence, match.normal_balance


@dataclass(frozen=True, slots=True)
class MappingAllocation:
    """One canonical target and exact percentage allocation for a source account."""

    canonical_code: str
    percentage: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.canonical_code, str) or not self.canonical_code.strip():
            raise ValueError("MappingAllocation.canonical_code must be a non-empty string.")
        if isinstance(self.percentage, bool) or not isinstance(self.percentage, Decimal):
            raise TypeError("MappingAllocation.percentage must be a decimal.Decimal.")
        if not self.percentage.is_finite() or self.percentage < Decimal("0"):
            raise ValueError("MappingAllocation.percentage must be a finite non-negative Decimal.")


def format_allocation_pct(percentage: Decimal) -> str:
    """Format a Decimal percentage cleanly without trailing zeros (e.g. '60', '33.33')."""
    text = format(percentage.normalize(), "f")
    if text in {"-0", "0"}:
        return "0"
    return text


def _normal_balance_for_code(code: str) -> NormalBalance:
    for rule in _RULES_BY_CODE.values():
        if rule.canonical == code:
            return rule.normal_balance
    for rule in _RULES_BY_NAME.values():
        if rule.canonical == code:
            return rule.normal_balance
    v2_nb = v2_normal_balance(code)
    if v2_nb == "credit":
        return NormalBalance.CREDIT
    if v2_nb == "debit":
        return NormalBalance.DEBIT
    return NormalBalance.DEBIT


def _split_money_amounts(
    amount: Money,
    allocations: Sequence[MappingAllocation],
) -> tuple[Money, ...]:
    """Split a Money amount across allocations using exact Decimal math.

    When percentages sum to exact 100%, the final active leg receives the exact
    remainder (identity algebra, zero rounding drift, zero balancing plug).
    When percentages do not sum to 100%, each leg is computed directly as
    ``amount * (percentage / 100)`` with no adjustment.
    """
    if not allocations:
        return ()
    total_pct = sum((item.percentage for item in allocations), Decimal("0"))
    hundred = Decimal("100")
    if total_pct == hundred and len(allocations) > 1:
        exp = amount.amount.as_tuple().exponent
        frac_places = max(2, -exp) if isinstance(exp, int) else 2
        quant = Decimal(1).scaleb(-frac_places)
        results: list[Money] = []
        running = Decimal("0")
        last_nonzero_idx = max(
            (idx for idx, item in enumerate(allocations) if item.percentage > Decimal("0")),
            default=len(allocations) - 1,
        )
        for idx, item in enumerate(allocations):
            if idx == last_nonzero_idx:
                results.append(Money(amount.amount - running, amount.currency, amount.scale))
            else:
                share = (amount.amount * (item.percentage / hundred)).quantize(
                    quant, rounding=ROUND_HALF_UP
                )
                running += share
                results.append(Money(share, amount.currency, amount.scale))
        return tuple(results)
    return tuple(
        Money(amount.amount * (item.percentage / hundred), amount.currency, amount.scale)
        for item in allocations
    )


def map_ledger_rows(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
    allocations: Mapping[str, Sequence[MappingAllocation]] | None = None,
) -> tuple[list[StatementLine], list[AuditException]]:
    """Map rows to canonical lines, applying optional multi-target percentage splits."""
    mapped: list[StatementLine] = []
    exceptions: list[AuditException] = []
    for row in rows:
        explicit = allocations.get(row.account_name) if allocations is not None else None
        if explicit is not None:
            active_allocs = tuple(item for item in explicit if item.percentage > Decimal("0"))
            if not active_allocs:
                exceptions.append(
                    AuditException(
                        code="UNMAPPED_ACCOUNT",
                        severity=EXCEPTION_CODES["UNMAPPED_ACCOUNT"],
                        message=(
                            f"Account {row.account_name!r} ({row.account_code}) is unmapped "
                            "(0% allocated); review the account mapping."
                        ),
                        source_ref=row.source_ref,
                    )
                )
                continue
            debit = row.debit.value
            credit = row.credit.value
            sources = (row.source_ref,)
            is_split = len(active_allocs) > 1 or active_allocs[0].percentage != Decimal("100")
            split_debits = (
                _split_money_amounts(debit, active_allocs) if debit is not None else None
            )
            split_credits = (
                _split_money_amounts(credit, active_allocs) if credit is not None else None
            )
            for idx, alloc in enumerate(active_allocs):
                canonical = alloc.canonical_code
                normal_balance = _normal_balance_for_code(canonical)
                pct_label = format_allocation_pct(alloc.percentage)
                suffix = f" · {pct_label}% split" if is_split else ""
                formula_suffix = f" [{pct_label}% allocation]" if is_split else ""
                alloc_debit = split_debits[idx] if split_debits is not None else None
                alloc_credit = split_credits[idx] if split_credits is not None else None
                if alloc_debit is None or alloc_credit is None:
                    available_values = tuple(
                        value for value in (alloc_debit, alloc_credit) if value is not None
                    )
                    figure = Figure(
                        value=None,
                        trace=ComputationTrace(
                            formula_label=(
                                f"Not computed: {row.account_name} has a missing debit or "
                                f"credit value{formula_suffix}"
                            ),
                            input_refs=(f"{row.source_ref.location}{suffix}",),
                            input_values=available_values,
                        ),
                        source_refs=sources,
                        exceptions=row.exceptions,
                        input_refs=("debit", "credit"),
                    )
                elif alloc_debit.currency is not alloc_credit.currency:
                    exception = AuditException(
                        code="CURRENCY_MISMATCH",
                        severity=EXCEPTION_CODES["CURRENCY_MISMATCH"],
                        message=f"Debit and credit currencies differ for {row.account_name!r}.",
                        source_ref=row.source_ref,
                    )
                    figure = Figure(
                        value=None,
                        trace=ComputationTrace(
                            formula_label="Not computed: debit and credit currencies differ",
                            input_refs=(f"{row.source_ref.location}{suffix}",),
                            input_values=(alloc_debit, alloc_credit),
                        ),
                        source_refs=sources,
                        exceptions=(exception,),
                    )
                else:
                    value = (
                        alloc_debit - alloc_credit
                        if normal_balance is NormalBalance.DEBIT
                        else alloc_credit - alloc_debit
                    )
                    trace = ComputationTrace(
                        formula_label=(
                            f"{normal_balance.value.lower()}-normal balance of "
                            f"{row.account_name} ({row.account_code}){formula_suffix}"
                        ),
                        input_refs=(
                            f"{row.source_ref.location} debit{suffix}",
                            f"{row.source_ref.location} credit{suffix}",
                        ),
                        input_values=(alloc_debit, alloc_credit),
                    )
                    figure = Figure(
                        value=value,
                        trace=trace,
                        source_refs=sources,
                        exceptions=row.exceptions,
                        input_refs=(row.account_code,),
                    )
                mapped.append(
                    StatementLine(
                        code=canonical,
                        label=AccountingFrameworkMaps.get_label(framework, canonical),
                        figure=figure,
                        input_codes=(row.account_code,),
                    )
                )
            continue

        opt_canonical, confidence, opt_normal_balance = map_account_to_line(
            row.account_name,
            row.account_code,
            framework=framework,
            account_group=row.account_group,
        )
        if opt_canonical is None or opt_normal_balance is None:
            if _is_suspense_account(row.account_name, row.account_code):
                exceptions.append(
                    AuditException(
                        code="SUSPENSE_ACCOUNT_FLAG",
                        severity=Severity.WARNING,
                        message=(
                            f"Suspense account {row.account_name!r} ({row.account_code}) "
                            "must stay unmapped until reconciled."
                        ),
                        source_ref=row.source_ref,
                    )
                )
            exceptions.append(
                AuditException(
                    code="UNMAPPED_ACCOUNT",
                    severity=EXCEPTION_CODES["UNMAPPED_ACCOUNT"],
                    message=(
                        f"Account {row.account_name!r} ({row.account_code}) is not mapped; "
                        "review the account mapping."
                    ),
                    source_ref=row.source_ref,
                )
            )
            continue

        if confidence < 0.7:
            exceptions.append(
                AuditException(
                    code="LOW_CONFIDENCE_MAPPING",
                    severity=Severity.WARNING,
                    message=(
                        f"Low-confidence mapping ({confidence}) for "
                        f"{row.account_name!r} ({row.account_code}) -> {opt_canonical}; "
                        "review required."
                    ),
                    source_ref=row.source_ref,
                )
            )

        norm_acct = _normalize_name(row.account_name)
        if "deferred charge" in norm_acct or "deferred expenditure" in norm_acct:
            dr_amt = row.debit.value.amount if row.debit.value is not None else Decimal("0")
            cr_amt = row.credit.value.amount if row.credit.value is not None else Decimal("0")
            if dr_amt != Decimal("0") or cr_amt != Decimal("0"):
                exceptions.append(
                    AuditException(
                        code="DEFERRED_CHARGES_NOTE",
                        severity=Severity.INFO,
                        message=(
                            f"Deferred expenditure {row.account_name!r} ({row.account_code}) "
                            "mapped to non-current assets; confirm capitalization basis."
                        ),
                        source_ref=row.source_ref,
                    )
                )

        debit = row.debit.value
        credit = row.credit.value
        sources = (row.source_ref,)
        if debit is None or credit is None:
            available_values = tuple(value for value in (debit, credit) if value is not None)
            figure = Figure(
                value=None,
                trace=ComputationTrace(
                    formula_label=(
                        f"Not computed: {row.account_name} has a missing debit or credit value"
                    ),
                    input_refs=(row.source_ref.location,),
                    input_values=available_values,
                ),
                source_refs=sources,
                exceptions=row.exceptions,
                input_refs=("debit", "credit"),
            )
        else:
            if debit.currency is not credit.currency:
                exception = AuditException(
                    code="CURRENCY_MISMATCH",
                    severity=EXCEPTION_CODES["CURRENCY_MISMATCH"],
                    message=f"Debit and credit currencies differ for {row.account_name!r}.",
                    source_ref=row.source_ref,
                )
                figure = Figure(
                    value=None,
                    trace=ComputationTrace(
                        formula_label="Not computed: debit and credit currencies differ",
                        input_refs=(row.source_ref.location,),
                        input_values=(debit, credit),
                    ),
                    source_refs=sources,
                    exceptions=(exception,),
                )
            else:
                value = (
                    debit - credit
                    if opt_normal_balance is NormalBalance.DEBIT
                    else credit - debit
                )
                trace = ComputationTrace(
                    formula_label=(
                        f"{opt_normal_balance.value.lower()}-normal balance of "
                        f"{row.account_name} ({row.account_code})"
                    ),
                    input_refs=(
                        f"{row.source_ref.location} debit",
                        f"{row.source_ref.location} credit",
                    ),
                    input_values=(debit, credit),
                )
                figure = Figure(
                    value=value,
                    trace=trace,
                    source_refs=sources,
                    exceptions=row.exceptions,
                    input_refs=(row.account_code,),
                )
        mapped.append(
            StatementLine(
                code=opt_canonical,
                label=AccountingFrameworkMaps.get_label(framework, opt_canonical),
                figure=figure,
                input_codes=(row.account_code,),
            )
        )
    return mapped, exceptions


__all__ = [
    "ACCOUNT_ALIASES",
    "ALL_SELECTABLE_CANONICAL_CODES",
    "CANONICAL_LINE_ITEMS",
    "AccountingFrameworkMaps",
    "IND_AS_SCH_III_LABELS",
    "IFRS_LABELS",
    "MappingAllocation",
    "US_GAAP_LABELS",
    "format_allocation_pct",
    "map_account_to_line",
    "map_ledger_rows",
]

# Public alias registry used by callers to inspect the deterministic mapping rules.
ACCOUNT_ALIASES: Mapping[str, str] = {
    **{key: value.canonical for key, value in _RULES_BY_CODE.items()},
    **{key: value.canonical for key, value in _RULES_BY_NAME.items()},
}
