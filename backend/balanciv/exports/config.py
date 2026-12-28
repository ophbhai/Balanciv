"""Shared configuration models and context for extensible Balanciv exports."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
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
from balanciv.engine.money import Scale
from balanciv.engine.ratios import RatioResult

ExportTarget = Literal["excel", "powerbi", "both"]
ExportFramework = Literal["IND_AS", "IND_AS_SCH_III", "US_GAAP", "IFRS"]
StatementKey = Literal["pnl", "balance_sheet", "cash_flow"]
NumberFormatStyle = Literal["INDIAN", "INTERNATIONAL"]
DisplayScale = Literal["units", "thousands", "lakhs", "millions", "crores"]
DISPLAY_SCALE_DIVISORS: Mapping[DisplayScale, Decimal] = {
    "units": Decimal("1"),
    "thousands": Decimal("1000"),
    "lakhs": Decimal("100000"),
    "millions": Decimal("1000000"),
    "crores": Decimal("10000000"),
}
DISPLAY_SCALE_LABELS: Mapping[DisplayScale, str] = {
    "units": "Units",
    "thousands": "Thousands",
    "lakhs": "Lakhs",
    "millions": "Millions",
    "crores": "Crores",
}
PowerBITable = Literal[
    "fact_statements",
    "fact_pnl",
    "fact_balance_sheet",
    "fact_cash_flow",
    "fact_ratios",
    "fact_checks",
    "dim_accounts",
    "dim_periods",
    "dim_statement_lines",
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
    dupont_analysis: bool = False
    working_capital: bool = False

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
                self.dupont_analysis,
                self.working_capital,
            )
        )


class ExcelOptions(BaseModel):
    """Formatting and structural options for customized Excel workbooks."""

    model_config = ConfigDict(extra="forbid")

    include_cover_sheet: bool = True
    include_formulas: bool = True
    number_format: NumberFormatStyle = "INDIAN"
    freeze_panes: bool = True
    include_print_headers_footers: bool = True
    professional_sheet_names: bool = False
    include_yoy_variance: bool = False
    include_common_size: bool = False
    include_charts: bool = False
    wall_street_color_coding: bool = False
    display_scale: DisplayScale = "units"
    enable_row_grouping: bool = False
    enable_conditional_formatting: bool = False
    protect_formulas: bool = False


class PowerBIOptions(BaseModel):
    """Table and companion artifact options for Power BI star-schema packs."""

    model_config = ConfigDict(extra="forbid")

    tables: list[PowerBITable] = Field(default_factory=lambda: list(DEFAULT_POWERBI_TABLES))
    include_dax_guide: bool = True
    include_schema_json: bool = True
    include_star_schema_dims: bool = False
    include_dax_measures: bool = False
    include_power_query_script: bool = False
    include_relationships_manifest: bool = False
    include_semantic_model_tmdl: bool = False
    include_report: bool = False
    fy_start_month: int = Field(default=4, ge=1, le=12)

    @field_validator("fy_start_month", mode="before")
    @classmethod
    def reject_bool_fy_start_month(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("fy_start_month must be an integer between 1 and 12.")
        return value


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


class ExcelExportConfig(BaseModel):
    """Dedicated Excel-only export config used by the combined bundle endpoint."""

    model_config = ConfigDict(extra="forbid")

    framework: ExportFramework = "IND_AS"
    periods: list[str] = Field(min_length=1)
    include_pnl: bool = True
    include_balance_sheet: bool = True
    include_cash_flow: bool = True
    include_ratios: bool = True
    include_checks: bool = True
    include_audit_trail: bool = True
    include_executive_summary: bool = True
    use_live_formulas: bool = True
    number_format_style: Literal["indian", "international"] = "indian"
    include_print_headers_footers: bool = True
    freeze_panes: bool = True
    include_dupont_analysis: bool = False
    include_working_capital: bool = False
    include_yoy_variance: bool = True
    include_common_size: bool = False
    include_charts: bool = True
    wall_street_color_coding: bool = True
    display_scale: DisplayScale = "units"
    enable_row_grouping: bool = True
    enable_conditional_formatting: bool = True
    protect_formulas: bool = False
    selected_line_items: dict[StatementKey, list[str]] = Field(default_factory=dict)
    selected_ratios: list[str] = Field(default_factory=list)
    hide_zero_rows: bool = False

    def to_export_config(self) -> ExportConfig:
        """Convert to canonical ExportConfig with professional worksheet naming."""
        return ExportConfig(
            target="excel",
            framework=self.framework,
            periods=self.periods,
            include_sections=IncludeSections(
                pnl=self.include_pnl,
                balance_sheet=self.include_balance_sheet,
                cash_flow=self.include_cash_flow,
                ratios=self.include_ratios,
                sanity_checks=self.include_checks,
                exceptions=self.include_checks,
                ledger_mapping=self.include_audit_trail,
                audit_trail=self.include_audit_trail,
                dupont_analysis=self.include_dupont_analysis,
                working_capital=self.include_working_capital,
            ),
            selected_line_items=self.selected_line_items,
            selected_ratios=self.selected_ratios,
            hide_zero_rows=self.hide_zero_rows,
            excel_options=ExcelOptions(
                include_cover_sheet=self.include_executive_summary,
                include_formulas=self.use_live_formulas,
                number_format=(
                    "INDIAN" if self.number_format_style == "indian" else "INTERNATIONAL"
                ),
                freeze_panes=self.freeze_panes,
                include_print_headers_footers=self.include_print_headers_footers,
                professional_sheet_names=True,
                include_yoy_variance=self.include_yoy_variance,
                include_common_size=self.include_common_size,
                include_charts=self.include_charts,
                wall_street_color_coding=self.wall_street_color_coding,
                display_scale=self.display_scale,
                enable_row_grouping=self.enable_row_grouping,
                enable_conditional_formatting=self.enable_conditional_formatting,
                protect_formulas=self.protect_formulas,
            ),
        )


class PowerBiExportConfig(BaseModel):
    """Dedicated Power BI-only export config used by the combined bundle endpoint."""

    model_config = ConfigDict(extra="forbid")

    framework: ExportFramework = "IND_AS"
    periods: list[str] = Field(min_length=1)
    include_pnl: bool = True
    include_balance_sheet: bool = True
    include_cash_flow: bool = True
    include_ratios: bool = True
    include_checks: bool = True
    include_audit_trail: bool = True
    include_star_schema_dims: bool = True
    include_dax_measures: bool = True
    include_power_query_script: bool = True
    include_relationships_manifest: bool = True
    include_semantic_model_tmdl: bool = False
    include_report: bool = False
    fy_start_month: int = Field(default=4, ge=1, le=12)
    selected_line_items: dict[StatementKey, list[str]] = Field(default_factory=dict)
    selected_ratios: list[str] = Field(default_factory=list)
    hide_zero_rows: bool = False

    @field_validator("fy_start_month", mode="before")
    @classmethod
    def reject_bool_fy_start_month(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("fy_start_month must be an integer between 1 and 12.")
        return value

    def to_export_config(self) -> ExportConfig:
        """Convert to canonical ExportConfig emitting only selected Power BI assets."""
        tables: list[PowerBITable] = []
        if self.include_pnl:
            tables.append("fact_pnl")
        if self.include_balance_sheet:
            tables.append("fact_balance_sheet")
        if self.include_cash_flow:
            tables.append("fact_cash_flow")
        if self.include_ratios:
            tables.append("fact_ratios")
        if self.include_checks:
            tables.append("fact_checks")
        if self.include_audit_trail:
            tables.append("fact_audit_trail")
        if self.include_star_schema_dims:
            tables.extend(("dim_accounts", "dim_periods", "dim_statement_lines"))
        return ExportConfig(
            target="powerbi",
            framework=self.framework,
            periods=self.periods,
            include_sections=IncludeSections(
                pnl=self.include_pnl,
                balance_sheet=self.include_balance_sheet,
                cash_flow=self.include_cash_flow,
                ratios=self.include_ratios,
                sanity_checks=self.include_checks,
                exceptions=self.include_checks,
                ledger_mapping=self.include_audit_trail,
                audit_trail=self.include_audit_trail,
            ),
            selected_line_items=self.selected_line_items,
            selected_ratios=self.selected_ratios,
            hide_zero_rows=self.hide_zero_rows,
            powerbi_options=PowerBIOptions(
                tables=tables,
                include_dax_guide=False,
                include_schema_json=False,
                include_star_schema_dims=self.include_star_schema_dims,
                include_dax_measures=self.include_dax_measures,
                include_power_query_script=self.include_power_query_script,
                include_relationships_manifest=self.include_relationships_manifest,
                include_semantic_model_tmdl=self.include_semantic_model_tmdl,
                include_report=self.include_report,
                fy_start_month=self.fy_start_month,
            ),
        )


class ExportBundleRequest(BaseModel):
    """Combined Excel + Power BI bundle payload."""

    model_config = ConfigDict(extra="forbid")

    excel: ExcelExportConfig
    powerbi: PowerBiExportConfig
    framework: ExportFramework | None = None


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
    detected_scale: Scale = Scale.UNITS
    run_status: str = "COMPLETED"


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
