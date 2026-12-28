"""Strangler boundary resolver mapping flat keys or dotted paths to ``node_key``."""

from __future__ import annotations

import sqlite3

from balanciv.kernel.schemas import Resolution
from balanciv.taxonomy.canonical_seed import TAXONOMY_VERSION, build_canonical_node_seeds


class CodeResolver:
    """Accepts either flat ``node_key`` or dotted ``taxonomy_path``; returns ``node_key``."""

    def __init__(
        self,
        entries: dict[str, tuple[str, str]] | None = None,
        *,
        taxonomy_version: str = TAXONOMY_VERSION,
    ) -> None:
        self._taxonomy_version = taxonomy_version
        if entries is None:
            seeds = build_canonical_node_seeds(taxonomy_version=taxonomy_version)
            entries = {seed.node_key: (seed.taxonomy_path, seed.taxonomy_version) for seed in seeds}
        self._by_key: dict[str, tuple[str, str]] = dict(entries)
        self._by_path: dict[str, str] = {path: key for key, (path, _ver) in self._by_key.items()}

    @classmethod
    def from_connection(
        cls,
        connection: sqlite3.Connection,
        *,
        taxonomy_version: str = TAXONOMY_VERSION,
    ) -> CodeResolver:
        rows = connection.execute(
            "SELECT node_key, taxonomy_path, taxonomy_version FROM canonical_node "
            "WHERE taxonomy_version = ?",
            (taxonomy_version,),
        ).fetchall()
        entries = {str(r[0]): (str(r[1]), str(r[2])) for r in rows}
        return cls(entries, taxonomy_version=taxonomy_version)

    def resolve(self, code_or_path: str) -> Resolution:
        cleaned = code_or_path.strip()
        if not cleaned:
            raise KeyError("Empty code or taxonomy path cannot be resolved.")
        upper = cleaned.upper()
        if upper in self._by_key:
            path, version = self._by_key[upper]
            return Resolution(
                input_code=code_or_path,
                node_key=upper,
                taxonomy_path=path,
                taxonomy_version=version,
                matched_by="NODE_KEY",
            )
        lower = cleaned.casefold()
        if lower in self._by_path:
            node_key = self._by_path[lower]
            path, version = self._by_key[node_key]
            return Resolution(
                input_code=code_or_path,
                node_key=node_key,
                taxonomy_path=path,
                taxonomy_version=version,
                matched_by="TAXONOMY_PATH",
            )
        raise KeyError(
            f"Unknown canonical node key or taxonomy path: {code_or_path!r} "
            f"(version {self._taxonomy_version})."
        )
