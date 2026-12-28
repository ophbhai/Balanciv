"""P13.7 Read-only NL-to-SQL executor (sqlparse single-SELECT, allow-list, SQLite mode=ro)."""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlparse
from sqlparse.sql import Identifier, IdentifierList
from sqlparse.tokens import Keyword

from balanciv.db.audit import append_event

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(UNION|INTERSECT|EXCEPT|PRAGMA|ATTACH|DETACH|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|VACUUM|LOAD_EXTENSION)\b",
    re.IGNORECASE,
)


class QuerySecurityError(ValueError):
    """Raised when generated SQL violates read-only or entity-isolation constraints."""


@dataclass(frozen=True, slots=True)
class ReadOnlyQueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    row_count: int


def _extract_tables(stmt: sqlparse.sql.Statement) -> list[str]:
    tables: list[str] = []
    from_seen = False
    for tok in stmt.tokens:
        if tok.is_whitespace:
            continue
        if from_seen:
            if tok.ttype is Keyword and tok.value.upper() in {
                "WHERE",
                "GROUP",
                "ORDER",
                "LIMIT",
                "HAVING",
                "JOIN",
            }:
                if tok.value.upper() != "JOIN":
                    from_seen = False
                continue
            if isinstance(tok, IdentifierList):
                for ident in tok.get_identifiers():
                    name = ident.get_real_name()
                    if name:
                        tables.append(name.casefold())
            elif isinstance(tok, Identifier):
                name = tok.get_real_name()
                if name:
                    tables.append(name.casefold())
            elif tok.ttype is not None:
                tables.append(str(tok.value).strip().casefold())
        elif tok.ttype is Keyword and tok.value.upper() in {"FROM", "JOIN"}:
            from_seen = True
    return tables


def validate_select_sql(
    sql: str,
    *,
    allowed_views: Mapping[str, frozenset[str]],
    entity_id: str,
) -> str:
    """Strict sqlparse validator: single SELECT on allowed views with entity filter."""
    stripped = sql.strip()
    if not stripped:
        raise QuerySecurityError("Empty SQL query.")
    if "--" in stripped or "/*" in stripped or "*/" in stripped:
        raise QuerySecurityError("SQL comments are forbidden.")
    if _FORBIDDEN_KEYWORDS.search(stripped):
        raise QuerySecurityError("Forbidden SQL keyword detected.")

    statements = [s for s in sqlparse.parse(stripped) if str(s).strip()]
    if len(statements) != 1:
        raise QuerySecurityError("Exactly one SELECT statement is permitted.")
    stmt = statements[0]
    if stmt.get_type() != "SELECT":
        raise QuerySecurityError(f"Only SELECT is permitted (got {stmt.get_type()}).")

    # Reject trailing/embedded semicolons creating multiple statements.
    body = stripped[:-1].strip() if stripped.endswith(";") else stripped
    if ";" in body:
        raise QuerySecurityError("Multiple statements are forbidden.")

    allowed_cf = {k.casefold(): {c.casefold() for c in cols} for k, cols in allowed_views.items()}
    tables = _extract_tables(stmt)
    if not tables:
        raise QuerySecurityError("Query must reference an allow-listed view.")
    for tbl in tables:
        if tbl not in allowed_cf:
            raise QuerySecurityError(f"View/table {tbl!r} is not on the read-only allow-list.")

    # Require explicit entity isolation predicate on entity_id literal or bound parameter.
    if (
        f"entity_id = '{entity_id}'" not in body
        and "entity_id = ?" not in body
        and "entity_id = :entity_id" not in body
    ):
        raise QuerySecurityError("Query must filter strictly by entity_id isolation predicate.")

    return body


def execute_readonly_query(
    db_path: Path,
    sql: str,
    *,
    entity_id: str,
    allowed_views: Mapping[str, frozenset[str]],
    max_rows: int = 200,
    timeout_s: float = 2.0,
    audit_conn: sqlite3.Connection | None = None,
) -> ReadOnlyQueryResult:
    """Execute validated read-only query via SQLite ``mode=ro`` URI with timeout & row cap."""
    safe_sql = validate_select_sql(sql, allowed_views=allowed_views, entity_id=entity_id)
    if "limit " not in safe_sql.casefold():
        safe_sql = f"{safe_sql} LIMIT {max_rows}"

    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=timeout_s)
    deadline = time.monotonic() + timeout_s

    def _progress() -> int:
        return 1 if time.monotonic() > deadline else 0

    try:
        con.set_progress_handler(_progress, 1000)
        params = {"entity_id": entity_id} if ":entity_id" in safe_sql else ()
        cur = con.execute(safe_sql, params)
        cols = tuple(d[0] for d in (cur.description or ()))
        rows = tuple(tuple(r) for r in cur.fetchmany(max_rows))
    finally:
        con.close()

    if audit_conn is not None:
        append_event(
            audit_conn,
            actor="nl_query",
            event_type="NL_QUERY_EXECUTED",
            entity_type="entity",
            entity_id=entity_id,
            payload={"sql": safe_sql, "row_count": len(rows)},
        )
    return ReadOnlyQueryResult(columns=cols, rows=rows, row_count=len(rows))
