"""Comprehensive F1-F15 completeness & regression tests."""

from __future__ import annotations

import base64
import importlib.util
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from balanciv.assurance.evidence_pack import (
    RestatementEntry,
    build_evidence_pack,
    check_newer_pack_banner,
    validate_restatement_register,
    verify_evidence_pack,
)
from balanciv.audit_analytics import (
    VoucherEntry,
    run_journal_entry_tests,
    sample_monetary_unit,
    sample_random,
    sample_systematic,
)
from balanciv.db.audit import AUDIT_SCHEMA_SQL, verify_chain
from balanciv.error_handling import (
    all_err_codes_have_recovery_actions,
    duplicate_upload_error,
    format_exception_response,
    install_global_error_handlers,
    is_encrypted_payload,
)
from balanciv.fpa import (
    aggregate_segments,
    budget_vs_actual,
    build_board_pack_narrative,
    dupont_3_and_5_step,
    run_scenarios,
    valuation_bridge,
    working_capital_driver_tree,
)
from balanciv.governor.observability import (
    ObservabilityMetrics,
    build_health_payload,
    can_run_ocr_and_export_concurrently,
)
from balanciv.i18n import find_missing_i18n_keys, format_indian_lakh, lookup_hindi_alias
from balanciv.learning import LearningStore, anonymise_for_learning
from balanciv.public_api import (
    ApiKeyRecord,
    create_public_api_router,
    hash_api_key,
    sign_webhook_payload,
    verify_webhook_signature,
)
from balanciv.schedules import SupplementarySchedule, apply_supplementary_schedule
from balanciv.workflows.batch_intake import (
    compute_layout_fingerprint,
    is_duplicate_or_resaved,
    process_batch_isolated,
    reconcile_bank_statement,
    split_combined_report_pages,
)
from balanciv.workflows.test_infra import (
    CI_TIERS,
    anonymise_corpus_record,
    differential_compare,
    metamorphic_shuffle_rows,
    replay_digest,
)
from balanciv_ocr import (
    assess_handwriting_or_strike,
    clean_dotted_leaders,
    extract_title_scale_hint,
    is_continuation_table,
    quality_too_low_advice,
    resolve_title_vs_header_scale,
    split_two_page_spread,
    strip_footnote_marker,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str, rel_path: str) -> object:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _audit_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.executescript(AUDIT_SCHEMA_SQL)
    return con


def test_f1_architecture_fitness_and_bad_import_caught(tmp_path: Path) -> None:
    mod = _load_script("check_architecture", "scripts/check_architecture.py")
    check_arch = mod.check_architecture  # type: ignore[attr-defined]
    # Live repository must pass all configured fitness rules.
    assert check_arch() == []

    # Deliberate bad import inside a fixture balanciv_ocr package must FAIL.
    fake_backend = tmp_path / "backend"
    (fake_backend / "balanciv_ocr").mkdir(parents=True)
    (fake_backend / "balanciv_ocr" / "bad.py").write_text(
        "from balanciv.verify import rules\n", encoding="utf-8"
    )
    violations = check_arch(backend_dir=fake_backend)
    assert any("balanciv_ocr -> verify" in v for v in violations)


def test_f3_error_handlers_encrypted_and_no_traceback() -> None:
    assert all_err_codes_have_recovery_actions()
    assert is_encrypted_payload(b"%PDF-1.4 /Encrypt 1 0 R", ".pdf")
    assert not is_encrypted_payload(b"%PDF-1.4 plain", ".pdf")
    assert duplicate_upload_error("v1", "abc")["existing_version_id"] == "v1"

    locked = format_exception_response(sqlite3.OperationalError("database is locked"))
    assert locked["safe_mode"] is True and "incident_id" in locked
    generic = format_exception_response(RuntimeError("internal secret path"))
    assert "internal secret path" not in str(generic) and "Traceback" not in str(generic)

    app = FastAPI()
    install_global_error_handlers(app)

    @app.get("/boom")
    def _boom() -> dict[str, str]:
        raise RuntimeError("secret stack info")

    resp = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert resp.status_code == 500
    assert resp.json()["code"] == "ERR-014"
    assert "secret stack info" not in resp.text


