"""Deterministic reconciliation and data quality checks for engine outputs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from balanciv.engine.ingest.common import period_sort_key
from balanciv.engine.mapping import MappingAllocation, format_allocation_pct, map_account_to_line
from balanciv.engine.model import AccountingFramework, CheckResult, LedgerRow, Statement
from balanciv.engine.money import Currency, Money, Scale


def _failure_difference(currency: Currency) -> Money:
    """CheckResult requires a nonzero difference for a failed nonnumeric check."""
    return Money(Decimal("1"), currency, Scale.UNITS)


def _default_currency(
    rows: Sequence[LedgerRow],
    statements: Sequence[Statement | None] = (),
) -> Currency:
    for statement in statements:
        if statement is not None:
            return statement.currency
    for row in rows:
        if row.debit.value is not None:
            return row.debit.value.currency
        if row.credit.value is not None:
            return row.credit.value.currency
    return Currency.INR


def _statement_value(statement: Statement | None, code: str) -> Money | None:
    if statement is None:
        return None
    try:
        return statement[code].figure.value
    except KeyError:
        return None


def _to_units(value: Money) -> Decimal:
    return value.to_units().amount


def _tb_period_totals(
    rows: Sequence[LedgerRow],
) -> tuple[dict[str, tuple[Decimal, Decimal]], list[str]]:
    totals: dict[str, tuple[Decimal, Decimal]] = {}
    missing: list[str] = []
    for row in rows:
        debit, credit = totals.get(row.period, (Decimal("0"), Decimal("0")))
        if row.debit.value is None:
            missing.append(f"{row.period} {row.account_code} debit")
        else:
            debit += _to_units(row.debit.value)
        if row.credit.value is None:
            missing.append(f"{row.period} {row.account_code} credit")
        else:
            credit += _to_units(row.credit.value)
        totals[row.period] = (debit, credit)
    return totals, missing


def _has_nonzero_numeric_rows(rows: Sequence[LedgerRow]) -> bool:
    for row in rows:
        if row.debit.value is not None and row.debit.value.amount != 0:
            return True
        if row.credit.value is not None and row.credit.value.amount != 0:
            return True
    return False


def _blocked_checks(*, currency: Currency, reason: str) -> list[CheckResult]:
    specs = (
        ("TB_BALANCE", f"BLOCKED: {reason}"),
        ("BS_TALLY", f"BLOCKED: {reason}"),
        ("CF_TIEOUT", f"BLOCKED: {reason}"),
        ("ZERO_PLUG", f"BLOCKED: {reason}"),
        ("MISSING_VALUES", f"BLOCKED: {reason}"),
        ("SIGN_CHECK", f"BLOCKED: {reason}"),
        ("ALLOCATION_TOTAL", f"BLOCKED: {reason}"),
    )
    return [
        CheckResult(
            code=code,
            passed=False,
            message=message,
            difference=None,
            status="BLOCKED",
        )
        for code, message in specs
    ]


def _tb_balance(rows: Sequence[LedgerRow], *, currency: Currency) -> CheckResult:
    totals, missing = _tb_period_totals(rows)
    differences = {
        period: (debit, credit, credit - debit)
        for period, (debit, credit) in sorted(totals.items(), key=lambda kv: period_sort_key(kv[0]))
    }
    failing = [
        (period, debit, credit, difference)
        for period, (debit, credit, difference) in differences.items()
        if difference != 0
    ]
    if failing:
        _period, _dr, _cr, difference = failing[0]
        detail = "; ".join(
            f"{name}: debit={dr}, credit={cr}, difference={diff}"
            for name, dr, cr, diff in failing
        )
        missing_detail = f"; missing cells: {', '.join(missing)}" if missing else ""
        return CheckResult(
            code="TB_BALANCE",
            passed=False,
            message=f"Trial balance is unbalanced ({detail}){missing_detail}",
            difference=Money(difference, currency, Scale.UNITS),
        )
    if missing:
        return CheckResult(
            code="TB_BALANCE",
            passed=False,
            message=f"Trial balance cannot be confirmed; missing cells: {', '.join(missing)}",
            difference=_failure_difference(currency),
        )
    return CheckResult(
        code="TB_BALANCE",
        passed=True,
        message="Trial balance debits equal credits for every period",
        difference=Money(Decimal("0"), currency, Scale.UNITS),
    )


def _tb_unbalanced_findings(
    rows: Sequence[LedgerRow],
    *,
    currency: Currency,
) -> list[CheckResult]:
    """Emit structured TRIAL_BALANCE_UNBALANCED findings per unbalanced period (no plugs)."""
    totals, _missing = _tb_period_totals(rows)
    findings: list[CheckResult] = []
    for period in sorted(totals.keys(), key=period_sort_key):
        debit_total, credit_total = totals[period]
        diff = credit_total - debit_total
        if diff != Decimal("0"):
            findings.append(
                CheckResult(
                    code="TRIAL_BALANCE_UNBALANCED",
                    passed=False,
                    message=(
                        f"TRIAL_BALANCE_UNBALANCED for period={period}: "
                        f"debit_total={debit_total}, credit_total={credit_total}, "
                        f"difference={diff}"
                    ),
                    difference=Money(diff, currency, Scale.UNITS),
                )
            )
    return findings


def _bs_tally(bs: Statement | None, *, fallback_currency: Currency) -> CheckResult:
    del fallback_currency
    assets = _statement_value(bs, "TOTAL_ASSETS")
    liabilities = _statement_value(bs, "TOTAL_LIABILITIES")
    equity = _statement_value(bs, "EQUITY_TOTAL")
    if assets is None or liabilities is None or equity is None:
        return CheckResult(
            code="BS_TALLY",
            passed=False,
            status="NOT_RUN",
            message="Cannot confirm balance sheet tally; a required total is missing.",
            difference=None,
        )
    if assets.currency is not liabilities.currency or assets.currency is not equity.currency:
        return CheckResult(
            code="BS_TALLY",
            passed=False,
            message="Cannot confirm balance sheet tally; total currencies differ.",
            difference=_failure_difference(assets.currency),
        )
    difference = _to_units(assets) - _to_units(liabilities) - _to_units(equity)
    return CheckResult(
        code="BS_TALLY",
        passed=difference == 0,
        message=(
            "Balance Sheet tallies: assets equal liabilities plus equity"
            if difference == 0
            else f"Balance Sheet difference (assets - liabilities - equity) = {difference}"
        ),
        difference=Money(difference, assets.currency, Scale.UNITS)
        if difference != 0
        else Money(Decimal("0"), assets.currency, Scale.UNITS),
    )


def _cf_tieout(cf: Statement | None, *, fallback_currency: Currency) -> CheckResult:
    del fallback_currency
    cfo = _statement_value(cf, "CASH_FROM_OPERATIONS")
    cfi = _statement_value(cf, "CASH_USED_INVESTING")
    cff = _statement_value(cf, "CASH_FROM_FINANCING")
    net = _statement_value(cf, "NET_CHANGE_IN_CASH")
    opening_cash = _statement_value(cf, "OPENING_CASH")
    closing_cash = _statement_value(cf, "CLOSING_CASH")
    if any(value is None for value in (cfo, cfi, cff, net, opening_cash, closing_cash)):
        return CheckResult(
            code="CF_TIEOUT",
            passed=False,
            status="NOT_RUN",
            message=(
                "Cannot confirm cash flow tie-out; a required cash flow or cash balance is missing."
            ),
            difference=None,
        )
    assert cfo is not None and cfi is not None and cff is not None
    assert net is not None and opening_cash is not None and closing_cash is not None
    currency = net.currency
    inputs = (cfo, cfi, cff, opening_cash, closing_cash)
    if any(value.currency is not currency for value in inputs):
        return CheckResult(
            code="CF_TIEOUT",
            passed=False,
            message="Cannot confirm cash flow tie-out; cash flow currencies differ.",
            difference=_failure_difference(currency),
        )
    component_total = _to_units(cfo) + _to_units(cfi) + _to_units(cff)
    cash_delta = _to_units(closing_cash) - _to_units(opening_cash)
    difference = component_total - cash_delta
    components_match_net = component_total == _to_units(net)
    if not components_match_net and difference == 0:
        difference = component_total - _to_units(net)
    passed = components_match_net and difference == 0
    return CheckResult(
        code="CF_TIEOUT",
        passed=passed,
        message=(
            "Cash flow components tie to net change and opening-to-closing cash"
            if passed
            else (
                f"Cash flow tie-out difference = {difference}; "
                f"components={component_total}, net change={_to_units(net)}, "
                f"cash movement={cash_delta}"
            )
        ),
        difference=Money(difference, currency, Scale.UNITS)
        if difference != 0
        else Money(Decimal("0"), currency, Scale.UNITS),
    )


def _zero_plug(
    rows: Sequence[LedgerRow],
    statements: Sequence[Statement | None],
    *,
    currency: Currency,
) -> CheckResult:
    row_plugs = [
        f"{row.account_code} {row.account_name}"
        for row in rows
        if "plug" in row.account_name.casefold() or "plug" in row.account_code.casefold()
    ]
    statement_plugs = [
        line.code
        for statement in statements
        if statement is not None
        for line in statement.lines
        if "plug" in line.code.casefold() or "plug" in line.label.casefold()
    ]
    found = row_plugs + statement_plugs
    return CheckResult(
        code="ZERO_PLUG",
        passed=not found,
        message=(
            "No balancing plug entries are present"
            if not found
            else f"Explicit balancing plug entries found: {', '.join(found)}"
        ),
        difference=Money(Decimal("0"), currency, Scale.UNITS)
        if not found
        else _failure_difference(currency),
    )


def _missing_values(rows: Sequence[LedgerRow], *, currency: Currency) -> CheckResult:
    missing: list[str] = []
    for row in rows:
        if row.debit.value is None:
            missing.append(f"{row.period} {row.account_code} debit ({row.source_ref.location})")
        if row.credit.value is None:
            missing.append(f"{row.period} {row.account_code} credit ({row.source_ref.location})")
    return CheckResult(
        code="MISSING_VALUES",
        passed=not missing,
        message=(
            "No missing ledger values"
            if not missing
            else f"Missing ledger values: {'; '.join(missing)}"
        ),
        difference=Money(Decimal("0"), currency, Scale.UNITS)
        if not missing
        else _failure_difference(currency),
    )


def _sign_check(
    rows: Sequence[LedgerRow],
    *,
    currency: Currency,
    framework: AccountingFramework,
) -> CheckResult:
    issues: list[str] = []
    for row in rows:
        for side_name, side in (("debit", row.debit.value), ("credit", row.credit.value)):
            if side is not None and side.amount < 0:
                issues.append(f"negative {side_name} for {row.account_code} {row.account_name}")
        if row.account_group:
            canonical, _confidence, normal_balance = map_account_to_line(
                row.account_name,
                row.account_code,
                framework=framework,
                account_group=row.account_group,
            )
        else:
            canonical, _confidence, normal_balance = map_account_to_line(
                row.account_name, row.account_code, framework=framework
            )
        if canonical not in {"CASH_AND_CASH_EQUIVALENTS", "REVENUE"} or normal_balance is None:
            continue
        debit = row.debit.value
        credit = row.credit.value
        if debit is None or credit is None:
            continue
        natural_balance = debit - credit if normal_balance.value == "DEBIT" else credit - debit
        if natural_balance.amount < 0:
            issues.append(
                f"negative {canonical.lower()} balance for {row.account_code} in {row.period}"
            )
    return CheckResult(
        code="SIGN_CHECK",
        passed=not issues,
        message="Account signs are consistent" if not issues else "; ".join(issues),
        difference=Money(Decimal("0"), currency, Scale.UNITS)
        if not issues
        else _failure_difference(currency),
    )


def _allocation_total_check(
    allocations: Mapping[str, Sequence[MappingAllocation]] | None,
    *,
    currency: Currency,
) -> CheckResult:
    issues: list[str] = []
    if allocations:
        hundred = Decimal("100")
        for account_name, items in sorted(allocations.items()):
            active = [item for item in items if item.percentage > Decimal("0")]
            if not active:
                continue  # Explicitly unmapped (0%); tracked via unmapped_items.
            total_pct = sum((item.percentage for item in active), Decimal("0"))
            if total_pct != hundred:
                formatted = format_allocation_pct(total_pct)
                if total_pct > hundred:
                    issues.append(
                        f'Total {formatted}% on "{account_name}" — '
                        "over-allocation causes double-counting"
                    )
                else:
                    remainder = format_allocation_pct(hundred - total_pct)
                    issues.append(
                        f'Total {formatted}% on "{account_name}" — '
                        f"partial allocation leaves {remainder}% unallocated"
                    )
    return CheckResult(
        code="ALLOCATION_TOTAL",
        passed=not issues,
        message=(
            "All mapped account allocations sum to 100%"
            if not issues
            else "; ".join(issues)
        ),
        difference=Money(Decimal("0"), currency, Scale.UNITS)
        if not issues
        else _failure_difference(currency),
    )


def run_checks(
    ledger_rows: Sequence[LedgerRow],
    *,
    pnl: Statement | None = None,
    bs: Statement | None = None,
    cf: Statement | None = None,
    framework: AccountingFramework = AccountingFramework.IND_AS_SCH_III,
    allocations: Mapping[str, Sequence[MappingAllocation]] | None = None,
    document_mode: str = "TRIAL_BALANCE",
    ingestion_failed: bool = False,
    is_single_period: bool = False,
) -> list[CheckResult]:
    """Run TB, statement tie-out, plug, missing-value, sign, and allocation checks."""
    statements = (pnl, bs, cf)
    currency = _default_currency(ledger_rows, statements)
    if ingestion_failed or not _has_nonzero_numeric_rows(ledger_rows):
        reason = (
            "ingestion failed critically or zero non-zero numeric rows were parsed."
        )
        return _blocked_checks(currency=currency, reason=reason)
    if document_mode == "PUBLISHED_STATEMENT":
        tb_checks = [
            CheckResult(
                code="TB_BALANCE",
                passed=False,
                status="NOT_APPLICABLE",
                message=(
                    "Skipped raw trial balance debit/credit check for "
                    "published financial statement input"
                ),
                difference=None,
            )
        ]
    else:
        tb_checks = [
            _tb_balance(ledger_rows, currency=currency),
            *_tb_unbalanced_findings(ledger_rows, currency=currency),
        ]
    if is_single_period and document_mode != "PUBLISHED_STATEMENT":
        cf_check = CheckResult(
            code="CF_TIEOUT",
            passed=False,
            status="NOT_APPLICABLE",
            message=(
                "Not applicable on single-period Trial Balance "
                "(no prior-period Balance Sheet for indirect Cash Flow)."
            ),
            difference=None,
        )
    else:
        cf_check = _cf_tieout(cf, fallback_currency=currency)
    return [
        *tb_checks,
        _bs_tally(bs, fallback_currency=currency),
        cf_check,
        _zero_plug(ledger_rows, statements, currency=currency),
        _missing_values(ledger_rows, currency=currency),
        _sign_check(ledger_rows, currency=currency, framework=framework),
        _allocation_total_check(allocations, currency=currency),
    ]


__all__ = ["run_checks"]
