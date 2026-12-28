"""End-to-end coverage for the Phase 1 local HTTP API and SQLite store."""

from __future__ import annotations

import csv
import json
import sqlite3
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from balanciv.api import create_app

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "balanciv-test.sqlite3"))


def _create_project(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/projects",
        json={
            "name": "Synthetic SME",
            "entity_name": "Synthetic Balanciv Test Co.",
            "default_framework": "IND_AS_SCH_III",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload_fixture(
    client: TestClient, project_id: str, fixture_name: str
) -> dict[str, Any]:
    fixture_path = FIXTURES_DIR / fixture_name
    with fixture_path.open("rb") as source:
        response = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": (fixture_path.name, source, "text/csv")},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _statement(
    payload: dict[str, Any], statement_type: str, period: str
) -> dict[str, Any]:
    statements = payload["statements"]
    assert isinstance(statements, list)
    return next(
        statement
        for statement in statements
        if statement["statement_type"] == statement_type and statement["period"] == period
    )


def _line(statement: dict[str, Any], code: str) -> dict[str, Any]:
    lines = statement["lines"]
    assert isinstance(lines, list)
    return next(line for line in lines if line["code"] == code)


def test_health_and_project_create_list_and_detail(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "service": "balanciv-api"}

        taxonomy = client.get("/api/taxonomy/canonical-codes")
        assert taxonomy.status_code == 200
        canonical_codes = taxonomy.json()["canonical_codes"]
        assert "OTHER_OPERATING_EXPENSES" in canonical_codes
        assert canonical_codes == sorted(set(canonical_codes))

        project = _create_project(client)
        project_id = str(project["id"])
        assert client.get("/api/projects").json()["projects"] == [project]
        assert client.get(f"/api/projects/{project_id}").json() == project
        missing = client.get("/api/projects/missing-project")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "http_error"


def test_project_patch_updates_supplied_fields_and_rejects_invalid_payloads(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        project_id = str(project["id"])

        response = client.patch(
            f"/api/projects/{project_id}",
            json={
                "name": "  FY26 close  ",
                "entity_name": "  Synthetic Holdings  ",
                "default_framework": "IFRS",
            },
        )
        assert response.status_code == 200, response.text
        updated = response.json()
        assert updated == {
            **project,
            "name": "FY26 close",
            "entity_name": "Synthetic Holdings",
            "default_framework": "IFRS",
        }
        partial = client.patch(f"/api/projects/{project_id}", json={"name": "Close 2"})
        assert partial.status_code == 200, partial.text
        assert partial.json()["name"] == "Close 2"
        assert partial.json()["entity_name"] == "Synthetic Holdings"
        assert partial.json()["default_framework"] == "IFRS"
        assert client.get(f"/api/projects/{project_id}").json() == partial.json()

        for invalid_payload in (
            {},
            {"name": "   "},
            {"default_framework": "GAAP"},
            {"entity_name": None},
            {"display_name": "Unknown field"},
        ):
            invalid = client.patch(f"/api/projects/{project_id}", json=invalid_payload)
            assert invalid.status_code == 422, (invalid_payload, invalid.text)

        missing = client.patch("/api/projects/missing-project", json={"name": "Missing"})
        assert missing.status_code == 404


def test_project_delete_cascades_runs_and_mapping_overrides(tmp_path: Path) -> None:
    database_path = tmp_path / "balanciv-test.sqlite3"
    with TestClient(create_app(database_path)) as client:
        project = _create_project(client)
        project_id = str(project["id"])
        payload = _upload_fixture(client, project_id, "indian_sme_tb_valid.csv")
        run_id = str(payload["run"]["id"])
        mapping = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={"overrides": {"Repairs and Maintenance": "OTHER_OPERATING_EXPENSES"}},
        )
        assert mapping.status_code == 200, mapping.text
        assert any(item["status"] == "OVERRIDDEN" for item in mapping.json()["mappings"])

        deleted = client.delete(f"/api/projects/{project_id}")
        assert deleted.status_code == 204
        assert deleted.content == b""
        assert client.get(f"/api/projects/{project_id}").status_code == 404
        assert client.get(f"/api/runs/{run_id}").status_code == 404
        with sqlite3.connect(database_path) as connection:
            assert connection.execute("SELECT COUNT(*) FROM runs").fetchone() == (0,)
            assert connection.execute("SELECT COUNT(*) FROM mapping_overrides").fetchone() == (0,)

        missing = client.delete(f"/api/projects/{project_id}")
        assert missing.status_code == 404


def test_valid_csv_upload_returns_exact_amounts_checks_and_fifteen_ratios_per_period(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")

        pnl = _statement(payload, "PROFIT_AND_LOSS", "FY2025-26")
        assert _line(pnl, "REVENUE")["figure"]["value"]["amount"] == "13500000"
        assert _line(pnl, "NET_PROFIT")["figure"]["value"]["amount"] == "2000000"
        balance_sheet = _statement(payload, "BALANCE_SHEET", "FY2025-26")
        assert _line(balance_sheet, "TOTAL_ASSETS")["figure"]["value"]["amount"] == "11850000"

        checks = payload["checks"]
        assert isinstance(checks, list)
        assert checks
        # Opening period FY2024-25 has no prior balance sheet for indirect CF tie-out;
        # every other check across both periods must pass.
        unexpected_failures = [
            check
            for check in checks
            if not check["passed"]
            and not (check["code"] == "CF_TIEOUT" and "[FY2024-25]" in check["message"])
        ]
        assert unexpected_failures == [], checks

        ratios = payload["ratios"]
        assert isinstance(ratios, list)
        assert len(ratios) == 30
        for period in {ratio["period"] for ratio in ratios}:
            assert sum(ratio["period"] == period for ratio in ratios) == 15

        run = payload["run"]
        assert isinstance(run, dict)
        saved = client.get(f"/api/runs/{run['id']}")
        assert saved.status_code == 200
        assert saved.json()["ratios"] == ratios


def test_edge_csv_upload_surfaces_exact_unbalanced_difference_and_missing_exception(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_edge_cases.csv")

        tb_balance = next(check for check in payload["checks"] if check["code"] == "TB_BALANCE")
        assert tb_balance["passed"] is False
        assert tb_balance["difference"]["amount"] == "2500"
        assert any(
            exception["code"] == "MISSING_VALUE"
            for exception in payload["audit_exceptions"]
        )


def test_xlsx_and_tally_xml_uploads_are_supported(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        for fixture_name, content_type in (
            (
                "indian_sme_tb_valid.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
            ("tally_tb_sample.xml", "application/xml"),
        ):
            fixture_path = FIXTURES_DIR / fixture_name
            with fixture_path.open("rb") as source:
                response = client.post(
                    f"/api/projects/{project['id']}/runs",
                    files={"file": (fixture_name, source, content_type)},
                )
            assert response.status_code == 201, response.text
            assert response.json()["run"]["file_type"] in {"xlsx", "xml"}


def test_framework_patch_changes_labels_and_sections_without_changing_totals(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]
        pnl_before = _statement(payload, "PROFIT_AND_LOSS", "FY2025-26")
        bs_before = _statement(payload, "BALANCE_SHEET", "FY2025-26")
        revenue_before = _line(pnl_before, "REVENUE")
        assets_before = _line(bs_before, "TOTAL_ASSETS")["figure"]["value"]["amount"]
        assert revenue_before["label"] == "Revenue from Operations"
        assert assets_before == "11850000"

        response = client.patch(f"/api/runs/{run_id}/framework", json={"framework": "IFRS"})
        assert response.status_code == 200, response.text
        updated = response.json()
        pnl_after = _statement(updated, "PROFIT_AND_LOSS", "FY2025-26")
        bs_after = _statement(updated, "BALANCE_SHEET", "FY2025-26")
        assert _line(pnl_after, "REVENUE")["label"] == "Revenue"
        assert _line(bs_after, "TOTAL_ASSETS")["section"] == "Statement of Financial Position"
        assert _line(bs_after, "TOTAL_ASSETS")["figure"]["value"]["amount"] == assets_before


def test_manual_mapping_patch_recomputes_and_updates_mapping_status(tmp_path: Path) -> None:
    fixture_path = FIXTURES_DIR / "indian_sme_tb_valid.csv"
    csv_bytes = fixture_path.read_bytes().replace(
        b"5601,Repairs and Maintenance", b"9999,Unclassified Service Fee"
    )
    with _client(tmp_path) as client:
        project = _create_project(client)
        response = client.post(
            f"/api/projects/{project['id']}/runs",
            files={
                "file": (
                    "indian_sme_tb_unmapped.csv",
                    BytesIO(csv_bytes),
                    "text/csv",
                )
            },
        )
        assert response.status_code == 201, response.text
        payload = response.json()
        assert any(
            item["source_account_name"] == "Unclassified Service Fee"
            and item["status"] == "UNMAPPED"
            for item in payload["mappings"]
        )
        run_id = payload["run"]["id"]

        updated_response = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={"overrides": {"Unclassified Service Fee": "OTHER_OPERATING_EXPENSES"}},
        )
        assert updated_response.status_code == 200, updated_response.text
        updated = updated_response.json()
        mapped = next(
            item
            for item in updated["mappings"]
            if item["source_account_name"] == "Unclassified Service Fee"
        )
        assert mapped["status"] == "OVERRIDDEN"
        assert mapped["canonical_code"] == "OTHER_OPERATING_EXPENSES"
        assert updated["unmapped_items"] == []
        unexpected_failures = [
            check
            for check in updated["checks"]
            if not check["passed"]
            and not (check["code"] == "CF_TIEOUT" and "[FY2024-25]" in check["message"])
        ]
        assert unexpected_failures == [], updated["checks"]


def test_export_download_is_a_valid_live_formula_workbook(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        response = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert response.status_code == 200
        assert (
            response.headers["content-type"]
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert response.headers["content-disposition"].endswith("-report.xlsx\"")

        workbook = load_workbook(BytesIO(response.content), data_only=False)
        formulas = [
            cell.value
            for worksheet in workbook.worksheets
            for row in worksheet.iter_rows()
            for cell in row
            if isinstance(cell.value, str) and cell.value.startswith("=")
        ]
        assert formulas
        assert all(isinstance(formula, str) for formula in formulas)
        workbook.close()


def test_custom_excel_export_filters_sheets_rows_ratios_and_preserves_values(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        config = {
            "target": "excel",
            "framework": "IFRS",
            "periods": ["FY2025-26"],
            "include_sections": {
                "pnl": True,
                "balance_sheet": False,
                "cash_flow": False,
                "ratios": True,
                "sanity_checks": False,
                "exceptions": False,
                "ledger_mapping": False,
                "audit_trail": False,
            },
            "selected_line_items": {"pnl": ["REVENUE", "NET_PROFIT"]},
            "selected_ratios": ["GROSS_MARGIN", "ROE"],
            "hide_zero_rows": True,
            "excel_options": {
                "include_cover_sheet": True,
                "include_formulas": False,
                "number_format": "INTERNATIONAL",
                "freeze_panes": False,
            },
        }
        response = client.post(f"/api/runs/{run_id}/export/excel", json=config)
        assert response.status_code == 200, response.text
        assert (
            response.headers["content-type"]
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert response.headers["content-disposition"].endswith('-custom.xlsx"')

        workbook = load_workbook(BytesIO(response.content), data_only=False)
        assert workbook.sheetnames == ["Executive Summary", "P&L", "Ratios"]

        pnl = workbook["P&L"]
        assert pnl.freeze_panes is None
        assert "Custom row selection applied" in str(pnl.cell(2, 1).value)
        assert pnl.cell(4, 3).value == "FY2025-26"
        codes = [pnl.cell(row, 1).value for row in range(5, pnl.max_row + 1)]
        assert codes == ["REVENUE", "NET_PROFIT"]
        assert Decimal(str(pnl.cell(5, 3).value)) == Decimal("13500000")
        assert Decimal(str(pnl.cell(6, 3).value)) == Decimal("2000000")
        assert pnl.cell(5, 3).number_format == '#,##0;[Red](#,##0);"-"'

        ratios = workbook["Ratios"]
        ratio_codes = [ratios.cell(row, 1).value for row in range(5, ratios.max_row + 1)]
        assert ratio_codes == ["GROSS_MARGIN", "ROE"]
        workbook.close()


def test_custom_excel_export_hide_zero_rows_and_indian_format(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        config = {
            "target": "excel",
            "framework": "IND_AS",
            "periods": ["FY2024-25", "FY2025-26"],
            "include_sections": {
                "pnl": True,
                "balance_sheet": True,
                "cash_flow": False,
                "ratios": False,
                "sanity_checks": False,
                "exceptions": False,
                "ledger_mapping": False,
                "audit_trail": True,
            },
            "hide_zero_rows": True,
            "excel_options": {
                "include_cover_sheet": False,
                "include_formulas": True,
                "number_format": "INDIAN",
                "freeze_panes": True,
            },
        }
        response = client.post(f"/api/runs/{run_id}/export/excel", json=config)
        assert response.status_code == 200, response.text
        workbook = load_workbook(BytesIO(response.content), data_only=False)
        assert workbook.sheetnames == ["P&L", "Balance Sheet", "Audit Trail"]
        pnl = workbook["P&L"]
        assert pnl.freeze_panes == "C5"
        assert pnl.cell(5, 3).number_format == '[$-en-IN]#,##,##0;[Red][$-en-IN](#,##,##0);"-"'
        workbook.close()


def test_custom_powerbi_export_zip_filters_tables_rows_and_includes_dax(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        config = {
            "target": "powerbi",
            "framework": "US_GAAP",
            "periods": ["FY2025-26"],
            "include_sections": {
                "pnl": True,
                "balance_sheet": False,
                "cash_flow": False,
                "ratios": True,
                "sanity_checks": False,
                "exceptions": False,
                "ledger_mapping": False,
                "audit_trail": False,
            },
            "selected_line_items": {"pnl": ["REVENUE", "GROSS_PROFIT"]},
            "selected_ratios": ["GROSS_MARGIN"],
            "hide_zero_rows": False,
            "powerbi_options": {
                "tables": ["fact_statements", "fact_ratios", "dim_periods"],
                "include_dax_guide": True,
                "include_schema_json": True,
            },
        }
        response = client.post(f"/api/runs/{run_id}/export/powerbi", json=config)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        assert response.headers["content-disposition"].endswith('-powerbi.zip"')

        with ZipFile(BytesIO(response.content), "r") as archive:
            names = set(archive.namelist())
            assert names == {
                "fact_statements.csv",
                "fact_ratios.csv",
                "dim_periods.csv",
                "dax_measures_guide.txt",
                "schema_manifest.json",
            }
            stmt_rows = list(
                csv.DictReader(StringIO(archive.read("fact_statements.csv").decode("utf-8")))
            )
            assert [row["canonical_code"] for row in stmt_rows] == ["REVENUE", "GROSS_PROFIT"]
            assert stmt_rows[0]["amount"] == "13500000"
            assert stmt_rows[0]["period"] == "FY2025-26"
            assert "Custom row selection applied" in stmt_rows[0]["custom_selection_note"]

            ratio_rows = list(
                csv.DictReader(StringIO(archive.read("fact_ratios.csv").decode("utf-8")))
            )
            assert len(ratio_rows) == 1
            assert ratio_rows[0]["ratio_code"] == "GROSS_MARGIN"

            dax = archive.read("dax_measures_guide.txt").decode("utf-8")
            assert "Gross Margin %" in dax
            assert "Current Ratio" in dax

            manifest = json.loads(archive.read("schema_manifest.json").decode("utf-8"))
            assert manifest["framework"] == "US_GAAP"
            assert manifest["periods"] == ["FY2025-26"]


def test_custom_export_rejects_empty_selection_and_invalid_period(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        bad_period = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={"target": "excel", "periods": ["FY1999-00"]},
        )
        assert bad_period.status_code == 422

        empty_excel = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "periods": ["FY2025-26"],
                "include_sections": {
                    "pnl": False,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": False,
                },
                "excel_options": {"include_cover_sheet": False},
            },
        )
        assert empty_excel.status_code == 422

        empty_pbi = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "tables": [],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                },
            },
        )
        assert empty_pbi.status_code == 422


def test_multi_period_run_preserves_checks_for_every_period(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        checks = payload["checks"]
        bs_checks = [check for check in checks if check["code"] == "BS_TALLY"]
        cf_checks = [check for check in checks if check["code"] == "CF_TIEOUT"]
        assert len(bs_checks) == 2
        assert len(cf_checks) == 2
        assert any("[FY2024-25]" in check["message"] for check in bs_checks)
        assert any("[FY2025-26]" in check["message"] for check in bs_checks)
        assert any("[FY2024-25]" in check["message"] for check in cf_checks)
        assert any("[FY2025-26]" in check["message"] for check in cf_checks)


def test_manual_mapping_override_reflected_in_custom_excel_and_powerbi_audit_trail(
    tmp_path: Path,
) -> None:
    fixture_path = FIXTURES_DIR / "indian_sme_tb_valid.csv"
    csv_bytes = fixture_path.read_bytes().replace(
        b"5601,Repairs and Maintenance", b"9999,Unclassified Service Fee"
    )
    with _client(tmp_path) as client:
        project = _create_project(client)
        upload = client.post(
            f"/api/projects/{project['id']}/runs",
            files={"file": ("unmapped_override.csv", BytesIO(csv_bytes), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        run_id = upload.json()["run"]["id"]

        patched = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={"overrides": {"Unclassified Service Fee": "OTHER_OPERATING_EXPENSES"}},
        )
        assert patched.status_code == 200, patched.text

        excel_resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "include_sections": {
                    "pnl": False,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": True,
                },
                "excel_options": {"include_cover_sheet": False},
            },
        )
        assert excel_resp.status_code == 200, excel_resp.text
        wb = load_workbook(BytesIO(excel_resp.content), data_only=False)
        audit = wb["Audit Trail"]
        matched_excel = [
            audit.cell(row, 4).value
            for row in range(5, audit.max_row + 1)
            if audit.cell(row, 3).value == "Unclassified Service Fee"
        ]
        wb.close()
        assert matched_excel == ["OTHER_OPERATING_EXPENSES"]

        pbi_resp = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "tables": ["fact_audit_trail"],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                },
            },
        )
        assert pbi_resp.status_code == 200, pbi_resp.text
        with ZipFile(BytesIO(pbi_resp.content), "r") as archive:
            audit_rows = list(
                csv.DictReader(StringIO(archive.read("fact_audit_trail.csv").decode("utf-8")))
            )
        matched_pbi = [
            row["mapped_key"]
            for row in audit_rows
            if row["ledger_name"] == "Unclassified Service Fee"
        ]
        assert matched_pbi == ["OTHER_OPERATING_EXPENSES"]


def test_mapping_split_allocations_unmapped_and_over_allocation(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        pnl_before = _statement(payload, "PROFIT_AND_LOSS", "FY2025-26")
        base_cogs = Decimal(_line(pnl_before, "COST_OF_GOODS_SOLD")["figure"]["value"]["amount"])
        base_opex = Decimal(
            _line(pnl_before, "OTHER_OPERATING_EXPENSES")["figure"]["value"]["amount"]
        )
        base_net = Decimal(_line(pnl_before, "NET_PROFIT")["figure"]["value"]["amount"])

        repairs_row = next(
            row
            for row in payload["trial_balance"]
            if row["account_name"] == "Repairs and Maintenance" and row["period"] == "FY2025-26"
        )
        repairs_amt = Decimal(repairs_row["debit"]["value"]["amount"]) - Decimal(
            repairs_row["credit"]["value"]["amount"]
        )

        # (a) 60% / 40% split between COGS and OTHER_OPERATING_EXPENSES
        split_resp = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={
                "allocations": {
                    "Repairs and Maintenance": [
                        {"canonical_key": "COST_OF_GOODS_SOLD", "percentage": "60"},
                        {"canonical_key": "OTHER_OPERATING_EXPENSES", "percentage": "40"},
                    ]
                }
            },
        )
        assert split_resp.status_code == 200, split_resp.text
        split_data = split_resp.json()
        pnl_split = _statement(split_data, "PROFIT_AND_LOSS", "FY2025-26")
        assert Decimal(_line(pnl_split, "COST_OF_GOODS_SOLD")["figure"]["value"]["amount"]) == (
            base_cogs + repairs_amt * Decimal("0.60")
        )
        assert Decimal(
            _line(pnl_split, "OTHER_OPERATING_EXPENSES")["figure"]["value"]["amount"]
        ) == (base_opex - repairs_amt * Decimal("0.60"))
        assert Decimal(_line(pnl_split, "NET_PROFIT")["figure"]["value"]["amount"]) == base_net

        alloc_check = next(
            chk for chk in split_data["checks"] if chk["code"] == "ALLOCATION_TOTAL"
        )
        assert alloc_check["passed"] is True
        bs_26 = next(
            chk
            for chk in split_data["checks"]
            if chk["code"] == "BS_TALLY" and "[FY2025-26]" in chk["message"]
        )
        assert bs_26["passed"] is True

        # Verify allocation_pct appears in custom Excel & Power BI audit trail exports.
        excel_resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "include_sections": {
                    "pnl": False,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": True,
                },
                "excel_options": {"include_cover_sheet": False},
            },
        )
        assert excel_resp.status_code == 200, excel_resp.text
        wb = load_workbook(BytesIO(excel_resp.content), data_only=False)
        audit = wb["Audit Trail"]
        excel_splits = [
            (audit.cell(r, 4).value, Decimal(str(audit.cell(r, 5).value)))
            for r in range(5, audit.max_row + 1)
            if audit.cell(r, 3).value == "Repairs and Maintenance"
        ]
        wb.close()
        assert excel_splits == [
            ("COST_OF_GOODS_SOLD", Decimal("0.6")),
            ("OTHER_OPERATING_EXPENSES", Decimal("0.4")),
        ]

        pbi_resp = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "tables": ["fact_audit_trail"],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                },
            },
        )
        assert pbi_resp.status_code == 200, pbi_resp.text
        with ZipFile(BytesIO(pbi_resp.content), "r") as archive:
            pbi_rows = list(
                csv.DictReader(StringIO(archive.read("fact_audit_trail.csv").decode("utf-8")))
            )
        pbi_splits = [
            (row["mapped_key"], row["allocation_pct"])
            for row in pbi_rows
            if row["ledger_name"] == "Repairs and Maintenance"
        ]
        assert pbi_splits == [
            ("COST_OF_GOODS_SOLD", "60"),
            ("OTHER_OPERATING_EXPENSES", "40"),
        ]

        # (b) Deselect all (allocations: []) marks account explicitly UNMAPPED.
        clear_resp = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={"allocations": {"Repairs and Maintenance": []}},
        )
        assert clear_resp.status_code == 200, clear_resp.text
        clear_data = clear_resp.json()
        repairs_map = next(
            m
            for m in clear_data["mappings"]
            if m["source_account_name"] == "Repairs and Maintenance"
        )
        assert repairs_map["status"] == "UNMAPPED"
        assert repairs_map["allocations"] == []
        assert any(
            m["source_account_name"] == "Repairs and Maintenance"
            for m in clear_data["unmapped_items"]
        )

        # (c) Over-allocation (100% + 100% = 200%) posts both w/o plugs & fails ALLOCATION_TOTAL.
        over_resp = client.patch(
            f"/api/runs/{run_id}/mappings",
            json={
                "allocations": {
                    "Repairs and Maintenance": [
                        {"canonical_key": "COST_OF_GOODS_SOLD", "percentage": "100"},
                        {"canonical_key": "OTHER_OPERATING_EXPENSES", "percentage": "100"},
                    ]
                }
            },
        )
        assert over_resp.status_code == 200, over_resp.text
        over_data = over_resp.json()
        pnl_over = _statement(over_data, "PROFIT_AND_LOSS", "FY2025-26")
        assert Decimal(_line(pnl_over, "COST_OF_GOODS_SOLD")["figure"]["value"]["amount"]) == (
            base_cogs + repairs_amt
        )
        assert Decimal(
            _line(pnl_over, "OTHER_OPERATING_EXPENSES")["figure"]["value"]["amount"]
        ) == base_opex
        alloc_fail = next(
            chk for chk in over_data["checks"] if chk["code"] == "ALLOCATION_TOTAL"
        )
        assert alloc_fail["passed"] is False
        assert "200%" in alloc_fail["message"]
        assert "Repairs and Maintenance" in alloc_fail["message"]
        bs_fail = next(
            chk
            for chk in over_data["checks"]
            if chk["code"] == "BS_TALLY" and "[FY2025-26]" in chk["message"]
        )
        assert bs_fail["passed"] is False


