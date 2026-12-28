"""Unit tests for Step 0 golden batch harness and OCR benchmark script."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import audit_batch, benchmark_ocr_8gb  # noqa: E402

_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def test_audit_batch_isolates_broken_csv_and_continues(tmp_path: Path) -> None:
    broken_csv = tmp_path / "broken_test.csv"
    broken_csv.write_text(
        "Account Code,Account Name,Debit,Credit,Period\n"
        "1001,Cash in Hand,NOT_A_NUMBER,0,FY2025-26\n",
        encoding="utf-8",
    )
    valid_csv = _FIXTURES_DIR / "indian_sme_tb_valid.csv"
    manifest_path = tmp_path / "manifest.json"
    out_path = tmp_path / "report.json"
    manifest = {
        "cases": [
            {
                "label": "broken_test",
                "file": str(broken_csv),
                "expect": {
                    "run_status": "INGESTION_FAILED",
                    "tb_status": "BLOCKED",
                    "bs_status": "BLOCKED",
                    "export_gate": "BLOCKED (422)",
                },
            },
            {
                "label": "valid_sme",
                "file": str(valid_csv),
                "expect": {
                    "detected_mode": "TRIAL_BALANCE",
                    "run_status": "COMPLETED",
                    "unmapped": 0,
                    "tb_status": "PASS",
                    "bs_status": "PASS",
                    "revenue": "13500000",
                    "pat": "2000000",
                    "export_gate": "ALLOWED",
                },
            },
        ]
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    exit_code = audit_batch.main(["--manifest", str(manifest_path), "--out", str(out_path)])
    assert exit_code == 0
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["total_cases"] == 2
    assert report["failed_expectations"] == 0
    assert report["passed"] is True

    broken_res, valid_res = report["results"]
    assert broken_res["run_status"] == "INGESTION_FAILED"
    assert broken_res["export_gate"] == "BLOCKED (422)"
    assert valid_res["revenue"] == "13500000"
    assert valid_res["pat"] == "2000000"
    assert valid_res["export_gate"] == "ALLOWED"

    table = audit_batch.format_summary_table(report["results"])
    assert "Label" in table
    assert "Export Gate" in table
    assert "broken_test" in table
    assert "valid_sme" in table


def test_audit_batch_exits_nonzero_on_empty_manifest_or_mismatch(tmp_path: Path) -> None:
    empty_manifest = tmp_path / "empty.json"
    empty_manifest.write_text(json.dumps({"cases": []}), encoding="utf-8")
    assert audit_batch.main(["--manifest", str(empty_manifest)]) == 1

    valid_csv = _FIXTURES_DIR / "indian_sme_tb_valid.csv"
    bad_manifest = tmp_path / "mismatch.json"
    bad_manifest.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "label": "valid_mismatch",
                        "file": str(valid_csv),
                        "expect": {"revenue": "999"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert audit_batch.main(["--manifest", str(bad_manifest)]) == 1


def test_audit_batch_missing_file_does_not_abort_remaining_cases(tmp_path: Path) -> None:
    valid_csv = _FIXTURES_DIR / "indian_sme_tb_valid.csv"
    report = audit_batch.run_batch(
        {
            "cases": [
                {"label": "missing", "file": str(tmp_path / "does_not_exist.csv")},
                {"label": "ok", "file": str(valid_csv)},
            ]
        }
    )
    assert report["total_cases"] == 2
    assert report["results"][0]["run_status"] == "FILE_MISSING"
    assert report["results"][1]["run_status"] == "COMPLETED"


def test_benchmark_parse_pages_and_cli_args() -> None:
    assert benchmark_ocr_8gb.parse_pages_arg(None) == [1, 2, 3, 4, 5]
    assert benchmark_ocr_8gb.parse_pages_arg("1, 3, 3, 5") == [1, 3, 5]
    with pytest.raises(ValueError):
        benchmark_ocr_8gb.parse_pages_arg("0")
    with pytest.raises(ValueError):
        benchmark_ocr_8gb.parse_pages_arg("abc")

    args = benchmark_ocr_8gb.build_parser().parse_args(
        ["sample.pdf", "--pages", "1,2", "--dpi", "150", "--out", "out.json"]
    )
    assert args.pdf_path == Path("sample.pdf")
    assert args.pages == "1,2"
    assert args.dpi == 150
    assert args.out == Path("out.json")


def test_benchmark_rss_watcher_samples_positive_rss() -> None:
    with benchmark_ocr_8gb.RssWatcher(interval_s=0.05) as watcher:
        time.sleep(0.15)
    assert watcher.sample_count >= 2
    assert watcher.peak_rss_mb > 0.0
