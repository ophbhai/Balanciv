"""Comprehensive tests for Canonical Mapping Catalog v2.0 (data, DB, C1-C12, API)."""

from __future__ import annotations

import sqlite3
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from balanciv.api.app import create_app
from balanciv.catalog_v2 import (
    CATALOG_BY_CODE,
    CATALOG_VERSION,
    DERIVED_LINES_V2,
    LEGACY_54_MAP,
    SELECTABLE_CATALOG_V2,
    evaluate_c1_to_c12,
    resolve_v2,
)
from balanciv.db.audit import verify_chain
from balanciv.db.database import Database


def test_catalog_v2_exact_counts_families_and_legacy_54_parity() -> None:
    assert CATALOG_VERSION == "2.0"
    assert len(SELECTABLE_CATALOG_V2) == 232
    assert len(DERIVED_LINES_V2) == 20
    assert len(CATALOG_BY_CODE) == 252
    assert len(LEGACY_54_MAP) == 54

    fam_counts = Counter(entry.family for entry in SELECTABLE_CATALOG_V2)
    assert dict(fam_counts) == {
        "equity": 19,
        "non_current_liabilities": 15,
        "current_liabilities": 20,
        "non_current_assets": 19,
        "current_assets": 19,
        "revenue_and_income": 25,
        "expenses": 49,
        "cash_flow": 66,
    }

    assert all(e.selectable and not e.derived and e.code.strip() for e in SELECTABLE_CATALOG_V2)
    assert all(d.derived and not d.selectable and d.code.strip() for d in DERIVED_LINES_V2)


def test_catalog_v2_db_migration_constraints_and_triggers(tmp_path: Path) -> None:
    db_file = tmp_path / "cat_v2.db"
    Database(db_file)
    con = sqlite3.connect(str(db_file))
    con.execute("PRAGMA foreign_keys = ON")

    versions = {int(r[0]) for r in con.execute("SELECT version FROM schema_migrations").fetchall()}
    assert 7 in versions
    sel_count = con.execute("SELECT COUNT(*) FROM canonical_code WHERE selectable = 1").fetchone()[
        0
    ]
    der_count = con.execute("SELECT COUNT(*) FROM canonical_code WHERE derived = 1").fetchone()[0]
    assert sel_count == 232
    assert der_count == 20

    # Blank code disallowed.
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO ledger_mapping_v2 (ledger_id, period_id, code, updated_at) "
            "VALUES ('ldg_1', 'FY25', '   ', '2026-01-01')"
        )
    # Derived code blocked on INSERT by trigger (C2).
    with pytest.raises(sqlite3.IntegrityError, match="C2"):
        con.execute(
            "INSERT INTO ledger_mapping_v2 (ledger_id, period_id, code, updated_at) "
            "VALUES ('ldg_1', 'FY25', 'TOTAL_ASSETS', '2026-01-01')"
        )
    # Valid selectable insert works; duplicate (ledger_id, period_id) blocked (C10).
    con.execute(
        "INSERT INTO ledger_mapping_v2 (ledger_id, period_id, code, updated_at) "
        "VALUES ('ldg_1', 'FY25', 'TRADE_PAYABLES_MSME', '2026-01-01')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO ledger_mapping_v2 (ledger_id, period_id, code, updated_at) "
            "VALUES ('ldg_1', 'FY25', 'TRADE_PAYABLES_OTHERS', '2026-01-01')"
        )
    # Updating existing row to derived code blocked by trigger (C2).
    with pytest.raises(sqlite3.IntegrityError, match="C2"):
        con.execute(
            "UPDATE ledger_mapping_v2 SET code = 'TOTAL_CURRENT_ASSETS' WHERE ledger_id = 'ldg_1'"
        )
    # Retired legacy code absent from canonical_code blocked by FOREIGN KEY.
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        con.execute(
            "UPDATE ledger_mapping_v2 SET code = 'CURRENT_ASSETS' WHERE ledger_id = 'ldg_1'"
        )
    # Immutable primary key canonical_code.code.
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE canonical_code SET code = 'PPE_NEW' WHERE code = 'PPE'")
    # Derived + selectable CHECK constraint.
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE canonical_code SET selectable = 1 WHERE code = 'TOTAL_ASSETS'")
    # Confidence range check [0, 10000 bp].
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO ledger_mapping_v2 "
            "(ledger_id, period_id, code, confidence_bp, updated_at) "
            "VALUES ('ldg_2', 'FY25', 'PPE', 15000, '2026-01-01')"
        )
    con.close()