def test_excel_only_pnl_tab_print_headers_and_footers(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "include_sections": {
                    "pnl": True,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": False,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": False,
                },
                "excel_options": {
                    "include_cover_sheet": False,
                    "include_formulas": True,
                    "number_format": "INDIAN",
                    "freeze_panes": True,
                    "include_print_headers_footers": True,
                    "professional_sheet_names": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        wb = load_workbook(BytesIO(resp.content), data_only=False)
        assert wb.sheetnames == ["Profit & Loss"]
        ws = wb["Profit & Loss"]
        assert ws.oddHeader is not None
        assert ws.oddHeader.center.text == "Profit & Loss"
        assert "FY2025-26" in (ws.oddHeader.right.text or "")
        assert ws.oddFooter is not None
        assert "Balanciv" in (ws.oddFooter.left.text or "")
        assert ws.oddFooter.center.text == "Page &P of &N"
        assert ws.page_setup.orientation == ws.ORIENTATION_LANDSCAPE
        assert ws.page_setup.fitToWidth == 1
        for row in ws.iter_rows(values_only=True):
            for cell_val in row:
                if isinstance(cell_val, str):
                    assert "#REF!" not in cell_val
                    assert "StatementLine(" not in cell_val
        wb.close()


def test_excel_ratios_only_falls_back_to_exact_values_without_ref_errors(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        resp = client.post(
            f"/api/runs/{run_id}/export/excel",
            json={
                "target": "excel",
                "framework": "IND_AS",
                "periods": ["FY2025-26"],
                "include_sections": {
                    "pnl": False,
                    "balance_sheet": False,
                    "cash_flow": False,
                    "ratios": True,
                    "sanity_checks": False,
                    "exceptions": False,
                    "ledger_mapping": False,
                    "audit_trail": False,
                },
                "excel_options": {
                    "include_cover_sheet": False,
                    "include_formulas": True,
                    "professional_sheet_names": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        wb = load_workbook(BytesIO(resp.content), data_only=False)
        assert wb.sheetnames == ["Financial Ratios"]
        ws = wb["Financial Ratios"]
        assert ws.max_row >= 5
        for row in ws.iter_rows(min_row=5, values_only=True):
            for cell_val in row:
                if isinstance(cell_val, str):
                    assert "#REF!" not in cell_val
                    assert "StatementLine(" not in cell_val
                    assert not cell_val.startswith("=")
        wb.close()


def test_powerbi_upgraded_assets_and_raw_numeric_columns(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        resp = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "framework": "IFRS",
                "periods": ["FY2024-25", "FY2025-26"],
                "powerbi_options": {
                    "tables": [
                        "fact_pnl",
                        "fact_ratios",
                        "fact_checks",
                        "dim_accounts",
                        "dim_periods",
                        "dim_statement_lines",
                    ],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                    "include_star_schema_dims": True,
                    "include_dax_measures": True,
                    "include_power_query_script": True,
                    "include_relationships_manifest": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        with ZipFile(BytesIO(resp.content), "r") as archive:
            names = set(archive.namelist())
            assert {
                "fact_pnl.csv",
                "fact_ratios.csv",
                "fact_checks.csv",
                "dim_accounts.csv",
                "dim_periods.csv",
                "dim_statement_lines.csv",
                "dax_measures.dax",
                "load_balanciv.pq",
                "relationships.json",
                "README_POWERBI.txt",
            }.issubset(names)
            pnl_rows = list(csv.DictReader(StringIO(archive.read("fact_pnl.csv").decode("utf-8"))))
            assert pnl_rows
            for row in pnl_rows:
                if row["amount"]:
                    assert "," not in row["amount"]
                    assert "₹" not in row["amount"]
                    Decimal(row["amount"])
            dax_text = archive.read("dax_measures.dax").decode("utf-8")
            assert "Revenue" in dax_text
            pq_text = archive.read("load_balanciv.pq").decode("utf-8")
            assert "fact_pnl.csv" in pq_text
            rel_text = archive.read("relationships.json").decode("utf-8")
            assert "dim_statement_layout.line_key" in rel_text


def test_bundle_export_combines_independent_excel_and_powerbi_configs(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        resp = client.post(
            f"/api/runs/{run_id}/export/bundle",
            json={
                "excel": {
                    "framework": "IND_AS",
                    "periods": ["FY2025-26"],
                    "include_pnl": True,
                    "include_balance_sheet": False,
                    "include_cash_flow": False,
                    "include_ratios": False,
                    "include_checks": False,
                    "include_audit_trail": False,
                    "include_executive_summary": True,
                    "use_live_formulas": True,
                    "number_format_style": "indian",
                    "include_print_headers_footers": True,
                    "freeze_panes": True,
                },
                "powerbi": {
                    "framework": "US_GAAP",
                    "periods": ["FY2024-25", "FY2025-26"],
                    "include_pnl": False,
                    "include_balance_sheet": True,
                    "include_cash_flow": False,
                    "include_ratios": True,
                    "include_checks": False,
                    "include_audit_trail": True,
                    "include_star_schema_dims": True,
                    "include_dax_measures": True,
                    "include_power_query_script": True,
                    "include_relationships_manifest": True,
                },
            },
        )
        assert resp.status_code == 200, resp.text
        with ZipFile(BytesIO(resp.content), "r") as bundle:
            members = bundle.namelist()
            excel_members = [m for m in members if m.startswith("excel/") and m.endswith(".xlsx")]
            assert len(excel_members) == 1
            wb = load_workbook(BytesIO(bundle.read(excel_members[0])), data_only=False)
            assert wb.sheetnames == ["Executive Summary", "Profit & Loss"]
            wb.close()

            pbi_members = {m for m in members if m.startswith("powerbi/")}
            assert "powerbi/fact_balance_sheet.csv" in pbi_members
            assert "powerbi/fact_ratios.csv" in pbi_members
            assert "powerbi/fact_audit_trail.csv" in pbi_members
            assert "powerbi/fact_pnl.csv" not in pbi_members
            assert "powerbi/dax_measures.dax" in pbi_members
            assert "powerbi/load_balanciv.pq" in pbi_members
            assert "powerbi/relationships.json" in pbi_members

        # Empty Excel side inside bundle returns clean HTTP 422.
        empty_resp = client.post(
            f"/api/runs/{run_id}/export/bundle",
            json={
                "excel": {
                    "periods": ["FY2025-26"],
                    "include_pnl": False,
                    "include_balance_sheet": False,
                    "include_cash_flow": False,
                    "include_ratios": False,
                    "include_checks": False,
                    "include_audit_trail": False,
                    "include_executive_summary": False,
                },
                "powerbi": {
                    "periods": ["FY2025-26"],
                    "include_pnl": True,
                },
            },
        )
        assert empty_resp.status_code == 422


def test_powerbi_pro_export_endpoint_and_validation(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = _create_project(client)
        payload = _upload_fixture(client, str(project["id"]), "indian_sme_tb_valid.csv")
        run_id = payload["run"]["id"]

        # 1. Default Power BI Pro bundle (no body, default Indian FY month = 4).
        response = client.post(f"/api/runs/{run_id}/export/powerbi-pro")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        assert response.headers["content-disposition"].endswith('-powerbi-pro.zip"')

        with ZipFile(BytesIO(response.content), "r") as archive:
            names = set(archive.namelist())
            assert "semantic_model/definition/tables/dim_calendar.tmdl" in names
            assert "semantic_model/definition/tables/dim_statement_layout.tmdl" in names
            assert "semantic_model/definition/tables/_measures.tmdl" in names
            assert "fact_statements.csv" in names
            assert "fact_ratios.csv" in names
            assert "dim_accounts.csv" in names
            assert "dim_periods.csv" in names
            assert "fact_audit_trail.csv" in names

            calendar_tmdl = archive.read(
                "semantic_model/definition/tables/dim_calendar.tmdl"
            ).decode("utf-8")
            assert "MONTH([Date]) >= 4" in calendar_tmdl
            assert "sortByColumn: fy_start_year" in calendar_tmdl

            measures_tmdl = archive.read(
                "semantic_model/definition/tables/_measures.tmdl"
            ).decode("utf-8")
            assert "DIVIDE(" in measures_tmdl
            assert "fact_statements" not in measures_tmdl
            assert "fact_pnl[amount]" in measures_tmdl
            assert "fact_balance_sheet[amount]" in measures_tmdl
            assert "MAX(dim_periods[period_order])" in measures_tmdl
            assert "dim_periods[period_order]" in measures_tmdl
            assert "isHidden" in measures_tmdl
            assert "₹#,##0.00" in measures_tmdl
            assert "DATE(2023, 4, 1)" in calendar_tmdl
            assert "DATE(2028, 3, 31)" in calendar_tmdl
            assert "sortByColumn: month_num" in calendar_tmdl

            manifest = json.loads(archive.read("schema_manifest.json").decode("utf-8"))
            assert "semantic_model/definition/tables/dim_calendar.tmdl" in manifest["assets"]
            assert "semantic_model/apply_in_tmdl_view.tmdl" in manifest["assets"]
            assert all(k.endswith(".csv") for k in manifest["tables"])

        # 1b. Verify relationships.json, load_balanciv.pq, dax_measures.dax, CSVs, and README.
        rel_resp = client.post(
            f"/api/runs/{run_id}/export/powerbi-pro",
            json={
                "target": "powerbi",
                "periods": ["FY2024-25", "FY2025-26"],
                "powerbi_options": {
                    "tables": [
                        "fact_pnl",
                        "fact_balance_sheet",
                        "fact_cash_flow",
                        "fact_ratios",
                        "fact_audit_trail",
                        "dim_accounts",
                        "dim_periods",
                        "dim_statement_lines",
                    ],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                    "include_dax_measures": True,
                    "include_power_query_script": True,
                    "include_relationships_manifest": True,
                    "include_semantic_model_tmdl": True,
                },
            },
        )
        assert rel_resp.status_code == 200, rel_resp.text
        with ZipFile(BytesIO(rel_resp.content), "r") as archive:
            rel_payload = json.loads(archive.read("relationships.json").decode("utf-8"))
            rel_pairs = {
                (item["from"], item["to"], item["cardinality"])
                for item in rel_payload["relationships"]
            }
            # Clean single-path star/snowflake: dim_calendar -> dim_periods -> 5 fact tables.
            assert ("dim_calendar.date", "dim_periods.period_end_date", "1:*") in rel_pairs
            assert ("dim_periods.period", "fact_pnl.period", "1:*") in rel_pairs
            assert ("dim_periods.period", "fact_balance_sheet.period", "1:*") in rel_pairs
            assert ("dim_periods.period", "fact_cash_flow.period", "1:*") in rel_pairs
            assert ("dim_periods.period", "fact_ratios.period", "1:*") in rel_pairs
            assert ("dim_periods.period", "fact_audit_trail.period", "1:*") in rel_pairs
            assert all(
                not (frm == "dim_calendar.date" and to.startswith("fact_"))
                for frm, to, _card in rel_pairs
            )
            assert ("dim_statement_layout.line_key", "fact_pnl.canonical_code", "1:*") in rel_pairs
            assert (
                "dim_statement_layout.line_key",
                "fact_balance_sheet.canonical_code",
                "1:*",
            ) in rel_pairs
            assert (
                "dim_statement_layout.line_key",
                "fact_cash_flow.canonical_code",
                "1:*",
            ) in rel_pairs
            assert (
                "dim_accounts.account_code",
                "fact_audit_trail.account_code",
                "1:*",
            ) in rel_pairs
            assert all(k.endswith(".csv") for k in rel_payload["tables"])
            assert (
                "semantic_model/definition/tables/dim_calendar.tmdl"
                in rel_payload["assets"]
            )
            assert (
                "semantic_model/definition/tables/dim_statement_layout.tmdl"
                in rel_payload["assets"]
            )
            assert (
                "semantic_model/definition/tables/_measures.tmdl"
                in rel_payload["assets"]
            )
            assert "semantic_model/apply_in_tmdl_view.tmdl" in rel_payload["assets"]

            # Standalone per-table .pq files exist for all 8 exported CSV tables.
            expected_pq = {
                f"pq_queries/{tbl}.pq"
                for tbl in (
                    "fact_pnl",
                    "fact_balance_sheet",
                    "fact_cash_flow",
                    "fact_ratios",
                    "fact_audit_trail",
                    "dim_accounts",
                    "dim_periods",
                    "dim_statement_lines",
                )
            }
            assert expected_pq.issubset(set(archive.namelist()))
            sample_pq = archive.read("pq_queries/dim_accounts.pq").decode("utf-8")
            assert "PromoteAllScalars=false" in sample_pq
            assert '{"account_code", type text}' in sample_pq

            apply_script = archive.read("semantic_model/apply_in_tmdl_view.tmdl").decode("utf-8")
            assert apply_script.startswith("createOrReplace")
            assert "table dim_calendar" in apply_script
            assert "table _measures" in apply_script

            pq_text = archive.read("load_balanciv.pq").decode("utf-8")
            assert "Result = FolderPath" not in pq_text
            assert "PromoteAllScalars=true" not in pq_text
            assert "PromoteAllScalars=false" in pq_text
            assert "Table.TransformColumnTypes" in pq_text
            assert "Currency.Type" in pq_text
            assert "type date" in pq_text
            assert "period_start_date" in pq_text
            assert "period_end_date" in pq_text
            assert "period_order" in pq_text and "Int64.Type" in pq_text
            assert "allocation_pct" in pq_text and "type number" in pq_text
            assert '{"is_subtotal", type logical}' in pq_text
            assert '{"period_end_date", type date}' in pq_text
            assert '{"account_code", type text}' in pq_text

            dax_text = archive.read("dax_measures.dax").decode("utf-8")
            assert "fact_statements" not in dax_text
            assert "MAX(fact_ratios[value])" not in dax_text
            assert "SELECTEDVALUE(dim_periods[period_order])" not in dax_text
            assert "[Revenue] - [COGS]" in dax_text
            assert 'fact_balance_sheet[canonical_code] = "BORROWINGS"' in dax_text
            assert "MAX(dim_periods[period_order])" in dax_text
            assert "VAR LatestNetIncome =" in dax_text
            assert "IF(TotalEquity <= 0, BLANK(), DIVIDE(TotalDebt, TotalEquity))" in dax_text
            assert "IF(AvgEquity <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgEquity))" in dax_text
            assert "IF(AvgAssets <= 0, BLANK(), DIVIDE(LatestNetIncome, AvgAssets))" in dax_text
            assert "Free Cash Flow =" in dax_text
            assert "Net Working Capital =" in dax_text
            assert "Net Debt =" in dax_text
            assert "Cash Conversion Cycle (Days) =" in dax_text
            assert "Statement Amount =" in dax_text
            assert "ABS(PriorRev)" in dax_text

            audit_rows = list(
                csv.DictReader(StringIO(archive.read("fact_audit_trail.csv").decode("utf-8")))
            )
            assert audit_rows
            assert "period_end_date" in audit_rows[0]
            assert all(
                r["period_end_date"] in {"2025-03-31", "2026-03-31"} for r in audit_rows
            )

            periods_rows = list(
                csv.DictReader(StringIO(archive.read("dim_periods.csv").decode("utf-8")))
            )
            assert periods_rows[0]["period"] == "FY2024-25"
            assert periods_rows[0]["period_start_date"] == "2024-04-01"
            assert periods_rows[0]["period_end_date"] == "2025-03-31"
            assert periods_rows[1]["period_end_date"] == "2026-03-31"

            bs_rows = list(
                csv.DictReader(StringIO(archive.read("fact_balance_sheet.csv").decode("utf-8")))
            )
            assert all(row["period_end_date"] in {"2025-03-31", "2026-03-31"} for row in bs_rows)
            profit_bs = [r for r in bs_rows if r["canonical_code"] == "CURRENT_PERIOD_PROFIT"]
            assert profit_bs
            assert all(r["section"] == "Equity" for r in profit_bs)
            assert all(r["canonical_code"] != "PROFIT_AFTER_TAX" for r in bs_rows)

            cf_rows = list(
                csv.DictReader(StringIO(archive.read("fact_cash_flow.csv").decode("utf-8")))
            )
            cf_recon = [
                r
                for r in cf_rows
                if r["canonical_code"]
                in {"NET_CHANGE_IN_CASH", "OPENING_CASH", "CLOSING_CASH"}
            ]
            assert cf_recon
            assert all(r["section"] == "Cash Reconciliation" for r in cf_recon)

            ratio_rows = list(
                csv.DictReader(StringIO(archive.read("fact_ratios.csv").decode("utf-8")))
            )
            assert ratio_rows
            assert "denominator_basis" in ratio_rows[0]
            assert "period_end_date" in ratio_rows[0]
            bases = {r["denominator_basis"] for r in ratio_rows}
            assert "CLOSING_FALLBACK" in bases
            assert "AVERAGE" in bases
            for row in ratio_rows:
                if row["value"]:
                    assert len(row["value"]) <= 16
                if row["denominator_amount"]:
                    assert not row["denominator_amount"].endswith(".0")

            acct_rows = list(
                csv.DictReader(StringIO(archive.read("dim_accounts.csv").decode("utf-8")))
            )
            assert acct_rows
            assert {"account_code", "ledger_name", "normal_balance"} == set(acct_rows[0].keys())
            assert "mapped_key" not in acct_rows[0]
            acct_codes = [r["account_code"] for r in acct_rows]
            assert len(acct_codes) == len(set(acct_codes))

            stmt_line_rows = list(
                csv.DictReader(
                    StringIO(archive.read("dim_statement_lines.csv").decode("utf-8"))
                )
            )
            assert "display_order" in stmt_line_rows[0]
            assert "sign_multiplier" in stmt_line_rows[0]
            by_code = {row["line_code"]: row for row in stmt_line_rows}
            assert by_code["CURRENT_PERIOD_PROFIT"]["section"] == "Equity"
            assert by_code["NET_PROFIT"]["label"] == "Net Income"
            assert by_code["NET_PROFIT"]["is_subtotal"] == "true"
            assert by_code["CF_NET_PROFIT"]["label"] == "Net Profit for the Period"
            assert by_code["CF_NET_PROFIT"]["is_subtotal"] == "false"
            assert by_code["CF_INTEREST_ADD_BACK"]["label"] == "Finance Costs Added Back"
            assert by_code["CF_INTEREST_PAID"]["label"] == "Interest Paid"
            assert by_code["CASH_FROM_OPERATIONS"]["is_subtotal"] == "true"
            assert by_code["CASH_USED_INVESTING"]["is_subtotal"] == "true"
            assert by_code["CASH_FROM_FINANCING"]["is_subtotal"] == "true"
            assert by_code["OPENING_CASH"]["is_subtotal"] == "false"
            assert by_code["CLOSING_CASH"]["is_subtotal"] == "false"
            if "CASH_FROM_OPERATIONS" in by_code:
                assert (
                    by_code["CASH_FROM_OPERATIONS"]["label"]
                    == "Cash Flow from Operating Activities"
                )

            readme_text = archive.read("README_POWERBI.txt").decode("utf-8")
            assert "TMDL View" in readme_text
            assert "Preview features" not in readme_text
            assert "pq_queries/" in readme_text
            assert "Ind AS 7" in readme_text
            assert "apply_in_tmdl_view.tmdl" in readme_text
            assert "createOrReplace" in readme_text
            assert "fy_start_month=4" in readme_text

        # 2. Custom calendar-year query parameter (?fy_start_month=1).
        cal_resp = client.post(f"/api/runs/{run_id}/export/powerbi-pro?fy_start_month=1")
        assert cal_resp.status_code == 200, cal_resp.text
        with ZipFile(BytesIO(cal_resp.content), "r") as archive:
            calendar_tmdl = archive.read(
                "semantic_model/definition/tables/dim_calendar.tmdl"
            ).decode("utf-8")
            assert "MONTH([Date]) >= 1" in calendar_tmdl

        # 3. Existing /export/powerbi endpoint honors include_semantic_model_tmdl + fy_start_month.
        ext_resp = client.post(
            f"/api/runs/{run_id}/export/powerbi",
            json={
                "target": "powerbi",
                "periods": ["FY2025-26"],
                "powerbi_options": {
                    "tables": ["fact_statements"],
                    "include_dax_guide": False,
                    "include_schema_json": False,
                    "include_semantic_model_tmdl": True,
                    "fy_start_month": 7,
                },
            },
        )
        assert ext_resp.status_code == 200, ext_resp.text
        with ZipFile(BytesIO(ext_resp.content), "r") as archive:
            ext_names = set(archive.namelist())
            assert ext_names == {
                "fact_statements.csv",
                "semantic_model/apply_in_tmdl_view.tmdl",
                "semantic_model/definition/tables/_measures.tmdl",
                "semantic_model/definition/tables/dim_calendar.tmdl",
                "semantic_model/definition/tables/dim_statement_layout.tmdl",
            }
            cal_text = archive.read(
                "semantic_model/definition/tables/dim_calendar.tmdl"
            ).decode("utf-8")
            assert "MONTH([Date]) >= 7" in cal_text

        # 4. Invalid fy_start_month returns 4xx cleanly on both query param and body.
        for bad_month in (0, 13, -3):
            bad_query = client.post(
                f"/api/runs/{run_id}/export/powerbi-pro?fy_start_month={bad_month}"
            )
            assert bad_query.status_code == 422, bad_query.text

            bad_body = client.post(
                f"/api/runs/{run_id}/export/powerbi",
                json={
                    "target": "powerbi",
                    "periods": ["FY2025-26"],
                    "powerbi_options": {
                        "include_semantic_model_tmdl": True,
                        "fy_start_month": bad_month,
                    },
                },
            )
            assert bad_body.status_code == 422, bad_body.text

        # 5. Missing run returns 404.
        missing = client.post("/api/runs/does-not-exist/export/powerbi-pro")
        assert missing.status_code == 404