def test_f4_b10_learning_loop_opt_in_anon_and_rollback() -> None:
    con = _audit_con()
    store = LearningStore(audit_conn=con)
    # Default OFF captures nothing.
    assert (
        store.capture_correction(
            entity_id="e1",
            proposal_id="p1",
            kind="alias",
            raw_text="Acme Ltd PAN ABCDE1234F Rs 50,000",
            target_node_key="CASH",
            entity_names=("Acme Ltd",),
        )
        is None
    )
    anon = anonymise_for_learning(
        "Acme Ltd PAN ABCDE1234F GSTIN 27ABCDE1234F1Z5 123456789012 450.50",
        entity_names=("Acme Ltd",),
    )
    for forbidden in ("Acme Ltd", "ABCDE1234F", "123456789012", "450.50"):
        assert forbidden not in anon

    store.set_opt_in("e1", True)
    prop = store.capture_correction(
        entity_id="e1",
        proposal_id="p1",
        kind="alias",
        raw_text="Acme Ltd cash",
        target_node_key="CASH",
        entity_names=("Acme Ltd",),
    )
    assert prop is not None and "Acme Ltd" not in prop.anonymised_pattern

    with pytest.raises(RuntimeError):
        store.promote_pack(
            version="v1", proposal_ids=["p1"], golden_passed=False, mutation_passed=True, actor="a"
        )
    store.promote_pack(
        version="v1", proposal_ids=["p1"], golden_passed=True, mutation_passed=True, actor="a"
    )
    store.promote_pack(
        version="v2", proposal_ids=["p1"], golden_passed=True, mutation_passed=True, actor="a"
    )
    restored = store.rollback(actor="a")
    assert restored is not None and restored.version == "v1"
    assert verify_chain(con) is None


