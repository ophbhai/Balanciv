"""Non-destructive Grid Rescue v0 service (creates new ``statement_version`` rows)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from balanciv.db.audit import append_event
from balanciv.db.database import Database
from balanciv.extractors import extract_document
from balanciv.grid import NormalizedGrid, normalize_grids
from balanciv.kernel.ids import canonical_json, cell_id, evidence_id, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.trust import BlobStore


class RescueDocumentNotFoundError(LookupError):
    """Raised when a rescue document ID has neither a statement version nor a stored document."""


class RescueCellEdit(BaseModel):
    """Single manual text override for one grid coordinate."""

    model_config = ConfigDict(extra="forbid")

    sheet_or_page: str
    row: int = Field(ge=1)
    col: int = Field(ge=1)
    raw_text: str


class RescueSaveRequest(BaseModel):
    """Payload accepted by ``POST /api/rescue/{document_id}/save``."""

    model_config = ConfigDict(extra="forbid")

    edits: list[RescueCellEdit] = Field(default_factory=list)
    header_rows: list[int] = Field(default_factory=list)
    column_hints: dict[str, str] = Field(default_factory=dict)
    actor: str = "user"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _persist_version(
    con: sqlite3.Connection,
    *,
    document_id: str,
    version_number: int,
    parent_version_id: str | None,
    source_kind: str,
    grids: Sequence[NormalizedGrid],
    header_rows: list[int],
    column_hints: dict[str, str],
    warnings: list[dict[str, Any]],
) -> tuple[str, str]:
    version_id = f"sv_{uuid.uuid4().hex[:24]}"
    created_at = _utc_now()
    con.execute(
        "INSERT INTO statement_version ("
        "id, document_id, version_number, parent_version_id, source_kind, "
        "header_rows_json, column_hints_json, warnings_json, created_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            version_id,
            document_id,
            version_number,
            parent_version_id,
            source_kind,
            canonical_json(header_rows),
            canonical_json(column_hints),
            canonical_json(warnings),
            created_at,
        ),
    )
    for t_idx, grid in enumerate(grids):
        tb_id = f"tb_{sha256_text(f'{version_id}:{t_idx}:{grid.sheet_or_page}')[:24]}"
        con.execute(
            "INSERT INTO table_block ("
            "id, statement_version_id, sheet_or_page, table_index, title, "
            "scale_hint, headers_json, metadata_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tb_id,
                version_id,
                grid.sheet_or_page,
                t_idx,
                grid.title,
                grid.scale_hint,
                canonical_json(list(grid.composite_headers)),
                canonical_json(dict(grid.metadata)),
            ),
        )
        for c_idx, cell in enumerate(grid.cells):
            cid = f"nc_{sha256_text(f'{tb_id}:{cell.row}:{cell.col}:{c_idx}')[:24]}"
            con.execute(
                "INSERT INTO normalized_cell ("
                "id, table_block_id, row_num, col_num, raw_text, normalized_text, "
                "source_rows_json, bold, indent, is_header, metadata_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    tb_id,
                    cell.row,
                    cell.col,
                    cell.raw_text,
                    cell.normalized_text,
                    canonical_json(list(cell.source_rows)),
                    1 if cell.bold else 0,
                    cell.indent,
                    1 if cell.is_header else 0,
                    canonical_json(dict(cell.metadata)),
                ),
            )
    return version_id, created_at


def _load_latest_version_payload(
    con: sqlite3.Connection, document_id: str
) -> dict[str, Any] | None:
    sv_row = con.execute(
        "SELECT * FROM statement_version WHERE document_id = ? "
        "ORDER BY version_number DESC, rowid DESC LIMIT 1",
        (document_id,),
    ).fetchone()
    if sv_row is None:
        return None
    sv_id = str(sv_row["id"])
    tb_rows = con.execute(
        "SELECT * FROM table_block WHERE statement_version_id = ? ORDER BY table_index ASC",
        (sv_id,),
    ).fetchall()
    tables_out: list[dict[str, Any]] = []
    for tb in tb_rows:
        cell_rows = con.execute(
            "SELECT * FROM normalized_cell WHERE table_block_id = ? "
            "ORDER BY row_num ASC, col_num ASC, rowid ASC",
            (str(tb["id"]),),
        ).fetchall()
        tables_out.append(
            {
                "table_id": str(tb["id"]),
                "sheet_or_page": str(tb["sheet_or_page"]),
                "title": tb["title"],
                "scale_hint": tb["scale_hint"],
                "headers": json.loads(str(tb["headers_json"])),
                "metadata": json.loads(str(tb["metadata_json"])),
                "cells": [
                    {
                        "row": int(c["row_num"]),
                        "col": int(c["col_num"]),
                        "raw_text": str(c["raw_text"]),
                        "normalized_text": str(c["normalized_text"]),
                        "source_rows": json.loads(str(c["source_rows_json"])),
                        "bold": bool(c["bold"]),
                        "indent": int(c["indent"]),
                        "is_header": bool(c["is_header"]),
                        "metadata": json.loads(str(c["metadata_json"])),
                    }
                    for c in cell_rows
                ],
            }
        )
    doc_row = con.execute(
        "SELECT blob_sha256, state FROM document_record WHERE id = ?",
        (document_id,),
    ).fetchone()
    return {
        "document_id": document_id,
        "blob_sha256": str(doc_row["blob_sha256"]) if doc_row is not None else None,
        "document_state": str(doc_row["state"]) if doc_row is not None else None,
        "statement_version_id": sv_id,
        "version_number": int(sv_row["version_number"]),
        "parent_version_id": sv_row["parent_version_id"],
        "source_kind": str(sv_row["source_kind"]),
        "header_rows": json.loads(str(sv_row["header_rows_json"])),
        "column_hints": json.loads(str(sv_row["column_hints_json"])),
        "warnings": json.loads(str(sv_row["warnings_json"])),
        "created_at": str(sv_row["created_at"]),
        "tables": tables_out,
    }


def _tables_payload_to_blocks(
    payload: dict[str, Any],
    edits: Sequence[RescueCellEdit],
    header_rows: Sequence[int],
) -> list[TableBlock]:
    blob_sha = str(payload.get("blob_sha256") or sha256_text(str(payload["document_id"])))
    edits_by_sheet: dict[str, dict[tuple[int, int], str]] = {}
    for edit in edits:
        edits_by_sheet.setdefault(edit.sheet_or_page, {})[(edit.row, edit.col)] = edit.raw_text

    explicit_hdr_count = max(header_rows) if header_rows else 0
    blocks: list[TableBlock] = []
    for idx, tb in enumerate(payload.get("tables", [])):
        sheet = str(tb["sheet_or_page"])
        cell_map: dict[tuple[int, int], dict[str, Any]] = {}
        for cell in tb.get("cells", []):
            cell_map[(int(cell["row"]), int(cell["col"]))] = dict(cell)
        for coord, new_text in edits_by_sheet.get(sheet, {}).items():
            existing = cell_map.get(coord)
            if existing is not None:
                existing["raw_text"] = new_text
            else:
                cell_map[coord] = {
                    "row": coord[0],
                    "col": coord[1],
                    "raw_text": new_text,
                    "bold": coord[0] in header_rows,
                    "indent": 0,
                    "metadata": {},
                }
        cells: list[Cell] = []
        for (r_num, c_num), info in sorted(cell_map.items()):
            raw_text = str(info["raw_text"])
            meta_dict = info.get("metadata") or {}
            meta_tuple = tuple((str(k), str(v)) for k, v in sorted(meta_dict.items()))
            cells.append(
                Cell(
                    cell_id=cell_id(blob_sha, sheet, r_num, c_num),
                    evidence_id=evidence_id(blob_sha, f"{sheet}:R{r_num}C{c_num}", raw_text),
                    row=r_num,
                    col=c_num,
                    raw_text=raw_text,
                    bold=bool(info.get("bold", False)),
                    indent=int(info.get("indent", 0)),
                    metadata=meta_tuple,
                )
            )
        tb_meta = tb.get("metadata") or {}
        blocks.append(
            TableBlock(
                table_id=str(tb.get("table_id") or f"rescue_{idx}"),
                blob_sha256=blob_sha,
                sheet_or_page=sheet,
                headers=tuple(str(h) for h in tb.get("headers", [])),
                cells=tuple(cells),
                title=tb.get("title"),
                scale_hint=tb.get("scale_hint"),
                header_row_count=explicit_hdr_count,
                metadata=tuple((str(k), str(v)) for k, v in sorted(tb_meta.items())),
            )
        )

    # Allow Rescue edits targeting a brand-new sheet_or_page if document initially had 0 tables.
    existing_sheets = {b.sheet_or_page for b in blocks}
    for sheet, coord_edits in sorted(edits_by_sheet.items()):
        if sheet in existing_sheets:
            continue
        cells = [
            Cell(
                cell_id=cell_id(blob_sha, sheet, r_num, c_num),
                evidence_id=evidence_id(blob_sha, f"{sheet}:R{r_num}C{c_num}", txt),
                row=r_num,
                col=c_num,
                raw_text=txt,
                bold=r_num in header_rows,
            )
            for (r_num, c_num), txt in sorted(coord_edits.items())
        ]
        blocks.append(
            TableBlock(
                table_id=f"rescue_{sha256_text(f'{blob_sha}:{sheet}')[:16]}",
                blob_sha256=blob_sha,
                sheet_or_page=sheet,
                headers=(),
                cells=tuple(cells),
                title=sheet,
                header_row_count=explicit_hdr_count,
            )
        )
    return blocks


class GridRescueService:
    """Versioned, non-destructive Grid Rescue v0 backed by SQLite + ``audit_event``."""

    def __init__(self, database: Database, blob_store: BlobStore | None = None) -> None:
        self._database = database
        self._blob_store = blob_store

    def register_initial_blocks(
        self,
        document_id: str,
        blocks: Sequence[TableBlock],
        *,
        blob_sha256: str | None = None,
        source_kind: str = "EXTRACTED",
        warnings: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        """Persist version 1 normalized grid rows without altering any immutable blob."""
        grids = normalize_grids(blocks)
        header_rows = sorted({r for g in grids for r in g.header_rows})
        merged_warnings = [*warnings, *(w for g in grids for w in g.warnings)]
        with self._database._connection() as con:
            existing_doc = con.execute(
                "SELECT id FROM document_record WHERE id = ?",
                (document_id,),
            ).fetchone()
            if existing_doc is None and blob_sha256 is not None:
                now = _utc_now()
                con.execute(
                    "INSERT INTO document_record (id, blob_sha256, state, created_at, updated_at) "
                    "VALUES (?, ?, 'RECEIVED', ?, ?)",
                    (document_id, blob_sha256, now, now),
                )
            prev = con.execute(
                "SELECT id, version_number FROM statement_version WHERE document_id = ? "
                "ORDER BY version_number DESC LIMIT 1",
                (document_id,),
            ).fetchone()
            version_number = int(prev["version_number"]) + 1 if prev is not None else 1
            parent_id = str(prev["id"]) if prev is not None else None
            _persist_version(
                con,
                document_id=document_id,
                version_number=version_number,
                parent_version_id=parent_id,
                source_kind=source_kind,
                grids=grids,
                header_rows=header_rows,
                column_hints={},
                warnings=merged_warnings,
            )
            payload = _load_latest_version_payload(con, document_id)
            assert payload is not None
            return payload

    def load_grid(self, document_id: str) -> dict[str, Any]:
        """Load the latest versioned grid (or derive one non-destructively from ``B0`` blob)."""
        with self._database._connection() as con:
            existing = _load_latest_version_payload(con, document_id)
            if existing is not None:
                return existing
            doc_row = con.execute(
                "SELECT blob_sha256, state FROM document_record WHERE id = ?",
                (document_id,),
            ).fetchone()
            if doc_row is None:
                raise RescueDocumentNotFoundError(f"Document {document_id!r} was not found.")
            blob_sha = str(doc_row["blob_sha256"])
            blob_row = con.execute(
                "SELECT filename FROM blob WHERE sha256 = ?",
                (blob_sha,),
            ).fetchone()

        if self._blob_store is not None and blob_row is not None:
            raw_bytes = self._blob_store.read_bytes(blob_sha)
            extracted = extract_document(str(blob_row["filename"]), raw_bytes)
            return self.register_initial_blocks(
                document_id,
                extracted.tables,
                blob_sha256=blob_sha,
                source_kind="AUTO_RESCUE_INIT",
                warnings=extracted.warnings,
            )

        return self.register_initial_blocks(
            document_id,
            (),
            blob_sha256=blob_sha,
            source_kind="EMPTY_RESCUE_INIT",
        )

    def save_grid(self, document_id: str, request: RescueSaveRequest) -> dict[str, Any]:
        """Create a new ``statement_version`` with manual edits and log ``GRID_RESCUE_SAVED``."""
        current = self.load_grid(document_id)
        prev_version_id = str(current["statement_version_id"])
        next_version_number = int(current["version_number"]) + 1
        header_rows = (
            sorted(set(request.header_rows))
            if request.header_rows
            else list(current["header_rows"])
        )
        column_hints = dict(current["column_hints"])
        column_hints.update(request.column_hints)

        updated_blocks = _tables_payload_to_blocks(current, request.edits, header_rows)
        normalized = normalize_grids(updated_blocks)
        warnings = [w for g in normalized for w in g.warnings]

        with self._database._connection() as con:
            new_sv_id, created_at = _persist_version(
                con,
                document_id=document_id,
                version_number=next_version_number,
                parent_version_id=prev_version_id,
                source_kind="GRID_RESCUE",
                grids=normalized,
                header_rows=header_rows,
                column_hints=column_hints,
                warnings=warnings,
            )
            append_event(
                con,
                actor=request.actor,
                event_type="GRID_RESCUE_SAVED",
                entity_type="statement_version",
                entity_id=new_sv_id,
                payload={
                    "document_id": document_id,
                    "parent_version_id": prev_version_id,
                    "version_number": next_version_number,
                    "edit_count": len(request.edits),
                    "header_rows": header_rows,
                    "column_hints": column_hints,
                },
                ts_utc=created_at,
            )
            saved = _load_latest_version_payload(con, document_id)
            assert saved is not None
            return saved
