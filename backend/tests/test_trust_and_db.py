"""Tests for B0 trust boundary, audit hash chain, DB triggers, state machine, and ERR-001..014."""

from __future__ import annotations

import sqlite3
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.db import Database
from balanciv.db.audit import append_event, create_checkpoint, verify_chain
from balanciv.db.state_machine import assert_draft_export_allowed
from balanciv.errors import ERROR_CATALOG, BalancivError, error_payload
from balanciv.trust import BlobStore, scan_upload_bytes


def _make_zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries:
            zf.writestr(name, content)
    return buf.getvalue()


def test_scanner_flags_zip_bomb_path_traversal_macro_external_link_and_encrypted_pdf() -> None:
    # Zip bomb (high compression ratio)
    bomb_bytes = _make_zip_bytes([("xl/worksheets/sheet1.xml", b"0" * 200_000)])
    bomb_scan = scan_upload_bytes("bomb.xlsx", bomb_bytes, max_zip_ratio=50)
    assert bomb_scan.safe is False
    assert bomb_scan.status == "QUARANTINED"
    assert bomb_scan.error_code == "ERR-004"

    # Path traversal
    trav_bytes = _make_zip_bytes([("../evil.txt", b"boom")])
    trav_scan = scan_upload_bytes("evil.xlsx", trav_bytes)
    assert trav_scan.safe is False
    assert trav_scan.status == "QUARANTINED"
    assert "traversal" in ";".join(trav_scan.findings).lower()

    # Macro detection (vbaProject.bin) + external link
    macro_bytes = _make_zip_bytes(
        [
            ("xl/vbaProject.bin", b"VBA"),
            ("xl/worksheets/_rels/sheet1.xml.rels", b'<Rel TargetMode="External"/>'),
        ]
    )
    macro_scan = scan_upload_bytes("macros.xlsx", macro_bytes)
    assert macro_scan.safe is False
    assert macro_scan.macros_detected is True
    assert macro_scan.external_links_detected is True

    # Password-protected PDF -> ERR-003
    enc_pdf = b"%PDF-1.7\n1 0 obj << /Encrypt 2 0 R >> endobj\n%%EOF"
    pdf_scan = scan_upload_bytes("secret.pdf", enc_pdf)
    assert pdf_scan.safe is False
    assert pdf_scan.password_protected is True
    assert pdf_scan.error_code == "ERR-003"


def test_blob_store_immutability_duplicate_err008_and_quarantine(tmp_path: Path) -> None:
    db = Database(tmp_path / "trust.db")
    store = BlobStore(tmp_path / "blobs")
    csv_bytes = b"Account Code,Account Name,Debit,Credit\n1001,Cash,100,0\n"

    with db._connection() as con:
        first = store.store(con, filename="tb.csv", data=csv_bytes)
        assert first.is_duplicate is False
        assert first.blob.status == "OK"
        assert store.read_bytes(first.blob.sha256) == csv_bytes

        dup = store.store(con, filename="tb_copy.csv", data=csv_bytes)
        assert dup.is_duplicate is True
        assert dup.error is not None
        assert dup.error["code"] == "ERR-008"
        assert dup.error["existing_sha256"] == first.blob.sha256

        bad = store.store(con, filename="bad.pdf", data=b"%PDF-1.7 /Encrypt <<>> %%EOF")
        assert bad.is_duplicate is False
        assert bad.blob.status == "QUARANTINED"
        assert bad.error is not None and bad.error["code"] == "ERR-003"
        assert bad.error["preserved"] is True


