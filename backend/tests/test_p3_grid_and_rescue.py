"""Phase P3 tests: B3 origin-agnostic grid normalizer, AST boundary & Grid Rescue v0."""

from __future__ import annotations

import ast
from pathlib import Path

from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.db.audit import verify_chain
from balanciv.grid import normalize_grid, normalize_grids
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.rescue import GridRescueService, RescueCellEdit, RescueSaveRequest
from balanciv.trust import BlobStore

_GRID_DIR = Path(__file__).resolve().parents[1] / "balanciv" / "grid"
_FORBIDDEN_ORIGIN_TOKENS = (
    "parser_name",
    "csv_adapter",
    "excel_adapter",
    "openpyxl",
    "calamine",
    "xlrd",
    "tally_xml",
    "xbrl_adapter",
    "pdfplumber",
)


def _cell(row: int, col: int, text: str, **kwargs: object) -> Cell:
    return Cell(
        cell_id=f"c_{row}_{col}",
        evidence_id=f"e_{row}_{col}",
        row=row,
        col=col,
        raw_text=text,
        **kwargs,  # type: ignore[arg-type]
    )


def test_b3_grid_normalizer_is_strictly_origin_agnostic() -> None:
    py_files = sorted(_GRID_DIR.glob("*.py"))
    assert py_files
    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr != "parser_name", f"{py_file.name} inspects parser_name!"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.casefold()
                for forbidden in _FORBIDDEN_ORIGIN_TOKENS:
                    assert forbidden not in low, f"{py_file.name} references {forbidden!r}!"


def test_b3_merged_headers_forward_fill_only_and_data_untouched() -> None:
    block = TableBlock(
        table_id="t_merge",
        blob_sha256="a" * 64,
        sheet_or_page="Sheet1",
        headers=(),
        header_row_count=2,
        scale_hint="in Lakhs",
        cells=(
            # Row 1: merged multi-column header span over cols 2..3
            _cell(1, 1, "Particulars", row_span=2, bold=True),
            _cell(1, 2, "FY 2024-25", col_span=2, bold=True),
            # Row 2: sub-headers
            _cell(2, 2, "Debit (in Lakhs)", bold=True),
            _cell(2, 3, "Credit (in Lakhs)", bold=True),
            # Row 3: merged DATA cell — MUST NOT forward-fill into col 3!
            _cell(3, 1, "Cash & Bank", indent=1),
            _cell(3, 2, "1,25,000.50", col_span=2),
        ),
    )
    grid = normalize_grid(block)
    assert grid.composite_headers == (
        "Particulars",
        "FY 2024-25 | Debit (in Lakhs)",
        "FY 2024-25 | Credit (in Lakhs)",
    )
    # Every cell preserves raw_text untouched and value=None (NO scale multiplication!).
    assert all(c.value is None for c in grid.cells)
    data_row3 = {c.col: c for c in grid.cells if c.row == 3}
    assert data_row3[2].raw_text == "1,25,000.50"
    assert 3 not in data_row3  # Merged data cell NEVER forward-filled!


def test_b3_cross_page_header_carry_wrapped_label_stitch_and_ambiguity() -> None:
    p1 = TableBlock(
        table_id="t_p1",
        blob_sha256="b" * 64,
        sheet_or_page="page_1",
        page=1,
        headers=(),
        header_row_count=1,
        cells=(
            _cell(1, 1, "Particulars", bold=True),
            _cell(1, 2, "Amount", bold=True),
            # Wrapped label Pattern A: lone row 2 + row 3 with value.
            _cell(2, 1, "Property, plant and"),
            _cell(3, 1, "equipment (incl. RoU)"),
            _cell(3, 2, "850.00"),
        ),
    )
    p2 = TableBlock(
        table_id="t_p2",
        blob_sha256="b" * 64,
        sheet_or_page="page_2",
        page=2,
        headers=(),
        cells=(
            _cell(1, 1, "(contd.)"),
            _cell(2, 1, "Trade receivables"),
            _cell(2, 2, "420.00"),
            # Wrapped label Pattern B: continuation in row 3 col 1 only.
            _cell(3, 1, "(unsecured, considered good)"),
        ),
    )
    g1, g2 = normalize_grids([p1, p2])
    stitched_p1 = next(c for c in g1.cells if c.col == 1 and not c.is_header)
    assert stitched_p1.raw_text == "Property, plant and equipment (incl. RoU)"
    assert stitched_p1.source_rows == (2, 3)

    assert g2.carried_header_from == "page_1"
    assert g2.composite_headers == ("Particulars", "Amount")
    stitched_p2 = next(c for c in g2.cells if c.col == 1 and not c.is_header)
    assert "Trade receivables" in stitched_p2.raw_text
    assert "(unsecured, considered good)" in stitched_p2.raw_text
    assert stitched_p2.source_rows == (2, 3)

    # Duplicate header labels trigger COLUMN_ROLE_AMBIGUOUS hint.
    dup_block = TableBlock(
        table_id="t_dup",
        blob_sha256="c" * 64,
        sheet_or_page="S1",
        headers=(),
        header_row_count=1,
        cells=(_cell(1, 1, "Amount"), _cell(1, 2, "Amount"), _cell(2, 1, "10"), _cell(2, 2, "20")),
    )
    dup_grid = normalize_grid(dup_block)
    assert any(w["code"] == "COLUMN_ROLE_AMBIGUOUS" for w in dup_grid.warnings)


