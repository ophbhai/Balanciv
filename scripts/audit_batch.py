"""Golden Batch Regression Harness for Balanciv.

Runs the existing Balanciv API pipeline (ingestion -> mapping -> statements ->
checks -> export gate) across every file listed in a JSON manifest using an
isolated temporary SQLite database per run so the user's live DB is never touched.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# Ensure local ``backend`` package is importable when executed directly from repo root.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from balanciv.api.app import create_app
from fastapi.testclient import TestClient

_DEBT_LINE_CODES = (
    "BORROWINGS",
    "CURRENT_BORROWINGS",
    "NON_CURRENT_LEASE_LIABILITIES",
    "CURRENT_LEASE_LIABILITIES",
)
_NUMERIC_EXPECT_KEYS = frozenset({"revenue", "pat", "total_debt", "cash"})


def _extract_error_message(resp_text: str, status_code: int) -> str:
    try:
        parsed = json.loads(resp_text)
    except json.JSONDecodeError:
        return f"HTTP {status_code}: {resp_text.strip()[:160]}"
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            code = err.get("code", "")
            msg = err.get("message", "")
            return f"{code}: {msg}" if code and msg else str(msg or code)
        detail = parsed.get("detail")
        if isinstance(detail, dict):
            return str(detail.get("message") or detail)
        if detail:
            return str(detail)
    return f"HTTP {status_code}"


def _statement_line_amount(
    statements: list[dict[str, Any]],
    statement_type: str,
    period: str,
    code: str,
) -> Decimal | None:
    for stmt in statements:
        if stmt.get("statement_type") != statement_type or stmt.get("period") != period:
            continue
        for line in stmt.get("lines", []):
            if line.get("code") == code:
                value = (line.get("figure") or {}).get("value")
                if isinstance(value, dict) and value.get("amount") is not None:
                    return Decimal(str(value["amount"]))
    return None


def _format_decimal_opt(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.normalize(), "f")


def _extract_check_status(checks: list[dict[str, Any]], code: str) -> str:
    matches = [chk for chk in checks if chk.get("code") == code]
    if not matches:
        return "MISSING"
    chosen = matches[-1]
    status = chosen.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip().upper()
    return "PASS" if chosen.get("passed") else "FAIL"


def run_pipeline(path: Path, *, label: str | None = None) -> dict[str, Any]:
    """Execute the real Balanciv pipeline on ``path`` inside an isolated temp SQLite DB."""
    case_label = label or path.stem
    record: dict[str, Any] = {
        "label": case_label,
        "file": str(path),
        "format": path.suffix.lstrip(".").upper() or "UNKNOWN",
        "detected_mode": "",
        "scale": "",
        "run_status": "",
        "rows": 0,
        "unmapped": 0,
        "tb_status": "",
        "bs_status": "",
        "tb_bs_status": "",
        "revenue": None,
        "pat": None,
        "total_debt": None,
        "cash": None,
        "export_gate": "",
        "error": "",
    }
    if not path.is_file():
        record["run_status"] = "FILE_MISSING"
        record["tb_bs_status"] = "N/A"
        record["export_gate"] = "SKIPPED"
        record["error"] = f"File not found: {path}"
        return record

    mime_type, _enc = mimetypes.guess_type(path.name)
    content_type = mime_type or "application/octet-stream"

    with tempfile.TemporaryDirectory(prefix="balanciv-audit-batch-") as tmp_dir:
        db_path = Path(tmp_dir) / "audit_batch.db"
        app = create_app(db_path)
        with TestClient(app) as client:
            proj = client.post(
                "/api/projects",
                json={"name": f"Audit {case_label}", "entity_name": case_label},
            )
            if proj.status_code != 201:
                record["run_status"] = "PROJECT_ERROR"
                record["tb_bs_status"] = "N/A"
                record["export_gate"] = "SKIPPED"
                record["error"] = _extract_error_message(proj.text, proj.status_code)
                return record
            project_id = str(proj.json()["id"])

            with path.open("rb") as fh:
                upload = client.post(
                    f"/api/projects/{project_id}/runs",
                    files={"file": (path.name, fh, content_type)},
                )
            if upload.status_code != 201:
                record["run_status"] = "UPLOAD_REJECTED"
                record["tb_bs_status"] = "N/A"
                record["export_gate"] = f"BLOCKED ({upload.status_code})"
                record["error"] = _extract_error_message(upload.text, upload.status_code)
                return record

            data = upload.json()
            run_meta = data.get("run", {})
            record["format"] = str(run_meta.get("source_format") or record["format"])
            record["detected_mode"] = str(run_meta.get("document_mode") or "")
            record["scale"] = str(run_meta.get("detected_scale") or "UNITS")
            record["run_status"] = str(run_meta.get("status") or "COMPLETED")
            record["rows"] = len(data.get("trial_balance", []))
            unmapped_names = {
                str(item.get("source_account_name", ""))
                for item in data.get("unmapped_items", [])
            }
            record["unmapped"] = len(unmapped_names)

            checks = data.get("checks", [])
            tb_status = _extract_check_status(checks, "TB_BALANCE")
            bs_status = _extract_check_status(checks, "BS_TALLY")
            record["tb_status"] = tb_status
            record["bs_status"] = bs_status
            record["tb_bs_status"] = f"{tb_status}/{bs_status}"

            statements = data.get("statements", [])
            periods = sorted({str(s.get("period", "")) for s in statements if s.get("period")})
            if periods:
                latest = periods[-1]
                record["revenue"] = _format_decimal_opt(
                    _statement_line_amount(statements, "PROFIT_AND_LOSS", latest, "REVENUE")
                )
                record["pat"] = _format_decimal_opt(
                    _statement_line_amount(statements, "PROFIT_AND_LOSS", latest, "NET_PROFIT")
                )
                debt_parts = [
                    amt
                    for code in _DEBT_LINE_CODES
                    if (
                        amt := _statement_line_amount(statements, "BALANCE_SHEET", latest, code)
                    )
                    is not None
                ]
                record["total_debt"] = (
                    _format_decimal_opt(sum(debt_parts, Decimal(0))) if debt_parts else None
                )
                record["cash"] = _format_decimal_opt(
                    _statement_line_amount(
                        statements, "BALANCE_SHEET", latest, "CASH_AND_CASH_EQUIVALENTS"
                    )
                )

            run_id = str(run_meta.get("id", ""))
            export_resp = client.get(f"/api/runs/{run_id}/export/xlsx")
            if export_resp.status_code == 200:
                record["export_gate"] = "ALLOWED"
            elif export_resp.status_code == 422:
                record["export_gate"] = "BLOCKED (422)"
                if record["run_status"] == "INGESTION_FAILED":
                    record["error"] = _extract_error_message(
                        export_resp.text, export_resp.status_code
                    )
            else:
                record["export_gate"] = f"HTTP {export_resp.status_code}"
                record["error"] = _extract_error_message(
                    export_resp.text, export_resp.status_code
                )

            if not record["error"] and record["run_status"] == "INGESTION_FAILED":
                for exc in data.get("audit_exceptions", []):
                    if exc.get("code") == "INGESTION_FAILED":
                        record["error"] = str(exc.get("message", ""))
                        break
    return record


def _values_match(key: str, actual: Any, expected: Any) -> bool:
    if key in _NUMERIC_EXPECT_KEYS:
        if actual is None or expected is None:
            return actual == expected
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except InvalidOperation:
            return str(actual) == str(expected)
    if isinstance(expected, str) and isinstance(actual, str):
        return actual.strip().upper() == expected.strip().upper()
    return bool(actual == expected)


def diff_expectations(actual: dict[str, Any], expect: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a list of expectation mismatches for one batch case."""
    mismatches: list[dict[str, Any]] = []
    for key, expected in expect.items():
        actual_val = actual.get(key)
        if not _values_match(key, actual_val, expected):
            mismatches.append({"field": key, "expected": expected, "actual": actual_val})
    return mismatches