def test_catalog_v2_resolver_and_c1_to_c12_guards() -> None:
    _norm, cands, auto = resolve_v2(
        "Spectrum Licence Fee",
        tally_group="Indirect Expenses",
        amount=Decimal("1250000"),
        enabled_industries=("telecom",),
    )
    assert cands[0].code == "TELECOM_SPECTRUM_AMORTISATION"
    assert cands[0].reason == "exact alias"
    assert auto == "TELECOM_SPECTRUM_AMORTISATION"

    # Contra balance applies -0.10 penalty and sets sign_flag (C9).
    _n2, contra_cands, _a2 = resolve_v2(
        "Spectrum Licence Fee",
        tally_group="Indirect Expenses",
        amount=Decimal("-1250000"),
    )
    assert contra_cands[0].sign_flag is True
    assert Decimal(contra_cands[0].score) == Decimal("0.90")

    # Never resolves to derived lines.
    _n3, derived_attempt, _a3 = resolve_v2("TOTAL_ASSETS")
    assert all(c.code != "TOTAL_ASSETS" for c in derived_attempt)

    # All 12 controls evaluated cleanly.
    guards = evaluate_c1_to_c12(
        code="DEFERRED_TAX_ASSETS",
        amount=Decimal("-100"),
        enabled_industries=("general",),
        duplicate_exists=True,
        bs_assets=Decimal("1000"),
        bs_liabilities_equity=Decimal("900"),
        cf_closing=Decimal("50"),
        bs_cash=Decimal("60"),
        parent_split_diff=Decimal("10"),
        msme_diff=Decimal("5"),
        dta_dtl_offset_confirmed=False,
        cf_tie_diff=Decimal("2"),
    )
    by_id = {g.control_id: g for g in guards}
    assert set(by_id) == {f"C{i}" for i in range(1, 13)}
    assert by_id["C3"].status == "FAIL"
    assert by_id["C4"].status == "FAIL"
    assert by_id["C5"].status == "WARNING"
    assert by_id["C6"].status == "WARNING"
    assert by_id["C7"].status == "WARNING"
    assert by_id["C8"].status == "FAIL"
    assert by_id["C9"].status == "WARNING"
    assert by_id["C10"].status == "FAIL"


def test_catalog_v2_api_endpoints_and_legacy_backcompat(tmp_path: Path) -> None:
    app = create_app(tmp_path / "api_v2.db")
    client = TestClient(app)

    # Legacy endpoint untouched (54 codes).
    legacy = client.get("/api/taxonomy/canonical-codes")
    assert legacy.status_code == 200
    assert len(legacy.json()["canonical_codes"]) == 54

    # Default GET /api/catalog/v2 (general only).
    base_cat = client.get("/api/catalog/v2?selectable=true")
    assert base_cat.status_code == 200
    base_data = base_cat.json()
    assert base_data["version"] == "2.0"
    assert base_data["selectable_count"] == 232
    assert base_data["derived_count"] == 20
    assert base_data["derived_lines"] == []
    assert base_data["count"] < 232  # Telecom & NBFC filtered out by default

    # Enabling both telecom & nbfc exposes all 232 selectable codes.
    full_cat = client.get("/api/catalog/v2?industry=telecom,nbfc&selectable=true")
    assert full_cat.status_code == 200
    assert full_cat.json()["count"] == 232

    # Derived-only view returns the 20 read-only lines.
    der_cat = client.get("/api/catalog/v2?selectable=false")
    assert der_cat.status_code == 200
    assert der_cat.json()["count"] == 20
    assert all(
        line["derived"] is True and line["selectable"] is False
        for line in der_cat.json()["derived_lines"]
    )

    # Search finds telecom codes even when industry pack is OFF (C11).
    search_cat = client.get("/api/catalog/v2?search=spectrum&selectable=true")
    found_codes = [
        item["code"]
        for fam in search_cat.json()["families"]
        for sec in fam["sections"]
        for item in sec["items"]
    ]
    assert "TELECOM_SPECTRUM_AMORTISATION" in found_codes

    # POST /api/mappings/resolve rejects raw float money and returns Decimal string scores.
    assert (
        client.post("/api/mappings/resolve", json={"ledger": "Cash", "amount": 12.5}).status_code
        == 422
    )
    res_ok = client.post(
        "/api/mappings/resolve",
        json={
            "ledger": "Spectrum Licence Fee",
            "group": "Indirect Expenses",
            "amount": "1250000",
            "industry": ["telecom"],
        },
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["candidates"][0]["code"] == "TELECOM_SPECTRUM_AMORTISATION"

    # POST /api/mappings/confirm enforces C1, C2, C10, C11, C12 + legacy alias handling.
    assert (
        client.post("/api/mappings/confirm", json={"ledger_id": "l1", "code": ""}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/mappings/confirm", json={"ledger_id": "l1", "code": "TOTAL_ASSETS"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/mappings/confirm", json={"ledger_id": "l1", "code": "TRADE_PAYABLES"}
        ).status_code
        == 422
    )

    ok_save = client.post(
        "/api/mappings/confirm",
        json={
            "ledger_id": "ldg_9182",
            "code": "TELECOM_SPECTRUM_AMORTISATION",
            "period_id": "FY25",
            "enabled_industries": ["general"],  # Pack off -> C11 warning, still saved with warning
        },
    )
    assert ok_save.status_code == 201
    saved_body = ok_save.json()
    assert saved_body["saved"] is True
    assert "P&L > Expenses > Telecom" in saved_body["report_preview"]
    assert any(w["control_id"] == "C11" for w in saved_body["warnings"])

    # Duplicate blocked with 409 when allow_remap=False (C10).
    dup = client.post(
        "/api/mappings/confirm",
        json={
            "ledger_id": "ldg_9182",
            "code": "PPE",
            "period_id": "FY25",
            "allow_remap": False,
        },
    )
    assert dup.status_code == 409
    assert dup.json()["control_id"] == "C10"

    # Legacy alias RENAME resolves cleanly when opted in.
    alias_save = client.post(
        "/api/mappings/confirm",
        json={
            "ledger_id": "ldg_alias",
            "code": "CURRENT_BORROWINGS",
            "period_id": "FY25",
            "allow_legacy_alias": True,
        },
    )
    assert alias_save.status_code == 201
    assert alias_save.json()["code"] == "SHORT_TERM_BORROWINGS"
    assert alias_save.json()["legacy_alias_resolved_from"] == "CURRENT_BORROWINGS"

    # Verify hash-chained audit_event remained intact.
    con = sqlite3.connect(str(tmp_path / "api_v2.db"))
    assert verify_chain(con) is None
    con.close()
