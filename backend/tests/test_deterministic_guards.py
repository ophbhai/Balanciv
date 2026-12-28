"""Regression tests for deterministic ingestion, mapping, gate, and export guards.

NOTE: The requested T3, C1, and C2 fixture files do not exist in
``backend/tests/fixtures/``, so this module defines clean, representative
synthetic T3, C1, and C2 fixtures directly in memory / ``tmp_path``.
"""

from __future__ import annotations

import csv
import zipfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from balanciv.api.app import create_app
from balanciv.engine.checks import run_checks
from balanciv.engine.ingest.csv_ingest import ingest_csv_document
from balanciv.engine.mapping import map_account_to_line, map_ledger_rows
from balanciv.engine.model import (
    AccountingFramework,
    CheckResult,
    LedgerRow,
    Scale,
    SourceRef,
    ledger_row_from_text,
)
from balanciv.engine.money import Currency, Money
from balanciv.engine.ratios import compute_ratios
from balanciv.engine.statements import build_statements
from balanciv.exports import ExcelOptions, ExportConfig, ExportContext, build_custom_excel_bytes
from balanciv.exports.powerbi_pro import build_powerbi_pro_bundle

# Synthetic T3: Single-period Trial Balance with unit suffixes in headers,
# Indian & Western comma grouping, currency prefixes, parenthesized negatives,
# zero placeholders ("-", "—", "NIL", blank), Suspense S-999, and unbalanced Dr/Cr.
_SYNTHETIC_T3_CSV = """\
Account Code,Account Name,Account Group,Debit (in Lakhs),Credit (in Lakhs),Period
1001,Cash in Hand,Current Assets,"₹1,25,000.50",-,FY2025-26
1101,Trade Receivables,Current Assets,"Rs. 50,000",NIL,FY2025-26
1201,Inventories,Current Assets,"25,000.00",—,FY2025-26
1501,Property Plant and Equipment,Non-Current Assets,"2,00,000",,FY2025-26
2001,Trade Payables,Current Liabilities,-,"1,00,000",FY2025-26
3001,Share Capital,Equity,,"2,00,000",FY2025-26
4001,Revenue from Operations,Revenue & Income,(500),"1,50,000",FY2025-26
5501,Other Expenses,Operating Expenses,"55,000",,FY2025-26
S-999,Suspense Account,Current Liabilities,0,"2,500",FY2025-26
"""

# Synthetic C1: All-zero / non-numeric trial balance (triggers hard ingestion gate).
_SYNTHETIC_C1_CSV = """\
Account Code,Account Name,Debit,Credit,Period
1001,Cash in Hand,-,NIL,FY2025-26
2001,Trade Payables,—,0,FY2025-26
4001,Revenue from Operations,0,,FY2025-26
"""

# Synthetic C2: Distressed entity with negative equity, zero/unmapped COGS,
# nuanced BS/P&L accounts for group-first guard testing, and CapEx + FD flows.
_SYNTHETIC_C2_CSV = """\
Account Code,Account Name,Account Group,Debit,Credit,Period
1001,Cash and Cash Equivalents,Current Assets,1000,0,FY2024-25
1101,Other Receivables,Current Assets,500,0,FY2024-25
1102,Prepaid Expenses,Current Assets,200,0,FY2024-25
1501,Property Plant and Equipment,Non-Current Assets,3000,0,FY2024-25
1601,Non-Current Investments,Non-Current Assets,800,0,FY2024-25
1701,Deferred Tax Assets,Non-Current Assets,150,0,FY2024-25
2001,Accrued Expenses,Current Liabilities,0,400,FY2024-25
2002,Unearned Revenue,Current Liabilities,0,300,FY2024-25
2101,Current Maturities of Long-Term Debt,Current Liabilities,0,2500,FY2024-25
2102,Lease Liabilities,Non-Current Liabilities,0,1000,FY2024-25
2103,Employee Benefit Obligations,Non-Current Liabilities,0,600,FY2024-25
2104,Deferred Tax Liabilities,Non-Current Liabilities,0,200,FY2024-25
3001,Share Capital,Equity,0,500,FY2024-25
3101,Retained Earnings,Equity,4000,0,FY2024-25
4001,Revenue from Operations,Income,0,2000,FY2024-25
4002,Other Income,Income,0,150,FY2024-25
5201,Amortisation Expense,Expenses,200,0,FY2024-25
5501,Exceptional Items,Expenses,100,0,FY2024-25
"""


def _client(tmp_path: Path) -> TestClient:
    app = create_app(tmp_path / "test_guards.db")
    return TestClient(app)