def test_f5_f6_f7_f8_f9_f10() -> None:
    # F5 supplementary schedules.
    con = _audit_con()
    assert (
        apply_supplementary_schedule(
            parent_node_key="BORROWINGS", face_amount_minor=1000, schedule=None
        ).status
        == "MISSING_LEFT_COMBINED"
    )
    bad_sch = SupplementarySchedule(
        "s1", "debt_maturity", "BORROWINGS", 1000, {"CMLTD": 400, "LT": 500}
    )
    assert (
        apply_supplementary_schedule(
            parent_node_key="BORROWINGS", face_amount_minor=1000, schedule=bad_sch
        ).status
        == "BLOCKED_MISMATCH"
    )
    ok_sch = SupplementarySchedule(
        "s2", "debt_maturity", "BORROWINGS", 1000, {"CMLTD": 400, "LT": 600}
    )
    res_ok = apply_supplementary_schedule(
        parent_node_key="BORROWINGS", face_amount_minor=1000, schedule=ok_sch, audit_conn=con
    )
    assert res_ok.applied and sum(res_ok.resulting_nodes_minor.values()) == 1000
    py_sch = SupplementarySchedule(
        "s3", "debt_maturity", "BORROWINGS", 1000, {"CMLTD": 400, "LT": 600}, from_prior_year=True
    )
    assert (
        apply_supplementary_schedule(
            parent_node_key="BORROWINGS", face_amount_minor=1000, schedule=py_sch
        ).status
        == "PROPOSAL_ONLY"
    )

    # F6 test infra.
    assert {"fast", "nightly", "weekly"} == set(CI_TIERS)
    safe_t, scaled = anonymise_corpus_record("Acme PAN ABCDE1234F", {"a": Decimal("100.00")})
    assert "ABCDE1234F" not in safe_t and scaled["a"] == Decimal("125.00")
    assert len(metamorphic_shuffle_rows([("a", Decimal("1")), ("b", Decimal("2"))])) == 2
    assert differential_compare({"CASH": 100}, {"CASH": 105}) == ["DIFF:CASH:100!=105"]
    assert replay_digest(["x", 1]) == replay_digest(["x", 1])

    # F7 Indian statement OCR hardening & TextLines -> B4 scale wiring.
    assert strip_footnote_marker("1,200(a)") == ("1,200", "(a)")
    assert strip_footnote_marker("500¹") == ("500", "¹")
    assert clean_dotted_leaders("Cash ......... 500") == "Cash 500"
    assert is_continuation_table("Balance Sheet (contd.)")
    assert len(split_two_page_spread(2000, 1000)) == 2
    hw = assess_handwriting_or_strike("100", is_handwritten=True)
    assert hw.verification_level == "V0" and not hw.auto_accept_allowed
    assert quality_too_low_advice(0.2) is not None
    assert extract_title_scale_hint(["Balance Sheet (Rs. in Lakhs)"]) == "LAKHS"
    ok_scale = resolve_title_vs_header_scale(["(Rs. in Lakhs)"], None)
    assert ok_scale["scale"] == "LAKHS" and ok_scale["source"] == "TITLE_TEXT_LINE"
    conflict = resolve_title_vs_header_scale(["(Rs. in Crores)"], "lakhs")
    assert conflict["scale"] == "UNCLEAR" and conflict["defer_constraints"] is True

    # F8 observability & RG concurrency gate.
    obs = ObservabilityMetrics()
    line = obs.log_event(
        document_id="d1",
        block="B2",
        parser_version="1.0",
        rule_pack_version="1.0",
        duration_ms=12,
        peak_rss_mb=180,
        status="OK",
    )
    assert "d1" in line
    with pytest.raises(ValueError):
        obs.log_event(
            document_id="d1",
            block="B2",
            parser_version="1.0",
            rule_pack_version="1.0",
            duration_ms=1,
            peak_rss_mb=1,
            status="OK",
            extra={"amount": "100"},
        )
    assert not can_run_ocr_and_export_concurrently(
        profile="standard", ocr_full_budget=True, export_full_budget=True
    )[0]
    assert (
        build_health_payload(
            engines_ok={"rapid": True, "tess": False},
            db_integrity_ok=True,
            audit_chain_ok=True,
            disk_free_mb=1000,
        )["status"]
        == "DEGRADED"
    )

    # F9 evidence pack, restatement register, standards-change monitor.
    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.b64encode(priv.public_key().public_bytes_raw()).decode("ascii")
    pack = build_evidence_pack(
        {"a.csv": b"h\n1\n"}, private_key=priv, rule_pack_version="rp1", engine_version="e1"
    )
    assert verify_evidence_pack(pack, trusted_public_key_b64=pub_b64) == (True, [])
    ok_reg, missing_reg = validate_restatement_register(
        {("FY24", "CASH"): (100, 120)},
        [RestatementEntry("r1", "FY24", "CASH", 100, 120, "reclass", "partner")],
    )
    assert ok_reg and not missing_reg
    assert (
        check_newer_pack_banner(
            doc_pack_version="v1",
            period_start=date(2027, 4, 1),
            available_packs=[("v1", date(2016, 4, 1)), ("v2", date(2027, 4, 1))],
        )
        is not None
    )

    # F10 batch isolation, splitter, layout fingerprint & bank recon.
    batch = process_batch_isolated(
        [("good.csv", b"ok"), ("bad.csv", b"bad")],
        lambda n, _b: (_ for _ in ()).throw(ValueError("x")) if n == "bad.csv" else "ok",
    )
    assert batch[0].ok and not batch[1].ok
    assert "BS" in split_combined_report_pages(["Balance Sheet Equity and Liabilities"])
    fp1 = compute_layout_fingerprint(
        b"v1", page_count=2, table_shapes=[(5, 3)], header_texts=["BS"]
    )
    fp2 = compute_layout_fingerprint(
        b"v2", page_count=2, table_shapes=[(5, 3)], header_texts=["bs"]
    )
    assert is_duplicate_or_resaved(fp2, [fp1]) == "RESAVED_LAYOUT_DUPLICATE"
    assert reconcile_bank_statement({"t1": 100}, None).status == "UNVERIFIED"
    assert reconcile_bank_statement({"t1": 100}, {"t1": 100}).status == "PASS"
    assert reconcile_bank_statement({"t1": 100}, {"t2": 90}).status == "FAIL"


