"""End-to-end coverage for the Phase 1 local HTTP API and SQLite store."""

from __future__ import annotations

import sqlite3
from io import BytesIO
from pathlib import Path
from typing import Any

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
        assert all(check["passed"] for check in checks), checks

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
        assert all(check["passed"] for check in updated["checks"])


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