def _create_project(client: TestClient) -> str:
    resp = client.post(
        "/api/projects",
        json={"name": "Guards Project", "entity_name": "Balanciv Test Ltd"},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def test_t3_scale_messy_numbers_physical_rows_and_single_period_checks(
    tmp_path: Path,
) -> None:
    tb_path = tmp_path / "synthetic_t3.csv"
    tb_path.write_text(_SYNTHETIC_T3_CSV, encoding="utf-8")

    ingested = ingest_csv_document(tb_path)
    assert ingested.detected_scale is Scale.LAKHS
    assert len(ingested.rows) == 9

    cash_row = next(r for r in ingested.rows if r.account_code == "1001")
    assert cash_row.source_ref.row == 2  # 1-based physical line number (header = line 1)
    assert cash_row.debit.value is not None
    assert cash_row.debit.value.scale is Scale.LAKHS
    assert cash_row.debit.value.amount == Decimal("125000.50")
    assert cash_row.credit.value is not None
    assert cash_row.credit.value.amount == Decimal("0")

    rev_row = next(r for r in ingested.rows if r.account_code == "4001")
    assert rev_row.debit.value is not None
    assert rev_row.debit.value.amount == Decimal("-500")
    assert rev_row.credit.value is not None
    assert rev_row.credit.value.amount == Decimal("150000")

    inv_row = next(r for r in ingested.rows if r.account_code == "1201")
    assert inv_row.credit.value is not None
    assert inv_row.credit.value.amount == Decimal("0")

    # Suspense S-999 stays unmapped with SUSPENSE_ACCOUNT_FLAG.
    _mapped, map_exc = map_ledger_rows(ingested.rows)
    assert any(e.code == "SUSPENSE_ACCOUNT_FLAG" for e in map_exc)
    assert any(e.code == "UNMAPPED_ACCOUNT" and "S-999" in e.message for e in map_exc)

    # API run check: single-period TB_BALANCE FAIL with exact diff & CF_TIEOUT NOT_APPLICABLE.
    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("synthetic_t3.csv", _SYNTHETIC_T3_CSV.encode("utf-8"), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        data = upload.json()
        assert data["run"]["status"] == "COMPLETED"
        assert data["run"]["detected_scale"] == "LAKHS"

        tb_check = next(c for c in data["checks"] if c["code"] == "TB_BALANCE")
        assert tb_check["passed"] is False
        assert tb_check["status"] == "FAIL"
        assert "debit=" in tb_check["message"]
        assert "credit=" in tb_check["message"]
        assert tb_check["difference"] is not None
        assert Decimal(tb_check["difference"]["amount"]) != Decimal("0")

        cf_check = next(c for c in data["checks"] if c["code"] == "CF_TIEOUT")
        assert cf_check["passed"] is False
        assert cf_check["status"] == "NOT_APPLICABLE"
        assert cf_check["difference"] is None

        s999 = next(m for m in data["mappings"] if m["source_account_code"] == "S-999")
        assert s999["canonical_code"] is None
        assert s999["status"] == "NEEDS_REVIEW"
        assert s999["review_status"] == "NEEDS_REVIEW"


def test_c1_hard_ingestion_gate_blocks_checks_and_all_exports(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("synthetic_c1.csv", _SYNTHETIC_C1_CSV.encode("utf-8"), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        data = upload.json()
        assert data["run"]["status"] == "INGESTION_FAILED"
        assert any(e["code"] == "INGESTION_FAILED" for e in data["audit_exceptions"])

        by_code = {c["code"]: c for c in data["checks"]}
        for required_code in ("ZERO_PLUG", "SIGN_CHECK", "ALLOCATION_TOTAL"):
            assert required_code in by_code
            assert by_code[required_code]["passed"] is False
            assert by_code[required_code]["status"] == "BLOCKED"
        assert all(c["status"] != "PASS" for c in data["checks"])

        run_id = data["run"]["id"]
        # All 5 export endpoints must refuse with HTTP 422 + INGESTION_FAILED code.
        for method, path, body in (
            ("GET", f"/api/runs/{run_id}/export/xlsx", None),
            (
                "POST",
                f"/api/runs/{run_id}/export/excel",
                {"target": "excel", "periods": ["FY2025-26"]},
            ),
            (
                "POST",
                f"/api/runs/{run_id}/export/powerbi",
                {"target": "powerbi", "periods": ["FY2025-26"]},
            ),
            ("POST", f"/api/runs/{run_id}/export/powerbi-pro", None),
            (
                "POST",
                f"/api/runs/{run_id}/export/bundle",
                {
                    "excel": {"periods": ["FY2025-26"]},
                    "powerbi": {"periods": ["FY2025-26"]},
                },
            ),
        ):
            if method == "GET":
                resp = client.get(path)
            elif body is None:
                resp = client.post(path)
            else:
                resp = client.post(path, json=body)
            assert resp.status_code == 422, (
                f"{method} {path} returned {resp.status_code}: {resp.text}"
            )
            err = resp.json()["error"]
            assert err["code"] == "INGESTION_FAILED"


def test_c2_group_first_mapping_boundaries_and_nuanced_accounts() -> None:
    # Statement-nature boundaries block cross-statement leakage.
    assert map_account_to_line(
        "Revenue from Operations", None, account_group="Current Liabilities"
    ) == (
        None,
        0.0,
        None,
    )
    assert map_account_to_line("Trade Receivables", None, account_group="Operating Expenses") == (
        None,
        0.0,
        None,
    )
    # Suspense code S-999 rejected even with benign name/group.
    assert map_account_to_line(
        "Clearing Account", "S-999", account_group="Current Liabilities"
    ) == (
        None,
        0.0,
        None,
    )

    # Nuanced account separations (Step 3 Schedule III taxonomy).
    assert map_account_to_line("Amortisation Expense", None, account_group="Expenses")[0] == (
        "DEPRECIATION_AMORTIZATION"
    )
    assert map_account_to_line("Amortisation of intangibles", "E-009", account_group="Expenses")[
        0
    ] == ("DEPRECIATION_AMORTIZATION")
    assert map_account_to_line("Depreciation on PPE and RoU", "E-008", account_group="Expenses")[
        0
    ] == ("DEPRECIATION_AMORTIZATION")
    assert (
        map_account_to_line("Unearned Revenue", None, account_group="Current Liabilities")[0]
        == "CURRENT_UNEARNED_REVENUE"
    )
    assert (
        map_account_to_line(
            "Unearned Revenue Non-Current", "L-003", account_group="Non-Current Liabilities"
        )[0]
        == "NON_CURRENT_UNEARNED_REVENUE"
    )
    assert (
        map_account_to_line(
            "Employee Benefit Obligations", "L-004", account_group="Non-Current Liabilities"
        )[0]
        == "EMPLOYEE_BENEFIT_OBLIGATIONS"
    )
    assert map_account_to_line("Other Receivables", "A-121", account_group="Current Assets")[0] == (
        "OTHER_RECEIVABLES"
    )
    assert map_account_to_line("Prepaid Expenses", "A-140", account_group="Current Assets")[0] == (
        "PREPAID_EXPENSES"
    )
    assert (
        map_account_to_line("Accrued Expenses", "L-008", account_group="Current Liabilities")[0]
        == "ACCRUED_EXPENSES"
    )
    assert (
        map_account_to_line("Current Debt", None, account_group="Current Liabilities")[0]
        == "CURRENT_BORROWINGS"
    )
    assert (
        map_account_to_line(
            "Current Lease Liabilities", "L-010", account_group="Current Liabilities"
        )[0]
        == "CURRENT_LEASE_LIABILITIES"
    )
    assert (
        map_account_to_line(
            "Lease Liabilities", "L-002", account_group="Non-Current Liabilities"
        )[0]
        == "NON_CURRENT_LEASE_LIABILITIES"
    )
    assert (
        map_account_to_line(
            "Current Tax Liabilities", "L-011", account_group="Current Liabilities"
        )[0]
        == "CURRENT_TAX_LIABILITIES"
    )
    assert (
        map_account_to_line(
            "Deferred Tax Liabilities", "L-005", account_group="Non-Current Liabilities"
        )[0]
        == "DEFERRED_TAX_LIABILITIES"
    )
    assert (
        map_account_to_line("Deferred Tax Assets", None, account_group="Non-Current Assets")[0]
        == "DEFERRED_TAX_ASSETS"
    )
    assert (
        map_account_to_line(
            "Non-Current Investments", "0020", account_group="Non-Current Assets"
        )[0]
        == "NON_CURRENT_INVESTMENTS"
    )
    assert (
        map_account_to_line("Short-Term Investments", "A-110", account_group="Current Assets")[0]
        == "CURRENT_INVESTMENTS"
    )
    assert map_account_to_line("Exceptional Items", "X-002", account_group="Exceptional")[0] == (
        "EXCEPTIONAL_ITEMS"
    )
    assert map_account_to_line("Other Income", "R-002", account_group="Income")[0] == (
        "OTHER_INCOME"
    )
    assert (
        map_account_to_line("Share of JV and Associates", "X-001", account_group="Income")[0]
        == "SHARE_OF_JV_ASSOCIATES"
    )
    # Strict 7-nature boundaries.
    assert map_account_to_line("Cash in Hand", None, account_group="Liabilities") == (
        None,
        0.0,
        None,
    )
    assert map_account_to_line("Trade Payables", None, account_group="Equity") == (None, 0.0, None)
    assert map_account_to_line("Cash in Hand", None, account_group="Expenses") == (
        None,
        0.0,
        None,
    )
    assert map_account_to_line("Other Expenses", None, account_group="Exceptional") == (
        None,
        0.0,
        None,
    )
    assert map_account_to_line("Deferred Tax Liabilities", None, account_group="Tax") == (
        None,
        0.0,
        None,
    )
    assert map_account_to_line("Other Expenses", None, account_group="Income") == (None, 0.0, None)
    assert (
        map_account_to_line("Retained earnings - opening balance", None, account_group="Equity")[0]
        == "RETAINED_EARNINGS"
    )


def test_c2_ratios_excel_guards_and_single_period_closing_labels(tmp_path: Path) -> None:
    tb_path = tmp_path / "synthetic_c2.csv"
    tb_path.write_text(_SYNTHETIC_C2_CSV, encoding="utf-8")
    ingested = ingest_csv_document(tb_path)
    pnl, bs, cf, checks, exc = build_statements(
        ingested.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2024-25",
        is_single_period=True,
    )
    ratios = compute_ratios(pnl, bs, cf, prior_bs=None)
    by_code = {r.code: r for r in ratios}

    # Gross Margin is None when COGS is missing/zero.
    assert by_code["GROSS_MARGIN"].value is None
    assert any(e.code == "RATIO_MISSING_INPUT" for e in by_code["GROSS_MARGIN"].exceptions)

    # Negative equity guards ROE and DEBT_TO_EQUITY.
    assert by_code["ROE"].value is None
    assert by_code["DEBT_TO_EQUITY"].value is None

    context = ExportContext(
        project_name="C2 Distressed",
        entity_name="C2 Entity Ltd",
        source_filename="synthetic_c2.csv",
        framework=AccountingFramework.IND_AS_SCH_III,
        ledger_rows=ingested.rows,
        statements=(pnl, bs, cf),
        checks=tuple(checks),
        ratios=ratios,
        audit_exceptions=tuple(exc),
        mappings=(),
    )
    config = ExportConfig(
        target="excel",
        periods=["FY2024-25"],
        excel_options=ExcelOptions(professional_sheet_names=True),
    )
    xlsx_bytes = build_custom_excel_bytes(context, config)
    wb = load_workbook(BytesIO(xlsx_bytes), data_only=False)
    ws = wb["Financial Ratios"]
    rows_by_code = {
        ws.cell(r, 1).value: r for r in range(5, ws.max_row + 1) if ws.cell(r, 1).value
    }

    # Single-period Closing label instead of Average.
    for code in ("ROA", "ROE", "ASSET_TURNOVER", "INVENTORY_TURNOVER", "RECEIVABLES_TURNOVER"):
        formula_label = str(ws.cell(rows_by_code[code], 5).value)
        assert "Closing " in formula_label, f"{code}: {formula_label}"
        assert "Average " not in formula_label, f"{code}: {formula_label}"

    # Excel formulas guard ROE and Debt/Equity with "NM";
    # Gross Margin is blank when COGS row is unmapped/absent.
    roe_formula = str(ws.cell(rows_by_code["ROE"], 6).value)
    dte_formula = str(ws.cell(rows_by_code["DEBT_TO_EQUITY"], 6).value)
    gm_val = ws.cell(rows_by_code["GROSS_MARGIN"], 6).value
    assert '"NM"' in roe_formula
    assert '"NM"' in dte_formula
    assert gm_val is None

    # When a COGS row exists on P&L, the live Excel formula explicitly guards COGS = 0.
    from balanciv.exports.excel_custom import _custom_ratio_formula

    zero_cogs_formula = _custom_ratio_formula(
        "GROSS_MARGIN",
        period="FY2024-25",
        periods=("FY2024-25",),
        pnl_title="Profit & Loss",
        bs_title="Balance Sheet",
        cf_title="Cash Flow",
        pnl_rows={"REVENUE": 5, "COST_OF_GOODS_SOLD": 6, "GROSS_PROFIT": 7},
        bs_rows={},
        cf_rows={},
        bs_by_period={},
        denominator_ref="Revenue",
    )
    assert zero_cogs_formula is not None
    assert '=0,""' in zero_cogs_formula

    # Sanity Checks tab shows NOT_APPLICABLE for single-period CF_TIEOUT.
    sc = wb["Sanity Checks"]
    statuses = {
        sc.cell(r, 2).value: sc.cell(r, 1).value
        for r in range(5, sc.max_row + 1)
        if sc.cell(r, 2).value
    }
    assert statuses["CF_TIEOUT"] == "NOT_APPLICABLE"


def test_powerbi_pro_dax_gross_margin_guard_and_fcf_excludes_investments(tmp_path: Path) -> None:
    manifest = build_powerbi_pro_bundle(tmp_path, fy_start_month=4, currency="INR")
    measures = manifest["measures"].read_text(encoding="utf-8")

    # Gross Margin % returns BLANK() when COGS is blank or zero.
    assert (
        "IF(ISBLANK([COGS]) || [COGS] = 0, BLANK(), DIVIDE([Gross Profit], [Revenue]))"
        in measures
    )

    # Free Cash Flow is strictly OCF - CapEx (CF_CAPEX_PPE / CF_CAPEX_INTANGIBLES),
    # never CASH_USED_INVESTING (which includes FD / investment flows).
    fcf_idx = measures.index("measure 'Free Cash Flow' =")
    fcf_block = measures[fcf_idx : fcf_idx + 800]
    assert 'fact_cash_flow[canonical_code] = "CASH_FROM_OPERATIONS"' in fcf_block
    assert '{"CF_CAPEX_PPE", "CF_CAPEX_INTANGIBLES"}' in fcf_block
    assert "CASH_USED_INVESTING" not in fcf_block
    assert "CFO - CapEx" in fcf_block


def test_check_result_supports_non_executed_statuses_and_preserves_fail_validation() -> None:
    blocked = CheckResult(
        code="ZERO_PLUG",
        passed=False,
        message="Blocked due to failed ingestion",
        difference=None,
        status="BLOCKED",
    )
    assert blocked.status == "BLOCKED"
    assert blocked.passed is False

    na_check = CheckResult(
        code="CF_TIEOUT",
        passed=False,
        message="Not applicable on single-period TB",
        difference=None,
        status="NOT_APPLICABLE",
    )
    assert na_check.status == "NOT_APPLICABLE"

    # Non-zero check fails with Decimal difference and LedgerRow keeps account_group.
    row = ledger_row_from_text(
        account_code="1001",
        account_name="Cash",
        period="FY2025-26",
        debit_text="100",
        credit_text="0",
        source_ref=SourceRef(file_name="t.csv", row=2),
        account_group="Current Assets",
    )
    assert isinstance(row, LedgerRow)
    assert row.account_group == "Current Assets"
    results = run_checks((row,))
    tb = next(c for c in results if c.code == "TB_BALANCE")
    assert tb.status == "FAIL"
    assert tb.difference == Money(Decimal("-100"), Currency.INR, Scale.UNITS)


def test_powerbi_zip_writes_status_for_non_applicable_checks(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("synthetic_t3.csv", _SYNTHETIC_T3_CSV.encode("utf-8"), "text/csv")},
        )
        run_id = upload.json()["run"]["id"]
        pbi = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "periods": ["FY2025-26"],
                "powerbi_options": {"tables": ["fact_checks"]},
            },
        )
        assert pbi.status_code == 200, pbi.text
        with zipfile.ZipFile(BytesIO(pbi.content)) as zf:
            checks_csv = zf.read("fact_checks.csv").decode("utf-8")
        rows = list(csv.DictReader(checks_csv.splitlines()))
        cf_row = next(r for r in rows if r["check_code"] == "CF_TIEOUT")
        assert cf_row["status"] == "NOT_APPLICABLE"


def test_partial_corrupted_amount_row_triggers_ingestion_failed_and_blocks_exports(
    tmp_path: Path,
) -> None:
    corrupted_csv = """\
Account Code,Account Name,Debit,Credit,Period
1001,Cash and Cash Equivalents,5000,0,FY2025-26
2001,Trade Payables,0,5000,FY2025-26
4001,Revenue from Operations,CORRUPT_AMT,0,FY2025-26
"""
    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("partial_corrupt.csv", corrupted_csv.encode("utf-8"), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        data = upload.json()
        assert data["run"]["status"] == "INGESTION_FAILED"
        assert data["run"]["ingestion_error_count"] == 1
        assert any(e["code"] == "INVALID_VALUE" for e in data["audit_exceptions"])
        assert any(e["code"] == "INGESTION_FAILED" for e in data["audit_exceptions"])

        by_code = {c["code"]: c for c in data["checks"]}
        for code in ("ZERO_PLUG", "SIGN_CHECK", "ALLOCATION_TOTAL", "TB_BALANCE", "BS_TALLY"):
            assert code in by_code
            assert by_code[code]["passed"] is False
            assert by_code[code]["status"] in {"BLOCKED", "NOT_RUN"}

        run_id = data["run"]["id"]
        for method, path, body in (
            ("GET", f"/api/runs/{run_id}/export/xlsx", None),
            (
                "POST",
                f"/api/runs/{run_id}/export/excel",
                {"target": "excel", "periods": ["FY2025-26"]},
            ),
            (
                "POST",
                f"/api/runs/{run_id}/export/powerbi",
                {"target": "powerbi", "periods": ["FY2025-26"]},
            ),
            ("POST", f"/api/runs/{run_id}/export/powerbi-pro", None),
            (
                "POST",
                f"/api/runs/{run_id}/export/bundle",
                {
                    "excel": {"periods": ["FY2025-26"]},
                    "powerbi": {"periods": ["FY2025-26"]},
                },
            ),
        ):
            if method == "GET":
                resp = client.get(path)
            elif body is None:
                resp = client.post(path)
            else:
                resp = client.post(path, json=body)
            assert resp.status_code == 422, f"{method} {path}: {resp.status_code} {resp.text}"
            err = resp.json()["error"]
            assert err["code"] == "INGESTION_FAILED"
            assert "INVALID_VALUE" in err["message"]


def test_audit_trail_suppresses_zero_balanced_total_on_ingestion_failed(tmp_path: Path) -> None:
    tb_path = tmp_path / "synthetic_c1.csv"
    tb_path.write_text(_SYNTHETIC_C1_CSV, encoding="utf-8")
    ingested = ingest_csv_document(tb_path)
    pnl, bs, cf, checks, exc = build_statements(
        ingested.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        ingestion_failed=True,
        is_single_period=True,
    )
    context = ExportContext(
        project_name="C1 Failed",
        entity_name="C1 Entity Ltd",
        source_filename="synthetic_c1.csv",
        framework=AccountingFramework.IND_AS_SCH_III,
        ledger_rows=ingested.rows,
        statements=(pnl, bs, cf),
        checks=tuple(checks),
        ratios=(),
        audit_exceptions=tuple(exc),
        mappings=(),
        detected_scale=ingested.detected_scale,
        run_status="INGESTION_FAILED",
    )
    config = ExportConfig(target="excel", periods=["FY2025-26"])
    xlsx_bytes = build_custom_excel_bytes(context, config)
    wb = load_workbook(BytesIO(xlsx_bytes), data_only=False)
    at = wb["Audit Trail"]
    col_a_values = [str(at.cell(r, 1).value or "") for r in range(1, at.max_row + 1)]
    assert "Total" not in col_a_values
    assert any("INGESTION_FAILED" in val and "not balanced" in val for val in col_a_values)
    assert "INGESTION_FAILED" in str(at.cell(2, 1).value)

    summary = wb["Executive Summary"]
    summary_text = " ".join(
        str(summary.cell(r, c).value or "")
        for r in range(1, summary.max_row + 1)
        for c in range(1, 4)
    )
    assert "INGESTION_FAILED" in summary_text


def test_lakhs_scale_propagates_to_api_excel_and_powerbi_metadata(tmp_path: Path) -> None:
    import json

    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("synthetic_t3.csv", _SYNTHETIC_T3_CSV.encode("utf-8"), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        data = upload.json()
        assert data["run"]["detected_scale"] == "LAKHS"

        assert data["detected_scale_label"] == "Lakhs"

        run_id = data["run"]["id"]
        xl = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={"target": "excel", "periods": ["FY2025-26"]},
        )
        assert xl.status_code == 200, xl.text
        wb = load_workbook(BytesIO(xl.content), data_only=False)
        for sheet_name in ("Executive Summary", "Audit Trail", "Sanity Checks"):
            ws = wb[sheet_name]
            banner_sub = str(ws.cell(2, 1).value or "")
            assert "INR Lakhs" in banner_sub, f"{sheet_name}: {banner_sub}"
            assert "INR Units" not in banner_sub, f"{sheet_name}: {banner_sub}"
        summary_ws = wb["Executive Summary"]
        scale_rows = {
            str(summary_ws.cell(r, 1).value): str(summary_ws.cell(r, 2).value)
            for r in range(5, 25)
            if summary_ws.cell(r, 1).value
        }
        assert scale_rows["Source scale"] == "Lakhs"
        assert "Lakhs" in scale_rows["Currency & display scale"]
        assert "Units" not in scale_rows["Currency & display scale"]

        pbi = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "include_dax_guide": True,
                    "include_schema_json": True,
                    "include_relationships_manifest": True,
                },
            },
        )
        assert pbi.status_code == 200, pbi.text
        with zipfile.ZipFile(BytesIO(pbi.content)) as zf:
            manifest = json.loads(zf.read("schema_manifest.json").decode("utf-8"))
            rels = json.loads(zf.read("relationships.json").decode("utf-8"))
            readme = zf.read("README_POWERBI.txt").decode("utf-8")
            dax_guide = zf.read("dax_measures_guide.txt").decode("utf-8")

        assert manifest["source_scale"] == "LAKHS"
        assert manifest["source_scale_label"] == "Lakhs"
        assert rels["source_scale"] == "LAKHS"
        assert rels["source_scale_label"] == "Lakhs"
        assert "Scale: INR Lakhs (LAKHS)" in readme
        assert "INR Units" not in readme
        assert "Scale: INR Lakhs" in dax_guide
        assert "INR Units" not in dax_guide


