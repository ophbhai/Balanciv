"""Profit and loss statement construction from mapped trial-balance lines."""

from __future__ import annotations

from collections.abc import Sequence

from balanciv.engine.mapping import AccountingFrameworkMaps, MappingAllocation, map_ledger_rows
from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    Figure,
    LedgerRow,
    Statement,
    StatementLine,
    StatementType,
)
from balanciv.engine.money import Currency, Scale
from balanciv.engine.statements._shared import add_figures, line, period_rows, sum_code

_INPUT_CODES = (
    "REVENUE",
    "COST_OF_GOODS_SOLD",
    "EMPLOYEE_BENEFITS",
    "DEPRECIATION_AMORTIZATION",
    "INTEREST_EXPENSE",
    "OTHER_OPERATING_EXPENSES",
    "TAX_EXPENSE",
    "MINORITY_INTEREST",
)
_ORDER = {code: index for index, code in enumerate(_INPUT_CODES)}
_ORDER.update(
    {
        "GROSS_PROFIT": 2,
        "PROFIT_BEFORE_TAX": 7,
        "PROFIT_AFTER_TAX": 9,
        "NET_PROFIT": 11,
    }
)


def build_pnl(
    rows: Sequence[LedgerRow],
    *,
    framework: AccountingFramework,
    period: str,
    allocations: dict[str, tuple[MappingAllocation, ...]] | None = None,
) -> tuple[Statement, list[AuditException]]:
    """Build P&L lines for one period using natural-balance signed amounts."""
    current_rows = period_rows(rows, period)
    mapped, exceptions = map_ledger_rows(
        current_rows, framework=framework, allocations=allocations
    )
    currency = next(
        (figure.value.currency for item in mapped if (figure := item.figure).value is not None),
        Currency.INR,
    )
    scale = next(
        (figure.value.scale for item in mapped if (figure := item.figure).value is not None),
        Scale.UNITS,
    )

    figures = {
        code: sum_code(mapped, code=code, label=f"Reported {code.replace('_', ' ').title()}")
        for code in _INPUT_CODES
        if any(item.code == code for item in mapped)
    }
    lines: list[StatementLine] = [
        line(
            code,
            AccountingFrameworkMaps.get_label(framework, code),
            figure,
            input_codes=(code,),
        )
        for code, figure in figures.items()
    ]

    revenue = figures.get("REVENUE")
    cogs = figures.get("COST_OF_GOODS_SOLD")
    if revenue is not None and cogs is not None:
        gross_profit = add_figures(
            ((revenue, 1), (cogs, -1)),
            label="Gross profit = revenue - cost of goods sold",
            input_refs=("REVENUE", "COST_OF_GOODS_SOLD"),
        )
        lines.append(
            line(
                "GROSS_PROFIT",
                AccountingFrameworkMaps.get_label(framework, "GROSS_PROFIT"),
                gross_profit,
                subtotal=True,
                input_codes=("REVENUE", "COST_OF_GOODS_SOLD"),
            )
        )

    pbt_codes = ["REVENUE"]
    if revenue is not None:
        pbt_terms: list[tuple[Figure, int]] = [(revenue, 1)]
        for code in _INPUT_CODES[1:6]:
            input_figure = figures.get(code)
            if input_figure is not None:
                pbt_terms.append((input_figure, -1))
                pbt_codes.append(code)
        pbt = add_figures(
            pbt_terms,
            label="Profit before tax = revenue - operating and finance expenses",
            input_refs=tuple(pbt_codes),
        )
    else:
        pbt = add_figures((), label="Profit before tax", input_refs=("REVENUE",))
    lines.append(
        line(
            "PROFIT_BEFORE_TAX",
            AccountingFrameworkMaps.get_label(framework, "PROFIT_BEFORE_TAX"),
            pbt,
            subtotal=True,
            input_codes=tuple(pbt_codes),
        )
    )

    tax = figures.get("TAX_EXPENSE")
    pat = (
        add_figures(
            ((pbt, 1), (tax, -1)),
            label="Profit after tax = profit before tax - tax expense",
            input_refs=("PROFIT_BEFORE_TAX", "TAX_EXPENSE"),
        )
        if tax is not None
        else pbt
    )
    lines.extend(
        (
            line(
                "PROFIT_AFTER_TAX",
                AccountingFrameworkMaps.get_label(framework, "PROFIT_AFTER_TAX"),
                pat,
                subtotal=True,
                input_codes=("PROFIT_BEFORE_TAX", "TAX_EXPENSE") if tax else ("PROFIT_BEFORE_TAX",),
            ),
            line(
                "NET_PROFIT",
                AccountingFrameworkMaps.get_label(framework, "NET_PROFIT"),
                pat,
                subtotal=True,
                input_codes=("PROFIT_AFTER_TAX",),
            ),
        )
    )
    lines.sort(key=lambda item: _ORDER.get(item.code, 99))
    statement = Statement(
        statement_type=StatementType.PROFIT_AND_LOSS,
        framework=framework,
        period=period,
        currency=currency,
        scale=scale,
        lines=tuple(lines),
    )
    return statement, exceptions
