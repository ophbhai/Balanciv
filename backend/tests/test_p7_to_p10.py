"""Comprehensive P7-P10 tests (O7, B4<->S-OCR, P8 mapping, P9 verify/workspace, P10 exports)."""

from __future__ import annotations

import io
import random
import sqlite3
import time
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from balanciv.assurance import (
    AuditQueryManager,
    MaterialityPolicy,
    check_permission,
    evaluate_posting_levels,
    sign_manifest,
    verify_manifest_signature,
)
from balanciv.compiler.cross_ties import (
    CrossStatementAnchor,
    build_cross_statement_constraints,
    run_two_round_resolve,
)
from balanciv.db.database import Database
from balanciv.exports_v2 import (
    build_deterministic_pdf_pack,
    build_streaming_xlsx,
    escape_formula_injection,
    generate_xbrl_instance,
)
from balanciv.mapping_v2 import (
    DEFAULT_RULE_PACK,
    TALLY_28_DEFAULT_GROUPS,
    MappingCandidate,
    MappingResolver,
    MappingReviewQueue,
    QueueItem,
    generate_xbrl_mapping_csv,
    load_approved_xbrl_mappings,
    resolve_tally_group_chain,
    verify_rule_pack,
)
from balanciv.verify import (
    B7CheckResult,
    compute_guarded_ratio,
    compute_overall_status,
    detect_hidden_plugs,
    request_export_gate,
    run_ps_suite,
    run_tb_suite,
)
from balanciv.workspace import (
    Stitcher,
    WorkspaceManager,
    compute_dep_hash,
    compute_ws_hash,
    link_ledgers_across_years,
)
from balanciv_ocr import (
    ResolverCandidate,
    ResolverConfig,
    ResolverConstraint,
    candidate_to_minor,
    resolve_cells,
)

# ---------------------------------------------------------------------------
# P7: O7 pure-integer resolver, B4<->S-OCR two-round, V-level materiality
# ---------------------------------------------------------------------------


def test_p7_o7_basic_repair_ambiguity_scale_mismatch_and_determinism() -> None:
    assert candidate_to_minor("1,250.50") == 125050
    assert candidate_to_minor("12.5", scale_pow10=2) == 125000

    # Single-cell repair to exact sum: 100 + 200 == 300 (top OCR misread 100 as 180).
    cells = {
        "a": [
            ResolverCandidate(text="180", value_minor=18000, cost=0.1, source="rapid"),
            ResolverCandidate(text="100", value_minor=10000, cost=0.4, source="tess"),
        ],
        "b": [
            ResolverCandidate(
                text="200",
                value_minor=20000,
                cost=0.05,
                source="rapid",
                independent_second_agree=True,
                min_digit_conf=0.99,
            )
        ],
        "tot": [
            ResolverCandidate(
                text="300",
                value_minor=30000,
                cost=0.05,
                source="rapid",
                independent_second_agree=True,
                min_digit_conf=0.99,
            )
        ],
    }
    con = ResolverConstraint(constraint_id="sum1", terms=(("a", 1), ("b", 1), ("tot", -1)))
    r1 = resolve_cells(cells, [con])
    r2 = resolve_cells(cells, [con])
    assert r1 == r2  # Strictly deterministic
    assert r1["a"].outcome == "ACCEPTED"
    assert r1["a"].chosen_minor == 10000
    assert r1["a"].verification_level == "V3"
    assert r1["a"].proof.residuals["sum1"] == 0

    # Ambiguity: top (15, 95) != 100 and neither k=1 fix works; both (10,90) & (20,80) tie at k=2.
    amb_cells = {
        "x": [
            ResolverCandidate(text="15", value_minor=1500, cost=0.1, source="r"),
            ResolverCandidate(text="10", value_minor=1000, cost=0.2, source="r"),
            ResolverCandidate(text="20", value_minor=2000, cost=0.2, source="r"),
        ],
        "y": [
            ResolverCandidate(text="95", value_minor=9500, cost=0.1, source="r"),
            ResolverCandidate(text="90", value_minor=9000, cost=0.2, source="r"),
            ResolverCandidate(text="80", value_minor=8000, cost=0.2, source="r"),
        ],
    }
    amb_con = ResolverConstraint(
        constraint_id="amb", terms=(("x", 1), ("y", 1)), expected_minor=10000
    )
    amb_res = resolve_cells(amb_cells, [amb_con])
    assert amb_res["x"].outcome == "AMBIGUOUS"
    assert amb_res["x"].verification_level == "V0"

    # Scale mismatch (1000x off) -> SCALE_MISMATCH_SUSPECTED (V0), never auto-applied.
    scale_cells = {
        "s1": [ResolverCandidate(text="100000", value_minor=10_000_000, cost=0.05, source="r")],
        "s2": [ResolverCandidate(text="100", value_minor=10_000, cost=0.05, source="r")],
    }
    scale_con = ResolverConstraint(constraint_id="sc", terms=(("s1", 1), ("s2", -1)))
    assert resolve_cells(scale_cells, [scale_con])["s1"].outcome == "SCALE_MISMATCH_SUSPECTED"
    assert resolve_cells(scale_cells, [scale_con])["s1"].verification_level == "V0"

    # Hypothesis / deferred constraints NEVER grant V3.
    hyp_con = ResolverConstraint(
        constraint_id="h1", terms=(("a", 1), ("b", 1), ("tot", -1)), hypothesis=True
    )
    hyp_res = resolve_cells(cells, [hyp_con])
    assert all(r.verification_level != "V3" for r in hyp_res.values())
    def_con = ResolverConstraint(
        constraint_id="d1",
        terms=(("a", 1), ("b", 1), ("tot", -1)),
        deferred=True,
        deferred_reason="scale_unclear",
    )
    def_res = resolve_cells(cells, [def_con])
    assert all(r.verification_level != "V3" for r in def_res.values())


