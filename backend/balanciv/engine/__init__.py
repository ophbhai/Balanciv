"""Deterministic math engine (pure, auditable).

RULES: this package must never import ``anthropic``, ``fastapi``, ``sqlite3``,
network/random modules, or read environment variables. Every financial figure
is computed here with ``decimal.Decimal`` and carries a trace back to source.
Enforced by ``backend/tests/test_engine_boundary.py``.
"""
