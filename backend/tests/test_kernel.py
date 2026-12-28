"""Unit, Hypothesis property-based, and isolation tests for Shared Kernel ``K``."""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from balanciv.kernel import (
    MINOR_EXP,
    Cell,
    Constraint,
    D,
    EngineProvider,
    ModelManifestEntry,
    Resolution,
    RoundingTolerance,
    ScaleInfo,
    TableBlock,
    Term,
    allocate,
    canonical_json,
    cell_id,
    evidence_id,
    expand_abbreviations,
    normalize_text,
    parse_amount,
    q,
    quantum_minor,
    reconcile,
    sha256_bytes,
    sha256_text,
    tax_line,
    to_base_minor,
)

_KERNEL_DIR = Path(__file__).resolve().parent.parent / "balanciv" / "kernel"


def test_kernel_has_zero_imports_from_other_balanciv_modules() -> None:
    for py_file in _KERNEL_DIR.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not (
                        alias.name.startswith("balanciv.")
                        and not alias.name.startswith("balanciv.kernel")
                    ), f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not (
                    node.module.startswith("balanciv.")
                    and not node.module.startswith("balanciv.kernel")
                ), f"{py_file.name} imports from {node.module}"


def test_money_rejects_float_and_bool() -> None:
    assert MINOR_EXP == 2
    for bad in (1.5, 0.0, True, False):
        with pytest.raises(TypeError):
            D(bad)  # type: ignore[arg-type]
    assert D("123.45") == Decimal("123.45")
    assert q("1.005") == Decimal("1.01")
    assert q("-1.005") == Decimal("-1.01")


def test_to_base_minor_rounding_and_subpaise_flag() -> None:
    minor, sub = to_base_minor(Decimal("12.34"), 0)
    assert (minor, sub) == (1234, False)

    minor_round, sub_round = to_base_minor(Decimal("12.345"), 0)
    assert (minor_round, sub_round) == (1235, True)

    # 1.234 Lakhs = 123,400.00 INR = 12,340,000 paise (exact).
    assert to_base_minor(Decimal("1.234"), 5) == (12340000, False)
    # 0.00000005 Lakhs = 0.005 INR -> rounds half-up to 1 paisa, flagged subpaise.
    assert to_base_minor(Decimal("0.00000005"), 5) == (1, True)


def test_quantum_minor_is_exact_integer() -> None:
    assert quantum_minor(5, 2, True) == 0
    assert isinstance(quantum_minor(5, 2, True), int)
    # Lakhs (pow10=5) + MINOR_EXP(2) - 2 decimals = 10**5 paise.
    assert quantum_minor(5, 2, False) == 100000
    assert quantum_minor(0, 5, False) == 1