def test_p7_o7_error_injection_zero_false_accepts_and_60cell_perf() -> None:
    rng = random.Random(2026)
    false_accepts = 0
    for trial in range(1000):
        a_true = rng.randint(100, 9999) * 100
        b_true = rng.randint(100, 9999) * 100
        tot_true = a_true + b_true
        # Inject wrong digit as top without true candidate; must NEVER claim V3!
        wrong = a_true + rng.choice([100, -100, 900, 1000])
        cells = {
            "a": [
                ResolverCandidate(text=str(wrong), value_minor=wrong, cost=0.1, source="r"),
                ResolverCandidate(
                    text=str(wrong + 500), value_minor=wrong + 500, cost=0.5, source="t"
                ),
            ],
            "b": [ResolverCandidate(text=str(b_true), value_minor=b_true, cost=0.1, source="r")],
            "tot": [
                ResolverCandidate(text=str(tot_true), value_minor=tot_true, cost=0.1, source="r")
            ],
        }
        con = ResolverConstraint(constraint_id=f"c{trial}", terms=(("a", 1), ("b", 1), ("tot", -1)))
        res = resolve_cells(cells, [con])
        if res["a"].verification_level == "V3" and res["a"].chosen_minor != a_true:
            false_accepts += 1
    assert false_accepts == 0

    # Performance guard: 60-cell connected table resolves cleanly within budget.
    big_cells = {
        f"c{i}": [ResolverCandidate(text="100", value_minor=10000, cost=0.1, source="r")]
        for i in range(59)
    }
    big_cells["tot"] = [ResolverCandidate(text="5900", value_minor=590000, cost=0.1, source="r")]
    big_terms = tuple((f"c{i}", 1) for i in range(59)) + (("tot", -1),)
    t0 = time.monotonic()
    big_res = resolve_cells(
        big_cells,
        [ResolverConstraint(constraint_id="big", terms=big_terms)],
        config=ResolverConfig(max_component_cells=60),
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0
    assert big_res["tot"].outcome == "UNCHANGED_VERIFIED"


@given(
    a=st.integers(min_value=1, max_value=50000),
    b=st.integers(min_value=1, max_value=50000),
)
@settings(max_examples=40, deadline=None)
def test_p7_o7_hypothesis_lattice_invariant(a: int, b: int) -> None:
    cells = {
        "a": [
            ResolverCandidate(text=str(a), value_minor=a, cost=0.1, source="r"),
            ResolverCandidate(text=str(a + 7), value_minor=a + 7, cost=0.4, source="t"),
        ],
        "b": [ResolverCandidate(text=str(b), value_minor=b, cost=0.1, source="r")],
        "tot": [ResolverCandidate(text=str(a + b), value_minor=a + b, cost=0.1, source="r")],
    }
    res = resolve_cells(
        cells, [ResolverConstraint(constraint_id="sum", terms=(("a", 1), ("b", 1), ("tot", -1)))]
    )
    for cid, decision in res.items():
        allowed_minors = {c.value_minor for c in cells[cid]}
        assert decision.chosen_minor in allowed_minors


def test_p7_cross_ties_two_round_and_materiality_levels() -> None:
    anchors = [
        CrossStatementAnchor("CF", "cf_cash", "closing_cash", 100000),
        CrossStatementAnchor("BS", "bs_cash", "cash", 100000),
        CrossStatementAnchor("PL", "pl_pbt", "pbt", 50000),
        CrossStatementAnchor("CF", "cf_pbt", "pbt", 50000),
    ]
    cons = build_cross_statement_constraints(anchors)
    assert {c.constraint_id for c in cons} == {"tie_cf_bs_cash", "tie_pnl_cf_pbt"}

    loop = run_two_round_resolve(
        table_id="t1",
        constraints=cons,
        resolve_fn=lambda _tid, _cs, rnd: (
            [{"cell_id": "cf_cash", "outcome": "ACCEPTED"}] if rnd == 1 else []
        ),
        max_rounds=5,  # Capped strictly at 2 rounds.
    )
    assert loop["rounds_executed"] == 2

    pol = MaterialityPolicy(override_minor=5000)
    s_block = evaluate_posting_levels(
        [{"id": "p1", "verification_level": "V0", "amount_minor": 10000}],
        policy=pol,
    )
    assert s_block.approval_blocked and s_block.overall_status == "UNVERIFIED"
    s_warn = evaluate_posting_levels(
        [{"id": "p1", "verification_level": "V1", "amount_minor": 10000}],
        policy=pol,
    )
    assert not s_warn.approval_blocked and s_warn.overall_status == "PASS_WITH_WARNING"
    s_pass = evaluate_posting_levels(
        [{"id": "p1", "verification_level": "V3", "amount_minor": 10000}],
        policy=pol,
    )
    assert s_pass.overall_status == "PASS"


# ---------------------------------------------------------------------------
# P8: Mapping rule pack, 28 Tally groups, XBRL APPROVED-only, review queue
# ---------------------------------------------------------------------------


def test_p8_mapping_rules_tally28_xbrl_and_review_queue(tmp_path: Path) -> None:
    assert verify_rule_pack(DEFAULT_RULE_PACK) == []
    assert len(TALLY_28_DEFAULT_GROUPS) == 28
    assert resolve_tally_group_chain(
        "My Custom Debtors", {"My Custom Debtors": "Sundry Debtors"}
    ) == (
        "TRADE_RECEIVABLES",
        "BS",
        "DEBIT",
    )

    resolver = MappingResolver(
        entity_overrides={
            "Special Cash": MappingCandidate(
                "CASH_AND_EQUIVALENTS", "manual", "OV-1", "BS", "DEBIT", Decimal("1.00")
            )
        }
    )
    assert resolver.resolve("Special Cash").method == "entity_override"
    # Conflict between Tally Sales (PL/CREDIT) and Suspense rule (BS/DEBIT) -> REVIEW!
    conflict = resolver.resolve("Suspense Sales Ledger", tally_group="Sales Accounts")
    assert conflict.status == "REVIEW" and "MAPPING_CONFLICT" in conflict.flags
    # Non-zero suspense -> TB-005 & REVIEW.
    susp = resolver.resolve("Suspense account", signed_balance_minor=500)
    assert "TB-005" in susp.flags and susp.status == "REVIEW"
    # Abnormal sign -> TB-006 without flipping sign!
    abn = resolver.resolve("Input CGST", signed_balance_minor=-100)
    assert "TB-006" in abn.flags

    # XBRL CSV PROPOSED -> APPROVED-only loader & mixed-version rejection.
    csv_path = generate_xbrl_mapping_csv(
        [
            {"concept": "in-indas:Cash", "proposed_node_key": "CASH", "taxonomy_version": "v1"},
            {"concept": "in-indas:Debt", "proposed_node_key": "DEBT", "taxonomy_version": "v2"},
        ],
        tmp_path / "xbrl_to_node.csv",
    )
    assert load_approved_xbrl_mappings(csv_path) == {}
    text = csv_path.read_text(encoding="utf-8").replace(",PROPOSED", ",APPROVED")
    csv_path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_approved_xbrl_mappings(csv_path)  # Mixed versions rejected

    # Review queue RBAC + preview == applied + undo.
    queue = MappingReviewQueue(
        [
            QueueItem("l1", "Small", 100, False, "CASH", "cash"),
            QueueItem("l2", "Big", 9000, True, "CASH", "cash"),
        ]
    )
    assert [i.ledger_id for i in queue.ordered()] == ["l2", "l1"]
    preview = queue.preview_bulk_approve("cash")
    with pytest.raises(PermissionError):
        queue.apply_bulk_approve(pattern_key="cash", actor="u1", role="preparer", reason="ok")
    applied = queue.apply_bulk_approve(
        pattern_key="cash", actor="r1", role="reviewer", reason="verified"
    )
    assert applied == preview
    assert queue.undo_last() == ["l1", "l2"]
    assert queue.decisions == {}


# ---------------------------------------------------------------------------
# P9: B7 suites, no-silent-PASS, B9 RBAC/Ed25519, Workspace, Stitcher, DB v6
# ---------------------------------------------------------------------------


def test_p9_verify_assurance_workspace_and_db_v6(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        B7CheckResult("TB-X", "TRIAL_BALANCE", "PASS", "INFO", "missing proof")
    with pytest.raises(ValueError):
        run_tb_suite(mode="PUBLISHED_STATEMENT")
    with pytest.raises(ValueError):
        run_ps_suite(mode="TRIAL_BALANCE")

    tb = run_tb_suite(mode="TRIAL_BALANCE", total_debit_minor=1000, total_credit_minor=1000)
    by_id = {c.rule_id: c for c in tb}
    assert by_id["TB-001"].status == "PASS"
    assert by_id["TB-008"].status == "UNVERIFIED"  # Absent GST returns never PASS!
    assert compute_overall_status(tb) == "UNVERIFIED"
    assert not request_export_gate(checks=tb)["allowed"]
    assert request_export_gate(checks=tb, draft=True)["watermarked"]

    ps = run_ps_suite(
        mode="PUBLISHED_STATEMENT",
        total_assets_minor=10000,
        total_eq_liab_minor=10000,
        bs_lines=[("Other balancing", 500, 1)],
        cf_closing_cash_minor=100,
        bs_cash_minor=100,
        memo_summed=True,
    )
    ps_map = {c.rule_id: c for c in ps}
    assert ps_map["PS-012"].status == "FAIL"
    assert ps_map["PS-020"].status == "FAIL"
    assert detect_hidden_plugs([("Rounding", 50, 1)], bs_diff_minor=0, tolerance_minor=10)

    assert (
        compute_guarded_ratio(
            definition_id="GROSS_MARGIN",
            numerator_minor=100,
            denominator_minor=200,
            sector="telecom",
        ).status
        == "NOT_APPLICABLE"
    )
    assert (
        compute_guarded_ratio(
            definition_id="ROE", numerator_minor=100, denominator_minor=-50
        ).status
        == "NOT_MEANINGFUL"
    )

    # B9 RBAC + separation of duties + Ed25519 manifest + audit queries.
    assert not check_permission("approver", "approve", actor="alice", last_editor="alice")
    assert check_permission("approver", "approve", actor="bob", last_editor="alice")
    manifest = sign_manifest(
        source_hash="abc", rule_pack_version="1.0", check_summary={"TB-001": "PASS"}
    )
    assert verify_manifest_signature(manifest)
    qm = AuditQueryManager()
    assert qm.raise_query("q1", "BS.CASH", "Verify").state == "OPEN"
    assert qm.assign("q1", "u1").state == "ASSIGNED"
    assert qm.respond("q1", "Confirmed").state == "RESPONDED"
    assert qm.close("q1").state == "CLOSED"

    # Workspace staleness, ALTERNATE, TB-014, Stitcher derived CF.
    ws = WorkspaceManager("ws1")
    ws.bind(
        fy_label="FY24",
        version_hash="h24",
        basis="PUBLISHED",
        closing_postings={"CASH": 100},
        opening_postings={},
    )
    ws.bind(
        fy_label="FY25",
        version_hash="h25",
        basis="TB",
        closing_postings={"CASH": 200},
        opening_postings={"CASH": 100},
    )
    ws.bind(
        fy_label="FY26",
        version_hash="h26",
        basis="TB",
        closing_postings={"CASH": 300},
        opening_postings={"CASH": 200},
    )
    # Identical hash -> NOOP.
    assert (
        ws.bind(
            fy_label="FY25",
            version_hash="h25",
            basis="TB",
            closing_postings={"CASH": 200},
            opening_postings={"CASH": 100},
        )["action"]
        == "NOOP"
    )
    # Same closing boundary -> zero neighbor staleness.
    r_same = ws.bind(
        fy_label="FY25",
        version_hash="h25b",
        basis="TB",
        closing_postings={"CASH": 200},
        opening_postings={"CASH": 100},
        replace_primary=True,
    )
    assert r_same["stale_fys"] == []
    # Changed closing boundary -> FY25 and FY26 STALE.
    r_chg = ws.bind(
        fy_label="FY25",
        version_hash="h25c",
        basis="TB",
        closing_postings={"CASH": 250},
        opening_postings={"CASH": 100},
        replace_primary=True,
    )
    assert r_chg["stale_fys"] == ["FY25", "FY26"]
    # Second claim for FY24 -> ALTERNATE + WS-RESTATE-001.
    alt = ws.bind(
        fy_label="FY24",
        version_hash="h24_alt",
        basis="TB",
        closing_postings={"CASH": 110},
        opening_postings={},
    )
    assert alt["action"] == "ALTERNATE_ADDED" and alt["warning"] == "WS-RESTATE-001:FY24"
    assert compute_dep_hash("h1", "p", "n") != compute_dep_hash("h2", "p", "n")
    assert compute_ws_hash(ws.bindings) == compute_ws_hash(ws.bindings)

    links = link_ledgers_across_years(
        {"Old Debtors": ("Sundry Debtors", 500), "Old Dropped": ("Cash", 75)},
        {"Renamed Debtors": ("Sundry Debtors", 500), "Brand New": ("Cash", 20)},
    )
    status_map = {(m.prior_name, m.curr_name): m.status for m in links}
    assert status_map[("Old Debtors", "Renamed Debtors")] == "LINKED_BY_BALANCE"
    assert status_map[("Old Dropped", None)] == "DROPPED_WITH_BALANCE"
    assert status_map[(None, "Brand New")] == "NEW_LEDGER"

    snap = Stitcher.stitch(
        "ws1",
        ws.bindings,
        pat_minor=100,
        opening_cash_minor=100,
        actual_closing_cash_minor=220,
    )
    assert snap.unclassified_movement_minor == 20 and snap.approval_blocked
    assert snap.basis_badges["FY24"] == "PUBLISHED" and snap.basis_badges["FY25"] == "TB"

    # DB migration v6 smoke check.
    db_file = tmp_path / "mig6.db"
    Database(db_file)
    con = sqlite3.connect(str(db_file))
    versions = {int(r[0]) for r in con.execute("SELECT version FROM schema_migrations").fetchall()}
    con.close()
    assert 6 in versions


# ---------------------------------------------------------------------------
# P10: SEC-004 formula escape, streaming XLSX, deterministic PDF, XBRL
# ---------------------------------------------------------------------------


def test_p10_secure_exports_determinism_and_xbrl() -> None:
    assert escape_formula_injection("=CMD|' /C calc'!A0").startswith("'")
    assert escape_formula_injection("+SUM(1,2)").startswith("'")
    assert escape_formula_injection("-100").startswith("'")
    assert escape_formula_injection("@evil").startswith("'")
    assert escape_formula_injection("Normal Ledger") == "Normal Ledger"

    with pytest.raises(PermissionError):
        build_streaming_xlsx(["A"], [["x"]], gate_token=None, require_gate_token=True)
    xlsx_bytes = build_streaming_xlsx(
        ["Ledger", "Amount"],
        [["=1+1", Decimal("123.45")], ["Cash", 100]],
        gate_token="gate_ok",
    )
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()

    # Deterministic PDF replay test (byte-identical excluding any mutable timestamps).
    pdf1 = build_deterministic_pdf_pack(
        entity_name="Acme Ltd",
        period_label="FY25",
        statement_lines=[("Revenue", "1,000.00")],
        level_counts={"V3": 1},
        gate_token="gate_ok",
    )
    pdf2 = build_deterministic_pdf_pack(
        entity_name="Acme Ltd",
        period_label="FY25",
        statement_lines=[("Revenue", "1,000.00")],
        level_counts={"V3": 1},
        gate_token="gate_ok",
    )
    assert pdf1 == pdf2
    with pytest.raises(PermissionError):
        build_deterministic_pdf_pack(
            entity_name="A", period_label="FY25", statement_lines=[], level_counts={}
        )

    # XBRL export APPROVED-only + mandatory node blocker.
    approved = {
        "in-indas:Cash": {"proposed_node_key": "CASH", "status": "APPROVED"},
        "in-indas:Draft": {"proposed_node_key": "DRAFT_NODE", "status": "PROPOSED"},
    }
    with pytest.raises(ValueError):
        generate_xbrl_instance(
            entity_identifier="CIN-123",
            period_start="2025-04-01",
            period_end="2026-03-31",
            approved_mappings=approved,
            postings_minor={"CASH": 10000},
            mandatory_nodes=("REVENUE",),
        )
    xml_out = generate_xbrl_instance(
        entity_identifier="CIN-123",
        period_start="2025-04-01",
        period_end="2026-03-31",
        approved_mappings=approved,
        postings_minor={"CASH": 10000, "DRAFT_NODE": 500},
    )
    assert "in-indas:Cash" in xml_out and "100.00" in xml_out
    assert "in-indas:Draft" not in xml_out
