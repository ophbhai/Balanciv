"""Phase P4 unit tests: AST isolation, periods, scale conflicts, R01, R11, resolver & API."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.compiler import (
    SemanticCompiler,
    build_tie_constraint,
    normalize_period_key,
)
from balanciv.db import Database
from balanciv.extractors import TextLine
from balanciv.grid import normalize_grid, normalize_grids
from balanciv.kernel.money import quantum_minor, to_base_minor
from balanciv.kernel.schemas import Cell, TableBlock

_COMPILER_DIR = Path(__file__).resolve().parents[1] / "balanciv" / "compiler"


def _cell(row: int, col: int, text: str, **kwargs: object) -> Cell:
    return Cell(
        cell_id=f"c_{row}_{col}",
        evidence_id=f"e_{row}_{col}",
        row=row,
        col=col,
        raw_text=text,
        **kwargs,  # type: ignore[arg-type]
    )


def test_b4_compiler_depends_strictly_on_kernel_only() -> None:
    py_files = sorted(_COMPILER_DIR.glob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not (
                        alias.name.startswith("balanciv.")
                        and not alias.name.startswith(("balanciv.kernel", "balanciv.compiler"))
                    ), f"{py_file.name} imports forbidden {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not (
                    node.module.startswith("balanciv.")
                    and not node.module.startswith(("balanciv.kernel", "balanciv.compiler"))
                ), f"{py_file.name} imports from forbidden {node.module}"


def test_period_keys_indian_formats_and_ambiguity() -> None:
    as_at = normalize_period_key("As at 31 March 2025")
    assert as_at is not None
    assert as_at.period_end == date(2025, 3, 31)
    assert as_at.canonical_label == "FY2024-25"
    assert as_at.needs_confirmation is False

    fy_end = normalize_period_key("Year ended 31.03.2025")
    assert fy_end is not None and fy_end.period_start == date(2024, 4, 1)

    fy25 = normalize_period_key("FY25")
    assert fy25 is not None and fy25.canonical_label == "FY2024-25"
    assert fy25.duration_months == 12

    fy_rng = normalize_period_key("FY 2024-25")
    assert fy_rng is not None and fy_rng.period_end == date(2025, 3, 31)

    q4 = normalize_period_key("Q4 FY25")
    assert q4 is not None and q4.is_interim is True and q4.duration_months == 3
    assert q4.period_start == date(2025, 1, 1) and q4.period_end == date(2025, 3, 31)

    m9 = normalize_period_key("9M FY25")
    assert m9 is not None and m9.is_interim is True and m9.duration_months == 9
    assert m9.period_start == date(2024, 4, 1) and m9.period_end == date(2024, 12, 31)

    bare_q4 = normalize_period_key("Q4")
    assert bare_q4 is not None and bare_q4.needs_confirmation is True

    ambig_dmy = normalize_period_key("04-05-2025")
    assert ambig_dmy is not None and ambig_dmy.needs_confirmation is True

    # Non-default calendar FY (Jan-Dec).
    cal_fy = normalize_period_key("FY25", fy_start_month=1)
    assert cal_fy is not None and cal_fy.period_start == date(2025, 1, 1)
    assert cal_fy.period_end == date(2025, 12, 31)


def test_scale_conflict_defers_constraints_and_mixed_scale_r11_tolerance() -> None:
    # Title banner says Crores while column header says Lakhs -> SCALE_UNCLEAR + deferred!
    conflict_blk = TableBlock(
        table_id="t_conflict",
        blob_sha256="1" * 64,
        sheet_or_page="PnL",
        title="Statement of Profit and Loss (INR in Crores)",
        headers=(),
        header_row_count=1,
        cells=(
            _cell(1, 1, "Particulars", bold=True),
            _cell(1, 2, "FY 2024-25 (in Lakhs)", bold=True),
            _cell(2, 1, "Revenue"),
            _cell(2, 2, "100.00"),
            _cell(3, 1, "Other income"),
            _cell(3, 2, "20.00"),
            _cell(4, 1, "Total income"),
            _cell(4, 2, "120.00"),
        ),
    )
    banner = TextLine(line_id="l1", text="Statement of P&L (INR in Crores)", sheet="PnL")
    compiled = SemanticCompiler().compile([normalize_grid(conflict_blk)], [banner])
    assert any(f.code == "SCALE_UNCLEAR" for f in compiled.flags)
    assert compiled.preflight_required is True
    assert compiled.constraints and all(c.deferred for c in compiled.constraints)
    assert all(c.deferred_reason == "SCALE_UNCLEAR" for c in compiled.constraints)

    # R11 Mixed-scale tie: 1,234.56 lakhs vs 12.35 crore.
    lakhs_minor, _ = to_base_minor(Decimal("1234.56"), 5)
    crore_minor, _ = to_base_minor(Decimal("12.35"), 7)
    q_lakhs = quantum_minor(5, 2, False)  # 100,000 paise (Rs 1,000)
    q_crore = quantum_minor(7, 2, False)  # 10,000,000 paise (Rs 1,00,000)
    tie = build_tie_constraint(
        constraint_id="tie_mix",
        label="Lakhs vs Crores Revenue",
        lhs_terms=[("c_lakhs", 1)],
        rhs_terms=[("c_crore", 1)],
        quanta_minor={"c_lakhs": q_lakhs, "c_crore": q_crore},
        values_minor={"c_lakhs": lakhs_minor, "c_crore": crore_minor},
    )
    assert tie.tolerance_minor == 50_500_00  # Rs 50,500.00 in paise
    assert abs(crore_minor - lakhs_minor) == 44_000_00  # Rs 44,000.00 diff
    assert tie.satisfies is True


def test_xbrl_r01_decimals_sets_quantum_without_scaling() -> None:
    xbrl_blk = TableBlock(
        table_id="t_xbrl",
        blob_sha256="2" * 64,
        sheet_or_page="xbrl_face_duration",
        headers=(),
        header_row_count=1,
        metadata=(("r01_full_amount", "true"),),
        cells=(
            _cell(1, 1, "Particulars", bold=True),
            _cell(1, 2, "FY 2024-25", bold=True),
            _cell(2, 1, "Revenue from operations"),
            _cell(2, 2, "500000000", metadata=(("decimals", "-5"),)),
            _cell(3, 1, "Exact revenue"),
            _cell(3, 2, "123456789", metadata=(("decimals", "INF"),)),
        ),
    )
    doc = SemanticCompiler().compile(normalize_grids([xbrl_blk]))
    r2 = next(r for r in doc.typed_rows if r.row_num == 2)
    c2 = next(c for c in r2.cells if c.col == 2)
    assert c2.scale_pow10 == 0
    assert c2.amount_minor == 50000000000  # 500,000,000.00 INR in paise (unscaled!)
    assert c2.quantum_minor == 10_000_000  # 10^(0 + 2 - (-5)) = 10^7 paise (Rs 1 lakh)

    r3 = next(r for r in doc.typed_rows if r.row_num == 3)
    c3 = next(c for c in r3.cells if c.col == 2)
    assert c3.scale_pow10 == 0
    assert c3.quantum_minor == 0


def test_bounded_ocr_resolver_caps_at_two_rounds() -> None:
    bad_sub = TableBlock(
        table_id="t_res",
        blob_sha256="3" * 64,
        sheet_or_page="S1",
        headers=(),
        header_row_count=1,
        cells=(
            _cell(1, 1, "Particulars", bold=True),
            _cell(1, 2, "FY25", bold=True),
            _cell(2, 1, "Revenue"),
            _cell(2, 2, "100"),
            _cell(3, 1, "Total income"),
            _cell(3, 2, "999"),  # Deliberate mismatch
        ),
    )

    class _ChattyResolver:
        def __init__(self) -> None:
            self.calls: list[int] = []

        def resolve(
            self, *, table_id: str, unresolved_cells: list[dict[str, Any]], round_num: int
        ) -> list[dict[str, Any]]:
            _ = table_id, unresolved_cells
            self.calls.append(round_num)
            return [{"candidate": "still_trying"}]

    resolver = _ChattyResolver()
    doc = SemanticCompiler().compile_with_ocr_resolver(
        [normalize_grid(bad_sub)], ocr_client=resolver, max_rounds=5
    )
    assert resolver.calls == [1, 2]
    assert doc.resolve_rounds == 2


def test_db_v4_migration_and_preflight_api(tmp_path: Path) -> None:
    app = create_app(tmp_path / "p4.db")
    db: Database = app.state.database
    with db._connection() as con:
        mig = con.execute("SELECT name FROM schema_migrations WHERE version = 4").fetchone()
        assert mig is not None and str(mig["name"]) == "p4_semantic_compiler"
        tables = {
            str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"typed_row", "period_column", "memo_fact"} <= tables

    csv_data = (
        b"Account Code,Particulars,Debit (in Lakhs),Credit (in Lakhs)\n"
        b"0010,Cash-in-Hand,500.00,-\n"
        b"0020,Sundry Debtors,300.00,-\n"
        b"0030,Sales Accounts,-,400.00\n"
        b"0040,Capital Account,-,400.00\n"
        b"0050,Bank Accounts,100.00,-\n"
        b"0060,Trade Payables,-,100.00\n"
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/compile/preflight",
            files={"file": ("tb.csv", csv_data, "text/csv")},
            data={"fy_start_month": "4", "dash_policy": "AUTO"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["doc_mode"] == "TRIAL_BALANCE"
    assert body["null_policy_summary"][0]["policy_id"] == "TB_PAIRED_DASH_AS_ZERO"