def test_allocate_positive_negative_and_tie_breaking() -> None:
    pos = allocate(Decimal("1.00"), [Decimal("1"), Decimal("1"), Decimal("1")])
    assert pos == [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")]
    assert sum(pos, Decimal("0")) == Decimal("1.00")

    neg = allocate(Decimal("-1.00"), [Decimal("1"), Decimal("1"), Decimal("1")])
    assert neg == [Decimal("-0.34"), Decimal("-0.33"), Decimal("-0.33")]
    assert sum(neg, Decimal("0")) == Decimal("-1.00")

    with pytest.raises(ValueError):
        allocate("10", [Decimal("0"), Decimal("0")])
    with pytest.raises(ValueError):
        allocate("10", [Decimal("-1"), Decimal("2")])


def test_tax_line_and_reconcile() -> None:
    assert tax_line("1000.00", "18") == Decimal("180.00")
    ok, diff = reconcile("100.00", "100.01", RoundingTolerance(abs_tol=Decimal("0.01")))
    assert ok is True
    assert diff == Decimal("-0.01")
    bad, _diff2 = reconcile("100.00", "100.05", RoundingTolerance(abs_tol=Decimal("0.01")))
    assert bad is False


@settings(max_examples=80, deadline=None)
@given(
    paise=st.integers(min_value=-10_000_000, max_value=10_000_000),
    weights=st.lists(st.integers(min_value=0, max_value=500), min_size=1, max_size=8).filter(
        lambda ws: sum(ws) > 0
    ),
)
def test_property_allocate_exact_sum(paise: int, weights: list[int]) -> None:
    total = Decimal(paise).scaleb(-2)
    parts = allocate(total, [Decimal(w) for w in weights])
    assert len(parts) == len(weights)
    assert sum(parts, Decimal("0")) == total


@settings(max_examples=80, deadline=None)
@given(
    whole=st.integers(min_value=-100_000, max_value=100_000),
    frac=st.integers(min_value=0, max_value=9999),
    scale_pow10=st.sampled_from([0, 3, 5, 6, 7]),
)
def test_property_to_base_minor_never_truncates_wrongly(
    whole: int, frac: int, scale_pow10: int
) -> None:
    dec = Decimal(f"{whole}.{frac:04d}")
    minor, had_sub = to_base_minor(dec, scale_pow10)
    assert isinstance(minor, int)
    assert isinstance(had_sub, bool)
    expected = (dec.scaleb(scale_pow10 + 2)).quantize(Decimal("1"), rounding="ROUND_HALF_UP")
    assert minor == int(expected)
    assert had_sub == (expected != dec.scaleb(scale_pow10 + 2))


def test_parse_amount_variants_and_invalid_groupings() -> None:
    assert parse_amount("5,03,83,100.00").value == Decimal("50383100.00")
    assert parse_amount("₹\u00a05,03,83,100.00").value == Decimal("50383100.00")
    assert parse_amount("Rs. 503,831.00").value == Decimal("503831.00")
    assert parse_amount("(1,200)").value == Decimal("-1200")
    assert parse_amount("(1,200)").sign_source == "PAREN"
    assert parse_amount("1,200-").value == Decimal("-1200")
    assert parse_amount("1,200-").sign_source == "TRAILING_MINUS"
    assert parse_amount("-1,200").sign_source == "LEADING_MINUS"

    dr = parse_amount("1,200 Dr")
    assert dr.value == Decimal("1200")
    assert dr.side == "DR"
    cr = parse_amount("-1,200 Cr")
    assert cr.value == Decimal("1200")
    assert cr.side == "CR"

    for dash in ("-", "\u2013", "\u2014", "\u2012", "\u2212"):
        res = parse_amount(dash)
        assert res.value is None and res.null_reason == "DASH"

    assert parse_amount("NIL").value == Decimal("0")
    assert parse_amount("NIL").null_reason == "NIL"
    assert parse_amount("N/A").value is None and parse_amount("N/A").null_reason == "NA"
    assert parse_amount("").value is None and parse_amount("").null_reason == "EMPTY"
    assert parse_amount(None).value is None and parse_amount(None).null_reason == "EMPTY"

    scaled_cr = parse_amount("1.2 Cr")
    assert scaled_cr.value == Decimal("1.2")
    assert scaled_cr.suffix_scale_pow10 == 7
    scaled_lk = parse_amount("1,200 lakhs")
    assert scaled_lk.value == Decimal("1200")
    assert scaled_lk.suffix_scale_pow10 == 5

    pct = parse_amount("18.5%")
    assert pct.is_percent is True
    assert pct.null_reason == "PERCENT"
    assert pct.value == Decimal("18.5")

    bad_grp = parse_amount("1,23,45")
    assert bad_grp.value is None
    assert bad_grp.grouping_ok is False
    assert bad_grp.null_reason == "INVALID"

    # Unicode Devanagari digits via NFKC.
    assert parse_amount("१२३.४५").value == Decimal("123.45")


def test_textnorm_ids_and_schemas() -> None:
    assert "account" in expand_abbreviations("Bank A/c")
    assert normalize_text("P&L Dr. A/c") == "profit and loss debit account"
    digest = sha256_text(canonical_json({"b": 1, "a": 2}))
    assert digest == sha256_bytes(b'{"a":2,"b":1}')
    assert evidence_id(digest, "row:2", "100").startswith("ev_")
    assert cell_id(digest, "Sheet1", 2, 3).startswith("cell_")

    scale = ScaleInfo(label="Lakhs", pow10=5)
    cell = Cell(cell_id="c1", evidence_id="e1", row=1, col=1, raw_text="100")
    block = TableBlock(
        table_id="t1", blob_sha256=digest, sheet_or_page="S1", headers=("A",), cells=(cell,),
        scale=scale,
    )
    term = Term(node_key="REVENUE", coefficient=Decimal("1"))
    constraint = Constraint(constraint_id="k1", label="Test", terms=(term,))
    resolution = Resolution(
        input_code="REVENUE",
        node_key="REVENUE",
        taxonomy_path="pnl.income.operating.revenue",
        taxonomy_version="2026.1",
        matched_by="NODE_KEY",
    )
    manifest = ModelManifestEntry(
        name="m", version="1", rel_path="a.onnx", sha256=digest, size_bytes=10,
        licence="Apache-2.0", commercial_ok=True,
    )
    assert block.scale == scale and constraint.terms[0].node_key == "REVENUE"
    assert resolution.node_key == "REVENUE" and manifest.commercial_ok is True
    assert EngineProvider is not None
