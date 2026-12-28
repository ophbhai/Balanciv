"""Comprehensive tests for Export Studio Pro — Sprint 1 (Wall Street / Big-4 Excel Engine)."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from balanciv.api import create_app

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "balanciv-excel-pro.sqlite3"))


def _create_project_and_run(client: TestClient) -> str:
    proj = client.post(
        "/api/projects",
        json={
            "name": "Excel Pro Project",
            "entity_name": "Apex Manufacturing Ltd.",
            "default_framework": "IND_AS_SCH_III",
        },
    )
    assert proj.status_code == 201, proj.text
    project_id = proj.json()["id"]
    csv_path = FIXTURES_DIR / "indian_sme_tb_valid.csv"
    with csv_path.open("rb") as fh:
        run = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": (csv_path.name, fh, "text/csv")},
        )
    assert run.status_code == 201, run.text
    return str(run.json()["run"]["id"])


def _excel_payload(
    *,
    periods: list[str] | None = None,
    sections: dict[str, bool] | None = None,
    excel_opts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    default_sections = {
        "pnl": True,
        "balance_sheet": True,
        "cash_flow": True,
        "ratios": True,
        "sanity_checks": True,
        "exceptions": True,
        "ledger_mapping": True,
        "audit_trail": True,
        "dupont_analysis": True,
        "working_capital": True,
    }
    if sections is not None:
        default_sections.update(sections)
    default_opts: dict[str, Any] = {
        "include_cover_sheet": True,
        "include_formulas": True,
        "number_format": "INDIAN",
        "freeze_panes": True,
        "include_print_headers_footers": True,
        "professional_sheet_names": True,
        "include_yoy_variance": True,
        "include_common_size": True,
        "include_charts": True,
        "wall_street_color_coding": True,
        "display_scale": "units",
        "enable_row_grouping": True,
        "enable_conditional_formatting": True,
        "protect_formulas": False,
    }
    if excel_opts is not None:
        default_opts.update(excel_opts)
    return {
        "target": "excel",
        "framework": "IND_AS",
        "periods": periods or ["FY2024-25", "FY2025-26"],
        "include_sections": default_sections,
        "excel_options": default_opts,
    }


def test_yoy_variance_common_size_grouping_cf_and_protection(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)
        resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(excel_opts={"protect_formulas": True}),
        )
        assert resp.status_code == 200, resp.text
        wb = load_workbook(BytesIO(resp.content), data_only=False)
        assert "Profit & Loss" in wb.sheetnames
        assert "Balance Sheet" in wb.sheetnames
        assert "DuPont Analysis" in wb.sheetnames
        assert "Working Capital & CCC" in wb.sheetnames

        pnl = wb["Profit & Loss"]
        headers = [pnl.cell(4, c).value for c in range(1, pnl.max_column + 1)]
        assert "YoY Change" in headers
        assert "YoY %" in headers
        assert "FY2024-25 % of Rev" in headers
        assert "FY2025-26 % of Rev" in headers
        yoy_pct_col = headers.index("YoY %") + 1
        cs_col = headers.index("FY2025-26 % of Rev") + 1
        yoy_formula = str(pnl.cell(5, yoy_pct_col).value)
        cs_formula = str(pnl.cell(5, cs_col).value)
        assert yoy_formula.startswith("=IF(COUNT(")
        assert "IFERROR(" in yoy_formula
        assert cs_formula.startswith("=IFERROR(")

        # Row grouping enabled on detail rows (non-subtotal).
        assert any(
            (pnl.row_dimensions[r].outlineLevel or 0) == 1
            for r in range(5, pnl.max_row + 1)
        )
        # Conditional formatting rules added on YoY % and Sanity Checks.
        assert len(pnl.conditional_formatting) >= 1
        checks_ws = wb["Sanity Checks"]
        assert len(checks_ws.conditional_formatting) >= 1

        # Sheet protection locks formula cells and allows non-formula cells.
        assert pnl.protection.sheet is True
        assert pnl.cell(5, yoy_pct_col).protection.locked is True
        assert pnl.cell(5, 1).protection.locked is False

        # Zero #REF! or #DIV/0! across all sheets.
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str):
                        assert "#REF!" not in val
                        assert "#DIV/0!" not in val
        wb.close()


def test_dupont_and_working_capital_cross_sheet_links_and_fallback(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)

        # (a) Statements enabled -> cross-sheet formulas + green font color (#15803D).
        linked = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(excel_opts={"include_charts": False}),
        )
        assert linked.status_code == 200, linked.text
        wb = load_workbook(BytesIO(linked.content), data_only=False)
        dupont = wb["DuPont Analysis"]
        net_profit_cell = dupont.cell(5, 5)
        assert isinstance(net_profit_cell.value, str)
        assert net_profit_cell.value.startswith("='Profit & Loss'!")
        assert net_profit_cell.font.color is not None
        assert str(net_profit_cell.font.color.rgb).endswith("15803D")

        wc = wb["Working Capital & CCC"]
        ar_cell = wc.cell(5, 5)
        assert isinstance(ar_cell.value, str)
        assert ar_cell.value.startswith("='Balance Sheet'!")
        assert ar_cell.font.color is not None
        assert str(ar_cell.font.color.rgb).endswith("15803D")
        assert str(wc.cell(14, 5).value).startswith("=IFERROR(")
        wb.close()

        # (b) Statements deselected -> exact numeric Decimal fallback (no #REF!, blue font).
        standalone = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(
                sections={
                    "pnl": False,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": False,
                    "dupont_analysis": True,
                    "working_capital": True,
                },
                excel_opts={"include_cover_sheet": False},
            ),
        )
        assert standalone.status_code == 200, standalone.text
        wb2 = load_workbook(BytesIO(standalone.content), data_only=False)
        assert wb2.sheetnames == ["DuPont Analysis", "Working Capital & CCC"]
        dp2 = wb2["DuPont Analysis"]
        assert isinstance(dp2.cell(5, 5).value, (int, float))
        assert dp2.cell(5, 5).font.color is not None
        assert str(dp2.cell(5, 5).font.color.rgb).endswith("1D4ED8")
        for ws in wb2.worksheets:
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str):
                        assert "#REF!" not in val
        wb2.close()


def test_display_scale_lakhs_and_charts_toggle(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)

        scaled_resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(
                excel_opts={
                    "display_scale": "lakhs",
                    "include_formulas": False,
                    "include_charts": True,
                }
            ),
        )
        assert scaled_resp.status_code == 200, scaled_resp.text
        wb = load_workbook(BytesIO(scaled_resp.content), data_only=False)
        cover = wb["Executive Summary"]
        assert isinstance(cover, Worksheet)
        assert "Lakhs" in str(cover.cell(2, 1).value)
        assert len(getattr(cover, "_charts", ())) == 2

        pnl = wb["Profit & Loss"]
        assert "Lakhs" in str(pnl.cell(2, 1).value)
        rev_row = next(
            r for r in range(5, pnl.max_row + 1) if pnl.cell(r, 1).value == "REVENUE"
        )
        # FY2024-25 Revenue in fixture is 11,500,000 -> 115.00 Lakhs.
        assert Decimal(str(pnl.cell(rev_row, 3).value)) == Decimal("115")

        # Ratios are unaffected by display_scale.
        ratios = wb["Financial Ratios"]
        gm_row = next(
            r for r in range(5, ratios.max_row + 1) if ratios.cell(r, 1).value == "GROSS_MARGIN"
        )
        gm_val = Decimal(str(ratios.cell(gm_row, 6).value))
        assert Decimal("0.4") < gm_val < Decimal("0.6")
        wb.close()

        no_charts_resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(excel_opts={"include_charts": False}),
        )
        assert no_charts_resp.status_code == 200, no_charts_resp.text
        wb_nc = load_workbook(BytesIO(no_charts_resp.content), data_only=False)
        cover_nc = wb_nc["Executive Summary"]
        assert isinstance(cover_nc, Worksheet)
        assert len(getattr(cover_nc, "_charts", ())) == 0
        wb_nc.close()


def test_bundle_preserves_excel_pro_config(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)
        resp = client.post(
            f"/api/runs/{run_id}/export/bundle",
            json={
                "excel": {
                    "framework": "IND_AS",
                    "periods": ["FY2024-25", "FY2025-26"],
                    "include_pnl": True,
                    "include_balance_sheet": True,
                    "include_cash_flow": False,
                    "include_ratios": True,
                    "include_checks": True,
                    "include_audit_trail": False,
                    "include_dupont_analysis": True,
                    "include_working_capital": True,
                    "include_executive_summary": True,
                    "use_live_formulas": True,
                    "number_format_style": "indian",
                    "include_print_headers_footers": True,
                    "freeze_panes": True,
                    "include_yoy_variance": True,
                    "include_common_size": True,
                    "include_charts": True,
                    "wall_street_color_coding": True,
                    "display_scale": "lakhs",
                    "enable_row_grouping": True,
                    "enable_conditional_formatting": True,
                    "protect_formulas": True,
                },
                "powerbi": {
                    "framework": "IND_AS",
                    "periods": ["FY2025-26"],
                    "include_pnl": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        with ZipFile(BytesIO(resp.content), "r") as zf:
            xlsx_name = next(name for name in zf.namelist() if name.endswith(".xlsx"))
            wb = load_workbook(BytesIO(zf.read(xlsx_name)), data_only=False)
            assert "DuPont Analysis" in wb.sheetnames
            assert "Working Capital & CCC" in wb.sheetnames
            exec_ws = wb["Executive Summary"]
            assert isinstance(exec_ws, Worksheet)
            assert len(getattr(exec_ws, "_charts", ())) == 2
            assert wb["Profit & Loss"].protection.sheet is True
            assert "Lakhs" in str(wb["Profit & Loss"].cell(2, 1).value)
            wb.close()


def test_excel_audit_fixes_bs_pat_pnl_order_ratios_cf_yoy_and_widths(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)

        resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(),
        )
        assert resp.status_code == 200, resp.text
        wb = load_workbook(BytesIO(resp.content), data_only=False)

        # 1. Balance Sheet PROFIT_AFTER_TAX links to Profit & Loss (NEVER Audit Trail).
        bs = wb["Balance Sheet"]
        bs_pat_row = next(
            r for r in range(5, bs.max_row + 1) if bs.cell(r, 1).value == "PROFIT_AFTER_TAX"
        )
        bs_pat_cell = bs.cell(bs_pat_row, 4)
        assert isinstance(bs_pat_cell.value, str)
        assert bs_pat_cell.value.startswith("='Profit & Loss'!")
        assert "Audit Trail" not in bs_pat_cell.value
        assert bs_pat_cell.font.color is not None
        assert str(bs_pat_cell.font.color.rgb).endswith("15803D")

        # 2. P&L canonical order, EBITDA memo row, no duplicate PAT+NET_PROFIT, live PBT formula.
        pnl = wb["Profit & Loss"]
        pnl_codes = [str(pnl.cell(r, 1).value) for r in range(5, pnl.max_row + 1)]
        assert pnl_codes.index("GROSS_PROFIT") < pnl_codes.index("EMPLOYEE_BENEFITS")
        assert pnl_codes.index("PROFIT_BEFORE_TAX") < pnl_codes.index("TAX_EXPENSE")
        assert "PROFIT_AFTER_TAX" not in pnl_codes
        assert "NET_PROFIT" in pnl_codes
        assert "EBITDA" in pnl_codes
        pbt_row = pnl_codes.index("PROFIT_BEFORE_TAX") + 5
        net_row = pnl_codes.index("NET_PROFIT") + 5
        assert str(pnl.cell(pbt_row, 4).value).startswith("=IF(COUNT(")
        assert str(pnl.cell(net_row, 4).value).startswith("=IF(COUNT(")

        # 3. Cash Flow strict order, OPENING_CASH above CLOSING_CASH, CASH_TIEOUT_CHECK, YoY guard.
        cf = wb["Cash Flow"]
        cf_codes = [str(cf.cell(r, 1).value) for r in range(5, cf.max_row + 1)]
        assert cf_codes.index("OPENING_CASH") < cf_codes.index("CLOSING_CASH")
        assert "CASH_TIEOUT_CHECK" in cf_codes
        cf_headers = [cf.cell(4, c).value for c in range(1, cf.max_column + 1)]
        yoy_diff_col = cf_headers.index("YoY Change") + 1
        yoy_pct_col = cf_headers.index("YoY %") + 1
        net_cf_row = cf_codes.index("NET_CHANGE_IN_CASH") + 5
        assert str(cf.cell(net_cf_row, 4).value).startswith("=IF(COUNT(")
        assert "SUM(" in str(cf.cell(net_cf_row, 4).value)
        assert "COUNT(" in str(cf.cell(5, yoy_diff_col).value)
        assert "<2" in str(cf.cell(5, yoy_diff_col).value)
        assert "COUNT(" in str(cf.cell(5, yoy_pct_col).value)
        assert "<2" in str(cf.cell(5, yoy_pct_col).value)
        assert cf.cell(5, 4).border.bottom.style != "double"
        assert cf.cell(net_cf_row, 4).border.bottom.style == "double"
        assert cf.cell(cf_codes.index("CLOSING_CASH") + 5, 4).border.bottom.style == "double"
        # Line-by-line indirect Cash Flow rows render above their SUM() section subtotals.
        assert "CF_NET_PROFIT" in cf_codes
        assert cf_codes.index("CF_NET_PROFIT") < cf_codes.index("CASH_FROM_OPERATIONS")
        cfo_row = cf_codes.index("CASH_FROM_OPERATIONS") + 5
        assert "SUM(" in str(cf.cell(cfo_row, 4).value)

        # 3b. Balance Sheet BS_CHECK row & zero auto_filter on structured statements.
        bs_codes = [str(bs.cell(r, 1).value) for r in range(5, bs.max_row + 1)]
        assert "BS_CHECK" in bs_codes
        assert pnl.auto_filter.ref is None
        assert bs.auto_filter.ref is None
        assert cf.auto_filter.ref is None
        assert wb["DuPont Analysis"].auto_filter.ref is None
        assert wb["Working Capital & CCC"].auto_filter.ref is None

        # 3c. YoY conditional formatting uses ISNUMBER FormulaRule (no "" > 0 bug).
        cf_rules = [rule for cf_item in pnl.conditional_formatting for rule in cf_item.rules]
        assert any(
            rule.type == "expression" and "ISNUMBER(" in str(rule.formula[0])
            for rule in cf_rules
        )

        # 3d. Sanity Checks includes Review Notes & Audit Exceptions section.
        checks_ws = wb["Sanity Checks"]
        assert any(
            checks_ws.cell(r, 1).value == "Review Notes & Audit Exceptions"
            for r in range(1, checks_ws.max_row + 1)
        )

        # 3e. Both Executive Summary charts have clean axis XML.
        cover_ws = wb["Executive Summary"]
        assert isinstance(cover_ws, Worksheet)
        charts = getattr(cover_ws, "_charts", ())
        assert len(charts) == 2
        for chart in charts:
            assert chart.x_axis.axPos == "b"
            assert chart.x_axis.delete is False

        # 3f. Audit exceptions count is an int, intermediate subtotals use thin bottom,
        # grand totals use double bottom, and ROA uses 3-arg COUNT guard.
        exc_count_row = next(
            r
            for r in range(5, cover_ws.max_row + 1)
            if cover_ws.cell(r, 1).value == "Audit exceptions count"
        )
        assert isinstance(cover_ws.cell(exc_count_row, 2).value, int)
        gp_row = pnl_codes.index("GROSS_PROFIT") + 5
        assert pnl.cell(gp_row, 4).border.bottom.style == "thin"
        assert pnl.cell(net_row, 4).border.bottom.style == "double"
        assert pnl.cell(pnl_codes.index("EBITDA") + 5, 4).border.bottom.style == "double"
        assert any(
            rng.min_col == 1 and rng.max_col == 5 and rng.min_row > 10
            for rng in checks_ws.merged_cells.ranges
        )
        ratios_check = wb["Financial Ratios"]
        roa_row = next(
            r for r in range(5, ratios_check.max_row + 1) if ratios_check.cell(r, 1).value == "ROA"
        )
        assert "<3" in str(ratios_check.cell(roa_row, 7).value)

        # 4. Financial Ratios use cross-sheet formulas when statements exist.
        ratios = wb["Financial Ratios"]
        gm_row = next(
            r for r in range(5, ratios.max_row + 1) if ratios.cell(r, 1).value == "GROSS_MARGIN"
        )
        assert str(ratios.cell(gm_row, 7).value).startswith("=IF(COUNT(")
        assert "'Profit & Loss'!" in str(ratios.cell(gm_row, 7).value)

        # 5. Executive Summary chart data links dynamically via formulas.
        cover = wb["Executive Summary"]
        chart_hdr_row = next(
            r for r in range(1, cover.max_row + 1) if cover.cell(r, 1).value == "Chart Data Series"
        )
        assert str(cover.cell(chart_hdr_row + 1, 2).value).startswith("='Profit & Loss'!")
        assert str(cover.cell(chart_hdr_row + 1, 5).value).startswith("='Financial Ratios'!")

        # 6. Auto-fit excludes merged banners -> Column A width <= 30 on Checks & Audit Trail.
        assert (wb["Sanity Checks"].column_dimensions["A"].width or 0) <= 30
        assert (wb["Audit Trail"].column_dimensions["A"].width or 0) <= 30

        # 7. Audit Trail stores Allocation % and Confidence as real numbers.
        audit = wb["Audit Trail"]
        assert isinstance(audit.cell(5, 5).value, (int, float))
        assert audit.cell(5, 5).number_format == "0.0%"
        assert isinstance(audit.cell(5, 14).value, (int, float))
        assert audit.cell(5, 14).number_format == "0.00"

        # 8. Zero #REF!, #N/A, #DIV/0!, #VALUE!, or NA() errors anywhere in the workbook.
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str):
                        assert "#REF!" not in val
                        assert "#N/A" not in val
                        assert "#DIV/0!" not in val
                        assert "#VALUE!" not in val
        wb.close()

        # Fallback: when P&L is omitted, Balance Sheet PROFIT_AFTER_TAX is a numeric value.
        bs_only_resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(
                sections={
                    "pnl": False,
                    "balance_sheet": True,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": False,
                    "dupont_analysis": False,
                    "working_capital": False,
                },
                excel_opts={"include_cover_sheet": False},
            ),
        )
        assert bs_only_resp.status_code == 200, bs_only_resp.text
        wb_bs = load_workbook(BytesIO(bs_only_resp.content), data_only=False)
        bs2 = wb_bs["Balance Sheet"]
        bs2_pat_row = next(
            r for r in range(5, bs2.max_row + 1) if bs2.cell(r, 1).value == "PROFIT_AFTER_TAX"
        )
        assert isinstance(bs2.cell(bs2_pat_row, 4).value, (int, float))
        wb_bs.close()


def test_ooxml_cached_values_data_only_and_cover_polish(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)
        resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json=_excel_payload(),
        )
        assert resp.status_code == 200, resp.text

        # Live formulas remain intact (data_only=False).
        wb_live = load_workbook(BytesIO(resp.content), data_only=False)
        cover_live = wb_live["Executive Summary"]
        assert isinstance(cover_live, Worksheet)
        assert cover_live.freeze_panes is None
        charts: list[object] = list(getattr(cover_live, "_charts", ()))
        assert len(charts) == 2
        assert getattr(getattr(charts[0], "y_axis", None), "title", None) is None
        wb_live.close()

        # Verify chart XML includes cached values for immediate rendering in Protected View.
        with ZipFile(BytesIO(resp.content), "r") as zf:
            chart_xmls = [
                zf.read(name).decode("utf-8")
                for name in zf.namelist()
                if name.startswith("xl/charts/chart") and name.endswith(".xml")
            ]
            assert len(chart_xmls) == 2
            assert all("<numCache>" in xml or "<c:numCache>" in xml for xml in chart_xmls)

        # Cached <v> values populate every formula sheet (data_only=True).
        wb_val = load_workbook(BytesIO(resp.content), data_only=True)
        assert wb_val["Executive Summary"].freeze_panes is None

        pnl = wb_val["Profit & Loss"]
        rev_row = next(r for r in range(5, pnl.max_row + 1) if pnl.cell(r, 1).value == "REVENUE")
        assert Decimal(str(pnl.cell(rev_row, 3).value)) == Decimal("11500000")
        assert Decimal(str(pnl.cell(rev_row, 4).value)) == Decimal("13500000")

        bs = wb_val["Balance Sheet"]
        bs_pat_row = next(
            r for r in range(5, bs.max_row + 1) if bs.cell(r, 1).value == "PROFIT_AFTER_TAX"
        )
        assert bs.cell(bs_pat_row, 4).value is not None
        assert Decimal(str(bs.cell(bs_pat_row, 4).value)) > Decimal("0")

        cf = wb_val["Cash Flow"]
        cf_headers = [cf.cell(4, c).value for c in range(1, cf.max_column + 1)]
        yoy_diff_col = cf_headers.index("YoY Change") + 1
        yoy_pct_col = cf_headers.index("YoY %") + 1
        open_row = next(
            r for r in range(5, cf.max_row + 1) if cf.cell(r, 1).value == "OPENING_CASH"
        )
        # Opening-period Cash Flow YoY has no prior period -> must remain blank (None/""), NOT 0.
        assert cf.cell(open_row, yoy_diff_col).value in (None, "")
        assert cf.cell(open_row, yoy_pct_col).value in (None, "")

        ratios = wb_val["Financial Ratios"]
        gm_row = next(
            r for r in range(5, ratios.max_row + 1) if ratios.cell(r, 1).value == "GROSS_MARGIN"
        )
        assert ratios.cell(gm_row, 7).value is not None
        assert Decimal("0.4") < Decimal(str(ratios.cell(gm_row, 7).value)) < Decimal("0.6")

        dupont = wb_val["DuPont Analysis"]
        roe_row = next(
            r for r in range(5, dupont.max_row + 1) if dupont.cell(r, 1).value == "DUPONT_ROE"
        )
        assert dupont.cell(roe_row, 5).value is not None
        assert Decimal(str(dupont.cell(roe_row, 5).value)) > Decimal("0")

        wc = wb_val["Working Capital & CCC"]
        ccc_row = next(r for r in range(5, wc.max_row + 1) if wc.cell(r, 1).value == "CCC")
        assert wc.cell(ccc_row, 5).value is not None

        cover_val = wb_val["Executive Summary"]
        chart_hdr = next(
            r
            for r in range(1, cover_val.max_row + 1)
            if cover_val.cell(r, 1).value == "Chart Data Series"
        )
        assert Decimal(str(cover_val.cell(chart_hdr + 1, 2).value)) == Decimal("11500000")
        assert cover_val.cell(chart_hdr + 1, 5).value is not None

        kpi_rev_row = next(
            r for r in range(1, cover_val.max_row + 1) if cover_val.cell(r, 1).value == "Revenue"
        )
        assert Decimal(str(cover_val.cell(kpi_rev_row, 2).value)) == Decimal("13500000")

        audit = wb_val["Audit Trail"]
        assert audit.cell(5, 9).value is not None
        total_row = next(
            r for r in range(5, audit.max_row + 1) if audit.cell(r, 1).value == "Total"
        )
        assert audit.cell(total_row, 7).value is not None
        assert Decimal(str(audit.cell(total_row, 7).value)) > Decimal("0")
        assert audit.cell(total_row, 8).value is not None
        assert Decimal(str(audit.cell(total_row, 8).value)) == Decimal(
            str(audit.cell(total_row, 7).value)
        )
        wb_val.close()
