"""Unit tests for Power BI Studio Pro TMDL/DAX semantic model generators."""

from __future__ import annotations

from pathlib import Path

import pytest

from balanciv.exports.powerbi_pro import (
    APPLY_SCRIPT_RELPATH,
    TABLES_SUBDIR,
    build_powerbi_pro_bundle,
    resolve_calendar_bounds,
    write_apply_in_tmdl_view_script,
    write_dim_calendar_tmdl,
    write_dim_statement_layout_tmdl,
    write_measures_tmdl,
)


def test_build_powerbi_pro_bundle_structure_and_manifest(tmp_path: Path) -> None:
    manifest = build_powerbi_pro_bundle(tmp_path)

    expected_dir = tmp_path / TABLES_SUBDIR
    assert set(manifest.keys()) == {
        "dim_calendar",
        "dim_statement_layout",
        "measures",
    }
    assert manifest["dim_calendar"] == expected_dir / "dim_calendar.tmdl"
    assert manifest["dim_statement_layout"] == expected_dir / "dim_statement_layout.tmdl"
    assert manifest["measures"] == expected_dir / "_measures.tmdl"
    for path in manifest.values():
        assert path.is_file()
        assert path.stat().st_size > 0


def test_dim_calendar_indian_fy_columns_and_sorting(tmp_path: Path) -> None:
    path = write_dim_calendar_tmdl(tmp_path)
    content = path.read_text(encoding="utf-8")

    for col in (
        "column date",
        "column fy_start_year",
        "column fy_label",
        "column fy_month_num",
        "column fy_quarter",
        "column fy_quarter_num",
    ):
        assert col in content

    assert "sortByColumn: fy_start_year" in content
    assert "sortByColumn: fy_quarter_num" in content
    assert "sortByColumn: month_num" in content
    assert "column calendar_year" in content
    assert "column month_name" in content
    assert "column fy_year_month" in content
    assert "MONTH([Date]) >= 4" in content
    assert "DATE(2031, 3, 31)" in content
    assert 'RIGHT(FORMAT(FYStartYear + 1, "0000"), 2)' in content


def test_dim_calendar_dynamic_bounds_from_periods(tmp_path: Path) -> None:
    start_year, end_year = resolve_calendar_bounds(["FY2024-25", "FY2025-26"])
    assert (start_year, end_year) == (2023, 2027)
    path = write_dim_calendar_tmdl(
        tmp_path,
        fy_start_month=4,
        start_year=start_year,
        end_year=end_year,
    )
    content = path.read_text(encoding="utf-8")
    assert "DATE(2023, 4, 1)" in content
    assert "DATE(2028, 3, 31)" in content


def test_dim_calendar_calendar_year_variant(tmp_path: Path) -> None:
    path = write_dim_calendar_tmdl(tmp_path, fy_start_month=1)
    content = path.read_text(encoding="utf-8")

    assert "MONTH([Date]) >= 1" in content
    assert "DATE(2030, 12, 31)" in content
    assert 'FORMAT(FYStartYear, "0000")' in content
    assert 'RIGHT(FORMAT(FYStartYear + 1, "0000"), 2)' not in content


@pytest.mark.parametrize("bad_month", [0, -1, 13, 99, True, False])
def test_invalid_fy_start_month_raises_value_error(
    tmp_path: Path, bad_month: int
) -> None:
    with pytest.raises(ValueError, match="fy_start_month"):
        write_dim_calendar_tmdl(tmp_path, fy_start_month=bad_month)

    with pytest.raises(ValueError, match="fy_start_month"):
        build_powerbi_pro_bundle(tmp_path, fy_start_month=bad_month)


def test_dim_statement_layout_hierarchy_and_columns(tmp_path: Path) -> None:
    path = write_dim_statement_layout_tmdl(tmp_path)
    content = path.read_text(encoding="utf-8")

    for col in (
        "column line_key",
        "column display_label",
        "column statement_type",
        "column section",
        "column display_order",
        "column sign_multiplier",
        "column is_subtotal",
    ):
        assert col in content

    assert "sortByColumn: display_order" in content
    # line_key must NOT declare both isKey and sortByColumn in Power BI Desktop.
    line_key_block = content.split("column line_key", maxsplit=1)[1].split(
        "column display_label", maxsplit=1
    )[0]
    assert "isKey" not in line_key_block
    assert "sortByColumn: display_order" in line_key_block
    display_label_block = content.split("column display_label", maxsplit=1)[1].split(
        "column statement_type", maxsplit=1
    )[0]
    assert "sortByColumn: display_order" in display_label_block
    expected_profit_row = (
        '"CURRENT_PERIOD_PROFIT", "Current Period Profit (from P&L)", "BALANCE_SHEET", "Equity"'
    )
    assert expected_profit_row in content
    assert '"Cash Flow from Operating Activities"' in content
    assert '"is_subtotal", BOOLEAN' in content
    for stmt in ("PROFIT_AND_LOSS", "BALANCE_SHEET", "CASH_FLOW"):
        assert f'"{stmt}"' in content
    assert '"REVENUE"' in content
    assert '"TOTAL_ASSETS"' in content
    assert '"CASH_FROM_OPERATIONS"' in content


