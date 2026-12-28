"""P0.2 regression & zero-orphan proof tests for Canonical Mapping Catalog v2.0."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from balanciv.api.app import create_app
from balanciv.catalog_v2 import (
    ALL_CODES_V2,
    DERIVED_CODES_V2,
    SELECTABLE_CODES_V2,
    v2_normal_balance,
    v2_rollup_bucket,
    v2_statement_of,
)
from balanciv.engine.mapping import ALL_SELECTABLE_CANONICAL_CODES, MappingAllocation
from balanciv.engine.model import (
    AccountingFramework,
    Currency,
    LedgerRow,
    SourceRef,
    figure_from_input,
)
from balanciv.engine.money import Money, Scale
from balanciv.engine.ratios import compute_ratios
from balanciv.engine.statements import build_balance_sheet, build_cash_flow, build_pnl
from balanciv.exports.powerbi_pro import STATEMENT_LAYOUT_BY_KEY


def _make_row(
    code: str, name: str, debit: str, credit: str, period: str = "FY2025-26"
) -> LedgerRow:
    ref = SourceRef(file_name="p02_test.csv", row=1)
    return LedgerRow(
        account_code=code,
        account_name=name,
        period=period,
        debit=figure_from_input(Money(Decimal(debit), Currency.INR, Scale.UNITS), ref),
        credit=figure_from_input(Money(Decimal(credit), Currency.INR, Scale.UNITS), ref),
        source_ref=ref,
    )


def test_p02_zero_orphan_selectable_codes_and_full_layout_coverage() -> None:
    assert len(SELECTABLE_CODES_V2) == 232
    assert len(DERIVED_CODES_V2) == 20
    assert len(ALL_CODES_V2) == 252

    # Every single selectable code is accepted by mapping engine & classified into a valid bucket.
    assert SELECTABLE_CODES_V2 <= ALL_SELECTABLE_CANONICAL_CODES
    assert not (DERIVED_CODES_V2 & ALL_SELECTABLE_CANONICAL_CODES)
    for code in sorted(SELECTABLE_CODES_V2):
        assert v2_statement_of(code) in {"BS", "PL", "CF"}, f"Missing statement for {code}"
        assert v2_normal_balance(code) in {"debit", "credit"}, f"Missing balance for {code}"
        bucket = v2_rollup_bucket(code)
        assert bucket is not None and bucket != "derived", f"Orphan bucket for {code}: {bucket}"

    # Power BI layout table covers ALL 232 selectable + ALL 20 derived codes.
    missing_from_pbi = ALL_CODES_V2 - set(STATEMENT_LAYOUT_BY_KEY.keys())
    assert missing_from_pbi == set(), f"Missing from STATEMENT_LAYOUT_BY_KEY: {missing_from_pbi}"


def test_p02_all_232_selectable_codes_appear_in_statements_and_20_derived_computed() -> None:
    # Build synthetic rows mapping every single one of the 232 selectable codes.
    rows: list[LedgerRow] = []
    allocs: dict[str, tuple[MappingAllocation, ...]] = {}
    for idx, code in enumerate(sorted(SELECTABLE_CODES_V2), start=1):
        acct_name = f"Acct_{code}"
        nb = v2_normal_balance(code)
        dr, cr = ("100.00", "0") if nb == "debit" else ("0", "100.00")
        rows.append(_make_row(f"C{idx:03d}", acct_name, dr, cr, "FY2025-26"))
        # Add prior period for cash flow opening balances on BS lines.
        if v2_statement_of(code) == "BS":
            rows.append(_make_row(f"C{idx:03d}", acct_name, dr, cr, "FY2024-25"))
        allocs[acct_name] = (MappingAllocation(canonical_code=code, percentage=Decimal("100")),)

    pnl, _ = build_pnl(
        rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        allocations=allocs,
    )
    bs, _ = build_balance_sheet(
        rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        current_period_pat=pnl["PROFIT_AFTER_TAX"],
        allocations=allocs,
    )
    cf, _ = build_cash_flow(
        rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        current_period_pat=pnl["PROFIT_AFTER_TAX"],
        allocations=allocs,
    )

    emitted_codes = {ln.code for stmt in (pnl, bs, cf) for ln in stmt.lines}
    orphans = SELECTABLE_CODES_V2 - emitted_codes
    assert orphans == set(), f"Orphan selectable codes dropped from statements: {sorted(orphans)}"

    missing_derived = DERIVED_CODES_V2 - emitted_codes
    assert missing_derived == set(), f"Missing derived lines: {sorted(missing_derived)}"

    # Ratios compute cleanly on v2.0 statements without crashing.
    ratios = compute_ratios(pnl, bs, cf)
    assert len(ratios) >= 1


def test_p02_api_maps_v2_codes_blocks_derived_and_exports_excel_and_powerbi(
    tmp_path: Path,
) -> None:
    app = create_app(tmp_path / "p02_api.db")
    csv_bytes = (
        b"account_code,account_name,period,debit,credit\n"
        b"A-001,Lease Right Of Use Asset,FY2025-26,500.00,0\n"
        b"A-002,Cash Operating Account,FY2025-26,300.00,0\n"
        b"A-003,Customer Trade Dues,FY2025-26,200.00,0\n"
        b"L-001,Vendor MSME Creditors,FY2025-26,0,120.00\n"
        b"L-002,Long Term Gratuity Provision,FY2025-26,0,80.00\n"
        b"E-001,Issued Ordinary Shares,FY2025-26,0,600.00\n"
        b"E-002,Opening Reserves,FY2025-26,0,100.00\n"
        b"R-001,Mobile Data Revenue,FY2025-26,0,400.00\n"
        b"X-001,Spectrum Amortisation Cost,FY2025-26,150.00,0\n"
        b"X-002,Material Cost Direct,FY2025-26,150.00,0\n"
    )

    with TestClient(app) as client:
        project_id = client.post(
            "/api/projects",
            json={
                "name": "P0.2 Telecom v2.0",
                "entity_name": "Bharti Telecom Demo",
                "default_framework": "IND_AS_SCH_III",
            },
        ).json()["id"]

        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("telecom_v2.csv", csv_bytes, "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        run_id = upload.json()["run"]["id"]

        # C1: blank code blocked on PATCH /mappings with HTTP 422 ERR-012.
        c1 = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={
                "allocations": {
                    "Vendor MSME Creditors": [{"canonical_key": "  ", "percentage": "100"}]
                }
            },
        )
        assert c1.status_code == 422
        assert c1.json()["error"]["code"] == "ERR-012"
        assert c1.json()["error"]["control_id"] == "C1"

        # C2: ALL 20 derived lines blocked on PATCH /mappings AND POST /mappings/confirm.
        for derived_code in sorted(DERIVED_CODES_V2):
            r_patch = client.patch(
                f"/api/runs/{run_id}/mappings",
                json={"overrides": {"Vendor MSME Creditors": derived_code}},
            )
            assert r_patch.status_code == 422, f"{derived_code} not blocked on PATCH"
            assert r_patch.json()["error"]["control_id"] == "C2"

            r_conf = client.post(
                "/api/mappings/confirm",
                json={"ledger_id": "L-001", "code": derived_code, "period_id": "FY2025-26"},
            )
            assert r_conf.status_code == 422, f"{derived_code} not blocked on confirm"
            assert r_conf.json()["control_id"] == "C2"

        # Map newly added v2.0 codes (no 54-code ceiling!) via PATCH /api/runs/{id}/mappings.
        mapped = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={
                "overrides": {
                    "Lease Right Of Use Asset": "ROU_ASSETS",
                    "Cash Operating Account": "CASH_AND_CASH_EQUIVALENTS",
                    "Customer Trade Dues": "TRADE_RECEIVABLES",
                    "Vendor MSME Creditors": "TRADE_PAYABLES_MSME",
                    "Long Term Gratuity Provision": "NONCURRENT_EMPLOYEE_BENEFIT_OBLIGATIONS",
                    "Issued Ordinary Shares": "EQUITY_SHARE_CAPITAL",
                    "Opening Reserves": "RETAINED_EARNINGS",
                    "Mobile Data Revenue": "REVENUE_TELECOM_SERVICES",
                    "Spectrum Amortisation Cost": "TELECOM_SPECTRUM_AMORTISATION",
                    "Material Cost Direct": "COST_OF_MATERIALS_CONSUMED",
                }
            },
        )
        assert mapped.status_code == 200, mapped.text
        body = mapped.json()

        stmt_lines = {
            ln["code"]: Decimal(ln["figure"]["value"]["amount"])
            for stmt in body["statements"]
            for ln in stmt["lines"]
            if ln["figure"]["value"] is not None
        }
        assert stmt_lines["ROU_ASSETS"] == Decimal("500.00")
        assert stmt_lines["TRADE_PAYABLES_MSME"] == Decimal("120.00")
        assert stmt_lines["NONCURRENT_EMPLOYEE_BENEFIT_OBLIGATIONS"] == Decimal("80.00")
        assert stmt_lines["TELECOM_SPECTRUM_AMORTISATION"] == Decimal("150.00")
        assert stmt_lines["TOTAL_ASSETS"] == Decimal("1000.00")
        assert stmt_lines["TOTAL_LIABILITIES"] == Decimal("200.00")
        assert stmt_lines["GROSS_PROFIT"] == Decimal("250.00")
        assert stmt_lines["PROFIT_FOR_PERIOD"] == Decimal("100.00")
        assert stmt_lines["EBITDA"] == Decimal("250.00")
        assert stmt_lines["TOTAL_EQUITY"] == Decimal("800.00")
        assert (
            stmt_lines["TOTAL_ASSETS"]
            == stmt_lines["TOTAL_LIABILITIES"] + stmt_lines["TOTAL_EQUITY"]
        )

        # Ratios include computed values from v2.0 lines.
        ratios_by_code = {r["code"]: r["value"] for r in body["ratios"]}
        assert ratios_by_code["GROSS_MARGIN"] is not None

        # Legacy Excel export succeeds with zero KeyErrors.
        xlsx_legacy = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert xlsx_legacy.status_code == 200, xlsx_legacy.text
        wb_leg = load_workbook(BytesIO(xlsx_legacy.content))
        assert len(wb_leg.sheetnames) >= 1

        # Custom Excel export includes mapped v2.0 lines.
        xlsx_custom = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={"periods": ["FY2025-26"]},
        )
        assert xlsx_custom.status_code == 200, xlsx_custom.text
        wb_cus = load_workbook(BytesIO(xlsx_custom.content))
        all_text = " ".join(
            str(cell.value)
            for name in wb_cus.sheetnames
            for row in wb_cus[name].iter_rows()
            for cell in row
            if cell.value is not None
        )
        assert "Right-of-use assets" in all_text or "ROU_ASSETS" in all_text
        assert "Trade payables - MSME" in all_text or "TRADE_PAYABLES_MSME" in all_text
        assert "Spectrum amortisation" in all_text or "TELECOM_SPECTRUM_AMORTISATION" in all_text

        # Power BI Pro pack includes dim_statement_layout.tmdl covering v2.0 lines & CSV facts.
        pbi = client.post(
            f"/api/runs/{run_id}/export/powerbi-pro?fy_start_month=4",
            json={
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "tables": [
                        "fact_statements",
                        "fact_pnl",
                        "fact_balance_sheet",
                        "fact_cash_flow",
                        "dim_statement_lines",
                        "dim_periods",
                    ],
                    "include_semantic_model_tmdl": True,
                },
            },
        )
        assert pbi.status_code == 200, pbi.text
        with ZipFile(BytesIO(pbi.content)) as zf:
            layout_tmdl = zf.read(
                "semantic_model/definition/tables/dim_statement_layout.tmdl"
            ).decode("utf-8")
            assert "TRADE_PAYABLES_MSME" in layout_tmdl
            assert "ROU_ASSETS" in layout_tmdl
            assert "NONCURRENT_EMPLOYEE_BENEFIT_OBLIGATIONS" in layout_tmdl
            assert "TELECOM_SPECTRUM_AMORTISATION" in layout_tmdl
            fact_bs = zf.read("fact_balance_sheet.csv").decode("utf-8")
            assert "ROU_ASSETS" in fact_bs
            assert "TRADE_PAYABLES_MSME" in fact_bs
            assert "NONCURRENT_EMPLOYEE_BENEFIT_OBLIGATIONS" in fact_bs
            fact_pnl = zf.read("fact_pnl.csv").decode("utf-8")
            assert "TELECOM_SPECTRUM_AMORTISATION" in fact_pnl
