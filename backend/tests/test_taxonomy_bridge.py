"""Contract tests for ``canonical_node`` strangler bridge and ``CodeResolver``."""

from __future__ import annotations

import re

import pytest

from balanciv.db import Database
from balanciv.engine.mapping import CANONICAL_LINE_ITEMS
from balanciv.exports.powerbi_pro import STATEMENT_LAYOUT_ROWS
from balanciv.taxonomy import (
    TAXONOMY_VERSION,
    CodeResolver,
    build_canonical_node_seeds,
    seed_canonical_nodes,
)

_DOTTED_PATH_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)+$")


def test_every_existing_flat_code_seeded_with_unique_tree_valid_path(tmp_path) -> None:
    all_existing_codes = set(CANONICAL_LINE_ITEMS) | {r.line_key for r in STATEMENT_LAYOUT_ROWS}
    seeds = build_canonical_node_seeds()
    seeded_keys = {s.node_key for s in seeds}
    assert all_existing_codes <= seeded_keys

    paths = [s.taxonomy_path for s in seeds]
    assert len(paths) == len(set(paths)), "Duplicate taxonomy_path detected!"
    for path in paths:
        assert _DOTTED_PATH_RE.match(path), f"Invalid dotted taxonomy_path: {path}"

    # Verify idempotent SQLite seeding & unique index.
    db = Database(tmp_path / "tax.db")
    with db._connection() as con:
        count1 = seed_canonical_nodes(con)
        count2 = seed_canonical_nodes(con)
        assert count1 == count2 == len(seeds)
        resolver = CodeResolver.from_connection(con, taxonomy_version=TAXONOMY_VERSION)

    # Round-trip both flat node_key and dotted taxonomy_path.
    for seed in seeds:
        r_key = resolver.resolve(seed.node_key)
        r_path = resolver.resolve(seed.taxonomy_path)
        assert r_key.node_key == seed.node_key
        assert r_key.matched_by == "NODE_KEY"
        assert r_path.node_key == seed.node_key
        assert r_path.matched_by == "TAXONOMY_PATH"

    with pytest.raises(KeyError):
        resolver.resolve("nonexistent.path")
