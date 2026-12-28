"""Block ``B3`` origin-agnostic grid normalizer.

Strict boundaries:
- Zero branching on originating parser or file format.
- Zero numeric coercion, value editing, or scale multiplication (``value=None`` always).
- Zero column-role assignment (emits ``COLUMN_ROLE_AMBIGUOUS`` hint only when headers conflict).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.kernel.textnorm import normalize_text

_NUMERIC_LIKE_RE = re.compile(r"^[+-]?(?:\(?[\d,\.\s]+\)?|[\-–—−]+|nil|n/?a)%?$", re.IGNORECASE)
_CONTD_MARKER_RE = re.compile(r"\b(?:contd\.?|continued)\b", re.IGNORECASE)
_OPEN_PAREN_UNCLOSED_RE = re.compile(r"\([^)]*$")
_DANGLING_END_RE = re.compile(r"(?:\band|\bof|\bfor|\bto|\bon|\bin|\bthe|[-/,&])$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NormalizedCell:
    """One normalized cell preserving untouched raw text and physical source coordinates."""

    row: int
    col: int
    raw_text: str
    normalized_text: str
    value: None
    source_rows: tuple[int, ...]
    source_cols: tuple[int, ...]
    is_header: bool = False
    bold: bool = False
    indent: int = 0
    hidden: bool = False
    formula: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class NormalizedGrid:
    """Normalized table matrix produced from any ``TableBlock`` regardless of origin."""

    table_id: str
    blob_sha256: str
    sheet_or_page: str
    page: int | None
    title: str | None
    scale_hint: str | None
    header_rows: tuple[int, ...]
    composite_headers: tuple[str, ...]
    normalized_headers: tuple[str, ...]
    cells: tuple[NormalizedCell, ...]
    warnings: tuple[dict[str, Any], ...] = ()
    carried_header_from: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()


def _is_numeric_like(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    stripped = cleaned.replace("₹", "").replace("$", "").replace("€", "").replace("£", "").strip()
    return bool(_NUMERIC_LIKE_RE.match(stripped))


def _is_contd_only_row(row_vals: dict[int, str]) -> bool:
    non_empty = [v.strip() for v in row_vals.values() if v.strip()]
    if not non_empty:
        return False
    joined = " ".join(non_empty)
    return bool(_CONTD_MARKER_RE.search(joined)) and len(joined) <= 80 and not any(
        _is_numeric_like(v) for v in non_empty
    )


def _detect_header_rows(
    ordered_rows: list[int],
    cells_by_row: dict[int, dict[int, Cell]],
    explicit_count: int,
    *,
    has_prior_headers: bool,
) -> list[int]:
    if not ordered_rows:
        return []
    if explicit_count > 0:
        return ordered_rows[:explicit_count]

    header_rows: list[int] = []
    for r_idx in ordered_rows[:4]:
        row_cells = cells_by_row[r_idx]
        non_empty = [c for c in row_cells.values() if c.raw_text.strip()]
        if not non_empty:
            continue
        texts = [c.raw_text.strip() for c in non_empty]
        numeric_count = sum(1 for t in texts if _is_numeric_like(t))
        has_span = any(c.col_span > 1 or c.row_span > 1 for c in non_empty)
        all_bold = all(c.bold for c in non_empty)

        # Standalone title banner (single cell spanning >= 2 cols or lone line before headers).
        if len(non_empty) == 1 and not header_rows and not has_prior_headers:
            if has_span or _CONTD_MARKER_RE.search(texts[0]):
                continue
        # Continuation-page marker is skipped when inheriting prior headers.
        if not header_rows and has_prior_headers and len(non_empty) <= 2:
            if _CONTD_MARKER_RE.search(" ".join(texts)):
                continue

        # Data row encountered: at least one numeric-like cell and no multi-col span / header cue.
        if numeric_count >= 1 and not has_span and not all_bold:
            break
        # Single non-bold text label with prior headers -> likely data row, carry previous header.
        if not header_rows and has_prior_headers and len(non_empty) >= 2 and numeric_count >= 1:
            break
        header_rows.append(r_idx)
        # Stop after 1 header row unless spans/bold indicate a multi-row header group.
        if len(header_rows) >= 1 and not has_span and not all_bold:
            next_pos = ordered_rows.index(r_idx) + 1
            if next_pos < len(ordered_rows):
                next_cells = [
                    c for c in cells_by_row[ordered_rows[next_pos]].values() if c.raw_text.strip()
                ]
                next_numeric = sum(1 for c in next_cells if _is_numeric_like(c.raw_text))
                if next_numeric >= 1 or not next_cells:
                    break
            else:
                break
        if len(header_rows) >= 3:
            break
    return header_rows


def _build_composite_headers(
    header_rows: list[int],
    expanded_header_grid: dict[tuple[int, int], str],
    max_col: int,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    raw_headers: list[str] = []
    norm_headers: list[str] = []
    for c_idx in range(1, max_col + 1):
        parts: list[str] = []
        for r_idx in header_rows:
            val = expanded_header_grid.get((r_idx, c_idx), "").strip()
            if val and (not parts or parts[-1].casefold() != val.casefold()):
                parts.append(val)
        composite = " | ".join(parts)
        raw_headers.append(composite)
        norm_headers.append(normalize_text(composite))
    return tuple(raw_headers), tuple(norm_headers)


def _check_header_ambiguity(
    composite_headers: tuple[str, ...],
    table_id: str,
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    non_empty = [h.strip() for h in composite_headers if h.strip()]
    if len(composite_headers) >= 2 and not non_empty:
        warnings.append(
            {
                "code": "COLUMN_ROLE_AMBIGUOUS",
                "message": "Header row is empty across multi-column grid; review required.",
                "table_id": table_id,
            }
        )
        return warnings

    dups = [
        hdr
        for hdr, count in Counter(h.casefold() for h in non_empty).items()
        if count > 1
    ]
    if dups:
        warnings.append(
            {
                "code": "COLUMN_ROLE_AMBIGUOUS",
                "message": f"Duplicate composite header labels detected: {sorted(dups)}.",
                "table_id": table_id,
                "duplicate_headers": sorted(dups),
            }
        )
    return warnings


def _should_stitch_preceding_label(top_text: str, bottom_text: str) -> bool:
    if not top_text or not bottom_text:
        return False
    if top_text.endswith(":"):
        return False
    if _OPEN_PAREN_UNCLOSED_RE.search(top_text):
        return True
    if _DANGLING_END_RE.search(top_text):
        return True
    if bottom_text[0].islower() or bottom_text.startswith(("(", "-")):
        return True
    return False


def _stitch_wrapped_data_rows(
    data_rows: list[int],
    row_maps: dict[int, dict[int, NormalizedCell]],
    max_col: int,
) -> list[tuple[tuple[int, ...], dict[int, NormalizedCell]]]:
    """Stitch wrapped multi-line particulars labels while preserving all source row numbers."""
    stitched: list[tuple[tuple[int, ...], dict[int, NormalizedCell]]] = []
    i = 0
    while i < len(data_rows):
        r_curr = data_rows[i]
        curr_map = row_maps.get(r_curr, {})
        non_empty_cols = sorted(c for c, cell in curr_map.items() if cell.raw_text.strip())
        c1_curr = curr_map.get(1)

        # Pattern A: lone label in col 1 followed immediately by col 1 + value columns.
        if (
            non_empty_cols == [1]
            and c1_curr is not None
            and max_col >= 2
            and i + 1 < len(data_rows)
        ):
            r_next = data_rows[i + 1]
            next_map = row_maps.get(r_next, {})
            next_cols = sorted(c for c, cell in next_map.items() if cell.raw_text.strip())
            c1_next = next_map.get(1)
            if (
                c1_next is not None
                and any(c >= 2 for c in next_cols)
                and _should_stitch_preceding_label(
                    c1_curr.raw_text.strip(), c1_next.raw_text.strip()
                )
            ):
                joined_raw = f"{c1_curr.raw_text.strip()} {c1_next.raw_text.strip()}"
                merged_map = dict(next_map)
                merged_map[1] = NormalizedCell(
                    row=r_next,
                    col=1,
                    raw_text=joined_raw,
                    normalized_text=normalize_text(joined_raw),
                    value=None,
                    source_rows=c1_curr.source_rows + c1_next.source_rows,
                    source_cols=tuple(dict.fromkeys(c1_curr.source_cols + c1_next.source_cols)),
                    is_header=False,
                    bold=c1_curr.bold or c1_next.bold,
                    indent=min(c1_curr.indent, c1_next.indent),
                    hidden=c1_curr.hidden and c1_next.hidden,
                    formula=c1_next.formula,
                    metadata=c1_next.metadata,
                )
                stitched.append(((r_curr, r_next), merged_map))
                i += 2
                continue

        # Pattern B: data row followed by a continuation fragment in col 1 only.
        if (
            stitched
            and non_empty_cols == [1]
            and c1_curr is not None
            and max_col >= 2
        ):
            prev_rows, prev_map = stitched[-1]
            prev_c1 = prev_map.get(1)
            prev_has_other = any(
                c >= 2 and cell.raw_text.strip() for c, cell in prev_map.items()
            )
            if (
                prev_c1 is not None
                and prev_has_other
                and _should_stitch_preceding_label(
                    prev_c1.raw_text.strip(), c1_curr.raw_text.strip()
                )
            ):
                joined_raw = f"{prev_c1.raw_text.strip()} {c1_curr.raw_text.strip()}"
                updated_map = dict(prev_map)
                updated_map[1] = NormalizedCell(
                    row=prev_c1.row,
                    col=1,
                    raw_text=joined_raw,
                    normalized_text=normalize_text(joined_raw),
                    value=None,
                    source_rows=prev_c1.source_rows + c1_curr.source_rows,
                    source_cols=tuple(dict.fromkeys(prev_c1.source_cols + c1_curr.source_cols)),
                    is_header=False,
                    bold=prev_c1.bold,
                    indent=prev_c1.indent,
                    hidden=prev_c1.hidden and c1_curr.hidden,
                    formula=prev_c1.formula,
                    metadata=prev_c1.metadata,
                )
                stitched[-1] = (prev_rows + (r_curr,), updated_map)
                i += 1
                continue

        stitched.append(((r_curr,), curr_map))
        i += 1
    return stitched


def normalize_grid(
    block: TableBlock,
    *,
    prior_headers: tuple[str, ...] | None = None,
    prior_source: str | None = None,
) -> NormalizedGrid:
    """Normalize a single ``TableBlock`` without inspecting its originating parser."""
    cells_by_row: dict[int, dict[int, Cell]] = {}
    max_col = len(block.headers)
    for cell in block.cells:
        cells_by_row.setdefault(cell.row, {})[cell.col] = cell
        max_col = max(max_col, cell.col + max(0, cell.col_span - 1))

    ordered_rows = sorted(cells_by_row)
    header_rows = _detect_header_rows(
        ordered_rows,
        cells_by_row,
        block.header_row_count,
        has_prior_headers=bool(prior_headers and len(prior_headers) == max_col),
    )
    header_row_set = set(header_rows)

    # Expand merged cells: forward-fill ONLY inside header_rows! Data rows NEVER forward-fill.
    expanded_header_grid: dict[tuple[int, int], str] = {}
    header_meta_grid: dict[tuple[int, int], Cell] = {}
    for r_idx in header_rows:
        for c_idx, cell in cells_by_row.get(r_idx, {}).items():
            for dr in range(max(1, cell.row_span)):
                target_r = r_idx + dr
                if target_r not in header_row_set:
                    continue
                for dc in range(max(1, cell.col_span)):
                    target_c = c_idx + dc
                    expanded_header_grid[(target_r, target_c)] = cell.raw_text
                    header_meta_grid.setdefault((target_r, target_c), cell)

    carried_from: str | None = None
    if header_rows:
        composite_headers, normalized_headers = _build_composite_headers(
            header_rows, expanded_header_grid, max_col
        )
    elif prior_headers and len(prior_headers) == max_col:
        composite_headers = prior_headers
        normalized_headers = tuple(normalize_text(h) for h in prior_headers)
        carried_from = prior_source
    elif block.headers:
        composite_headers = tuple(block.headers)
        normalized_headers = tuple(normalize_text(h) for h in block.headers)
    else:
        composite_headers = tuple("" for _ in range(max_col))
        normalized_headers = tuple("" for _ in range(max_col))

    warnings = _check_header_ambiguity(composite_headers, block.table_id)

    norm_cells: list[NormalizedCell] = []
    # Emit expanded header cells (marked is_header=True, value=None).
    for r_idx in header_rows:
        for c_idx in range(1, max_col + 1):
            raw_val = expanded_header_grid.get((r_idx, c_idx), "")
            if raw_val == "":
                continue
            origin = header_meta_grid.get((r_idx, c_idx))
            src_rows = (origin.row,) if origin is not None else (r_idx,)
            src_cols = (origin.col,) if origin is not None else (c_idx,)
            norm_cells.append(
                NormalizedCell(
                    row=r_idx,
                    col=c_idx,
                    raw_text=raw_val,
                    normalized_text=normalize_text(raw_val),
                    value=None,
                    source_rows=src_rows,
                    source_cols=src_cols,
                    is_header=True,
                    bold=origin.bold if origin is not None else False,
                    indent=origin.indent if origin is not None else 0,
                    hidden=origin.hidden if origin is not None else False,
                    formula=origin.formula if origin is not None else None,
                    metadata=origin.metadata if origin is not None else (),
                )
            )

    # Build data row maps strictly WITHOUT forward-filling merged spans.
    data_rows = [r for r in ordered_rows if r not in header_row_set]
    row_maps: dict[int, dict[int, NormalizedCell]] = {}
    filtered_data_rows: list[int] = []
    for r_idx in data_rows:
        raw_row = cells_by_row.get(r_idx, {})
        if _is_contd_only_row({c: cell.raw_text for c, cell in raw_row.items()}):
            continue
        rmap: dict[int, NormalizedCell] = {}
        for c_idx, cell in sorted(raw_row.items()):
            # Raw text untouched, value strictly None, NO scale multiplication!
            rmap[c_idx] = NormalizedCell(
                row=cell.row,
                col=cell.col,
                raw_text=cell.raw_text,
                normalized_text=normalize_text(cell.raw_text),
                value=None,
                source_rows=(cell.row,),
                source_cols=(cell.col,),
                is_header=False,
                bold=cell.bold,
                indent=cell.indent,
                hidden=cell.hidden,
                formula=cell.formula,
                metadata=cell.metadata,
            )
        if rmap:
            row_maps[r_idx] = rmap
            filtered_data_rows.append(r_idx)

    stitched_rows = _stitch_wrapped_data_rows(filtered_data_rows, row_maps, max_col)
    for _src_rows, rmap in stitched_rows:
        for c_idx in sorted(rmap):
            norm_cells.append(rmap[c_idx])

    return NormalizedGrid(
        table_id=block.table_id,
        blob_sha256=block.blob_sha256,
        sheet_or_page=block.sheet_or_page,
        page=block.page,
        title=block.title,
        scale_hint=block.scale_hint,
        header_rows=tuple(header_rows),
        composite_headers=composite_headers,
        normalized_headers=normalized_headers,
        cells=tuple(norm_cells),
        warnings=tuple(warnings),
        carried_header_from=carried_from,
        metadata=block.metadata,
    )


def normalize_grids(blocks: Sequence[TableBlock]) -> tuple[NormalizedGrid, ...]:
    """Normalize a sequence of ``TableBlock``s with consecutive-page header carry-forward."""
    results: list[NormalizedGrid] = []
    prev_grid: NormalizedGrid | None = None
    for block in blocks:
        can_carry = (
            prev_grid is not None
            and prev_grid.page is not None
            and block.page is not None
            and block.page == prev_grid.page + 1
            and bool(prev_grid.composite_headers)
        )
        # Only pass prior headers when consecutive page AND table width aligns.
        block_max_col = max(
            (c.col + max(0, c.col_span - 1) for c in block.cells),
            default=len(block.headers),
        )
        prior_hdrs = (
            prev_grid.composite_headers
            if can_carry
            and prev_grid is not None
            and len(prev_grid.composite_headers) == block_max_col
            else None
        )
        prior_src = (
            prev_grid.sheet_or_page if prior_hdrs is not None and prev_grid is not None else None
        )
        grid = normalize_grid(block, prior_headers=prior_hdrs, prior_source=prior_src)
        results.append(grid)
        prev_grid = grid
    return tuple(results)
