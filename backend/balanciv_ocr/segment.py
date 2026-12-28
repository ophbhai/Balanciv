"""``O4`` cell segmentation producing deterministic, gap-free ``OcrCell`` skeletons."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from balanciv.kernel.ids import sha256_text
from balanciv_ocr.layout import TableRegion

_CONTD_RE = re.compile(r"\b(?:contd\.?|continued)\b", re.IGNORECASE)
_SHORT_NOTE_RE = re.compile(r"^\d{1,2}[A-Za-z]?$")


class CellSkeleton(BaseModel):
    """One segmented cell skeleton anchored to exact table coordinates."""

    model_config = ConfigDict(frozen=True)

    cell_id: str
    row: int = Field(ge=1)
    col: int = Field(ge=1)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    bbox: tuple[int, int, int, int]
    is_header: bool = False
    note_col_hint: bool = False


class SegmentedTable(BaseModel):
    """Complete segmented table grid with deterministic IDs & structural flags."""

    model_config = ConfigDict(frozen=True)

    table_id: str
    page_no: int
    bbox: tuple[int, int, int, int]
    num_rows: int
    num_cols: int
    cells: tuple[CellSkeleton, ...]
    header_rows: tuple[int, ...] = ()
    note_col_hint: int | None = None
    continued_from_table_id: str | None = None
    inconsistent_rows: tuple[int, ...] = ()
    flags: tuple[dict[str, Any], ...] = ()


def make_stable_cell_id(
    doc_sha256: str,
    page_no: int,
    table_index: int,
    row: int,
    col: int,
) -> str:
    """Deterministic hash of ``(document_sha256, page, table_index, row, col)``."""
    digest = sha256_text(f"{doc_sha256}:{page_no}:{table_index}:{row}:{col}")
    return f"sc_{digest[:20]}"


class CellSegmenter:
    """Segments a ``TableRegion`` into a non-overlapping, gap-free ``CellSkeleton`` grid."""

    def segment(
        self,
        region: TableRegion,
        *,
        doc_sha256: str,
        page_no: int,
        table_index: int = 0,
        merged_spans: Sequence[tuple[int, int, int, int]] = (),
        row_col_counts: Sequence[int] | None = None,
        header_row_count: int = 1,
        column_sample_texts: dict[int, list[str]] | None = None,
        prev_table: SegmentedTable | None = None,
        prev_header_text: str = "",
        curr_header_text: str = "",
        curr_first_label: str = "",
    ) -> SegmentedTable:
        """Build cell skeletons.

        ``merged_spans`` is a sequence of ``(row, col, row_span, col_span)`` (1-based).
        """
        tx0, ty0, tx1, ty1 = region.bbox
        r_lines = list(region.row_lines) if len(region.row_lines) >= 2 else [ty0, ty1]
        c_lines = list(region.col_lines) if len(region.col_lines) >= 2 else [tx0, tx1]
        num_rows = len(r_lines) - 1
        num_cols = len(c_lines) - 1
        table_id = f"ot_{sha256_text(f'{doc_sha256}:{page_no}:{table_index}')[:18]}"

        flags: list[dict[str, Any]] = []
        inconsistent_rows: list[int] = []
        if row_col_counts is not None:
            for idx, cnt in enumerate(row_col_counts, start=1):
                if cnt != num_cols:
                    inconsistent_rows.append(idx)
        if inconsistent_rows:
            flags.append(
                {
                    "scope": "TABLE",
                    "target_id": table_id,
                    "code": "STRUCTURE_FAILED",
                    "severity": "ERROR",
                    "detail": {
                        "page_no": page_no,
                        "expected_cols": num_cols,
                        "offending_rows": inconsistent_rows,
                    },
                }
            )

        # Narrow sparse integer column adjacent to text/amounts -> note_col_hint (hint only!).
        note_col_hint: int | None = None
        if column_sample_texts:
            for col_idx, samples in sorted(column_sample_texts.items()):
                non_empty = [s.strip() for s in samples if s.strip()]
                if not non_empty:
                    continue
                if sum(1 for s in non_empty if _SHORT_NOTE_RE.match(s)) / len(non_empty) >= 0.70:
                    note_col_hint = col_idx
                    break
        elif num_cols >= 3:
            widths = [c_lines[i + 1] - c_lines[i] for i in range(num_cols)]
            avg_w = sum(widths) / len(widths)
            for idx in range(1, num_cols - 1):
                if widths[idx] < avg_w * 0.45:
                    note_col_hint = idx + 1
                    break

        # Validate & clamp merged spans so grid stays non-overlapping & gap-free.
        span_at: dict[tuple[int, int], tuple[int, int]] = {}
        covered: set[tuple[int, int]] = set()
        for r, c, rs, cs in merged_spans:
            if not (1 <= r <= num_rows and 1 <= c <= num_cols):
                continue
            safe_rs = max(1, min(rs, num_rows - r + 1))
            safe_cs = max(1, min(cs, num_cols - c + 1))
            coords = [
                (r + dr, c + dc)
                for dr in range(safe_rs)
                for dc in range(safe_cs)
            ]
            if any(pt in covered for pt in coords):
                continue
            span_at[(r, c)] = (safe_rs, safe_cs)
            covered.update(coords)

        header_rows = tuple(range(1, min(header_row_count, num_rows) + 1))
        cells: list[CellSkeleton] = []
        emitted_covered: set[tuple[int, int]] = set()
        for r in range(1, num_rows + 1):
            for c in range(1, num_cols + 1):
                if (r, c) in emitted_covered:
                    continue
                rs, cs = span_at.get((r, c), (1, 1))
                for dr in range(rs):
                    for dc in range(cs):
                        emitted_covered.add((r + dr, c + dc))
                cx0 = c_lines[c - 1]
                cy0 = r_lines[r - 1]
                cx1 = c_lines[c - 1 + cs]
                cy1 = r_lines[r - 1 + rs]
                cells.append(
                    CellSkeleton(
                        cell_id=make_stable_cell_id(doc_sha256, page_no, table_index, r, c),
                        row=r,
                        col=c,
                        row_span=rs,
                        col_span=cs,
                        bbox=(cx0, cy0, cx1, cy1),
                        is_header=(r in header_rows),
                        note_col_hint=(note_col_hint == c),
                    )
                )

        # Multi-page linking by repeated header text or 'contd.' cue.
        continued_from: str | None = None
        if prev_table is not None and page_no == prev_table.page_no + 1:
            repeated_hdr = bool(
                prev_header_text
                and curr_header_text
                and prev_header_text.strip().casefold() == curr_header_text.strip().casefold()
            )
            contd_cue = bool(
                _CONTD_RE.search(curr_first_label) or _CONTD_RE.search(curr_header_text)
            )
            if repeated_hdr or contd_cue:
                continued_from = prev_table.table_id
                if prev_table.num_cols != num_cols and not inconsistent_rows:
                    flags.append(
                        {
                            "scope": "TABLE",
                            "target_id": table_id,
                            "code": "STRUCTURE_FAILED",
                            "severity": "ERROR",
                            "detail": {
                                "reason": "continued_table_column_count_mismatch",
                                "prev_cols": prev_table.num_cols,
                                "curr_cols": num_cols,
                            },
                        }
                    )

        return SegmentedTable(
            table_id=table_id,
            page_no=page_no,
            bbox=region.bbox,
            num_rows=num_rows,
            num_cols=num_cols,
            cells=tuple(cells),
            header_rows=header_rows,
            note_col_hint=note_col_hint,
            continued_from_table_id=continued_from,
            inconsistent_rows=tuple(inconsistent_rows),
            flags=tuple(flags),
        )
