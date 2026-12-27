"""Shared configuration models and context for extensible Balanciv exports."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from balanciv.engine.model import (
    AccountingFramework,
    AuditException,
    CheckResult,
    LedgerRow,
    Statement,
    StatementType,
)
from balanciv.engine.ratios import RatioResult

ExportTarget = Literal["excel", "powerbi"]
ExportFramework = Literal["IND_AS", "IND_AS_SCH_III", "US_GAAP", "IFRS"]
StatementKey = Literal["pnl", "balance_sheet", "cash_flow"]
NumberFormatStyle = Literal["INDIAN", "INTERNATIONAL"]
PowerBITable = Literal[
    "fact_statements",
    "fact_ratios",
    "dim_accounts",
    "dim_periods",
    "fact_audit_trail",
]

STATEMENT_KEY_TO_TYPE: Mapping[StatementKey, StatementType] = {
    "pnl": StatementType.PROFIT_AND_LOSS,
    "balance_sheet": StatementType.BALANCE_SHEET,
    "cash_flow": StatementType.CASH_FLOW,
}
STATEMENT_TYPE_TO_KEY: Mapping[StatementType, StatementKey] = {
    statement_type: key for key, statement_type in STATEMENT_KEY_TO_TYPE.items()
}
DEFAULT_POWERBI_TABLES: tuple[PowerBITable, ...] = (
    "fact_statements",
    "fact_ratios",
    "dim_accounts",
    "dim_periods",
    "fact_audit_trail",
)


class IncludeSections(BaseModel):
    """Feature flags controlling which sections are included in an export."""

    model_config = ConfigDict(extra="forbid")

    pnl: bool = True
    balance_sheet: bool = True
    cash_flow: bool = True
    ratios: bool = True
    sanity_checks: bool = True
    exceptions: bool = True
    ledger_mapping: bool = True
    audit_trail: bool = True

    def statement_enabled(self, key: StatementKey) -> bool:
        """Return whether a statement key is enabled."""
        if key == "pnl":
            return self.pnl
        if key == "balance_sheet":
            return self.balance_sheet
        return self.cash_flow

    def any_enabled(self) -> bool:
        """Return True if at least one content section is enabled."""
        return any(
            (
                self.pnl,
                self.balance_sheet,
                self.cash_flow,
                self.ratios,
                self.sanity_checks,
                self.exceptions,
                self.ledger_mapping,
                self.audit_trail,
            )
        )


class ExcelOptions(BaseModel):
    """Formatting and structural options for customized Excel workbooks."""

    model_config = ConfigDict(extra="forbid")

    include_cover_sheet: bool = True
    include_formulas: bool = True
    number_format: NumberFormatStyle = "INDIAN"
    freeze_panes: bool = True


class PowerBIOptions(BaseModel):
    """Table and companion artifact options for Power BI star-schema packs."""

    model_config = ConfigDict(extra="forbid")

    tables: list[PowerBITable] = Field(default_factory=lambda: list(DEFAULT_POWERBI_TABLES))
    include_dax_guide: bool = True
    include_schema_json: bool = True


class ExportConfig(BaseModel):
    """Shared export specification designed to extend to future targets (PDF, Tableau)."""

    model_config = ConfigDict(extra="forbid")

    target: ExportTarget = "excel"
    framework: ExportFramework = "IND_AS"
    periods: list[str] = Field(min_length=1)
    include_sections: IncludeSections = Field(default_factory=IncludeSections)
    selected_line_items: dict[StatementKey, list[str]] = Field(default_factory=dict)
    selected_ratios: list[str] = Field(default_factory=list)
    hide_zero_rows: bool = False
    excel_options: ExcelOptions = Field(default_factory=ExcelOptions)
    powerbi_options: PowerBIOptions = Field(default_factory=PowerBIOptions)

    @field_validator("periods")
    @classmethod
    def clean_periods(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(item.strip() for item in value if item.strip()))
        if not cleaned:
            raise ValueError("At least one valid reporting period must be selected.")
        return cleaned

    @field_validator("selected_ratios")
    @classmethod
    def clean_ratios(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @field_validator("selected_line_items")
    @classmethod
    def clean_line_items(
        cls, value: dict[StatementKey, list[str]]
    ) -> dict[StatementKey, list[str]]:
        return {
            key: list(dict.fromkeys(code.strip() for code in codes if code.strip()))
            for key, codes in value.items()
        }

    def resolved_framework(self) -> AccountingFramework:
        """Map export framework alias to the canonical engine enum."""
        if self.framework in {"IND_AS", "IND_AS_SCH_III"}:
            return AccountingFramework.IND_AS_SCH_III
        if self.framework == "US_GAAP":
            return AccountingFramework.US_GAAP
        return AccountingFramework.IFRS


@dataclass(frozen=True, slots=True)
class ExportContext:
    """Engine-computed outputs and project metadata passed to an exporter."""

    project_name: str
    entity_name: str
    source_filename: str
    framework: AccountingFramework
    ledger_rows: tuple[LedgerRow, ...]
    statements: tuple[Statement, ...]
    checks: tuple[CheckResult, ...]
    ratios: tuple[RatioResult, ...]
    audit_exceptions: tuple[AuditException, ...]
    mappings: tuple[dict[str, Any], ...]


def validate_periods(context: ExportContext, config: ExportConfig) -> tuple[str, ...]:
    """Validate requested periods against the run and preserve chronological order."""
    available = sorted({statement.period for statement in context.statements})
    if not available:
        raise ValueError("This run does not contain any statement periods to export.")
    unknown = sorted(set(config.periods) - set(available))
    if unknown:
        joined = ", ".join(unknown)
        raise ValueError(f"Unknown reporting period(s): {joined}.")
    selected = tuple(period for period in available if period in set(config.periods))
    if not selected:
        raise ValueError("At least one valid reporting period must be selected.")
    return selected