_FY25_TELECOM_47_TB_CSV = """\
Account Code,Account Name,Account Group,Debit (in Lakhs),Credit (in Lakhs),Period
R-001,Revenue from Operations,Income,0,4357200.00,FY2024-25
R-002,Other Income,Income,0,102000.00,FY2024-25
X-001,Share of Profit/Loss of JV and Associates,Income,0,200.00,FY2024-25
E-001,Network operating costs,Expenses,1000000.00,0,FY2024-25
E-002,Power and fuel,Expenses,450000.00,0,FY2024-25
E-003,Roaming and access charges,Expenses,420000.00,0,FY2024-25
E-004,License fees and spectrum usage,Expenses,480000.00,0,FY2024-25
E-005,Employee benefits expense,Expenses,210000.00,0,FY2024-25
E-006,Marketing and advertising,Expenses,150000.00,0,FY2024-25
E-007,Administrative and other expenses,Expenses,130000.00,0,FY2024-25
E-008,Depreciation on PPE and RoU,Expenses,1100000.00,0,FY2024-25
E-009,Amortisation of intangibles,Expenses,1150000.00,0,FY2024-25
E-010,Interest and finance charges,Expenses,2000000.00,0,FY2024-25
X-002,Exceptional items,Exceptional,100000.00,0,FY2024-25
T-001,Income tax expense,Tax,7800.00,0,FY2024-25
A-101,Cash in hand,Current Assets,5700.00,0,FY2024-25
A-102,Bank - current accounts,Current Assets,20000.00,0,FY2024-25
A-110,Short-term investments,Current Assets,300000.00,0,FY2024-25
A-120,Trade receivables,Current Assets,200000.00,0,FY2024-25
A-121,Other receivables,Current Assets,500000.00,0,FY2024-25
A-130,Inventories,Current Assets,200000.00,0,FY2024-25
A-140,Prepaid expenses,Current Assets,800000.00,0,FY2024-25
A-150,Other current assets,Current Assets,1078200.00,0,FY2024-25
0010,Property plant and equipment,Non-Current Assets,7000000.00,0,FY2024-25
0011,Right of use assets,Non-Current Assets,2500000.00,0,FY2024-25
0015,Intangible assets,Non-Current Assets,11500000.00,0,FY2024-25
0020,Non-current investments,Non-Current Assets,1500000.00,0,FY2024-25
0025,Deferred tax assets,Non-Current Assets,1000000.00,0,FY2024-25
0030,Deferred charges,Non-Current Assets,581400.00,0,FY2024-25
Q-001,Equity share capital,Equity,0,7000000.00,FY2024-25
Q-002,Securities premium,Equity,0,11000000.00,FY2024-25
Q-003,Retained earnings - opening balance,Equity,16000000.00,0,FY2024-25
Q-004,Other reserves and comprehensive income,Equity,0,1500000.00,FY2024-25
L-007,Trade payables,Current Liabilities,0,1047700.00,FY2024-25
L-008,Accrued expenses,Current Liabilities,0,1200000.00,FY2024-25
L-009,Current maturities of long-term debt,Current Liabilities,0,1500000.00,FY2024-25
L-010,Current lease liabilities,Current Liabilities,0,600000.00,FY2024-25
L-011,Current tax liabilities,Current Liabilities,0,150000.00,FY2024-25
L-012,Unearned revenue - current,Current Liabilities,0,500000.00,FY2024-25
L-013,Other current liabilities,Current Liabilities,0,536700.00,FY2024-25
L-001,Non-current borrowings,Non-Current Liabilities,0,12000000.00,FY2024-25
L-002,Non-current lease liabilities,Non-Current Liabilities,0,2500000.00,FY2024-25
L-003,Unearned revenue - non-current,Non-Current Liabilities,0,800000.00,FY2024-25
L-004,Employee benefit obligations,Non-Current Liabilities,0,150000.00,FY2024-25
L-005,Deferred tax liabilities,Non-Current Liabilities,0,200000.00,FY2024-25
L-006,Other non-current liabilities,Non-Current Liabilities,0,5185300.00,FY2024-25
S-999,Suspense account,Current Liabilities,0,27000.00,FY2024-25
"""


