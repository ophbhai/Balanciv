"""``O8`` Manual Review Workbench: flags, live arithmetic delta, maker-checker & bulk guard."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from balanciv.db.audit import append_event
from balanciv.kernel.ids import canonical_json
from balanciv.kernel.money import to_base_minor
from balanciv.kernel.numeric import parse_amount


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_minor_exact(raw: str | None) -> int | None:
    if raw is None:
        return None
    parsed = parse_amount(raw)
    if parsed.value is None:
        return None
    minor, _sub = to_base_minor(parsed.value, parsed.suffix_scale_pow10)
    return minor


def _recompute_page_and_job_state(con: sqlite3.Connection, job_id: str, page_no: int) -> None:
    open_page_flags = con.execute(
        "SELECT COUNT(*) FROM ocr_flag "
        "WHERE job_id = ? AND state = 'OPEN' AND ("
        "  (scope = 'PAGE' AND target_id = ?) OR "
        "  (scope = 'TABLE' AND target_id IN ("
        "      SELECT id FROM ocr_table WHERE job_id = ? AND page_no = ?"
        "  )) OR "
        "  (scope = 'CELL' AND EXISTS ("
        "      SELECT 1 FROM ocr_cell oc JOIN ocr_table ot ON oc.table_id = ot.id "
        "      WHERE ot.job_id = ? AND ot.page_no = ? AND oc.cell_id = ocr_flag.target_id"
        "  )) OR "
        "  (scope = 'CONSTRAINT' AND EXISTS ("
        "      SELECT 1 FROM ocr_constraint ok JOIN ocr_table ot ON ok.table_id = ot.id "
        "      WHERE ot.job_id = ? AND ot.page_no = ? AND ok.id = ocr_flag.target_id"
        "  ))"
        ")",
        (job_id, str(page_no), job_id, page_no, job_id, page_no, job_id, page_no),
    ).fetchone()[0]
    unconfirmed_material = con.execute(
        "SELECT COUNT(*) FROM manual_entry me "
        "JOIN ocr_flag f ON me.flag_id = f.id "
        "WHERE f.job_id = ? AND me.materiality_exceeded = 1 AND me.second_confirm_by IS NULL "
        "AND (me.table_id IN (SELECT id FROM ocr_table WHERE job_id = ? AND page_no = ?) "
        "     OR f.target_id = ?)",
        (job_id, job_id, page_no, str(page_no)),
    ).fetchone()[0]
    new_page_state = (
        "PAGE_RESOLVED"
        if (int(open_page_flags) == 0 and int(unconfirmed_material) == 0)
        else "PAGE_NEEDS_HUMAN"
    )
    con.execute(
        "UPDATE ocr_page SET state = ? WHERE job_id = ? AND page_no = ?",
        (new_page_state, job_id, page_no),
    )

    states = [
        str(r[0])
        for r in con.execute("SELECT state FROM ocr_page WHERE job_id = ?", (job_id,)).fetchall()
    ]
    if states and all(s == "PAGE_RESOLVED" for s in states):
        new_job_state = "COMPLETE"
        con.execute(
            "UPDATE ocr_job SET state = ?, finished_at = ? WHERE id = ?",
            (new_job_state, _utc_now(), job_id),
        )
    else:
        con.execute(
            "UPDATE ocr_job SET state = 'PARTIAL_NEEDS_HUMAN' WHERE id = ? "
            "AND state NOT IN ('PAUSED_LOW_MEMORY', 'PAUSED_BY_USER', 'FAILED_SAFE')",
            (job_id,),
        )


def evaluate_constraints_live(
    con: sqlite3.Connection,
    table_id: str,
    *,
    overrides: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate all linear constraints on ``table_id`` in integer paise (zero float math)."""
    cell_rows = con.execute(
        "SELECT cell_id, final_text, text_top1 FROM ocr_cell WHERE table_id = ?",
        (table_id,),
    ).fetchall()
    values_minor: dict[str, int] = {}
    for row in cell_rows:
        cid = str(row[0])
        raw: str | None
        if overrides and cid in overrides:
            raw = overrides[cid]
        else:
            raw = (
                str(row[1])
                if row[1] is not None
                else (str(row[2]) if row[2] is not None else None)
            )
        parsed = _parse_minor_exact(raw)
        if parsed is not None:
            values_minor[cid] = parsed

    con_rows = con.execute(
        "SELECT id, kind, lhs_json, rhs_json, tolerance, hypothesis "
        "FROM ocr_constraint WHERE table_id = ? ORDER BY id ASC",
        (table_id,),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for crow in con_rows:
        c_id = str(crow[0])
        kind = str(crow[1])
        lhs_terms = json.loads(str(crow[2]))
        rhs_terms = json.loads(str(crow[3]))
        tolerance = int(crow[4])
        hypothesis = bool(crow[5])

        computed_minor = 0
        for item in lhs_terms:
            if "cell_id" in item:
                computed_minor += int(item.get("coeff", 1)) * values_minor.get(
                    str(item["cell_id"]), 0
                )
            elif "const_minor" in item:
                computed_minor += int(item["const_minor"])
        printed_minor = 0
        for item in rhs_terms:
            if "cell_id" in item:
                printed_minor += int(item.get("coeff", 1)) * values_minor.get(
                    str(item["cell_id"]), 0
                )
            elif "const_minor" in item:
                printed_minor += int(item["const_minor"])
        delta_minor = computed_minor - printed_minor
        satisfied = abs(delta_minor) <= tolerance
        results.append(
            {
                "constraint_id": c_id,
                "kind": kind,
                "computed_minor": computed_minor,
                "printed_minor": printed_minor,
                "delta_minor": delta_minor,
                "tolerance_minor": tolerance,
                "hypothesis": hypothesis,
                "satisfied": satisfied,
            }
        )
    return results


def _sync_constraint_flags(
    con: sqlite3.Connection,
    *,
    job_id: str,
    table_id: str,
    deltas: Sequence[dict[str, Any]],
) -> None:
    now = _utc_now()
    for d in deltas:
        cid = str(d["constraint_id"])
        existing = con.execute(
            "SELECT id, state FROM ocr_flag "
            "WHERE job_id = ? AND scope = 'CONSTRAINT' AND target_id = ? "
            "AND code = 'SUBTOTAL_MISMATCH' LIMIT 1",
            (job_id, cid),
        ).fetchone()
        if d["satisfied"]:
            if existing is not None and str(existing[1]) == "OPEN":
                con.execute(
                    "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = 'arithmetic_gate', "
                    "resolution_json = ? WHERE id = ?",
                    (canonical_json(d), str(existing[0])),
                )
        else:
            if existing is None:
                fid = f"flg_{uuid.uuid4().hex[:20]}"
                con.execute(
                    "INSERT INTO ocr_flag ("
                    "id, job_id, scope, target_id, code, severity, detail_json, created_at, state"
                    ") VALUES (?, ?, 'CONSTRAINT', ?, 'SUBTOTAL_MISMATCH', 'ERROR', ?, ?, 'OPEN')",
                    (fid, job_id, cid, canonical_json(d), now),
                )
            else:
                con.execute(
                    "UPDATE ocr_flag SET state = 'OPEN', detail_json = ?, resolved_by = NULL, "
                    "resolution_json = NULL WHERE id = ?",
                    (canonical_json(d), str(existing[0])),
                )


def save_manual_table(
    con: sqlite3.Connection,
    *,
    job_id: str,
    page_no: int,
    rows: Sequence[Sequence[str]],
    constraints: Sequence[dict[str, Any]] | None = None,
    user: str,
    materiality_minor: int = 100_000_00,
    bbox: tuple[int, int, int, int] | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Save pasted/typed manual grid, evaluate constraints, and enforce maker-checker."""
    now = _utc_now()
    existing_tbl = con.execute(
        "SELECT id, version FROM ocr_table WHERE job_id = ? AND page_no = ? "
        "ORDER BY version DESC LIMIT 1",
        (job_id, page_no),
    ).fetchone()
    if existing_tbl is not None:
        table_id = str(existing_tbl[0])
        new_version = int(existing_tbl[1]) + 1
        con.execute(
            "UPDATE ocr_table SET version = ?, bbox_json = ? WHERE id = ?",
            (new_version, canonical_json(list(bbox)) if bbox else None, table_id),
        )
        con.execute("DELETE FROM ocr_cell WHERE table_id = ?", (table_id,))
        con.execute("DELETE FROM ocr_constraint WHERE table_id = ?", (table_id,))
    else:
        table_id = f"otbl_{uuid.uuid4().hex[:20]}"
        new_version = 1
        con.execute(
            "INSERT INTO ocr_table "
            "(id, job_id, page_no, bbox_json, structure_confidence, round, version) "
            "VALUES (?, ?, ?, ?, 1.0, 0, 1)",
            (table_id, job_id, page_no, canonical_json(list(bbox)) if bbox else None),
        )

    # Ensure a flag exists to anchor material manual_entry rows.
    page_flag = con.execute(
        "SELECT id FROM ocr_flag WHERE job_id = ? AND scope = 'PAGE' AND target_id = ? "
        "AND code = 'NO_TABLE_FOUND' LIMIT 1",
        (job_id, str(page_no)),
    ).fetchone()
    anchor_flag_id: str
    if page_flag is not None:
        anchor_flag_id = str(page_flag[0])
        con.execute(
            "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = ?, resolution_json = ? "
            "WHERE id = ?",
            (
                user,
                canonical_json({"table_id": table_id, "source": "manual_table"}),
                anchor_flag_id,
            ),
        )
    else:
        anchor_flag_id = f"flg_{uuid.uuid4().hex[:20]}"
        con.execute(
            "INSERT INTO ocr_flag ("
            "id, job_id, scope, target_id, code, severity, detail_json, created_at, state, "
            "resolved_by, resolution_json"
            ") VALUES (?, ?, 'PAGE', ?, 'NO_TABLE_FOUND', 'INFO', '{}', ?, 'RESOLVED', ?, ?)",
            (
                anchor_flag_id,
                job_id,
                str(page_no),
                now,
                user,
                canonical_json({"table_id": table_id, "source": "manual_table"}),
            ),
        )

    material_entries: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, raw_val in enumerate(row, start=1):
            val = str(raw_val)
            cid = f"r{r_idx}c{c_idx}"
            con.execute(
                "INSERT INTO ocr_cell ("
                "table_id, cell_id, row, col, bbox_json, text_top1, conf_top1, "
                "candidates_json, verification_level, final_text, final_source"
                ") VALUES (?, ?, ?, ?, NULL, ?, 1.0, '[]', 'M', ?, 'manual')",
                (table_id, cid, r_idx, c_idx, val, val),
            )
            minor = _parse_minor_exact(val)
            if minor is not None and abs(minor) > materiality_minor:
                entry_id = f"me_{uuid.uuid4().hex[:20]}"
                con.execute(
                    "INSERT INTO manual_entry ("
                    "id, flag_id, table_id, cell_id, value_text, original_text, candidates_json, "
                    "user, ts, crop_sha256, materiality_exceeded"
                    ") VALUES (?, ?, ?, ?, ?, NULL, '[]', ?, ?, NULL, 1)",
                    (entry_id, anchor_flag_id, table_id, cid, val, user, now),
                )
                material_entries.append(entry_id)

    for idx, cdef in enumerate(constraints or (), start=1):
        c_id = str(cdef.get("id") or f"{table_id}_k{idx}")
        con.execute(
            "INSERT INTO ocr_constraint ("
            "id, table_id, kind, lhs_json, rhs_json, tolerance, hypothesis, round"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            (
                c_id,
                table_id,
                str(cdef.get("kind", "SUM")),
                canonical_json(cdef.get("lhs", [])),
                canonical_json(cdef.get("rhs", [])),
                int(cdef.get("tolerance", 0)),
                1 if cdef.get("hypothesis") else 0,
            ),
        )

    deltas = evaluate_constraints_live(con, table_id)
    _sync_constraint_flags(con, job_id=job_id, table_id=table_id, deltas=deltas)
    _recompute_page_and_job_state(con, job_id, page_no)

    append_event(
        con,
        actor=actor or user,
        event_type="OCR_MANUAL_TABLE_SAVED",
        entity_type="ocr_table",
        entity_id=table_id,
        payload={
            "job_id": job_id,
            "page_no": page_no,
            "version": new_version,
            "rows": len(rows),
            "material_entries": len(material_entries),
            "constraints_all_satisfied": all(d["satisfied"] for d in deltas),
        },
        ts_utc=now,
    )
    page_state = str(
        con.execute(
            "SELECT state FROM ocr_page WHERE job_id = ? AND page_no = ?",
            (job_id, page_no),
        ).fetchone()[0]
    )
    job_state = str(
        con.execute("SELECT state FROM ocr_job WHERE id = ?", (job_id,)).fetchone()[0]
    )
    return {
        "table_id": table_id,
        "version": new_version,
        "page_no": page_no,
        "page_state": page_state,
        "job_state": job_state,
        "constraints": deltas,
        "material_entry_ids": material_entries,
    }


def apply_manual_entry(
    con: sqlite3.Connection,
    *,
    flag_id: str,
    value_text: str,
    user: str,
    materiality_minor: int = 100_000_00,
    crop_sha256: str | None = None,
) -> dict[str, Any]:
    """Apply a single manual cell value, record ``manual_entry``, and re-evaluate constraints."""
    flag_row = con.execute(
        "SELECT id, job_id, scope, target_id, code, detail_json FROM ocr_flag WHERE id = ?",
        (flag_id,),
    ).fetchone()
    if flag_row is None:
        raise LookupError(f"OCR flag {flag_id!r} was not found.")

    job_id = str(flag_row[1])
    target_id = str(flag_row[3])
    detail = json.loads(str(flag_row[5])) if flag_row[5] else {}
    table_id = str(detail["table_id"]) if "table_id" in detail else None
    cell_id = str(detail["cell_id"]) if "cell_id" in detail else target_id
    if table_id is None:
        found = con.execute(
            "SELECT oc.table_id FROM ocr_cell oc JOIN ocr_table ot ON oc.table_id = ot.id "
            "WHERE ot.job_id = ? AND oc.cell_id = ? LIMIT 1",
            (job_id, cell_id),
        ).fetchone()
        if found is not None:
            table_id = str(found[0])

    original_text: str | None = None
    candidates_json = "[]"
    page_no: int | None = None
    if table_id is not None:
        cell_row = con.execute(
            "SELECT text_top1, candidates_json FROM ocr_cell WHERE table_id = ? AND cell_id = ?",
            (table_id, cell_id),
        ).fetchone()
        if cell_row is not None:
            original_text = str(cell_row[0]) if cell_row[0] is not None else None
            candidates_json = str(cell_row[1])
            con.execute(
                "UPDATE ocr_cell SET final_text = ?, final_source = 'manual', "
                "verification_level = 'M' WHERE table_id = ? AND cell_id = ?",
                (value_text, table_id, cell_id),
            )
        t_row = con.execute(
            "SELECT page_no FROM ocr_table WHERE id = ?",
            (table_id,),
        ).fetchone()
        if t_row is not None:
            page_no = int(t_row[0])

    minor = _parse_minor_exact(value_text)
    material_exceeded = bool(minor is not None and abs(minor) > materiality_minor)
    now = _utc_now()
    entry_id = f"me_{uuid.uuid4().hex[:20]}"
    con.execute(
        "INSERT INTO manual_entry ("
        "id, flag_id, table_id, cell_id, value_text, original_text, candidates_json, "
        "user, ts, crop_sha256, materiality_exceeded"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            entry_id,
            flag_id,
            table_id,
            cell_id,
            value_text,
            original_text,
            candidates_json,
            user,
            now,
            crop_sha256,
            1 if material_exceeded else 0,
        ),
    )

    deltas: list[dict[str, Any]] = []
    if table_id is not None:
        deltas = evaluate_constraints_live(con, table_id)
        _sync_constraint_flags(con, job_id=job_id, table_id=table_id, deltas=deltas)

    all_ok = all(d["satisfied"] for d in deltas)
    if not material_exceeded and all_ok:
        con.execute(
            "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = ?, resolution_json = ? "
            "WHERE id = ?",
            (user, canonical_json({"entry_id": entry_id, "value_text": value_text}), flag_id),
        )

    if page_no is not None:
        _recompute_page_and_job_state(con, job_id, page_no)

    append_event(
        con,
        actor=user,
        event_type="OCR_MANUAL_ENTRY",
        entity_type="manual_entry",
        entity_id=entry_id,
        payload={
            "flag_id": flag_id,
            "table_id": table_id,
            "cell_id": cell_id,
            "materiality_exceeded": material_exceeded,
            "constraints_all_satisfied": all_ok,
        },
        ts_utc=now,
    )
    return {
        "entry_id": entry_id,
        "flag_id": flag_id,
        "table_id": table_id,
        "cell_id": cell_id,
        "verification_level": "M",
        "materiality_exceeded": material_exceeded,
        "requires_second_confirm": material_exceeded,
        "constraints": deltas,
    }


def confirm_manual_entry(
    con: sqlite3.Connection,
    *,
    entry_id: str,
    confirmer: str,
    retyped_value: str | None = None,
    single_user_blind_retype: bool = False,
) -> dict[str, Any]:
    """Maker-checker second confirmation (rejects same-user unless blind retype matches)."""
    row = con.execute(
        "SELECT me.id, me.flag_id, me.table_id, me.value_text, me.user, f.job_id "
        "FROM manual_entry me JOIN ocr_flag f ON me.flag_id = f.id WHERE me.id = ?",
        (entry_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"Manual entry {entry_id!r} was not found.")

    flag_id = str(row[1])
    table_id = str(row[2]) if row[2] is not None else None
    stored_value = str(row[3])
    maker = str(row[4])
    job_id = str(row[5])

    if confirmer.strip() == maker.strip():
        if not single_user_blind_retype:
            raise PermissionError(
                "Maker-checker violation: confirmer must differ from maker unless "
                "single_user_blind_retype=True with a matching retyped value."
            )
        if retyped_value is None or retyped_value.strip() != stored_value.strip():
            raise ValueError("Blind retype value does not match original manual entry.")

    now = _utc_now()
    con.execute(
        "UPDATE manual_entry SET second_confirm_by = ?, second_confirm_ts = ? WHERE id = ?",
        (confirmer, now, entry_id),
    )

    deltas: list[dict[str, Any]] = []
    if table_id is not None:
        deltas = evaluate_constraints_live(con, table_id)
        _sync_constraint_flags(con, job_id=job_id, table_id=table_id, deltas=deltas)
        if all(d["satisfied"] for d in deltas):
            con.execute(
                "UPDATE ocr_flag SET state = 'RESOLVED', resolved_by = ?, resolution_json = ? "
                "WHERE id = ?",
                (confirmer, canonical_json({"entry_id": entry_id, "confirmed": True}), flag_id),
            )
        t_row = con.execute("SELECT page_no FROM ocr_table WHERE id = ?", (table_id,)).fetchone()
        if t_row is not None:
            _recompute_page_and_job_state(con, job_id, int(t_row[0]))

    append_event(
        con,
        actor=confirmer,
        event_type="OCR_MANUAL_CONFIRMED",
        entity_type="manual_entry",
        entity_id=entry_id,
        payload={
            "maker": maker,
            "confirmer": confirmer,
            "single_user_blind_retype": single_user_blind_retype,
        },
        ts_utc=now,
    )
    return {
        "entry_id": entry_id,
        "confirmed": True,
        "second_confirm_by": confirmer,
        "second_confirm_ts": now,
        "constraints": deltas,
    }


def bulk_accept_cells(
    con: sqlite3.Connection,
    *,
    table_id: str,
    cell_ids: Sequence[str],
    user: str,
    reason: str,
) -> dict[str, Any]:
    """Allow bulk accept ONLY on ``V2`` cells with a logged reason (reject ``V0``/``V1``)."""
    clean_reason = reason.strip()
    if not clean_reason:
        raise ValueError("Bulk accept requires a non-empty logged reason.")
    if not cell_ids:
        return {"accepted_count": 0, "table_id": table_id}

    placeholders = ", ".join("?" for _ in cell_ids)
    rows = con.execute(
        f"SELECT cell_id, verification_level, text_top1 FROM ocr_cell "
        f"WHERE table_id = ? AND cell_id IN ({placeholders})",
        (table_id, *cell_ids),
    ).fetchall()
    disallowed = [
        (str(r[0]), str(r[1]))
        for r in rows
        if str(r[1]) != "V2"
    ]
    if disallowed:
        raise ValueError(
            f"Bulk accept blocked: only V2 cells are eligible (found {disallowed})."
        )
    if len(rows) != len(set(cell_ids)):
        raise LookupError("One or more requested cell_ids were not found on table.")

    now = _utc_now()
    for cid, _lvl, top1 in rows:
        con.execute(
            "UPDATE ocr_cell SET final_text = COALESCE(final_text, ?), final_source = 'bulk_v2' "
            "WHERE table_id = ? AND cell_id = ?",
            (top1, table_id, str(cid)),
        )
    append_event(
        con,
        actor=user,
        event_type="OCR_BULK_ACCEPT",
        entity_type="ocr_table",
        entity_id=table_id,
        payload={"cell_ids": list(cell_ids), "reason": clean_reason, "level": "V2"},
        ts_utc=now,
    )
    return {"accepted_count": len(rows), "table_id": table_id, "reason": clean_reason}


def get_workbench_payload(con: sqlite3.Connection, job_id: str) -> dict[str, Any]:
    """Return materiality-sorted open flags, tables, cells, constraints & maker-checker queue."""
    job_row = con.execute(
        "SELECT id, document_id, state, profile, priority FROM ocr_job WHERE id = ?",
        (job_id,),
    ).fetchone()
    if job_row is None:
        raise LookupError(f"OCR job {job_id!r} was not found.")

    flags_raw = con.execute(
        "SELECT id, scope, target_id, code, severity, detail_json, created_at, state, "
        "resolved_by, resolution_json FROM ocr_flag WHERE job_id = ? ORDER BY created_at ASC",
        (job_id,),
    ).fetchall()
    sev_rank = {"ERROR": 0, "WARNING": 1, "INFO": 2}
    flags = [
        {
            "id": str(r[0]),
            "scope": str(r[1]),
            "target_id": str(r[2]),
            "code": str(r[3]),
            "severity": str(r[4]),
            "detail": json.loads(str(r[5])) if r[5] else {},
            "created_at": str(r[6]),
            "state": str(r[7]),
            "resolved_by": r[8],
            "resolution": json.loads(str(r[9])) if r[9] else None,
        }
        for r in flags_raw
    ]
    flags.sort(key=lambda f: (0 if f["state"] == "OPEN" else 1, sev_rank.get(f["severity"], 9)))

    tables_raw = con.execute(
        "SELECT id, page_no, bbox_json, structure_confidence, round, version "
        "FROM ocr_table WHERE job_id = ? ORDER BY page_no ASC, id ASC",
        (job_id,),
    ).fetchall()
    tables_out: list[dict[str, Any]] = []
    for tr in tables_raw:
        tid = str(tr[0])
        cells_raw = con.execute(
            "SELECT cell_id, row, col, bbox_json, text_top1, conf_top1, candidates_json, "
            "verification_level, final_text, final_source FROM ocr_cell WHERE table_id = ? "
            "ORDER BY row ASC, col ASC",
            (tid,),
        ).fetchall()
        tables_out.append(
            {
                "table_id": tid,
                "page_no": int(tr[1]),
                "bbox": json.loads(str(tr[2])) if tr[2] else None,
                "structure_confidence": tr[3],
                "round": int(tr[4]),
                "version": int(tr[5]),
                "cells": [
                    {
                        "cell_id": str(c[0]),
                        "row": int(c[1]),
                        "col": int(c[2]),
                        "bbox": json.loads(str(c[3])) if c[3] else None,
                        "text_top1": c[4],
                        "conf_top1": c[5],
                        "candidates": json.loads(str(c[6])),
                        "verification_level": str(c[7]),
                        "final_text": c[8],
                        "final_source": c[9],
                    }
                    for c in cells_raw
                ],
                "constraints": evaluate_constraints_live(con, tid),
            }
        )

    pending_entries = con.execute(
        "SELECT me.id, me.flag_id, me.table_id, me.cell_id, me.value_text, me.user, me.ts "
        "FROM manual_entry me JOIN ocr_flag f ON me.flag_id = f.id "
        "WHERE f.job_id = ? AND me.materiality_exceeded = 1 AND me.second_confirm_by IS NULL "
        "ORDER BY me.ts ASC",
        (job_id,),
    ).fetchall()

    return {
        "job_id": str(job_row[0]),
        "document_id": str(job_row[1]),
        "state": str(job_row[2]),
        "profile": str(job_row[3]),
        "priority": str(job_row[4]),
        "flags": flags,
        "tables": tables_out,
        "pending_maker_checker": [
            {
                "entry_id": str(r[0]),
                "flag_id": str(r[1]),
                "table_id": r[2],
                "cell_id": r[3],
                "value_text": str(r[4]),
                "maker": str(r[5]),
                "ts": str(r[6]),
            }
            for r in pending_entries
        ],
    }
