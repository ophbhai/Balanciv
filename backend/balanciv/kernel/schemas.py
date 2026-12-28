"""Pure data contracts shared across Balanciv pipeline blocks."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ScaleInfo:
    """Detected unit scale metadata carried from ingestion through export."""

    label: str
    pow10: int
    source: str = "HEADER"
    decimals: int = 2
    exact: bool = False


@dataclass(frozen=True, slots=True)
class Cell:
    """One extracted grid cell anchored to its immutable evidence record."""

    cell_id: str
    evidence_id: str
    row: int
    col: int
    raw_text: str
    parsed_minor: int | None = None
    had_subpaise: bool = False
    bbox: tuple[int, int, int, int] | None = None
    row_span: int = 1
    col_span: int = 1
    bold: bool = False
    indent: int = 0
    hidden: bool = False
    formula: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class TableBlock:
    """One extracted table matrix with provenance and detected scale."""

    table_id: str
    blob_sha256: str
    sheet_or_page: str
    headers: tuple[str, ...]
    cells: tuple[Cell, ...]
    scale: ScaleInfo | None = None
    confidence: Decimal = Decimal("1.0")
    parser_name: str = ""
    parser_version: str = ""
    sheet: str | None = None
    page: int | None = None
    title: str | None = None
    scale_hint: str | None = None
    bbox: tuple[int, int, int, int] | None = None
    source: str = ""
    hidden_rows: tuple[int, ...] = ()
    hidden_cols: tuple[int, ...] = ()
    header_row_count: int = 0
    metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Term:
    """One symbolic term in a deterministic accounting constraint."""

    node_key: str
    coefficient: Decimal


@dataclass(frozen=True, slots=True)
class Constraint:
    """One accounting identity or reconciliation rule over canonical nodes."""

    constraint_id: str
    label: str
    terms: tuple[Term, ...]
    expected: Decimal = Decimal("0")
    tolerance_minor: int = 0


@dataclass(frozen=True, slots=True)
class Resolution:
    """Canonical node resolution result from ``CodeResolver``."""

    input_code: str
    node_key: str
    taxonomy_path: str
    taxonomy_version: str
    matched_by: Literal["NODE_KEY", "TAXONOMY_PATH"]


@dataclass(frozen=True, slots=True)
class ModelManifestEntry:
    """Locked manifest entry for a locally packaged model asset."""

    name: str
    version: str
    rel_path: str
    sha256: str
    size_bytes: int
    licence: str
    commercial_ok: bool
    source_url: str = ""
    notes: str = ""


@runtime_checkable
class EngineProvider(Protocol):
    """Minimal protocol for pluggable extraction/OCR engines."""

    name: str
    version: str
    licence: str

    def extract_tables(self, blob_path: str) -> list[TableBlock]: ...
