"""Unit and API tests for Module 3.1: Multi-File Merge & Multi-Period Consolidation."""

from __future__ import annotations

import csv
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from balanciv.api import create_app
from balanciv.engine.ingest import (
    MergedSourceFile,
    MergeValidationError,
    aggregate_same_period_balances,
    ingest_merged_files,
)
from balanciv.engine.ingest import merge as merge_module
from balanciv.engine.model import SourceRef, ledger_row_from_text
from balanciv.engine.money import Currency, Scale

FIXTURES_DIR = Path(__file__).parent / "fixtures"
VALID_CSV = FIXTURES_DIR / "indian_sme_tb_valid.csv"


def _split_valid_fixture_by_period() -> tuple[bytes, bytes]:
    text = VALID_CSV.read_text(encoding="utf-8")
    reader = csv.reader(StringIO(text))
    header = next(reader)
    fy25_rows: list[list[str]] = []
    fy26_rows: list[list[str]] = []
    for row in reader:
        if row[1] == "FY2024-25":
            fy25_rows.append(row)
        elif row[1] == "FY2025-26":
            fy26_rows.append(row)

    def _encode_csv(rows: list[list[str]]) -> bytes:
        buf = StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        return buf.getvalue().encode("utf-8")

    return _encode_csv(fy25_rows), _encode_csv(fy26_rows)


def _csv_bytes_to_xlsx_bytes(csv_bytes: bytes) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    reader = csv.reader(StringIO(csv_bytes.decode("utf-8")))
    for row in reader:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_same_period_pair() -> tuple[bytes, bytes]:
    header = [
        "data_classification",
        "fiscal_year",
        "account_code",
        "account_name",
        "account_type",
        "currency",
        "debit_FY25",
        "credit_FY25",
        "debit_FY26",
        "credit_FY26",
    ]
    ho_rows = [
        [
            "SYNTHETIC", "FY2024-25", "1001", "Cash and Cash Equivalents",
            "Asset", "INR", "600", "0", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "3001", "Share Capital",
            "Equity", "INR", "0", "600", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "5501", "Other Operating Expenses",
            "Expense", "INR", "250", "0", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "4001", "Revenue from Operations",
            "Revenue", "INR", "0", "250", "0", "0",
        ],
    ]
    branch_rows = [
        [
            "SYNTHETIC", "FY2024-25", "1001", "Cash and Cash Equivalents",
            "Asset", "INR", "400", "0", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "3001", "Share Capital",
            "Equity", "INR", "0", "400", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "5501", "Other Operating Expenses",
            "Expense", "INR", "150", "0", "0", "0",
        ],
        [
            "SYNTHETIC", "FY2024-25", "4001", "Revenue from Operations",
            "Revenue", "INR", "0", "150", "0", "0",
        ],
    ]

    def _to_csv(rows: list[list[str]]) -> bytes:
        buf = StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        return buf.getvalue().encode("utf-8")

    return _to_csv(ho_rows), _to_csv(branch_rows)


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "balanciv-merge-test.sqlite3"))