def test_measures_tmdl_contains_all_core_measures_with_divide_guards(tmp_path: Path) -> None:
    path = write_measures_tmdl(tmp_path, currency="INR")
    content = path.read_text(encoding="utf-8")

    for measure_name in (
        "measure 'Latest Period' =",
        "measure 'Statement Amount' =",
        "measure 'Formatted Ratio Value' =",
        "measure Revenue =",
        "measure COGS =",
        "measure 'Gross Profit' =",
        "measure 'Gross Margin %' =",
        "measure EBITDA =",
        "measure 'EBITDA Margin %' =",
        "measure 'Net Income' =",
        "measure 'Net Margin %' =",
        "measure 'YoY Revenue Growth %' =",
        "measure 'Total Assets' =",
        "measure 'Current Assets' =",
        "measure 'Current Liabilities' =",
        "measure 'Net Working Capital' =",
        "measure 'Current Ratio' =",
        "measure 'Debt to Equity' =",
        "measure 'Net Debt' =",
        "measure 'Net Debt to EBITDA' =",
        "measure ROE =",
        "measure ROA =",
        "measure 'Operating Cash Flow' =",
        "measure 'Free Cash Flow' =",
        "measure 'DSO (Days)' =",
        "measure 'DIO (Days)' =",
        "measure 'DPO (Days)' =",
        "measure 'Cash Conversion Cycle (Days)' =",
    ):
        assert measure_name in content

    assert content.count("DIVIDE(") >= 12
    assert "₹#,##0.00" in content
    assert "fact_statements" not in content
    assert "MAX(fact_ratios[value])" not in content
    assert "SELECTEDVALUE(dim_periods[period_order])" not in content
    assert "ISINSCOPE(dim_statement_layout[display_label])" in content
    assert "formatStringDefinition =" in content
    assert "SUM(fact_pnl[amount])" in content
    assert 'fact_pnl[canonical_code] = "REVENUE"' in content
    assert 'fact_pnl[canonical_code] = "COST_OF_GOODS_SOLD"' in content
    assert 'fact_pnl[canonical_code] = "NET_PROFIT"' in content
    assert "SUM(fact_balance_sheet[amount])" in content
    assert 'fact_balance_sheet[canonical_code] = "CURRENT_ASSETS"' in content
    assert 'fact_balance_sheet[canonical_code] = "CURRENT_LIABILITIES"' in content
    assert 'fact_balance_sheet[canonical_code] = "BORROWINGS"' in content
    assert 'fact_balance_sheet[canonical_code] = "EQUITY_TOTAL"' in content
    assert "MAX(dim_periods[period_order])" in content
    assert "dim_periods[period_order] = LatestPeriodOrder" in content
    assert "dim_periods[period_order] = CurrentOrder - 1" in content
    assert "DIVIDE([Gross Profit], [Revenue])" in content
    assert "DIVIDE(CurrentRev - PriorRev, ABS(PriorRev))" in content
    assert "DIVIDE(CurrentAssetsVal, CurrentLiabilitiesVal)" in content
    assert "IF(TotalEquity <= 0, BLANK(), DIVIDE(TotalDebt, TotalEquity))" in content
    assert "IF(AvgEquity <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgEquity))" in content
    assert "IF(AvgAssets <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgAssets))" in content
    assert "VAR LatestNetIncome =" in content
    assert "CALCULATE([Net Income], dim_periods[period_order] = LatestPeriodOrder)" in content
    anchor_block = content.split("column MeasureAnchor", maxsplit=1)[1]
    assert "isHidden" in anchor_block


def test_apply_in_tmdl_view_script_contains_create_or_replace(tmp_path: Path) -> None:
    path = write_apply_in_tmdl_view_script(tmp_path, fy_start_month=4)
    assert path == tmp_path / APPLY_SCRIPT_RELPATH
    content = path.read_text(encoding="utf-8")
    assert content.startswith("createOrReplace")
    assert "table dim_calendar" in content
    assert "table dim_statement_layout" in content
    assert "table _measures" in content
    assert "DATE(2031, 3, 31)" in content
