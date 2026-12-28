"""Tests for PBIP + PBIR executive dashboard generation and visual schema binding."""

from __future__ import annotations

import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from fastapi.testclient import TestClient

from balanciv.api import create_app
from balanciv.exports.pbip_report import CANVAS_HEIGHT, CANVAS_WIDTH, CSV_TABLE_ORDER

FIXTURES_DIR = Path(__file__).parent / "fixtures"

_TMDL_COL_RE = re.compile(r"^\tcolumn\s+(?:'([^']+)'|([^\s]+))", re.MULTILINE)
_TMDL_MSR_RE = re.compile(r"^\tmeasure\s+(?:'([^']+)'|([^\s=]+))", re.MULTILINE)


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "balanciv-pbip.sqlite3"))


def _create_project_and_run(client: TestClient) -> str:
    proj = client.post(
        "/api/projects",
        json={
            "name": "PBIP Test Project",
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


def _extract_tmdl_schema(archive: ZipFile) -> dict[str, set[str]]:
    """Parse every exported table TMDL into {table_name: {columns_and_measures}}."""
    prefix = "pbip/Balanciv.SemanticModel/definition/tables/"
    schema: dict[str, set[str]] = {}
    for name in archive.namelist():
        if not (name.startswith(prefix) and name.endswith(".tmdl")):
            continue
        table_name = name[len(prefix) : -len(".tmdl")]
        text = archive.read(name).decode("utf-8")
        fields: set[str] = set()
        for match in _TMDL_COL_RE.finditer(text):
            fields.add(match.group(1) or match.group(2))
        for match in _TMDL_MSR_RE.finditer(text):
            fields.add(match.group(1) or match.group(2))
        schema[table_name] = fields
    return schema


def _collect_field_refs(node: Any) -> list[tuple[str, str]]:
    """Recursively collect every (Entity, Property) Column/Measure reference in visual.json."""
    refs: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key in ("Column", "Measure"):
            if key in node and isinstance(node[key], dict):
                spec = node[key]
                entity = (
                    spec.get("Expression", {}).get("SourceRef", {}).get("Entity")
                )
                prop = spec.get("Property")
                if isinstance(entity, str) and isinstance(prop, str):
                    refs.append((entity, prop))
        for val in node.values():
            refs.extend(_collect_field_refs(val))
    elif isinstance(node, list):
        for item in node:
            refs.extend(_collect_field_refs(item))
    return refs


def _boxes_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ax1, ay1 = a["x"], a["y"]
    ax2, ay2 = ax1 + a["width"], ay1 + a["height"]
    bx1, by1 = b["x"], b["y"]
    bx2, by2 = bx1 + b["width"], by1 + b["height"]
    return not (ax2 <= bx1 or bx2 <= ax1 or ay2 <= by1 or by2 <= ay1)


def test_powerbi_pro_default_omits_pbip_report(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)
        resp = client.post(f"/api/runs/{run_id}/export/powerbi-pro?include_report=false")
        assert resp.status_code == 200, resp.text
        with ZipFile(BytesIO(resp.content), "r") as archive:
            names = set(archive.namelist())
            assert not any(name.startswith("pbip/") for name in names)
            manifest = json.loads(archive.read("schema_manifest.json").decode("utf-8"))
            assert manifest["include_report"] is False


def test_powerbi_pro_with_report_validates_pbip_pbir_layout_and_bindings(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        run_id = _create_project_and_run(client)
        resp = client.post(
            f"/api/runs/{run_id}/export/powerbi-pro?fy_start_month=4&include_report=true"
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"] == "application/zip"

        with ZipFile(BytesIO(resp.content), "r") as archive:
            names = set(archive.namelist())

            # Zero UTF-8 BOM across all text/JSON/TMDL files in the archive.
            for name in names:
                raw = archive.read(name)
                assert not raw.startswith(b"\xef\xbb\xbf"), f"Unexpected UTF-8 BOM in {name}"

            # All 8 CSV tables referenced by PBIP M partitions are present in ZIP root.
            for tbl in CSV_TABLE_ORDER:
                assert f"{tbl}.csv" in names

            # Core PBIP & Semantic Model structure.
            required = {
                "pbip/Balanciv.pbip",
                "pbip/Balanciv.SemanticModel/definition.pbism",
                "pbip/Balanciv.SemanticModel/definition/database.tmdl",
                "pbip/Balanciv.SemanticModel/definition/model.tmdl",
                "pbip/Balanciv.SemanticModel/definition/expressions.tmdl",
                "pbip/Balanciv.SemanticModel/definition/relationships.tmdl",
                "pbip/Balanciv.Report/definition.pbir",
                "pbip/Balanciv.Report/definition/version.json",
                "pbip/Balanciv.Report/StaticResources/RegisteredResources/balanciv_executive_theme.json",
                "pbip/Balanciv.Report/definition/report.json",
                "pbip/Balanciv.Report/definition/pages/pages.json",
            }
            assert required.issubset(names)

            pbip_doc = json.loads(archive.read("pbip/Balanciv.pbip").decode("utf-8"))
            assert pbip_doc["version"] == "1.0"
            assert pbip_doc["artifacts"][0]["report"]["path"] == "Balanciv.Report"

            pbism = json.loads(
                archive.read("pbip/Balanciv.SemanticModel/definition.pbism").decode("utf-8")
            )
            assert pbism["version"] == "4.2"

            pbir = json.loads(
                archive.read("pbip/Balanciv.Report/definition.pbir").decode("utf-8")
            )
            assert pbir["version"] == "4.0"
            assert pbir["datasetReference"]["byPath"]["path"] == "../Balanciv.SemanticModel"

            theme = json.loads(
                archive.read(
                    "pbip/Balanciv.Report/StaticResources/RegisteredResources/"
                    "balanciv_executive_theme.json"
                ).decode("utf-8")
            )
            assert theme["dataColors"][0] == "#1E3A8A"
            assert theme["good"] == "#059669"
            assert theme["bad"] == "#DC2626"

            expr_tmdl = archive.read(
                "pbip/Balanciv.SemanticModel/definition/expressions.tmdl"
            ).decode("utf-8")
            assert "expression FolderPath =" in expr_tmdl

            rels_tmdl = archive.read(
                "pbip/Balanciv.SemanticModel/definition/relationships.tmdl"
            ).decode("utf-8")
            assert "fromColumn: dim_periods.period_end_date" in rels_tmdl
            assert "toColumn: dim_calendar.date" in rels_tmdl
            assert "fromColumn: fact_audit_trail.account_code" in rels_tmdl
            assert "toColumn: dim_accounts.account_code" in rels_tmdl

            manifest = json.loads(archive.read("schema_manifest.json").decode("utf-8"))
            assert manifest["include_report"] is True
            assert "pbip/Balanciv.pbip" in manifest["assets"]

            # Parse every TMDL table schema to cross-check every single visual.json binding.
            tmdl_schema = _extract_tmdl_schema(archive)
            assert len(tmdl_schema) == 11

            # Validate pages.json + all 3 pages + every visual.json.
            pages_meta = json.loads(
                archive.read("pbip/Balanciv.Report/definition/pages/pages.json").decode("utf-8")
            )
            assert "$schema" in pages_meta
            assert pages_meta["pageOrder"] == [
                "exec_overview",
                "financial_statements",
                "ratios_audit",
            ]

            for page_id in pages_meta["pageOrder"]:
                page_json_path = f"pbip/Balanciv.Report/definition/pages/{page_id}/page.json"
                page_def = json.loads(archive.read(page_json_path).decode("utf-8"))
                assert "$schema" in page_def
                assert page_def["width"] == CANVAS_WIDTH
                assert page_def["height"] == CANVAS_HEIGHT

                vis_prefix = f"pbip/Balanciv.Report/definition/pages/{page_id}/visuals/"
                vis_paths = [
                    n for n in names if n.startswith(vis_prefix) and n.endswith("/visual.json")
                ]
                assert vis_paths, f"No visuals found for page {page_id}"

                boxes: list[tuple[str, dict[str, Any]]] = []
                for vpath in vis_paths:
                    vdoc = json.loads(archive.read(vpath).decode("utf-8"))
                    assert "$schema" in vdoc, f"Missing $schema in {vpath}"
                    pos = vdoc["position"]
                    assert pos["x"] >= 0 and pos["y"] >= 0
                    assert pos["x"] + pos["width"] <= CANVAS_WIDTH, f"Overflow X in {vpath}"
                    assert pos["y"] + pos["height"] <= CANVAS_HEIGHT, f"Overflow Y in {vpath}"
                    boxes.append((vpath, pos))

                    # Verify every single (Entity, Property) exists verbatim in TMDL!
                    for entity, prop in _collect_field_refs(vdoc):
                        assert entity in tmdl_schema, f"Unknown table {entity!r} in {vpath}"
                        assert (
                            prop in tmdl_schema[entity]
                        ), f"Unknown field {entity}[{prop}] in {vpath}"

                # Zero overlapping sibling bounding boxes on this page.
                for i in range(len(boxes)):
                    for j in range(i + 1, len(boxes)):
                        name_a, box_a = boxes[i]
                        name_b, box_b = boxes[j]
                        assert not _boxes_overlap(
                            box_a, box_b
                        ), f"Overlapping visuals on {page_id}: {name_a} vs {name_b}"

            # Check README_POWERBI.txt includes 3-step PBIP quick start when emitted.
            rel_resp = client.post(
                f"/api/runs/{run_id}/export/powerbi-pro?include_report=true",
                json={
                    "target": "powerbi",
                    "periods": ["FY2025-26"],
                    "powerbi_options": {
                        "tables": list(CSV_TABLE_ORDER),
                        "include_relationships_manifest": True,
                        "include_semantic_model_tmdl": True,
                        "include_report": True,
                    },
                },
            )
            assert rel_resp.status_code == 200, rel_resp.text
            with ZipFile(BytesIO(rel_resp.content), "r") as r_archive:
                readme = r_archive.read("README_POWERBI.txt").decode("utf-8")
                assert "pbip\\Balanciv.pbip" in readme
                assert "Edit Parameters" in readme
                rels_json = json.loads(r_archive.read("relationships.json").decode("utf-8"))
                assert rels_json["include_report"] is True
                assert "pbip/Balanciv.pbip" in rels_json["assets"]