def _create_project(client: TestClient) -> dict[str, Any]:
    resp = client.post(
        "/api/projects",
        json={
            "name": "Merge Test Project",
            "entity_name": "Balanciv Consolidated Co.",
            "default_framework": "IND_AS_SCH_III",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_engine_merge_cross_period_and_same_period_provenance() -> None:
    fy25_csv, fy26_csv = _split_valid_fixture_by_period()
    fy26_xlsx = _csv_bytes_to_xlsx_bytes(fy26_csv)
    result = ingest_merged_files(
        [
            MergedSourceFile(filename="FY2024-25.csv", content=fy25_csv),
            MergedSourceFile(filename="FY2025-26.xlsx", content=fy26_xlsx),
        ]
    )
    assert result.periods == ("FY2024-25", "FY2025-26")
    assert result.source_filenames == ("FY2024-25.csv", "FY2025-26.xlsx")
    assert result.currency is Currency.INR
    assert result.scale is Scale.UNITS
    file_names = {row.source_ref.file_name for row in result.rows}
    assert file_names == {"FY2024-25.csv", "FY2025-26.xlsx"}

    ho_csv, branch_csv = _make_same_period_pair()
    same = ingest_merged_files(
        [
            MergedSourceFile(filename="HeadOffice_FY25.csv", content=ho_csv),
            MergedSourceFile(filename="Branch_FY25.csv", content=branch_csv),
        ]
    )
    consolidated = aggregate_same_period_balances(same.rows)
    cash_row = next(r for r in consolidated if r.account_name == "Cash and Cash Equivalents")
    assert cash_row.debit.value is not None
    assert cash_row.debit.value.amount == Decimal("1000")
    assert {src.file_name for src in cash_row.debit.source_refs} == {
        "HeadOffice_FY25.csv",
        "Branch_FY25.csv",
    }
    assert all(src.row == 1 for src in cash_row.debit.source_refs)


def test_engine_merge_rejects_invalid_inputs_and_scale_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fy25_csv, fy26_csv = _split_valid_fixture_by_period()
    with pytest.raises(MergeValidationError, match="At least 2"):
        ingest_merged_files([MergedSourceFile(filename="only_one.csv", content=fy25_csv)])

    with pytest.raises(MergeValidationError, match="empty"):
        ingest_merged_files(
            [
                MergedSourceFile(filename="a.csv", content=fy25_csv),
                MergedSourceFile(filename="b.csv", content=b""),
            ]
        )

    with pytest.raises(MergeValidationError, match="Unsupported file extension"):
        ingest_merged_files(
            [
                MergedSourceFile(filename="a.csv", content=fy25_csv),
                MergedSourceFile(filename="b.txt", content=b"invalid"),
            ]
        )

    usd_csv = fy26_csv.replace(b",INR,", b",USD,")
    with pytest.raises(MergeValidationError, match="Conflicting currencies"):
        ingest_merged_files(
            [
                MergedSourceFile(filename="FY2024-25.csv", content=fy25_csv),
                MergedSourceFile(filename="FY2025-26.csv", content=usd_csv),
            ]
        )

    # Simulate conflicting scale units (UNITS vs LAKHS) cleanly.
    def _fake_ingest(
        source: MergedSourceFile, *, temp_root: Path, index: int
    ) -> merge_module.IngestResult:
        del temp_root
        scale = Scale.UNITS if index == 0 else Scale.LAKHS
        row = ledger_row_from_text(
            account_code="1001",
            account_name="Cash",
            period="FY2024-25",
            debit_text="100",
            credit_text="0",
            source_ref=SourceRef(file_name=source.filename, row=1),
            currency=Currency.INR,
            scale=scale,
        )
        return merge_module.IngestResult(
            rows=(row,),
            exceptions=(),
            source_format="CSV",
            document_mode="TRIAL_BALANCE",
            detected_scale=scale,
        )

    monkeypatch.setattr(merge_module, "_ingest_single_source", _fake_ingest)
    with pytest.raises(MergeValidationError, match="Conflicting scale units"):
        ingest_merged_files(
            [
                MergedSourceFile(filename="units.csv", content=b"x"),
                MergedSourceFile(filename="lakhs.csv", content=b"y"),
            ]
        )


def test_api_merged_cross_period_cf_tieout_override_and_exports(tmp_path: Path) -> None:
    fy25_csv, fy26_csv = _split_valid_fixture_by_period()
    fy26_xlsx = _csv_bytes_to_xlsx_bytes(fy26_csv)

    with _client(tmp_path) as client:
        project = _create_project(client)
        resp = client.post(
            f"/api/projects/{project['id']}/runs/merged",
            files=[
                ("files", ("FY2024-25.csv", fy25_csv, "text/csv")),
                (
                    "files",
                    (
                        "FY2025-26.xlsx",
                        fy26_xlsx,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                ),
            ],
            data={"framework": "IND_AS_SCH_III", "run_name": "FY25-FY26 Consolidated"},
        )
        assert resp.status_code == 201, resp.text
        merged = resp.json()
        run_id = merged["run"]["id"]
        assert merged["run"]["file_type"] == "merged"
        assert merged["run"]["source_filenames"] == ["FY2024-25.csv", "FY2025-26.xlsx"]
        assert sorted({s["period"] for s in merged["statements"]}) == ["FY2024-25", "FY2025-26"]

        # FY2025-26 Cash Flow ties out automatically with CF_TIEOUT PASS.
        cf_26_check = next(
            chk
            for chk in merged["checks"]
            if chk["code"] == "CF_TIEOUT" and "[FY2025-26]" in chk["message"]
        )
        assert cf_26_check["passed"] is True

        # Framework switch preserves merged multi-file dataset.
        sw = client.patch(f"/api/runs/{run_id}/framework", json={"framework": "US_GAAP"})
        assert sw.status_code == 200, sw.text
        assert sw.json()["framework"] == "US_GAAP"
        assert sw.json()["run"]["source_filenames"] == ["FY2024-25.csv", "FY2025-26.xlsx"]

        # Multi-split mapping override recomputes across merged files cleanly.
        patched = client.patch(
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
        assert patched.status_code == 200, patched.text

        # Legacy Excel export works on merged run.
        legacy = client.get(f"/api/runs/{run_id}/export/xlsx")
        assert legacy.status_code == 200, legacy.text
        legacy_wb = load_workbook(BytesIO(legacy.content), data_only=False)
        assert "P&L" in legacy_wb.sheetnames
        legacy_wb.close()

        # Combined bundle export includes source filenames & split allocation in Audit Trails.
        bundle = client.post(
            f"/api/runs/{run_id}/export/bundle",
            json={
                "excel": {
                    "framework": "US_GAAP",
                    "periods": ["FY2024-25", "FY2025-26"],
                    "include_pnl": True,
                    "include_audit_trail": True,
                    "include_executive_summary": False,
                },
                "powerbi": {
                    "framework": "US_GAAP",
                    "periods": ["FY2024-25", "FY2025-26"],
                    "include_pnl": True,
                    "include_audit_trail": True,
                    "include_star_schema_dims": True,
                    "include_dax_measures": True,
                    "include_power_query_script": False,
                    "include_relationships_manifest": False,
                },
            },
        )
        assert bundle.status_code == 200, bundle.text
        with ZipFile(BytesIO(bundle.content), "r") as archive:
            excel_member = next(m for m in archive.namelist() if m.endswith(".xlsx"))
            wb = load_workbook(BytesIO(archive.read(excel_member)), data_only=False)
            audit_ws = wb["Audit Trail"]
            source_files_excel = {
                str(audit_ws.cell(r, 10).value)
                for r in range(5, audit_ws.max_row + 1)
                if audit_ws.cell(r, 1).value != "Total"
            }
            repairs_excel = [
                (
                    audit_ws.cell(r, 4).value,
                    Decimal(str(audit_ws.cell(r, 5).value)),
                    audit_ws.cell(r, 10).value,
                )
                for r in range(5, audit_ws.max_row + 1)
                if audit_ws.cell(r, 3).value == "Repairs and Maintenance"
            ]
            wb.close()
            assert source_files_excel == {"FY2024-25.csv", "FY2025-26.xlsx"}
            assert repairs_excel == [
                ("COST_OF_GOODS_SOLD", Decimal("0.6"), "FY2025-26.xlsx"),
                ("OTHER_OPERATING_EXPENSES", Decimal("0.4"), "FY2025-26.xlsx"),
            ]

            pbi_rows = list(
                csv.DictReader(
                    StringIO(archive.read("powerbi/fact_audit_trail.csv").decode("utf-8"))
                )
            )
            assert {row["source_filename"] for row in pbi_rows} == {
                "FY2024-25.csv",
                "FY2025-26.xlsx",
            }
            repairs_pbi = [
                (row["mapped_key"], row["allocation_pct"], row["source_filename"])
                for row in pbi_rows
                if row["ledger_name"] == "Repairs and Maintenance"
            ]
            assert repairs_pbi == [
                ("COST_OF_GOODS_SOLD", "60", "FY2025-26.xlsx"),
                ("OTHER_OPERATING_EXPENSES", "40", "FY2025-26.xlsx"),
            ]


def test_api_merged_same_period_and_validation_errors(tmp_path: Path) -> None:
    ho_csv, branch_csv = _make_same_period_pair()
    usd_csv = branch_csv.replace(b",INR,", b",USD,")

    with _client(tmp_path) as client:
        project = _create_project(client)

        # Same-period consolidation sums HO + Branch deterministically.
        ok = client.post(
            f"/api/projects/{project['id']}/runs/merged",
            files=[
                ("files", ("HeadOffice_FY25.csv", ho_csv, "text/csv")),
                ("files", ("Branch_FY25.csv", branch_csv, "text/csv")),
            ],
        )
        assert ok.status_code == 201, ok.text
        data = ok.json()
        bs = next(s for s in data["statements"] if s["statement_type"] == "BALANCE_SHEET")
        cash_line = next(
            line for line in bs["lines"] if line["code"] == "CASH_AND_CASH_EQUIVALENTS"
        )
        assert Decimal(cash_line["figure"]["value"]["amount"]) == Decimal("1000")
        assert {ref["file_name"] for ref in cash_line["figure"]["source_refs"]} == {
            "HeadOffice_FY25.csv",
            "Branch_FY25.csv",
        }

        # Fewer than 2 files -> 422.
        too_few = client.post(
            f"/api/projects/{project['id']}/runs/merged",
            files=[("files", ("HeadOffice_FY25.csv", ho_csv, "text/csv"))],
        )
        assert too_few.status_code == 422

        # Currency mismatch -> 422.
        mismatch = client.post(
            f"/api/projects/{project['id']}/runs/merged",
            files=[
                ("files", ("HeadOffice_FY25.csv", ho_csv, "text/csv")),
                ("files", ("Branch_USD.csv", usd_csv, "text/csv")),
            ],
        )
        assert mismatch.status_code == 422
        assert "currency" in mismatch.text.lower() or "currencies" in mismatch.text.lower()