def test_f11_f12_f13_f14_and_f15_docs() -> None:
    # F11 FP&A suite.
    scen = run_scenarios(
        approved_revenue=Decimal("1000"),
        approved_margin_pct=Decimal("20"),
        drivers={"base": (Decimal("10"), Decimal("0"))},
    )
    assert scen["base"].is_projection and scen["base"].revenue == Decimal("1100.00")
    assert budget_vs_actual(budget=Decimal("100"), actual=Decimal("110"), forecast=Decimal("105"))[
        "variance_pct"
    ] == Decimal("10.00")
    wc = working_capital_driver_tree(
        receivables=Decimal("100"),
        inventory=Decimal("50"),
        payables=Decimal("50"),
        revenue=Decimal("365"),
        cogs=Decimal("365"),
    )
    assert wc["CCC"] == Decimal("100.00")
    dp = dupont_3_and_5_step(
        net_income=Decimal("100"),
        ebt=Decimal("125"),
        ebit=Decimal("150"),
        revenue=Decimal("1000"),
        avg_assets=Decimal("2000"),
        avg_equity=Decimal("1000"),
    )
    assert dp["roe_direct"] == dp["dupont_3_roe"] == dp["dupont_5_roe"]
    assert valuation_bridge(ebitda=Decimal("100"), multiple=Decimal("8"), net_debt=Decimal("200"))[
        "equity_value"
    ] == Decimal("600.00")
    assert aggregate_segments([("IN", Decimal("10")), ("IN", Decimal("5"))])["IN"] == Decimal(
        "15.00"
    )
    assert "INR 500.00" in build_board_pack_narrative(
        "Revenue {{amount:REV:FY25}}", {("REV", "FY25"): Decimal("500")}
    )

    # F12 JE testing & seeded sampling.
    entries = [
        VoucherEntry(f"v{i}", date(2026, 3, 29), date(2026, 4, 20), "u1", "CASH", 100_000_00)
        for i in range(2)
    ]
    flags = run_journal_entry_tests(entries, period_end_date=date(2026, 3, 31))
    assert {f.test_name for f in flags} >= {
        "WEEKEND_OR_HOLIDAY",
        "PERIOD_END_CLUSTER",
        "ROUND_AMOUNT",
        "BACKDATED_ENTRY",
        "DUPLICATE_ENTRY",
    }
    assert sample_random(entries, 1, seed=42) == sample_random(entries, 1, seed=42)
    assert sample_systematic(entries, 2) == ["v0"]
    assert sample_monetary_unit(entries, 2, seed=7) == sample_monetary_unit(entries, 2, seed=7)

    # F13 Public API /api/v1 & HMAC webhooks.
    con = _audit_con()
    raw_key = "bk_live_test_key_123"
    rec = ApiKeyRecord(
        key_id="k1",
        key_sha256=hash_api_key(raw_key),
        scopes=frozenset({"statements:read"}),
        expires_at_iso=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    app = FastAPI()
    app.include_router(
        create_public_api_router(
            enabled=True,
            keys={rec.key_sha256: rec},
            approved_store={
                "e1": {"status": "APPROVED", "data": {"rev": "100"}},
                "e2": {"status": "DRAFT", "data": {"rev": "999"}},
            },
            audit_conn=con,
        )
    )
    tc = TestClient(app)
    assert tc.get("/api/v1/statements/e1").status_code == 401
    assert tc.get("/api/v1/statements/e1", headers={"X-API-Key": raw_key}).status_code == 200
    assert tc.get("/api/v1/statements/e2", headers={"X-API-Key": raw_key}).status_code == 404
    rec.revoked = True
    assert tc.get("/api/v1/statements/e1", headers={"X-API-Key": raw_key}).status_code == 401
    hdr, body = sign_webhook_payload("whsec", {"event": "approved"}, timestamp_s=1000)
    assert verify_webhook_signature("whsec", hdr, body, now_s=1050)
    assert not verify_webhook_signature("whsec", hdr, body, now_s=2000)  # Replay rejected

    # F14 Hindi aliases & Indian lakh grouping.
    assert lookup_hindi_alias("कुल परिसंपत्तियां") == ("TOTAL_ASSETS", "PROPOSED")
    assert format_indian_lakh(Decimal("1234567.89")) == "12,34,567.89"
    assert find_missing_i18n_keys({"a": "1", "b": "2"}, {"a": "1"}) == ["b"]
