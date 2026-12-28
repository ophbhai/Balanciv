"""Characterization (golden) tests for all 4 existing Balanciv exporters."""

from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from balanciv.engine.export import export_xlsx
from balanciv.engine.ingest import ingest_file
from balanciv.engine.model import AccountingFramework, CheckResult, Statement
from balanciv.engine.ratios import RatioResult, compute_ratios
from balanciv.engine.statements import build_statements
from balanciv.exports import (
    ExcelOptions,
    ExportConfig,
    ExportContext,
    PowerBIOptions,
    build_custom_excel_bytes,
    build_powerbi_zip_bytes,
)
from balanciv.exports.powerbi_pro import build_powerbi_pro_bundle

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "indian_sme_tb_valid.csv"


def _build_fixture_context() -> tuple[ExportContext, list[str]]:
    rows, exc = ingest_file(_FIXTURE)
    periods = sorted({r.period for r in rows})
    statements: list[Statement] = []
    checks: list[CheckResult] = []
    all_exc = list(exc)
    ratios: list[RatioResult] = []
    prior_bs = None
    for period in periods:
        pnl, bs, cf, chks, p_exc = build_statements(
            rows, framework=AccountingFramework.IND_AS_SCH_III, period=period
        )
        statements.extend((pnl, bs, cf))
        checks.extend(chks)
        all_exc.extend(p_exc)
        ratios.extend(compute_ratios(pnl, bs, cf, prior_bs))
        prior_bs = bs
    ctx = ExportContext(
        project_name="Golden SME",
        entity_name="Golden SME Pvt Ltd",
        source_filename=_FIXTURE.name,
        framework=AccountingFramework.IND_AS_SCH_III,
        ledger_rows=tuple(rows),
        statements=tuple(statements),
        checks=tuple(checks),
        ratios=tuple(ratios),
        audit_exceptions=tuple(all_exc),
        mappings=(),
    )
    return ctx, periods


def test_characterization_excel_custom_and_legacy_xlsx(tmp_path: Path) -> None:
    ctx, periods = _build_fixture_context()

    # 1. excel_custom.py deterministic sheet & key-row signature.
    custom_cfg = ExportConfig(
        target="excel",
        periods=periods,
        excel_options=ExcelOptions(professional_sheet_names=True, include_formulas=True),
    )
    custom_bytes = build_custom_excel_bytes(ctx, custom_cfg)
    wb_custom = load_workbook(BytesIO(custom_bytes), data_only=True)
    assert wb_custom.sheetnames == [
        "Executive Summary",
        "Profit & Loss",
        "Balance Sheet",
        "Cash Flow",
        "Financial Ratios",
        "Sanity Checks",
        "Audit Trail",
    ]
    pnl_ws = wb_custom["Profit & Loss"]
    pnl_codes = [pnl_ws.cell(r, 1).value for r in range(5, pnl_ws.max_row + 1)]
    assert "REVENUE" in pnl_codes and "NET_PROFIT" in pnl_codes

    # 2. legacy xlsx_export.py deterministic sheet signature.
    legacy_path = tmp_path / "legacy.xlsx"
    export_xlsx(
        legacy_path,
        ledger_rows=ctx.ledger_rows,
        statements=ctx.statements,
        ratios=ctx.ratios,
        checks=ctx.checks,
    )
    wb_legacy = load_workbook(legacy_path, data_only=False)
    assert wb_legacy.sheetnames == [
        "Summary & Checks",
        "P&L",
        "Balance Sheet",
        "Cash Flow",
        "Ratios",
        "Trial Balance & Audit Trail",
    ]


def test_characterization_powerbi_pro_and_powerbi_pack(tmp_path: Path) -> None:
    ctx, periods = _build_fixture_context()

    # 3. powerbi_pro.py deterministic TMDL manifest.
    manifest = build_powerbi_pro_bundle(tmp_path / "pro", fy_start_month=4, currency="INR")
    assert sorted(manifest.keys()) == ["dim_calendar", "dim_statement_layout", "measures"]
    measures_text = manifest["measures"].read_text(encoding="utf-8")
    assert "measure Revenue =" in measures_text
    assert "measure 'Gross Margin %' =" in measures_text
    assert "measure 'Free Cash Flow' =" in measures_text

    # 4. powerbi_pack.py deterministic ZIP member set & manifest structure.
    pbi_cfg = ExportConfig(
        target="powerbi",
        periods=periods,
        powerbi_options=PowerBIOptions(
            include_dax_guide=True,
            include_schema_json=True,
            include_relationships_manifest=True,
            include_semantic_model_tmdl=True,
        ),
    )
    pbi_bytes = build_powerbi_zip_bytes(ctx, pbi_cfg)
    with zipfile.ZipFile(BytesIO(pbi_bytes), mode="r") as zf:
        names = set(zf.namelist())
        for required in (
            "schema_manifest.json",
            "relationships.json",
            "README_POWERBI.txt",
            "dax_measures_guide.txt",
            "semantic_model/definition/tables/_measures.tmdl",
            "semantic_model/definition/tables/dim_calendar.tmdl",
            "semantic_model/definition/tables/dim_statement_layout.tmdl",
        ):
            assert required in names, f"Missing {required}"
        schema_json = json.loads(zf.read("schema_manifest.json").decode("utf-8"))
        assert schema_json["source_scale"] == "UNITS"
        assert schema_json["periods"] == periods