def test_full_47_ledger_fy25_telecom_tb_reconciliation(tmp_path: Path) -> None:
    from decimal import ROUND_HALF_UP

    tb_path = tmp_path / "fy25_telecom_47.csv"
    tb_path.write_text(_FY25_TELECOM_47_TB_CSV, encoding="utf-8")

    ingested = ingest_csv_document(tb_path)
    assert len(ingested.rows) == 47
    assert ingested.detected_scale is Scale.LAKHS

    total_dr = sum(
        (r.debit.value.amount for r in ingested.rows if r.debit.value is not None),
        Decimal("0"),
    )
    total_cr = sum(
        (r.credit.value.amount for r in ingested.rows if r.credit.value is not None),
        Decimal("0"),
    )
    assert total_dr == Decimal("50383100.00")
    assert total_cr == Decimal("50356100.00")
    assert total_dr - total_cr == Decimal("27000.00")

    pnl, bs, cf, checks, _exc = build_statements(
        ingested.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2024-25",
        is_single_period=True,
    )
    ratios = compute_ratios(pnl, bs, cf, prior_bs=None)
    ratio_by_code = {r.code: r for r in ratios}

    # P&L exact benchmarks (lakhs)
    assert pnl["REVENUE"].figure.value is not None
    assert pnl["REVENUE"].figure.value.amount == Decimal("4357200.00")
    assert pnl["OTHER_INCOME"].figure.value is not None
    assert pnl["OTHER_INCOME"].figure.value.amount == Decimal("102000.00")
    assert pnl["SHARE_OF_JV_ASSOCIATES"].figure.value is not None
    assert pnl["SHARE_OF_JV_ASSOCIATES"].figure.value.amount == Decimal("200.00")
    assert pnl["DEPRECIATION_AMORTIZATION"].figure.value is not None
    assert pnl["DEPRECIATION_AMORTIZATION"].figure.value.amount == Decimal("2250000.00")
    assert pnl["EXCEPTIONAL_ITEMS"].figure.value is not None
    assert pnl["EXCEPTIONAL_ITEMS"].figure.value.amount == Decimal("100000.00")
    assert pnl["NET_PROFIT"].figure.value is not None
    assert pnl["NET_PROFIT"].figure.value.amount == Decimal("-2738400.00")

    # Balance Sheet exact benchmarks (lakhs)
    assert bs["CASH_AND_CASH_EQUIVALENTS"].figure.value is not None
    assert bs["CASH_AND_CASH_EQUIVALENTS"].figure.value.amount == Decimal("25700.00")
    assert bs["TRADE_RECEIVABLES"].figure.value is not None
    assert bs["TRADE_RECEIVABLES"].figure.value.amount == Decimal("200000.00")
    assert bs["NON_CURRENT_INVESTMENTS"].figure.value is not None
    assert bs["NON_CURRENT_INVESTMENTS"].figure.value.amount == Decimal("1500000.00")
    assert bs["CURRENT_INVESTMENTS"].figure.value is not None
    assert bs["CURRENT_INVESTMENTS"].figure.value.amount == Decimal("300000.00")
    assert bs["OTHER_RECEIVABLES"].figure.value is not None
    assert bs["OTHER_RECEIVABLES"].figure.value.amount == Decimal("500000.00")
    assert bs["PREPAID_EXPENSES"].figure.value is not None
    assert bs["PREPAID_EXPENSES"].figure.value.amount == Decimal("800000.00")
    assert bs["OTHER_CURRENT_ASSETS"].figure.value is not None
    assert bs["OTHER_CURRENT_ASSETS"].figure.value.amount == Decimal("1078200.00")
    assert bs["TRADE_PAYABLES"].figure.value is not None
    assert bs["TRADE_PAYABLES"].figure.value.amount == Decimal("1047700.00")
    assert bs["CURRENT_ASSETS"].figure.value is not None
    assert bs["CURRENT_ASSETS"].figure.value.amount == Decimal("3103900.00")
    assert bs["CURRENT_LIABILITIES"].figure.value is not None
    assert bs["CURRENT_LIABILITIES"].figure.value.amount == Decimal("5534400.00")
    assert bs["CURRENT_BORROWINGS"].figure.value is not None
    assert bs["CURRENT_BORROWINGS"].figure.value.amount == Decimal("1500000.00")
    assert bs["CURRENT_LEASE_LIABILITIES"].figure.value is not None
    assert bs["CURRENT_LEASE_LIABILITIES"].figure.value.amount == Decimal("600000.00")
    assert bs["CURRENT_TAX_LIABILITIES"].figure.value is not None
    assert bs["CURRENT_TAX_LIABILITIES"].figure.value.amount == Decimal("150000.00")
    assert bs["CURRENT_UNEARNED_REVENUE"].figure.value is not None
    assert bs["CURRENT_UNEARNED_REVENUE"].figure.value.amount == Decimal("500000.00")
    assert bs["NON_CURRENT_LEASE_LIABILITIES"].figure.value is not None
    assert bs["NON_CURRENT_LEASE_LIABILITIES"].figure.value.amount == Decimal("2500000.00")
    assert bs["NON_CURRENT_UNEARNED_REVENUE"].figure.value is not None
    assert bs["NON_CURRENT_UNEARNED_REVENUE"].figure.value.amount == Decimal("800000.00")
    assert bs["EMPLOYEE_BENEFIT_OBLIGATIONS"].figure.value is not None
    assert bs["EMPLOYEE_BENEFIT_OBLIGATIONS"].figure.value.amount == Decimal("150000.00")
    assert bs["DEFERRED_TAX_LIABILITIES"].figure.value is not None
    assert bs["DEFERRED_TAX_LIABILITIES"].figure.value.amount == Decimal("200000.00")

    # Debit-balance retained earnings stays inside Equity as negative balance.
    assert bs["RETAINED_EARNINGS"].figure.value is not None
    assert bs["RETAINED_EARNINGS"].figure.value.amount == Decimal("-3500000.00")

    # Exact Current Ratio = 31,03,900 / 55,34,400 = 0.56 (ROUND_HALF_UP).
    cr_val = ratio_by_code["CURRENT_RATIO"].value
    assert cr_val is not None
    assert cr_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == Decimal("0.56")

    # TB_BALANCE fails honestly with exact imbalance 27,000.00 lakhs (= 2,700,000,000 INR);
    # CF_TIEOUT is NOT_APPLICABLE on single-period TB.
    by_code = {c.code: c for c in checks}
    assert by_code["TB_BALANCE"].status == "FAIL"
    assert by_code["TB_BALANCE"].difference is not None
    assert by_code["TB_BALANCE"].difference.scale is Scale.UNITS
    assert by_code["TB_BALANCE"].difference.amount == Decimal("-2700000000")
    assert by_code["CF_TIEOUT"].status == "NOT_APPLICABLE"

    # API confirms S-999 Suspense stays NEEDS_REVIEW (unmapped).
    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={
                "file": (
                    "fy25_telecom_47.csv",
                    _FY25_TELECOM_47_TB_CSV.encode("utf-8"),
                    "text/csv",
                )
            },
        )
        assert upload.status_code == 201, upload.text
        data = upload.json()
        s999 = next(m for m in data["mappings"] if m["source_account_code"] == "S-999")
        assert s999["canonical_code"] is None
        assert s999["status"] == "NEEDS_REVIEW"
        assert s999["review_status"] == "NEEDS_REVIEW"
        assert data["run"]["detected_scale"] == "LAKHS"


