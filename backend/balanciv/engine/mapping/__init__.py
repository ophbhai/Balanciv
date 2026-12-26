"""Deterministic, rule-based mapping from ledger accounts to canonical lines."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from balanciv.engine.model import (
    EXCEPTION_CODES,
    AccountingFramework,
    AuditException,
    ComputationTrace,
    Figure,
    LedgerRow,
    NormalBalance,
    StatementLine,
)

CANONICAL_LINE_ITEMS: tuple[str, ...] = (
    "REVENUE",
    "COST_OF_GOODS_SOLD",
    "GROSS_PROFIT",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "OPERATING_EXPENSES",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "PROFIT_BEFORE_TAX",
    "TAX_EXPENSE",
    "PROFIT_AFTER_TAX",
    "MINORITY_INTEREST",
    "NET_PROFIT",
    "TOTAL_ASSETS",
    "FIXED_ASSETS_PPE",
    "INTANGIBLE_ASSETS",
    "CURRENT_ASSETS",
    "CURRENT_LIABILITIES",
    "LONG_TERM_LIABILITIES",
    "TOTAL_LIABILITIES",
    "SHARE_CAPITAL",
    "RETAINED_EARNINGS",
    "EQUITY_TOTAL",
    "BORROWINGS",
    "CASH_AND_CASH_EQUIVALENTS",
    "INVENTORIES",
    "TRADE_RECEIVABLES",
    "TRADE_PAYABLES",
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
}

_RULES_BY_NAME: Mapping[str, _Rule] = {
    "cash and cash equivalents": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "cash and bank balances": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET),
    "cash": _rule("CASH_AND_CASH_EQUIVALENTS", _ASSET, 0.95),
    "trade receivables": _rule("TRADE_RECEIVABLES", _ASSET),
    "sundry debtors": _rule("TRADE_RECEIVABLES", _ASSET),
    "accounts receivable": _rule("TRADE_RECEIVABLES", _ASSET),
    "inventories": _rule("INVENTORIES", _ASSET),
    "inventory": _rule("INVENTORIES", _ASSET),
    "property plant and equipment": _rule("FIXED_ASSETS_PPE", _ASSET),
    "property plant equipment": _rule("FIXED_ASSETS_PPE", _ASSET),
    "fixed assets": _rule("FIXED_ASSETS_PPE", _ASSET, 0.95),
    "intangible assets": _rule("INTANGIBLE_ASSETS", _ASSET),
    "trade payables": _rule("TRADE_PAYABLES", _CREDIT),
    "sundry creditors": _rule("TRADE_PAYABLES", _CREDIT),
    "accounts payable": _rule("TRADE_PAYABLES", _CREDIT),
    "borrowings": _rule("BORROWINGS", _CREDIT),
    "borrowings term loan": _rule("BORROWINGS", _CREDIT),
    "term loan": _rule("BORROWINGS", _CREDIT),
    "share capital": _rule("SHARE_CAPITAL", _CREDIT),
    "retained earnings": _rule("RETAINED_EARNINGS", _CREDIT),
    "reserves and surplus": _rule("RETAINED_EARNINGS", _CREDIT),
    "revenue": _rule("REVENUE", _CREDIT),
    "revenue from operations": _rule("REVENUE", _CREDIT),
    "sales": _rule("REVENUE", _CREDIT),
    "cost of goods sold": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "cost of sales": _rule("COST_OF_GOODS_SOLD", _EXPENSE),
    "employee benefits expense": _rule("EMPLOYEE_BENEFITS", _EXPENSE),
    "employee benefits": _rule("EMPLOYEE_BENEFITS", _EXPENSE),
    "salaries and wages": _rule("EMPLOYEE_BENEFITS", _EXPENSE, 0.95),
    "depreciation and amortization": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "depreciation and amortisation": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE),
    "depreciation": _rule("DEPRECIATION_AMORTIZATION", _EXPENSE, 0.95),
    "interest expense": _rule("INTEREST_EXPENSE", _EXPENSE),
    "finance costs": _rule("INTEREST_EXPENSE", _EXPENSE, 0.95),
    "income tax expense": _rule("TAX_EXPENSE", _EXPENSE),
    "tax expense": _rule("TAX_EXPENSE", _EXPENSE),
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
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


IND_AS_SCH_III_LABELS: Mapping[str, str] = {
    "REVENUE": "Revenue from Operations",
    "COST_OF_GOODS_SOLD": "Cost of Goods Sold",
    "GROSS_PROFIT": "Gross Profit",
    "EMPLOYEE_BENEFITS": "Employee Benefits Expense",
    "DEPRECIATION_AMORTIZATION": "Depreciation and Amortization",
    "OPERATING_EXPENSES": "Other Operating Expenses",
    "INTEREST_EXPENSE": "Finance Costs",
    "OTHER_OPERATING_EXPENSES": "Other Expenses",
    "PROFIT_BEFORE_TAX": "Profit Before Tax",
    "TAX_EXPENSE": "Income Tax Expense",
    "PROFIT_AFTER_TAX": "Profit After Tax",
    "MINORITY_INTEREST": "Non-controlling Interests",
    "NET_PROFIT": "Profit for the Year",
    "TOTAL_ASSETS": "Total Assets",
    "FIXED_ASSETS_PPE": "Property, Plant and Equipment",
    "INTANGIBLE_ASSETS": "Intangible Assets",
    "CURRENT_ASSETS": "Current Assets",
    "CURRENT_LIABILITIES": "Current Liabilities",
    "LONG_TERM_LIABILITIES": "Non-current Liabilities",
    "TOTAL_LIABILITIES": "Total Liabilities",
    "SHARE_CAPITAL": "Share Capital",
    "RETAINED_EARNINGS": "Reserves and Surplus",
    "EQUITY_TOTAL": "Total Equity",
    "BORROWINGS": "Borrowings",
    "CASH_AND_CASH_EQUIVALENTS": "Cash and Cash Equivalents",
    "INVENTORIES": "Inventories",
    "TRADE_RECEIVABLES": "Trade Receivables",
    "TRADE_PAYABLES": "Trade Payables",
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

_PNL_CODES = frozenset(
    {
        "REVENUE",
        "COST_OF_GOODS_SOLD",
        "GROSS_PROFIT",
        "EMPLOYEE_BENEFITS",
        "DEPRECIATION_AMORTIZATION",
        "OPERATING_EXPENSES",
        "INTEREST_EXPENSE",
        "OTHER_OPERATING_EXPENSES",
        "PROFIT_BEFORE_TAX",
        "TAX_EXPENSE",
        "PROFIT_AFTER_TAX",
        "MINORITY_INTEREST",
        "NET_PROFIT",
    }
)
_BS_CODES = frozenset(
    {
        "TOTAL_ASSETS",
        "FIXED_ASSETS_PPE",
        "INTANGIBLE_ASSETS",
        "CURRENT_ASSETS",
        "CURRENT_LIABILITIES",
        "LONG_TERM_LIABILITIES",
        "TOTAL_LIABILITIES",
        "SHARE_CAPITAL",
        "RETAINED_EARNINGS",
        "EQUITY_TOTAL",
        "BORROWINGS",
        "CASH_AND_CASH_EQUIVALENTS",
        "INVENTORIES",
        "TRADE_RECEIVABLES",
        "TRADE_PAYABLES",
    }
)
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
        return cls.LABEL_MAPS[framework].get(code, code)

    @classmethod
    def section_for_code(
        cls, code: str, framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III
    ) -> str:
        if code in _PNL_CODES:
            return cls.SECTION_MAPS[framework]["income_statement"]
        if code in _BS_CODES:
            return cls.SECTION_MAPS[framework]["balance_sheet"]
        if code in {"CASH_FROM_OPERATIONS", "CASH_USED_INVESTING", "CASH_FROM_FINANCING"}:
            return cls.SECTION_MAPS[framework]["cash_flow"]
        return "Other"


def map_account_to_line(
    account_name: str | None,
    account_code: str | None,
    *,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
) -> tuple[str | None, float, NormalBalance | None]:
    """Return the canonical code, confidence, and normal balance for an account."""
    del framework  # Framework affects presentation, never mapping decisions.
    code = (account_code or "").strip()
    match = _RULES_BY_CODE.get(code)
    if match is None:
        match = _RULES_BY_NAME.get(_normalize_name(account_name or ""))
    if match is None:
        return None, 0.0, None
    return match.canonical, match.confidence, match.normal_balance


def map_ledger_rows(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
) -> tuple[list[StatementLine], list[AuditException]]:
    """Map rows to canonical lines and return an exception for every unknown account."""
    mapped: list[StatementLine] = []
    exceptions: list[AuditException] = []
    for row in rows:
        canonical, _confidence, normal_balance = map_account_to_line(
            row.account_name, row.account_code, framework=framework
        )
        if canonical is None or normal_balance is None:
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
                value = debit - credit if normal_balance is NormalBalance.DEBIT else credit - debit
                trace = ComputationTrace(
                    formula_label=(
                        f"{normal_balance.value.lower()}-normal balance of "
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
                code=canonical,
                label=AccountingFrameworkMaps.get_label(framework, canonical),
                figure=figure,
                input_codes=(row.account_code,),
            )
        )
    return mapped, exceptions


__all__ = [
    "ACCOUNT_ALIASES",
    "CANONICAL_LINE_ITEMS",
    "AccountingFrameworkMaps",
    "IND_AS_SCH_III_LABELS",
    "IFRS_LABELS",
    "US_GAAP_LABELS",
    "map_account_to_line",
    "map_ledger_rows",
]

# Public alias registry used by callers to inspect the deterministic mapping rules.
ACCOUNT_ALIASES: Mapping[str, str] = {
    **{key: value.canonical for key, value in _RULES_BY_CODE.items()},
    **{key: value.canonical for key, value in _RULES_BY_NAME.items()},
}