def test_audit_event_hash_chain_immutability_and_tamper_detection(tmp_path: Path) -> None:
    db = Database(tmp_path / "audit.db")
    with db._connection() as con:
        ev1 = append_event(
            con,
            actor="system",
            event_type="DOC_RECEIVED",
            entity_type="document",
            entity_id="d1",
            payload={"sha256": "abc"},
        )
        ev2 = append_event(
            con,
            actor="user:1",
            event_type="DOC_MAPPED",
            entity_type="document",
            entity_id="d1",
            payload={"rows": 12},
        )
        assert ev2["prev_hash"] == ev1["this_hash"]
        assert verify_chain(con) is None
        ckpt = create_checkpoint(con)
        assert ckpt["event_seq"] == ev2["seq"]

        # DB triggers MUST reject UPDATE and DELETE on audit_event.
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            con.execute("UPDATE audit_event SET actor = 'mallory' WHERE seq = ?", (ev1["seq"],))
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            con.execute("DELETE FROM audit_event WHERE seq = ?", (ev1["seq"],))

    # Simulate out-of-band tampering (drop trigger, mutate row) -> verify_chain catches it.
    with db._connection() as con:
        con.execute("DROP TRIGGER audit_event_no_update")
        con.execute("UPDATE audit_event SET actor = 'mallory' WHERE seq = 1")
        assert verify_chain(con) == 1

    # Restarting Database must refuse tampered audit chain.
    with pytest.raises(RuntimeError, match="ERR-011"):
        Database(tmp_path / "audit.db")


def test_state_machine_triggers_and_draft_export_gate(tmp_path: Path) -> None:
    db = Database(tmp_path / "sm.db")
    with db._connection() as con:
        proj_id = "p1"
        con.execute(
            "INSERT INTO projects (id, name, entity_name, default_framework, created_at) "
            "VALUES (?, 'P', 'E', 'IND_AS_SCH_III', '2026-01-01T00:00:00Z')",
            (proj_id,),
        )
        con.execute(
            "INSERT INTO document_record (id, blob_sha256, state, created_at, updated_at) "
            "VALUES ('d1', 'aaa', 'RECEIVED', 't', 't')"
        )
        con.execute(
            "UPDATE document_record SET state = 'ROUTED' WHERE id = 'd1'"
        )
        # Illegal jump RECEIVED/ROUTED -> EXPORTED rejected by trigger.
        with pytest.raises(sqlite3.IntegrityError, match="illegal document state transition"):
            con.execute("UPDATE document_record SET state = 'EXPORTED' WHERE id = 'd1'")

        con.execute(
            "INSERT INTO workspace_record (id, project_id, state, created_at, updated_at) "
            "VALUES ('w1', ?, 'WS_DRAFT', 't', 't')",
            (proj_id,),
        )
        con.execute("UPDATE workspace_record SET state = 'WS_STITCHED' WHERE id = 'w1'")
        with pytest.raises(sqlite3.IntegrityError, match="illegal workspace state transition"):
            con.execute("UPDATE workspace_record SET state = 'WS_EXPORTED' WHERE id = 'w1'")

    assert assert_draft_export_allowed("MAPPED")["watermarked"] is True
    assert assert_draft_export_allowed("MAPPED")["mutates_state"] is False
    for blocked_state in ("INGESTION_FAILED", "QUARANTINED"):
        with pytest.raises(BalancivError) as exc_info:
            assert_draft_export_allowed(blocked_state)
        assert exc_info.value.code == "ERR-012"
        assert exc_info.value.http_status == 422


def test_error_catalog_and_global_unhandled_handler_returns_err014(tmp_path: Path) -> None:
    expected_codes = {f"ERR-{i:03d}" for i in range(1, 15)}
    assert set(ERROR_CATALOG.keys()) == expected_codes
    for code in expected_codes:
        payload = error_payload(code)
        assert set(("code", "message", "retryable", "preserved", "next_actions")) <= set(payload)

    app = create_app(tmp_path / "err.db")

    @app.get("/api/_boom_test")
    def _boom() -> dict[str, str]:
        raise RuntimeError("sensitive internal secret")

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/_boom_test")
    assert resp.status_code == 500
    err = resp.json()["error"]
    assert err["code"] == "ERR-014"
    assert "sensitive internal secret" not in resp.text
    assert err["retryable"] is True
    assert isinstance(err["next_actions"], list) and err["next_actions"]
