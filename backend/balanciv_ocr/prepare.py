"""``O2`` deterministic image preparation using Pillow + ``numpy`` (no OpenCV DLLs)."""

from __future__ import annotations

from io import BytesIO
from typing import Any

import numpy as np  # type: ignore[import-not-found]
from PIL import Image, ImageFilter, ImageOps  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict

from balanciv.kernel.ids import sha256_bytes


class TransformMap(BaseModel):
    """Exact coordinate round-trip mapping between original and prepared page images."""

    model_config = ConfigDict(frozen=True)

    orig_width: int
    orig_height: int
    crop_x0: int = 0
    crop_y0: int = 0
    prepared_width: int
    prepared_height: int
    deskew_deg: float = 0.0
    downscaled: bool = False
    watermark_suppressed: bool = False

    def to_prepared_bbox(
        self, bbox: tuple[int, int, int, int]
    ) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = bbox
        nx0 = max(0, min(self.prepared_width, x0 - self.crop_x0))
        ny0 = max(0, min(self.prepared_height, y0 - self.crop_y0))
        nx1 = max(nx0, min(self.prepared_width, x1 - self.crop_x0))
        ny1 = max(ny0, min(self.prepared_height, y1 - self.crop_y0))
        return (nx0, ny0, nx1, ny1)

    def to_original_bbox(
        self, bbox: tuple[int, int, int, int]
    ) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = bbox
        ox0 = max(0, min(self.orig_width, x0 + self.crop_x0))
        oy0 = max(0, min(self.orig_height, y0 + self.crop_y0))
        ox1 = max(ox0, min(self.orig_width, x1 + self.crop_x0))
        oy1 = max(oy0, min(self.orig_height, y1 + self.crop_y0))
        return (ox0, oy0, ox1, oy1)


def _suppress_colored_watermarks(img: Image.Image) -> Image.Image:
    """Suppress light coloured stamps/watermarks while preserving neutral dark ink."""
    arr = np.asarray(img, dtype=np.int16)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    saturation = max_c - min_c
    # Coloured and light-to-mid pixels -> push toward white.
    mask = (saturation > 45) & (min_c > 110)
    out = arr.copy()
    out[mask] = 255
    return Image.fromarray(out.astype(np.uint8), mode="RGB")


def _estimate_deskew_angle(gray: Image.Image) -> float:
    """Lightweight horizontal projection variance deskew estimate in ``[-3, +3]`` deg."""
    thumb = gray.copy()
    thumb.thumbnail((420, 420))
    arr = np.asarray(thumb, dtype=np.uint8)
    binary = (arr < 200).astype(np.float32)
    if float(binary.sum()) < 50.0:
        return 0.0
    best_angle = 0.0
    best_score = -1.0
    for step in (-3, -2, -1, 0, 1, 2, 3):
        rotated = thumb.rotate(float(step), resample=Image.Resampling.BILINEAR, fillcolor=255)
        rot_bin = (np.asarray(rotated, dtype=np.uint8) < 200).astype(np.float32)
        row_sums = rot_bin.sum(axis=1)
        score = float(np.var(row_sums))
        if score > best_score:
            best_score = score
            best_angle = float(step)
    # Only apply non-zero deskew when clearly better than 0°.
    return best_angle if abs(best_angle) >= 1.0 else 0.0


def _crop_margins(gray: Image.Image, *, margin_pad: int = 8) -> tuple[int, int, int, int]:
    w, h = gray.size
    arr = np.asarray(gray, dtype=np.uint8)
    ink = arr < 245
    ys, xs = np.where(ink)
    if ys.size == 0 or xs.size == 0:
        return (0, 0, w, h)
    x0 = max(0, int(xs.min()) - margin_pad)
    y0 = max(0, int(ys.min()) - margin_pad)
    x1 = min(w, int(xs.max()) + margin_pad + 1)
    y1 = min(h, int(ys.max()) + margin_pad + 1)
    if (x1 - x0) < 16 or (y1 - y0) < 16:
        return (0, 0, w, h)
    return (x0, y0, x1, y1)


def prepare_page_image(
    png_bytes: bytes,
    *,
    suppress_watermarks: bool = False,
    downscaled: bool = False,
) -> tuple[bytes, str, TransformMap]:
    """Run ``O2`` deterministic preparation returning ``(png_bytes, sha256, TransformMap)``."""
    with Image.open(BytesIO(png_bytes)) as src:
        rgb: Any = src.convert("RGB")
    orig_w, orig_h = rgb.size

    if suppress_watermarks:
        rgb = _suppress_colored_watermarks(rgb)

    gray = ImageOps.grayscale(rgb)
    # Adaptive contrast stretch + mild median denoise.
    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = gray.filter(ImageFilter.MedianFilter(size=3))

    deskew_deg = _estimate_deskew_angle(gray)
    # Note: keep pixel crop coordinates deterministic and exact without altering origin framing
    # unless a clear skew exists.
    if deskew_deg != 0.0:
        gray = gray.rotate(deskew_deg, resample=Image.Resampling.BILINEAR, fillcolor=255)

    x0, y0, x1, y1 = _crop_margins(gray)
    cropped = gray.crop((x0, y0, x1, y1))

    out_buf = BytesIO()
    cropped.save(out_buf, format="PNG")
    out_bytes = out_buf.getvalue()
    transform = TransformMap(
        orig_width=orig_w,
        orig_height=orig_h,
        crop_x0=x0,
        crop_y0=y0,
        prepared_width=cropped.size[0],
        prepared_height=cropped.size[1],
        deskew_deg=deskew_deg,
        downscaled=downscaled,
        watermark_suppressed=suppress_watermarks,
    )
    return out_bytes, sha256_bytes(out_bytes), transform