def test_grid_rescue_v0_versioning_immutability_audit_and_api(tmp_path: object) -> None:
    from pathlib import Path as _Path

    base = _Path(str(tmp_path))
    app = create_app(base / "rescue.db")
    db: Database = app.state.database
    store: BlobStore = app.state.blob_store
    service: GridRescueService = app.state.rescue_service

    with db._connection() as con:
        mig = con.execute("SELECT name FROM schema_migrations WHERE version = 3").fetchone()
        assert mig is not None and str(mig["name"]) == "p3_grid_rescue"
        raw_bytes = b"garbage???\nnot a valid table"
        stored = store.store(con, filename="broken.bin", data=raw_bytes)
        blob_sha = stored.blob.sha256
        con.execute(
            "INSERT INTO document_record (id, blob_sha256, state, created_at, updated_at) "
            "VALUES ('doc-1', ?, 'RECEIVED', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (blob_sha,),
        )

    with TestClient(app) as client:
        # Initial unknown doc returns HTTP 200 with v1 rescue grid.
        r1 = client.get("/api/rescue/doc-1/grid")
        assert r1.status_code == 200
        v1 = r1.json()
        assert v1["version_number"] == 1
        v1_id = v1["statement_version_id"]

        # Save manual edits -> creates v2 linked to v1 without mutating v1 or B0 blob.
        payload = RescueSaveRequest(
            edits=[
                RescueCellEdit(sheet_or_page="Sheet1", row=1, col=1, raw_text="Particulars"),
                RescueCellEdit(sheet_or_page="Sheet1", row=1, col=2, raw_text="FY 2024-25"),
                RescueCellEdit(sheet_or_page="Sheet1", row=2, col=1, raw_text="Revenue"),
                RescueCellEdit(sheet_or_page="Sheet1", row=2, col=2, raw_text="999"),
            ],
            header_rows=[1],
            column_hints={"1": "label", "2": "amount"},
            actor="analyst:1",
        )
        r2 = client.post("/api/rescue/doc-1/save", json=payload.model_dump())
        assert r2.status_code == 200
        v2 = r2.json()
        assert v2["version_number"] == 2
        assert v2["parent_version_id"] == v1_id
        assert v2["header_rows"] == [1]
        assert v2["column_hints"] == {"1": "label", "2": "amount"}

        # Unknown document returns structured 404 ERR-014.
        missing = client.get("/api/rescue/does-not-exist/grid")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "ERR-014"

    # Original B0 blob bytes MUST stay untouched and audit hash chain MUST verify!
    assert store.read_bytes(blob_sha) == raw_bytes
    with db._connection() as con:
        assert verify_chain(con) is None
        ev = con.execute(
            "SELECT event_type, entity_id FROM audit_event WHERE event_type = 'GRID_RESCUE_SAVED'"
        ).fetchall()
        assert len(ev) == 1
        assert str(ev[0]["entity_id"]) == v2["statement_version_id"]
        # Both v1 and v2 remain persisted (non-destructive).
        vers = con.execute(
            "SELECT version_number FROM statement_version WHERE document_id = 'doc-1' "
            "ORDER BY version_number"
        ).fetchall()
        assert [int(r[0]) for r in vers] == [1, 2]
        assert service is not None
