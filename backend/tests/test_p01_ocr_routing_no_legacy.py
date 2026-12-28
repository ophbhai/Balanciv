"""P0.1 regression tests: eliminate legacy ocr_pdf.py fallback on recompute & merged uploads."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import balanciv.engine.ingest.ocr_pdf as legacy_ocr_pdf
from balanciv.api.app import _process_run_record, create_app
from balanciv.db import Database
from balanciv.engine.model import AccountingFramework
from balanciv.governor import ResourceGovernor, SystemMetrics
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


def _forbid_legacy_ocr(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("Legacy engine/ingest/ocr_pdf.py MUST NOT be called in P0.1 paths.")


def test_p01_recompute_and_post_unlock_export_stay_on_balanciv_ocr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not _T7_PDF.exists():
        pytest.skip(f"Fixture not found: {_T7_PDF}")

    monkeypatch.setattr(legacy_ocr_pdf, "run_scanned_pdf_ocr", _forbid_legacy_ocr)

    db_path = tmp_path / "p01_recompute.db"
    app = create_app(db_path)
    app.state.ocr_client = LocalOcrClient(
        db_path,
        tmp_path / "ocr_store",
        governor=ResourceGovernor(metrics_provider=_StaticMetrics(4096)),
        enable_o3_o7=True,
    )

    with TestClient(app) as client:
        project_id = client.post(
            "/api/projects",
            json={
                "name": "P0.1 Scanned Recompute",
                "entity_name": "Vodafone Idea Ltd",
                "default_framework": "IND_AS_SCH_III",
            },
        ).json()["id"]

        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": (_T7_PDF.name, _T7_PDF.read_bytes(), "application/pdf")},
        )
        assert upload.status_code == 201, upload.text
        run_meta = upload.json()["run"]
        run_id = run_meta["id"]
        job_id = run_meta["ocr_job_id"]
        assert run_meta["source_format"] == "PDF_SCANNED"
        assert run_meta["ocr_export_blocked"] is True

        # Recompute via PATCH /framework must reuse the existing balanciv_ocr job.
        recomp = client.patch(
            f"/api/runs/{run_id}/framework",
            json={"framework": "IFRS"},
        )
        assert recomp.status_code == 200, recomp.text
        recomp_meta = recomp.json()["run"]
        assert recomp_meta["ocr_job_id"] == job_id
        assert recomp_meta["ocr_export_blocked"] is True

        # Still blocked before human resolution with ERR-012 / UNRESOLVED_AT_APPROVAL.
        blocked_exp = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert blocked_exp.status_code == 422
        err = blocked_exp.json()["error"]
        assert err["code"] == "ERR-012"
        assert err["flag_code"] == "UNRESOLVED_AT_APPROVAL"
        assert err["workbench_url"] == f"/api/ocr/jobs/{job_id}/workbench"

        # Simulate maker-checker resolution of all open flags & V0 cells on the persisted OCR job.
        db = Database(db_path)
        with db._connection() as con:
            job_count_before = con.execute("SELECT COUNT(*) FROM ocr_job").fetchone()[0]
            assert job_count_before == 1
            con.execute(
                "UPDATE ocr_cell SET verification_level = 'M', final_source = 'manual' "
                "WHERE table_id IN (SELECT id FROM ocr_table WHERE job_id = ?) "
                "AND verification_level = 'V0'",
                (job_id,),
            )
            con.execute(
                "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = 'checker_bob' "
                "WHERE job_id = ? AND state = 'OPEN'",
                (job_id,),
            )
            con.execute(
                "UPDATE ocr_job SET state = 'COMPLETE' WHERE id = ?",
                (job_id,),
            )

        refreshed = client.get(f"/api/runs/{run_id}")
        assert refreshed.status_code == 200
        assert refreshed.json()["run"]["ocr_export_blocked"] is False
        assert refreshed.json()["run"]["ocr_v0_count"] == 0
        assert refreshed.json()["run"]["ocr_open_flag_count"] == 0

        # Post-unlock export succeeds without invoking legacy ocr_pdf.py or creating a new job.
        exported = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert exported.status_code == 200, exported.text
        wb = load_workbook(BytesIO(exported.content))
        assert len(wb.sheetnames) >= 1

        with db._connection() as con:
            job_count_after = con.execute("SELECT COUNT(*) FROM ocr_job").fetchone()[0]
            assert job_count_after == 1


def test_p01_merged_upload_with_scanned_pdf_uses_balanciv_ocr_never_legacy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not _T7_PDF.exists():
        pytest.skip(f"Fixture not found: {_T7_PDF}")

    monkeypatch.setattr(legacy_ocr_pdf, "run_scanned_pdf_ocr", _forbid_legacy_ocr)

    db_path = tmp_path / "p01_merged.db"
    app = create_app(db_path)
    app.state.ocr_client = LocalOcrClient(
        db_path,
        tmp_path / "ocr_store",
        governor=ResourceGovernor(metrics_provider=_StaticMetrics(4096)),
        enable_o3_o7=True,
    )

    companion_csv = (
        b"account_code,account_name,period,debit (in Crores),credit (in Crores)\n"
        b"4001,Revenue from Operations,FY2023-24,0,100.00\n"
        b"1001,Cash and Cash Equivalents,FY2023-24,100.00,0\n"
    )

    with TestClient(app) as client:
        project_id = client.post(
            "/api/projects",
            json={
                "name": "P0.1 Merged Scanned",
                "entity_name": "Vodafone Idea Ltd",
                "default_framework": "IND_AS_SCH_III",
            },
        ).json()["id"]

        upload = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("companion_fy24.csv", companion_csv, "text/csv")),
                ("files", (_T7_PDF.name, _T7_PDF.read_bytes(), "application/pdf")),
            ],
        )
        assert upload.status_code == 201, upload.text
        run_meta = upload.json()["run"]
        run_id = run_meta["id"]
        job_id = run_meta["ocr_job_id"]
        assert run_meta["source_format"] == "MERGED"
        assert isinstance(job_id, str) and job_id.startswith("ocr_")
        assert run_meta["ocr_export_blocked"] is True

        # Export must be blocked with ERR-012 / UNRESOLVED_AT_APPROVAL.
        exp = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert exp.status_code == 422
        err = exp.json()["error"]
        assert err["code"] == "ERR-012"
        assert err["flag_code"] == "UNRESOLVED_AT_APPROVAL"
        assert err["workbench_url"] == f"/api/ocr/jobs/{job_id}/workbench"

        # Recomputing merged run keeps the same OCR job and never invokes legacy ocr_pdf.py.
        recomp = client.patch(
            f"/api/runs/{run_id}/framework",
            json={"framework": "US_GAAP"},
        )
        assert recomp.status_code == 200, recomp.text
        assert recomp.json()["run"]["ocr_job_id"] == job_id


def test_p01_process_run_record_without_existing_job_uses_local_ocr_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not _T7_PDF.exists():
        pytest.skip(f"Fixture not found: {_T7_PDF}")

    monkeypatch.setattr(legacy_ocr_pdf, "run_scanned_pdf_ocr", _forbid_legacy_ocr)

    db_path = tmp_path / "p01_direct.db"
    db = Database(db_path)
    ocr_client = LocalOcrClient(
        db_path,
        tmp_path / "ocr_store",
        governor=ResourceGovernor(metrics_provider=_StaticMetrics(4096)),
        enable_o3_o7=True,
    )
    proj = db.create_project(
        name="Direct",
        entity_name="Test Entity",
        default_framework="IND_AS_SCH_III",
    )
    rec = db.create_run(
        project_id=proj["id"],
        source_filename=_T7_PDF.name,
        file_type="pdf",
        framework="IND_AS_SCH_III",
        raw_input_bytes=_T7_PDF.read_bytes(),
        result_json="{}",
    )
    result = _process_run_record(
        rec,
        framework=AccountingFramework.IND_AS_SCH_III,
        allocations={},
        ocr_client=ocr_client,
    )
    assert result.source_format == "PDF_SCANNED"
    assert result.ocr_verification is not None
    assert str(result.ocr_verification["ocr_job_id"]).startswith("ocr_")
    assert result.ocr_verification["export_blocked"] is True