def test_step4_telecom_47_excel_powerbi_pro_and_pack_audit_guards(tmp_path: Path) -> None:
    """Export Excel + Power BI Pro + Power BI Pack from the 47-ledger telecom TB
    with negative closing equity (-70,32,000 lakhs = -₹70,320 Cr) and verify every
    Step 4 downstream guard and Schedule III code propagation.
    """
    # Raise Retained Earnings debit so Closing Equity is strongly negative:
    # Q-001 (70L) + Q-002 (110L) + Q-004 (15L) - Q-003 (260.464L) + PAT (-27.384L)
    # = 195L - 260.464L - 27.384L ... use 2,35,46,400.00? Simpler:
    # 1,95,00,000 - 8,70,81,600 - 27,38,400 = -7,03,20,000 lakhs (-₹7,03,200 Cr)
    # or -70,32,000 lakhs (-₹70,320 Cr): Q-003 = 2,37,93,600.00.
    neg_eq_csv = _FY25_TELECOM_47_TB_CSV.replace(
        "Q-003,Retained earnings - opening balance,Equity,16000000.00,0,FY2024-25",
        "Q-003,Retained earnings - opening balance,Equity,23793600.00,0,FY2024-25",
    )
    tb_path = tmp_path / "fy25_telecom_neg_eq.csv"
    tb_path.write_text(neg_eq_csv, encoding="utf-8")

    ingested = ingest_csv_document(tb_path)
    pnl, bs, cf, checks, exc = build_statements(
        ingested.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2024-25",
        is_single_period=True,
    )
    assert bs["EQUITY_TOTAL"].figure.value is not None
    assert bs["EQUITY_TOTAL"].figure.value.amount == Decimal("-7032000.00")

    ratios = compute_ratios(pnl, bs, cf, prior_bs=None)
    ratio_by_code = {r.code: r for r in ratios}
    # Total Debt = L-001 (120L) + L-009 (15L) + L-002 (25L) + L-010 (6L) = 1,66,00,000
    # (MUST exclude DTL 2L, EBO 1.5L, ONCL 51.853L!).
    assert ratio_by_code["DEBT_TO_EQUITY"].numerator is not None
    assert ratio_by_code["DEBT_TO_EQUITY"].numerator.amount == Decimal("16600000.00")
    assert ratio_by_code["ROE"].value is None
    assert ratio_by_code["DEBT_TO_EQUITY"].value is None

    with _client(tmp_path) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("fy25_telecom_neg_eq.csv", neg_eq_csv.encode("utf-8"), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        run_id = upload.json()["run"]["id"]

        # 1. Excel export verification (both formula view and cached value view).
        xl = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "periods": ["FY2024-25"],
                "excel_options": {
                    "professional_sheet_names": True,
                    "include_formulas": True,
                },
                "include_sections": {
                    "pnl": True,
                    "balance_sheet": True,
                    "cash_flow": True,
                    "ratios": True,
                    "sanity_checks": True,
                    "audit_trail": True,
                    "dupont_analysis": True,
                    "working_capital": True,
                },
            },
        )
        assert xl.status_code == 200, xl.text
        wb_f = load_workbook(BytesIO(xl.content), data_only=False)
        wb_v = load_workbook(BytesIO(xl.content), data_only=True)

        # ROE and Debt/Equity show "NM" in BOTH live formula and cached value.
        rf = wb_f["Financial Ratios"]
        rv = wb_v["Financial Ratios"]
        r_rows = {rf.cell(r, 1).value: r for r in range(5, rf.max_row + 1) if rf.cell(r, 1).value}
        assert '"NM"' in str(rf.cell(r_rows["ROE"], 6).value)
        assert '"NM"' in str(rf.cell(r_rows["DEBT_TO_EQUITY"], 6).value)
        assert rv.cell(r_rows["ROE"], 6).value == "NM"
        assert rv.cell(r_rows["DEBT_TO_EQUITY"], 6).value == "NM"

        # Single-period ratio labels say "Closing", never "Average".
        for code in ("ROA", "ROE", "ASSET_TURNOVER", "INVENTORY_TURNOVER", "RECEIVABLES_TURNOVER"):
            label = str(rf.cell(r_rows[code], 5).value)
            assert "Closing" in label, f"{code}: {label}"
            assert "Average" not in label, f"{code}: {label}"

        # P&L renders Other Income (1,02,000.00), Share of JV, and Exceptional Items.
        pnl_ws = wb_v["Profit & Loss"]
        pnl_vals = {
            str(pnl_ws.cell(r, 1).value): pnl_ws.cell(r, 3).value
            for r in range(5, pnl_ws.max_row + 1)
            if pnl_ws.cell(r, 1).value
        }
        assert pnl_vals["OTHER_INCOME"] == 102000
        assert pnl_vals["SHARE_OF_JV_ASSOCIATES"] == 200
        assert pnl_vals["EXCEPTIONAL_ITEMS"] == 100000

        # BS renders all separated Asset & Liability lines.
        bs_ws = wb_v["Balance Sheet"]
        bs_codes = {
            str(bs_ws.cell(r, 1).value)
            for r in range(5, bs_ws.max_row + 1)
            if bs_ws.cell(r, 1).value
        }
        for expected_code in (
            "CASH_AND_CASH_EQUIVALENTS",
            "CURRENT_INVESTMENTS",
            "OTHER_RECEIVABLES",
            "PREPAID_EXPENSES",
            "OTHER_CURRENT_ASSETS",
            "NON_CURRENT_INVESTMENTS",
            "DEFERRED_TAX_ASSETS",
            "OTHER_NON_CURRENT_ASSETS",
            "ACCRUED_EXPENSES",
            "CURRENT_BORROWINGS",
            "CURRENT_LEASE_LIABILITIES",
            "CURRENT_TAX_LIABILITIES",
            "CURRENT_UNEARNED_REVENUE",
            "OTHER_CURRENT_LIABILITIES",
            "NON_CURRENT_LEASE_LIABILITIES",
            "NON_CURRENT_UNEARNED_REVENUE",
            "EMPLOYEE_BENEFIT_OBLIGATIONS",
            "DEFERRED_TAX_LIABILITIES",
            "OTHER_NON_CURRENT_LIABILITIES",
        ):
            assert expected_code in bs_codes, f"Missing BS line: {expected_code}"

        # Cash Flow tab carries honest single-period summary/unavailable wording.
        cf_ws = wb_f["Cash Flow"]
        assert "Summary / Unavailable" in str(cf_ws.cell(2, 1).value)
        assert "single-period TB requires opening and closing balances" in str(
            cf_ws.cell(2, 1).value
        )

        # DuPont & Working Capital single-period labels use "Closing", not "Average".
        dp_ws = wb_f["DuPont Analysis"]
        dp_text = " ".join(
            str(dp_ws.cell(r, c).value or "")
            for r in range(5, dp_ws.max_row + 1)
            for c in (2, 3)
        )
        assert "Closing Total Assets" in dp_text
        assert "Average Total Assets" not in dp_text

        # 2. Power BI Pro (TMDL) & Power BI Pack (DAX guide + README) verification.
        pbi_pro = client.post(f"/api/runs/{run_id}/export/powerbi-pro")
        assert pbi_pro.status_code == 200, pbi_pro.text
        with zipfile.ZipFile(BytesIO(pbi_pro.content)) as zf:
            layout = zf.read("semantic_model/definition/tables/dim_statement_layout.tmdl").decode(
                "utf-8"
            )
            measures = zf.read("semantic_model/definition/tables/_measures.tmdl").decode("utf-8")
        for expected_code in (
            "OTHER_INCOME",
            "SHARE_OF_JV_ASSOCIATES",
            "EXCEPTIONAL_ITEMS",
            "CURRENT_INVESTMENTS",
            "NON_CURRENT_INVESTMENTS",
            "OTHER_RECEIVABLES",
            "PREPAID_EXPENSES",
            "OTHER_CURRENT_ASSETS",
            "DEFERRED_TAX_ASSETS",
            "OTHER_NON_CURRENT_ASSETS",
            "ACCRUED_EXPENSES",
            "CURRENT_BORROWINGS",
            "CURRENT_LEASE_LIABILITIES",
            "CURRENT_TAX_LIABILITIES",
            "CURRENT_UNEARNED_REVENUE",
            "OTHER_CURRENT_LIABILITIES",
            "NON_CURRENT_LEASE_LIABILITIES",
            "NON_CURRENT_UNEARNED_REVENUE",
            "EMPLOYEE_BENEFIT_OBLIGATIONS",
            "DEFERRED_TAX_LIABILITIES",
            "OTHER_NON_CURRENT_LIABILITIES",
        ):
            assert expected_code in layout, f"Missing TMDL layout row: {expected_code}"
        assert "ISBLANK([COGS]) || [COGS] = 0" in measures
        assert "service/telecom" in measures
        assert "CFO - CapEx" in measures
        assert '{"CF_CAPEX_PPE", "CF_CAPEX_INTANGIBLES"}' in measures
        assert (
            '{"CURRENT_BORROWINGS", "NON_CURRENT_LEASE_LIABILITIES", '
            '"CURRENT_LEASE_LIABILITIES"}'
        ) in measures

        pbi = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "periods": ["FY2024-25"],
                "powerbi_options": {
                    "include_dax_guide": True,
                    "include_relationships_manifest": True,
                    "include_schema_json": True,
                },
            },
        )
        assert pbi.status_code == 200, pbi.text
        with zipfile.ZipFile(BytesIO(pbi.content)) as zf:
            dax_guide = zf.read("dax_measures_guide.txt").decode("utf-8")
            readme = zf.read("README_POWERBI.txt").decode("utf-8")
        assert "ISBLANK([Cost of Goods Sold]) || [Cost of Goods Sold] = 0" in dax_guide
        assert "CFO - CapEx" in dax_guide
        assert "CURRENT_LEASE_LIABILITIES" in dax_guide
        assert "Summary / Unavailable" in readme
        assert "line-by-line indirect" not in readme.lower()