def format_summary_table(results: list[dict[str, Any]]) -> str:
    """Format a clean pipe-delimited summary table across all batch records."""
    headers = (
        "Label",
        "Format",
        "Detected Mode",
        "Scale",
        "Rows",
        "Unmapped",
        "TB/BS Status",
        "Revenue",
        "PAT",
        "Total Debt",
        "Cash",
        "Export Gate",
        "Error",
    )
    rows: list[tuple[str, ...]] = [headers]
    for item in results:
        err = str(item.get("error") or "")
        if len(err) > 48:
            err = err[:45] + "..."
        rows.append(
            (
                str(item.get("label") or ""),
                str(item.get("format") or ""),
                str(item.get("detected_mode") or "-"),
                str(item.get("scale") or "-"),
                str(item.get("rows") if item.get("rows") is not None else "-"),
                str(item.get("unmapped") if item.get("unmapped") is not None else "-"),
                str(item.get("tb_bs_status") or "-"),
                "-" if item.get("revenue") is None else str(item["revenue"]),
                "-" if item.get("pat") is None else str(item["pat"]),
                "-" if item.get("total_debt") is None else str(item["total_debt"]),
                "-" if item.get("cash") is None else str(item["cash"]),
                str(item.get("export_gate") or "-"),
                err or "-",
            )
        )
    widths = [max(len(r[idx]) for r in rows) for idx in range(len(headers))]
    lines = [" | ".join(rows[0][i].ljust(widths[i]) for i in range(len(headers)))]
    lines.append("-+-".join("-" * w for w in widths))
    for r in rows[1:]:
        lines.append(" | ".join(r[i].ljust(widths[i]) for i in range(len(headers))))
    return "\n".join(lines)


