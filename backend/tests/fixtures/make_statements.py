"""Synthetic Indian financial statement fixture generator with ground-truth cell boxes."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-untyped]


def _load_font(size: int) -> Any:
    for name in ("DejaVuSans.ttf", "C:\\Windows\\Fonts\\arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def generate_statement_fixture(
    *,
    style: str,
    title: str,
    rows: list[list[str]],
    width: int = 1200,
    height: int = 900,
) -> tuple[bytes, dict[str, Any]]:
    """Draw a synthetic statement PNG in style: ``ruled`` | ``horizontal`` | ``unruled``."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(28)
    body_font = _load_font(22)

    draw.text((80, 40), title, fill=(0, 0, 0), font=title_font)

    tx0, ty0, tx1 = 80, 120, width - 80
    num_rows = len(rows)
    num_cols = len(rows[0]) if rows else 2
    row_h = 68
    col_widths = [520] + [(tx1 - tx0 - 520) // max(num_cols - 1, 1)] * (num_cols - 1)
    col_xs = [tx0]
    for cw in col_widths:
        col_xs.append(col_xs[-1] + cw)
    col_xs[-1] = tx1
    row_ys = [ty0 + i * row_h for i in range(num_rows + 1)]
    ty1 = row_ys[-1]

    if style == "ruled":
        for y in row_ys:
            draw.line([(tx0, y), (tx1, y)], fill=(0, 0, 0), width=3)
        for x in col_xs:
            draw.line([(x, ty0), (x, ty1)], fill=(0, 0, 0), width=3)
    elif style == "horizontal":
        for y in row_ys:
            draw.line([(tx0, y), (tx1, y)], fill=(0, 0, 0), width=3)

    gt_cells: list[dict[str, Any]] = []
    for r_i, row in enumerate(rows):
        for c_i, val in enumerate(row):
            x0, y0, x1, y1 = col_xs[c_i], row_ys[r_i], col_xs[c_i + 1], row_ys[r_i + 1]
            draw.text((x0 + 14, y0 + 20), val, fill=(0, 0, 0), font=body_font)
            gt_cells.append(
                {
                    "row": r_i + 1,
                    "col": c_i + 1,
                    "text": val,
                    "bbox": [x0, y0, x1, y1],
                }
            )

    buf = BytesIO()
    img.save(buf, format="PNG")
    img.close()
    gt = {
        "style": style,
        "title": title,
        "table_bbox": [tx0, ty0, tx1, ty1],
        "num_rows": num_rows,
        "num_cols": num_cols,
        "cells": gt_cells,
    }
    return buf.getvalue(), gt


def generate_benchmark_corpus(out_dir: Path, *, count: int = 20) -> Path:
    """Write ``count`` synthetic statements + ``ground_truth.json`` for Prompt 6.9."""
    out_dir.mkdir(parents=True, exist_ok=True)
    styles = ("ruled", "horizontal", "unruled")
    manifest: list[dict[str, Any]] = []
    for idx in range(1, count + 1):
        style = styles[(idx - 1) % len(styles)]
        rev = f"{idx * 125000:,.2f}"
        oi = f"{idx * 5000:,.2f}"
        tot = f"{idx * 130000:,.2f}"
        rows = [
            ["Particulars", "Note", "FY 2024-25"],
            ["Revenue from operations", str((idx % 30) + 1), rev],
            ["Other income", str((idx % 20) + 10), oi],
            ["Total income", "-", tot],
            ["Cash and cash equivalents", "8", f"{idx * 10000:,.2f}"],
        ]
        png, gt = generate_statement_fixture(
            style=style,
            title=f"Statement of Profit and Loss #{idx} (INR in Lakhs)",
            rows=rows,
        )
        fname = f"stmt_{idx:02d}_{style}.png"
        (out_dir / fname).write_bytes(png)
        manifest.append({"file": fname, "ground_truth": gt})

    gt_path = out_dir / "ground_truth.json"
    gt_path.write_text(json.dumps({"schema_version": "1.0", "items": manifest}, indent=2))
    return gt_path
