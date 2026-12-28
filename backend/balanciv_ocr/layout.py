"""``O3`` rule-based layout and table detection (ruled via ``scipy.ndimage``, unruled proj)."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import Any, Literal

import numpy as np  # type: ignore[import-not-found]
from PIL import Image, ImageOps  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field
from scipy import ndimage  # type: ignore[import-untyped]

from balanciv_ocr.prepare import TransformMap

TableHypothesis = Literal["ruled", "horizontal_ruled", "unruled"]


@dataclass(frozen=True, slots=True)
class TableDetectorConfig:
    """Explicit configurable thresholds for ``O3`` rule-based table detection."""

    ink_threshold: int = 200
    h_line_min_ratio: float = 0.25
    v_line_min_ratio: float = 0.18
    line_merge_gap_px: int = 6
    min_table_width_px: int = 80
    min_table_height_px: int = 40
    min_h_lines: int = 2
    min_v_lines: int = 2
    band_ink_threshold_ratio: float = 0.008
    min_col_gap_px: int = 8
    min_row_gap_px: int = 4
    min_unruled_rows: int = 2
    min_unruled_cols: int = 2


class TableRegion(BaseModel):
    """Detected table bounding box with hypothesis, confidence, and grid band hints."""

    model_config = ConfigDict(frozen=True)

    bbox: tuple[int, int, int, int]
    original_bbox: tuple[int, int, int, int]
    structure_hypothesis: TableHypothesis
    confidence: float = Field(ge=0.0, le=1.0)
    method: str
    row_lines: tuple[int, ...] = ()
    col_lines: tuple[int, ...] = ()


def _merge_positions(positions: list[int], gap: int) -> list[int]:
    if not positions:
        return []
    ordered = sorted(positions)
    groups: list[list[int]] = [[ordered[0]]]
    for pos in ordered[1:]:
        if pos - groups[-1][-1] <= gap:
            groups[-1].append(pos)
        else:
            groups.append([pos])
    return [int(round(sum(g) / len(g))) for g in groups]


def _extract_bands(proj: np.ndarray, threshold: float, min_gap: int) -> list[tuple[int, int]]:
    active = proj >= threshold
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for idx, flag in enumerate(active):
        if flag and start is None:
            start = idx
        elif not flag and start is not None:
            bands.append((start, idx))
            start = None
    if start is not None:
        bands.append((start, len(active)))
    # Merge bands separated by gaps smaller than min_gap.
    merged: list[tuple[int, int]] = []
    for s, e in bands:
        if merged and (s - merged[-1][1]) < min_gap:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


class TableDetector:
    """Pure rule-based ``O3`` detector (no ML weights, no Docling, no PP-Structure)."""

    def __init__(self, config: TableDetectorConfig | None = None) -> None:
        self.config = config if config is not None else TableDetectorConfig()

    def detect(
        self,
        png_bytes: bytes,
        *,
        transform: TransformMap | None = None,
        page_type: str | None = None,
        page_no: int = 1,
    ) -> tuple[list[TableRegion], list[dict[str, Any]]]:
        """Detect ruled, horizontal-ruled, or unruled tables without throwing."""
        cfg = self.config
        with Image.open(BytesIO(png_bytes)) as src:
            gray = ImageOps.grayscale(src)
        arr = np.asarray(gray, dtype=np.uint8)
        h, w = arr.shape
        if w < cfg.min_table_width_px or h < cfg.min_table_height_px:
            return [], self._no_table_flags(page_type, page_no)

        binary = arr < cfg.ink_threshold

        # 1. Ruled-line morphology via scipy.ndimage (BSD-3-Clause).
        h_len = max(20, int(w * cfg.h_line_min_ratio))
        v_len = max(20, int(h * cfg.v_line_min_ratio))
        h_kernel = np.ones((1, h_len), dtype=bool)
        v_kernel = np.ones((v_len, 1), dtype=bool)

        h_mask = ndimage.binary_opening(binary, structure=h_kernel)
        v_mask = ndimage.binary_opening(binary, structure=v_kernel)

        h_rows = [int(y) for y in np.where(h_mask.sum(axis=1) >= h_len)[0]]
        v_cols = [int(x) for x in np.where(v_mask.sum(axis=0) >= v_len)[0]]
        merged_h = _merge_positions(h_rows, cfg.line_merge_gap_px)
        merged_v = _merge_positions(v_cols, cfg.line_merge_gap_px)

        if len(merged_h) >= cfg.min_h_lines and len(merged_v) >= cfg.min_v_lines:
            bbox = (merged_v[0], merged_h[0], merged_v[-1], merged_h[-1])
            if (bbox[2] - bbox[0]) >= cfg.min_table_width_px and (
                bbox[3] - bbox[1]
            ) >= cfg.min_table_height_px:
                orig = transform.to_original_bbox(bbox) if transform else bbox
                return (
                    [
                        TableRegion(
                            bbox=bbox,
                            original_bbox=orig,
                            structure_hypothesis="ruled",
                            confidence=0.95,
                            method="scipy_morphology_ruled",
                            row_lines=tuple(merged_h),
                            col_lines=tuple(merged_v),
                        )
                    ],
                    [],
                )

        if len(merged_h) >= cfg.min_h_lines:
            # Horizontal rules only: infer column bands from vertical whitespace projection.
            y0, y1 = merged_h[0], merged_h[-1]
            sub = binary[y0:y1, :]
            h_xs = np.where(h_mask[merged_h[0] : merged_h[-1] + 1, :].any(axis=0))[0]
            x0 = int(h_xs.min()) if h_xs.size else 0
            x1 = int(h_xs.max()) if h_xs.size else w
            col_bands = _extract_bands(
                sub[:, x0:x1].mean(axis=0),
                threshold=cfg.band_ink_threshold_ratio,
                min_gap=cfg.min_col_gap_px,
            )
            col_lines = [x0]
            for idx in range(len(col_bands) - 1):
                col_lines.append(x0 + (col_bands[idx][1] + col_bands[idx + 1][0]) // 2)
            col_lines.append(x1)
            bbox = (x0, y0, x1, y1)
            if (bbox[2] - bbox[0]) >= cfg.min_table_width_px and (
                bbox[3] - bbox[1]
            ) >= cfg.min_table_height_px:
                orig = transform.to_original_bbox(bbox) if transform else bbox
                return (
                    [
                        TableRegion(
                            bbox=bbox,
                            original_bbox=orig,
                            structure_hypothesis="horizontal_ruled",
                            confidence=0.88,
                            method="scipy_horizontal_rules_plus_vproj",
                            row_lines=tuple(merged_h),
                            col_lines=tuple(sorted(set(col_lines))),
                        )
                    ],
                    [],
                )

        # 2. Unruled table fallback via horizontal + vertical whitespace projections.
        row_bands = _extract_bands(
            binary.mean(axis=1),
            threshold=cfg.band_ink_threshold_ratio,
            min_gap=cfg.min_row_gap_px,
        )
        col_bands = _extract_bands(
            binary.mean(axis=0),
            threshold=cfg.band_ink_threshold_ratio,
            min_gap=cfg.min_col_gap_px,
        )
        if len(row_bands) >= cfg.min_unruled_rows and len(col_bands) >= cfg.min_unruled_cols:
            y0 = row_bands[0][0]
            y1 = row_bands[-1][1]
            x0 = col_bands[0][0]
            x1 = col_bands[-1][1]
            row_lines = [y0]
            for idx in range(len(row_bands) - 1):
                row_lines.append((row_bands[idx][1] + row_bands[idx + 1][0]) // 2)
            row_lines.append(y1)
            col_lines = [x0]
            for idx in range(len(col_bands) - 1):
                col_lines.append((col_bands[idx][1] + col_bands[idx + 1][0]) // 2)
            col_lines.append(x1)
            bbox = (x0, y0, x1, y1)
            if (bbox[2] - bbox[0]) >= cfg.min_table_width_px and (
                bbox[3] - bbox[1]
            ) >= cfg.min_table_height_px:
                orig = transform.to_original_bbox(bbox) if transform else bbox
                return (
                    [
                        TableRegion(
                            bbox=bbox,
                            original_bbox=orig,
                            structure_hypothesis="unruled",
                            confidence=0.78,
                            method="whitespace_projection_unruled",
                            row_lines=tuple(sorted(set(row_lines))),
                            col_lines=tuple(sorted(set(col_lines))),
                        )
                    ],
                    [],
                )

        return [], self._no_table_flags(page_type, page_no)

    @staticmethod
    def _no_table_flags(page_type: str | None, page_no: int) -> list[dict[str, Any]]:
        if page_type in {"BS", "PL", "CF", "SOCIE", None}:
            return [
                {
                    "scope": "PAGE",
                    "target_id": str(page_no),
                    "code": "NO_TABLE_FOUND",
                    "severity": "ERROR",
                    "detail": {"page_no": page_no, "page_type": page_type},
                }
            ]
        return []
