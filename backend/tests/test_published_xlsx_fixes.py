"""Regression tests for published financial statement XLSX ingestion, mapping, and checks."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

from balanciv.api.app import create_app
from balanciv.engine.ingest.common import resolve_published_statement_columns
from balanciv.engine.ingest.xlsx_ingest import ingest_spreadsheet_document
from balanciv.engine.mapping import map_account_to_line
from balanciv.engine.model import Scale


def _build_3_period_published_xlsx(path: Path) -> None:
    wb = Workbook()
    # Sheet 1: Statement of Profit & Loss (Particulars + Note + 3 FY columns, INR Millions)
    pnl = wb.active
    assert pnl is not None
    pnl.title = "Statement of Profit & Loss"
    pnl.append(["Vodafone Idea Limited — Consolidated P&L (INR in Millions)"])
    pnl.append(["Particulars", "Note", "FY2022-23", "FY2023-24", "FY2024-25"])
    pnl_rows = [
        ("Revenue from operations", 31, 421772, 426517, 435720),
        ("Other income", 32, 3113, 1130, 10200),
        ("Network expenses and IT outsourcing cost", 33, 98000, 99000, 100000),
        ("License fees and spectrum usage charges", 34, 41000, 40500, 42000),
        ("Roaming and access charges", 35, 39000, 38500, 40000),
        ("Subscriber acquisition and servicing expenditure", 36, 22000, 21500, 23000),
        ("Advertisement, business promotion and content cost", 37, 15000, 14500, 16000),
        ("Other expenses (incl. cost of trading goods)", 38, 12000, 11500, 13000),
        ("Depreciation", 39, 105000, 108000, 110000),
        ("Amortisation", 40, 112000, 114000, 115000),
        ("Finance costs", 41, 195000, 198000, 200000),
        ("Exceptional items (net) - gain", 42, -5000, -2000, -10000),
        ("Tax expense/(credit)", 43, 500, 600, 780),
    ]
    for r in pnl_rows:
        pnl.append(list(r))

    # Sheet 2: Balance Sheet (Note BEFORE Particulars to test swap guard too!)
    bs = wb.create_sheet("Balance Sheet")
    bs.append(["Balance Sheet (INR in Millions)"])
    bs.append(["Note", "Particulars", "FY2022-23", "FY2023-24", "FY2024-25"])
    bs_rows: list[tuple[int, str, int, int, int]] = [
        (8, "Cash and cash equivalents", 2200, 2400, 2570),
        (9, "Trade receivables", 19000, 19500, 20000),
        (10, "Property, plant and equipment", 650000, 680000, 700000),
        (11, "Trade payables", 102000, 103500, 104770),
        (12, "Non-current borrowings", 1180000, 1190000, 1200000),
    ]
    for bs_row in bs_rows:
        bs.append(list(bs_row))

    # Sheet 3: Cash Flow (includes Memo informational row)
    cf = wb.create_sheet("Cash Flow")
    cf.append(["Statement of Cash Flows (INR in Millions)"])
    cf.append(["Particulars", "FY2022-23", "FY2023-24", "FY2024-25"])
    cf_rows: list[tuple[str, int, int, int]] = [
        ("(Gain) on sale of assets", -500, -300, -400),
        ("Other non-cash and operating adjustments", 1200, 1100, 1300),
        ("Change in other operating assets and liabilities", -800, -600, -700),
        ("Net cash from operating activities (A)", 180000, 185000, 190000),
        ("(Purchase)/sale of securities (net)", -5000, -4000, -3000),
        ("Sale of real estate", 1000, 0, 500),
        ("Other investing activities", -2000, -1500, -1000),
        ("Net cash from investing activities (B)", -50000, -48000, -46000),
        ("Proceeds from issue of equity shares", 0, 180000, 5000),
        ("Other financing flows (not itemised)", -1000, -1200, -800),
        ("Net cash from financing activities (C)", -129000, -136000, -143000),
        ("Net increase/(decrease) in cash (A+B+C)", 1000, 1000, 1000),
        ("Memo: cash interest paid (already included in C)", -95000, -96000, -97000),
    ]
    for cf_row in cf_rows:
        cf.append(list(cf_row))

    wb.save(path)


def test_published_column_resolver_never_swaps_note_into_account_name() -> None:
    headers = ["Particulars", "Note", "FY2022-23", "FY2023-24", "FY2024-25"]
    data = [
        ["Revenue from operations", "31", "421772", "426517", "435720"],
        ["Cash and cash equivalents", "8", "2200", "2400", "2570"],
        ["Trade receivables", "9", "19000", "19500", "20000"],
    ]
    label_idx, code_idx, note_idx = resolve_published_statement_columns(headers, data, 2)
    assert label_idx == 0
    assert note_idx == 1
    assert code_idx is None

    # Sanity guard even if headers are blank or misleading.
    bad_headers = ["Code", "Account Name", "FY2024-25"]
    swapped_data = [
        ["Revenue from operations", "31", "435720"],
        ["Other income", "32", "10200"],
        ["Network expenses", "33", "100000"],
    ]
    s_label, s_code, _s_note = resolve_published_statement_columns(bad_headers, swapped_data, 2)
    assert s_label == 0
    assert s_code != 0


def test_published_cash_flow_and_pnl_mappings() -> None:
    cases = [
        ("Net cash from operating activities (A)", "CASH_FROM_OPERATIONS"),
        ("Net cash from investing activities (B)", "CASH_FROM_INVESTING"),
        ("Net cash from financing activities (C)", "CASH_FROM_FINANCING"),
        ("Net increase/(decrease) in cash (A+B+C)", "NET_CHANGE_IN_CASH"),
        ("(Gain) on sale of assets", "CF_GAIN_LOSS_ON_ASSET_SALE"),
        ("Other non-cash and operating adjustments", "CF_OTHER_OPERATING_ADJUSTMENTS"),
        ("Change in other operating assets and liabilities", "CF_CHANGE_OTHER_OPERATING"),
        ("(Purchase)/sale of securities (net)", "CF_INVESTMENTS_NET"),
        ("Sale of real estate", "CF_SALE_OF_REAL_ESTATE"),
        ("Other investing activities", "CF_OTHER_INVESTING"),
        ("Proceeds from issue of equity shares", "CF_SHARE_CAPITAL_CHANGE"),
        ("Other financing flows (not itemised)", "CF_OTHER_FINANCING"),
        ("Network expenses and IT outsourcing cost", "OTHER_OPERATING_EXPENSES"),
        ("License fees and spectrum usage charges", "OTHER_OPERATING_EXPENSES"),
        ("Roaming and access charges", "OTHER_OPERATING_EXPENSES"),
        ("Subscriber acquisition and servicing expenditure", "OTHER_OPERATING_EXPENSES"),
        ("Advertisement, business promotion and content cost", "OTHER_OPERATING_EXPENSES"),
        ("Other expenses (incl. cost of trading goods)", "OTHER_OPERATING_EXPENSES"),
        ("Depreciation", "DEPRECIATION_AMORTIZATION"),
        ("Amortisation", "DEPRECIATION_AMORTIZATION"),
        ("Exceptional items (net) - gain", "EXCEPTIONAL_ITEMS"),
        ("Tax expense/(credit)", "TAX_EXPENSE"),
    ]
    for label, expected in cases:
        canonical, conf, _nb = map_account_to_line(label, None)
        assert canonical == expected, f"{label}: got {canonical}, expected {expected}"
        assert conf >= 0.85


def test_3_period_published_xlsx_end_to_end(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "T1_VI_Published_Financials.xlsx"
    _build_3_period_published_xlsx(xlsx_path)

    ingested = ingest_spreadsheet_document(xlsx_path)
    assert ingested.document_mode == "PUBLISHED_STATEMENT"
    assert ingested.detected_scale is Scale.MILLIONS

    # Particulars NEVER replaced by Note numbers.
    names = {r.account_name for r in ingested.rows}
    assert "Revenue from operations" in names
    assert "Cash and cash equivalents" in names
    assert "Net cash from operating activities (A)" in names
    assert not any(name.isdigit() for name in names)

    # Memo rows are skipped with MEMO_ROW_SKIPPED info note (never unmapped noise).
    assert not any(name.startswith("Memo:") for name in names)
    assert any(e.code == "MEMO_ROW_SKIPPED" for e in ingested.exceptions)

    # Upload via API and inspect checks + mapping payload.
    app = create_app(tmp_path / "pub_test.db")
    with TestClient(app) as client:
        project = client.post(
            "/api/projects",
            json={"name": "VI Pub", "entity_name": "Vodafone Idea Ltd"},
        )
        assert project.status_code == 201
        project_id = project.json()["id"]

        with xlsx_path.open("rb") as fh:
            resp = client.post(
                f"/api/projects/{project_id}/runs",
                files={
                    "file": (
                        "T1_VI_Published_Financials.xlsx",
                        fh,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["run"]["document_mode"] == "PUBLISHED_STATEMENT"
        assert data["run"]["detected_scale"] == "MILLIONS"
        assert data["run"]["detected_scale_label"] == "Millions"

        # TB_BALANCE must be NOT_APPLICABLE (never PASS).
        tb_check = next(c for c in data["checks"] if c["code"] == "TB_BALANCE")
        assert tb_check["status"] == "NOT_APPLICABLE"
        assert tb_check["passed"] is False
        assert tb_check["difference"] is None

        # No fake INR 1 sentinel difference anywhere on BS_TALLY / CF_TIEOUT.
        for chk in data["checks"]:
            if chk["status"] in {"NOT_RUN", "NOT_APPLICABLE", "BLOCKED"}:
                assert chk["difference"] is None, chk
            if chk["difference"] is not None:
                assert Decimal(chk["difference"]["amount"]) != Decimal("1") or chk["passed"]

        # All P&L/BS/CF lines auto-mapped cleanly (zero unmapped items) and include period.
        assert data["unmapped_items"] == [], data["unmapped_items"]
        assert all(
            m.get("period") in {"FY2022-23", "FY2023-24", "FY2024-25"}
            for m in data["mappings"]
        )
