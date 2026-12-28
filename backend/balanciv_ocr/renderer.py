"""Single-page PDF/image rendering via ``pypdfium2`` + Pillow (no PyMuPDF/Poppler)."""

from __future__ import annotations

import gc
from dataclasses import dataclass
from io import BytesIO
from typing import Protocol, runtime_checkable

from PIL import Image  # type: ignore[import-untyped]

MAX_RENDER_DIMENSION = 4096
DEFAULT_DPI = 200
RETRY_DPI = 300


@dataclass(frozen=True, slots=True)
class RenderedPage:
    """One rendered page bitmap converted to PNG bytes with safe dimension telemetry."""

    page_no: int
    png_bytes: bytes
    width: int
    height: int
    dpi: int
    downscaled: bool = False
    original_width: int = 0
    original_height: int = 0


@runtime_checkable
class PageRenderer(Protocol):
    """Abstract single-page renderer ensuring memory-safe page-by-page execution."""

    def page_count(self, data: bytes) -> int: ...
    def render_page(self, data: bytes, page_no: int, *, dpi: int = DEFAULT_DPI) -> RenderedPage: ...


def _is_pdf(data: bytes) -> bool:
    return data.lstrip().startswith(b"%PDF-")


def _downscale_if_needed(img: Image.Image) -> tuple[Image.Image, bool]:
    orig_w, orig_h = img.size
    max_dim = max(orig_w, orig_h)
    if max_dim <= MAX_RENDER_DIMENSION:
        return img, False
    scale = MAX_RENDER_DIMENSION / float(max_dim)
    new_w = max(1, int(round(orig_w * scale)))
    new_h = max(1, int(round(orig_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    return resized, True


class PypdfiumPageRenderer:
    """Permissive ``pypdfium2`` PDF renderer + Pillow image renderer (releases RAM per page)."""

    def __init__(self, *, max_dimension: int = MAX_RENDER_DIMENSION) -> None:
        self.max_dimension = max(256, max_dimension)

    def page_count(self, data: bytes) -> int:
        if not data:
            return 0
        if not _is_pdf(data):
            return 1
        import pypdfium2 as pdfium  # type: ignore[import-untyped]

        doc = pdfium.PdfDocument(data)
        try:
            return int(len(doc))
        finally:
            doc.close()

    def render_page(self, data: bytes, page_no: int, *, dpi: int = DEFAULT_DPI) -> RenderedPage:
        if page_no < 1:
            raise ValueError(f"page_no must be >= 1, got {page_no}.")
        if not _is_pdf(data):
            if page_no != 1:
                raise IndexError(f"Image document only has page 1 (requested {page_no}).")
            with Image.open(BytesIO(data)) as raw_img:
                rgb = raw_img.convert("RGB")
            orig_w, orig_h = rgb.size
            rgb, downscaled = self._fit(rgb)
            buf = BytesIO()
            rgb.save(buf, format="PNG")
            png = buf.getvalue()
            w, h = rgb.size
            rgb.close()
            return RenderedPage(
                page_no=1,
                png_bytes=png,
                width=w,
                height=h,
                dpi=dpi,
                downscaled=downscaled,
                original_width=orig_w,
                original_height=orig_h,
            )

        import pypdfium2 as pdfium  # type: ignore[import-untyped]

        doc = pdfium.PdfDocument(data)
        bitmap = None
        page = None
        pil_img = None
        try:
            if page_no > len(doc):
                raise IndexError(f"Page {page_no} out of range (total {len(doc)}).")
            page = doc[page_no - 1]
            scale = float(dpi) / 72.0
            # Clamp render scale proactively when page points * scale would exceed cap.
            pw_pt, ph_pt = page.get_size()
            orig_est_w = max(1, int(round(pw_pt * scale)))
            orig_est_h = max(1, int(round(ph_pt * scale)))
            proactive_downscale = max(orig_est_w, orig_est_h) > self.max_dimension
            if proactive_downscale:
                scale *= self.max_dimension / float(max(orig_est_w, orig_est_h))

            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil().convert("RGB")
            pil_img, extra_down = self._fit(pil_img)
            buf = BytesIO()
            pil_img.save(buf, format="PNG")
            w, h = pil_img.size
            return RenderedPage(
                page_no=page_no,
                png_bytes=buf.getvalue(),
                width=w,
                height=h,
                dpi=dpi,
                downscaled=proactive_downscale or extra_down,
                original_width=orig_est_w,
                original_height=orig_est_h,
            )
        finally:
            if pil_img is not None:
                pil_img.close()
            if bitmap is not None:
                bitmap.close()
            if page is not None:
                page.close()
            doc.close()
            gc.collect()

    def _fit(self, img: Image.Image) -> tuple[Image.Image, bool]:
        orig_w, orig_h = img.size
        max_dim = max(orig_w, orig_h)
        if max_dim <= self.max_dimension:
            return img, False
        scale = self.max_dimension / float(max_dim)
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        return resized, True
