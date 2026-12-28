"""Build linked P&L, balance sheet, and indirect cash flow statements."""

from __future__ import annotations

from collections.abc import Sequence

from balanciv.engine.checks import run_checks
from balanciv.engine.mapping import MappingAllocation
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    CheckResult,
    LedgerRow,
    Statement,
)
from balanciv.engine.statements.balance_sheet import build_balance_sheet
from balanciv.engine.statements.cash_flow import build_cash_flow
from balanciv.engine.statements.pnl import build_pnl


def build_statements(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
    period: str,
    interest_in_financing: bool | None = None,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
    document_mode: str = "TRIAL_BALANCE",
    ingestion_failed: bool = False,
    is_single_period: bool = False,
) -> tuple[Statement, Statement, Statement, list[CheckResult], list[AuditException]]:
    """Build all three statements for ``period`` and run deterministic checks."""
    pnl, pnl_exceptions = build_pnl(
        rows, framework=framework, period=period, allocations=allocations
    )
    bs, bs_exceptions = build_balance_sheet(
        rows,
        framework=framework,
        period=period,
        current_period_pat=pnl["NET_PROFIT"],
        allocations=allocations,
    )
    cf, cf_exceptions = build_cash_flow(
        rows,
        framework=framework,
        period=period,
        current_period_pat=pnl["NET_PROFIT"],
        interest_in_financing=interest_in_financing,
        allocations=allocations,
    )
    check_results = run_checks(
        rows,
        pnl=pnl,
        bs=bs,
        cf=cf,
        framework=framework,
        allocations=allocations,
        document_mode=document_mode,
        ingestion_failed=ingestion_failed,
        is_single_period=is_single_period,
    )

    all_exceptions: list[AuditException] = []
    candidates = (
        *pnl_exceptions,
        *bs_exceptions,
        *cf_exceptions,
        *(exception for statement in (pnl, bs, cf) for exception in statement.exceptions),
    )
    for exception in candidates:
        if exception not in all_exceptions:
            all_exceptions.append(exception)
    return pnl, bs, cf, check_results, all_exceptions


__all__ = ["build_statements"]
