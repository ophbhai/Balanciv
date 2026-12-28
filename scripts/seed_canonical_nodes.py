"""CLI to idempotently seed ``canonical_node`` in a Balanciv SQLite database."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from balanciv.db import Database
from balanciv.taxonomy import TAXONOMY_VERSION, seed_canonical_nodes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed canonical_node table idempotently.")
    parser.add_argument("--db", type=Path, default=None, help="Optional SQLite DB path.")
    parser.add_argument("--version", type=str, default=TAXONOMY_VERSION)
    args = parser.parse_args(argv)

    database = Database(args.db)
    with database._connection() as con:
        count = seed_canonical_nodes(con, taxonomy_version=args.version)
    print(f"Seeded {count} canonical nodes (version={args.version}) into {database.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