def run_batch(manifest: dict[str, Any]) -> dict[str, Any]:
    """Run every case in ``manifest`` without aborting on individual file failures."""
    raw_cases = manifest.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        return {
            "total_cases": 0,
            "failed_expectations": 0,
            "passed": False,
            "results": [],
        }

    results: list[dict[str, Any]] = []
    failed_expectations = 0
    for entry in raw_cases:
        if not isinstance(entry, dict):
            failed_expectations += 1
            results.append(
                {
                    "label": "INVALID_CASE",
                    "file": "",
                    "format": "",
                    "detected_mode": "",
                    "scale": "",
                    "run_status": "INVALID_MANIFEST",
                    "rows": 0,
                    "unmapped": 0,
                    "tb_bs_status": "N/A",
                    "revenue": None,
                    "pat": None,
                    "total_debt": None,
                    "cash": None,
                    "export_gate": "SKIPPED",
                    "error": f"Manifest case must be an object (got {type(entry).__name__}).",
                    "mismatches": [],
                }
            )
            continue
        label = str(entry.get("label") or Path(str(entry.get("file", "case"))).stem)
        file_path = Path(str(entry.get("file") or ""))
        expect = entry.get("expect")
        try:
            record = run_pipeline(file_path, label=label)
        except Exception as exc:  # noqa: BLE001 — isolate every failing file in batch.
            record = {
                "label": label,
                "file": str(file_path),
                "format": file_path.suffix.lstrip(".").upper() or "UNKNOWN",
                "detected_mode": "",
                "scale": "",
                "run_status": "CRASHED",
                "rows": 0,
                "unmapped": 0,
                "tb_status": "",
                "bs_status": "",
                "tb_bs_status": "ERR/ERR",
                "revenue": None,
                "pat": None,
                "total_debt": None,
                "cash": None,
                "export_gate": "SKIPPED",
                "error": f"{type(exc).__name__}: {exc}",
            }
        mismatches = diff_expectations(record, expect) if isinstance(expect, dict) else []
        record["mismatches"] = mismatches
        if mismatches:
            failed_expectations += 1
        results.append(record)

    return {
        "total_cases": len(results),
        "failed_expectations": failed_expectations,
        "passed": failed_expectations == 0,
        "results": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the Balanciv golden batch audit harness across a JSON manifest."
    )
    parser.add_argument("--manifest", type=Path, required=True, help="Path to manifest JSON.")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional output path to write the JSON report.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.manifest.is_file():
        print(f"Manifest file not found: {args.manifest}", file=sys.stderr)
        return 1
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    report = run_batch(manifest)
    print(format_summary_table(report["results"]))
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if report["total_cases"] == 0 or not report["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
