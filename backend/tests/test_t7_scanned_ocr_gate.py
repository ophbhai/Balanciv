"""End-to-end regression tests for live scanned-PDF OCR wiring and hard export gate."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.db.audit import verify_chain
from balanciv.extractors.ocr_bridge import compute_live_ocr_verification
from balanciv.governor import ResourceGovernor, SystemMetrics
from balanciv.kernel.ids import canonical_json
from balanciv_ocr import LocalOcrClient

_T7_PDF = Path(r"C:\Users\hp\Downloads\files\T7_VI_Statements_scanned.pdf")


class _StaticMetrics:
    def __init__(self, avail_mb: int) -> None:
        self._avail_mb = avail_mb

    def read(self) -> SystemMetrics:
        return SystemMetrics(
            total_ram_mb=8192,
            available_ram_mb=self._avail_mb,
            cpu_cores=8,
            disk_free_mb=10000,
        )


def test_t7_scanned_pdf_live_upload_uses_balanciv_ocr_and_blocks_export(tmp_path: Path) -> None:
    if not _T7_PDF.exists():
        pytest.skip(f"Fixture not found: {_T7_PDF}")

    db_path = tmp_path / "t7_live.db"
    app = create_app(db_path)
    app.state.ocr_client = LocalOcrClient(
        db_path,
        tmp_path / "ocr_store",
        governor=ResourceGovernor(metrics_provider=_StaticMetrics(4096)),
        enable_o3_o7=True,
    )

    with TestClient(app) as client:
        proj_resp = client.post(
            "/api/projects",
            json={
                "name": "T7 Scanned Audit",
                "entity_name": "Vodafone Idea Ltd",
                "default_framework": "IND_AS_SCH_III",
            },
        )
        assert proj_resp.status_code == 201
        project_id = proj_resp.json()["id"]

        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": (_T7_PDF.name, _T7_PDF.read_bytes(), "application/pdf")},
        )
        assert upload.status_code == 201, upload.text
        payload = upload.json()
        run_meta = payload["run"]
        run_id = run_meta["id"]
        job_id = run_meta["ocr_job_id"]

        assert run_meta["source_format"] == "PDF_SCANNED"
        assert isinstance(job_id, str) and job_id.startswith("ocr_")
        assert run_meta["ocr_export_blocked"] is True
        assert (run_meta["ocr_v0_count"] > 0) or (run_meta["ocr_open_flag_count"] > 0)
        assert run_meta["ocr_workbench_url"] == f"/api/ocr/jobs/{job_id}/workbench"

        # Garbled labels or unresolved OCR warnings must be surfaced honestly.
        exc_codes = {e["code"] for e in payload["audit_exceptions"]}
        assert "UNRESOLVED_AT_APPROVAL" in exc_codes

        # Workbench exposes persisted tables, cells, and open flags for human review.
        wb_resp = client.get(run_meta["ocr_workbench_url"])
        assert wb_resp.status_code == 200
        wb = wb_resp.json()
        assert len(wb["tables"]) >= 1
        assert any(f["state"] == "OPEN" for f in wb["flags"])

        # Hard verification gate blocks ALL final export routes with ERR-012.
        valid_period = (
            payload["trial_balance"][0]["period"] if payload.get("trial_balance") else "31-Mar-26"
        )
        export_body = {"periods": [valid_period]}
        for method, url, json_body in (
            ("GET", f"/api/runs/{run_id}/export/xlsx", None),
            ("POST", f"/api/runs/{run_id}/export/excel", export_body),
            ("POST", f"/api/runs/{run_id}/export/powerbi", export_body),
            ("POST", f"/api/runs/{run_id}/export/powerbi-pro", None),
        ):
            if method == "GET":
                exp = client.get(url)
            elif json_body is not None:
                exp = client.post(url, json=json_body)
            else:
                exp = client.post(url)
            assert exp.status_code == 422, f"{method} {url} unexpectedly returned {exp.status_code}"
            err = exp.json()["error"]
            assert err["code"] == "ERR-012"
            assert err["flag_code"] == "UNRESOLVED_AT_APPROVAL"
            assert err["workbench_url"] == f"/api/ocr/jobs/{job_id}/workbench"

    db = Database(db_path)
    with db._connection() as con:
        assert verify_chain(con) is None


def test_two_round_o7_resolves_slip_to_v3_and_keeps_ambiguous_v0(tmp_path: Path) -> None:
    db_path = tmp_path / "o7_gate.db"
    db = Database(db_path)
    client = LocalOcrClient(
        db_path,
        tmp_path / "ocr_store",
        governor=ResourceGovernor(metrics_provider=_StaticMetrics(4096)),
        enable_o3_o7=True,
    )

    job_id = "ocr_test_o7_gate"
    tbl_id = "tbl_o7_1"
    cid_slip = "cell_slip"
    cid_b = "cell_b"
    cid_tot = "cell_tot"
    cid_amb = "cell_amb"
    now = "2026-12-28T00:00:00+00:00"

    with db._connection() as con:
        con.execute(
            "INSERT INTO ocr_job (id, document_id, state, profile, priority, "
            "created_at, engine_set_json) "
            "VALUES (?, 'doc_o7', 'PARTIAL_NEEDS_HUMAN', 'standard', 'interactive', ?, '{}')",
            (job_id, now),
        )
        con.execute(
            "INSERT INTO ocr_page (job_id, page_no, route, state, image_sha256, attempts) "
            "VALUES (?, 1, 'ocr', 'PAGE_RESOLVED_WITH_FLAGS', '00', 1)",
            (job_id,),
        )
        con.execute(
            "INSERT INTO ocr_table (id, job_id, page_no, bbox_json, structure_confidence, "
            "round, version) VALUES (?, ?, 1, '[0,0,100,100]', 0.9, 0, 1)",
            (tbl_id, job_id),
        )
        # Slip cell: OCR top-1 read 180 instead of 100 (digit confusion alt 100).
        con.execute(
            "INSERT INTO ocr_cell (table_id, cell_id, row, col, bbox_json, text_top1, "
            "conf_top1, candidates_json, verification_level, final_text, final_source) "
            "VALUES (?, ?, 1, 2, '[0,0,10,10]', '180', 0.82, ?, 'V0', '180', 'rapidocr')",
            (
                tbl_id,
                cid_slip,
                canonical_json(
                    [
                        {"engine": "rapidocr", "text": "180", "confidence": 0.82},
                        {"engine": "o6_conf", "text": "100", "confidence": 0.55},
                    ]
                ),
            ),
        )
        con.execute(
            "INSERT INTO ocr_cell (table_id, cell_id, row, col, bbox_json, text_top1, "
            "conf_top1, candidates_json, verification_level, final_text, final_source) "
            "VALUES (?, ?, 2, 2, '[0,10,10,20]', '200', 0.99, ?, 'V2', '200', 'rapidocr')",
            (
                tbl_id,
                cid_b,
                canonical_json([{"engine": "rapidocr", "text": "200", "confidence": 0.99}]),
            ),
        )
        con.execute(
            "INSERT INTO ocr_cell (table_id, cell_id, row, col, bbox_json, text_top1, "
            "conf_top1, candidates_json, verification_level, final_text, final_source) "
            "VALUES (?, ?, 3, 2, '[0,20,10,30]', '300', 0.99, ?, 'V2', '300', 'rapidocr')",
            (
                tbl_id,
                cid_tot,
                canonical_json([{"engine": "rapidocr", "text": "300", "confidence": 0.99}]),
            ),
        )
        # Unrelated ambiguous cell with no arithmetic constraint.
        con.execute(
            "INSERT INTO ocr_cell (table_id, cell_id, row, col, bbox_json, text_top1, "
            "conf_top1, candidates_json, verification_level, final_text, final_source) "
            "VALUES (?, ?, 4, 2, '[0,30,10,40]', '450', 0.71, ?, 'V0', '450', 'rapidocr')",
            (
                tbl_id,
                cid_amb,
                canonical_json([{"engine": "rapidocr", "text": "450", "confidence": 0.71}]),
            ),
        )
        for cid in (cid_slip, cid_amb):
            con.execute(
                "INSERT INTO ocr_flag (id, job_id, scope, target_id, code, severity, "
                "detail_json, created_at, state) "
                "VALUES (?, ?, 'CELL', ?, 'LOW_CONF', 'WARNING', '{}', ?, 'OPEN')",
                (f"flg_{cid}", job_id, cid, now),
            )

    res = client.resolve(
        job_id,
        [
            {
                "id": "sum_1",
                "terms": [(cid_slip, 1), (cid_b, 1), (cid_tot, -1)],
                "expected_minor": 0,
                "tolerance_minor": 0,
                "hypothesis": False,
            }
        ],
        round_num=1,
    )
    assert res.report.v3_count >= 1
    assert res.report.v0_count >= 1

    with db._connection() as con:
        slip_row = con.execute(
            "SELECT verification_level, final_text, final_source FROM ocr_cell WHERE cell_id = ?",
            (cid_slip,),
        ).fetchone()
        assert slip_row is not None
        assert slip_row["verification_level"] == "V3"
        assert slip_row["final_text"] == "100"
        assert slip_row["final_source"] == "o7_resolver"

        slip_flag = con.execute(
            "SELECT state FROM ocr_flag WHERE target_id = ?", (cid_slip,)
        ).fetchone()
        assert slip_flag is not None and slip_flag["state"] == "RESOLVED"

        amb_row = con.execute(
            "SELECT verification_level FROM ocr_cell WHERE cell_id = ?", (cid_amb,)
        ).fetchone()
        assert amb_row is not None and amb_row["verification_level"] == "V0"

        amb_flag = con.execute(
            "SELECT state FROM ocr_flag WHERE target_id = ?", (cid_amb,)
        ).fetchone()
        assert amb_flag is not None and amb_flag["state"] == "OPEN"

    live = compute_live_ocr_verification(str(db_path), job_id)
    assert live is not None
    assert live["export_blocked"] is True
    assert live["v3_count"] >= 1
    assert live["v0_count"] >= 1
    assert live["open_flag_count"] >= 1
