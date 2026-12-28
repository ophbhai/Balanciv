"""``O1`` page triage & quality assessment (text-layer probe, skew, orient, script, type)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from io import BytesIO
from typing import Literal

import numpy as np  # type: ignore[import-not-found]
from PIL import Image, ImageOps  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

PageRoute = Literal["TEXT_LAYER", "IMAGE", "SKIP", "UNKNOWN"]
PageType = Literal["BS", "PL", "CF", "SOCIE", "NOTES", "AUDITOR", "COVER", "OTHER"]
ScriptType = Literal["LATIN", "DEVANAGARI", "MIXED", "UNKNOWN"]

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_NUMBER_TOKEN_RE = re.compile(r"\d[\d,]*\.?\d*")

_PAGE_TYPE_RULES: tuple[tuple[PageType, re.Pattern[str]], ...] = (
    (
        "AUDITOR",
        re.compile(
            r"\b(independent\s+auditor|auditors?\s+report|chartered\s+accountants|"
            r"opinion|basis\s+for\s+opinion|key\s+audit\s+matters)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SOCIE",
        re.compile(
            r"\b(statement\s+of\s+changes\s+in\s+equity|changes\s+in\s+equity|socie)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "CF",
        re.compile(
            r"\b(cash\s+flow\s+statement|statement\s+of\s+cash\s+flows|"
            r"operating\s+activities|investing\s+activities|financing\s+activities)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "BS",
        re.compile(
            r"\b(balance\s+sheet|statement\s+of\s+financial\s+position|"
            r"equity\s+and\s+liabilities|non[- ]current\s+assets|total\s+assets)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "PL",
        re.compile(
            r"\b(statement\s+of\s+profit\s+and\s+loss|profit\s+and\s+loss|"
            r"income\s+statement|revenue\s+from\s+operations|profit\s+before\s+tax)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "NOTES",
        re.compile(
            r"\b(notes\s+forming\s+part|notes\s+to\s+(?:the\s+)?financial|"
            r"significant\s+accounting\s+policies|note\s+\d+)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "COVER",
        re.compile(
            r"\b(annual\s+report|table\s+of\s+contents|contents|directors?\s+report)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class TriageConfig:
    """Explicit configurable thresholds for ``O1`` triage (zero magic numbers)."""

    blank_ink_ratio: float = 0.002
    min_quality_score: float = 0.35
    min_dimension_px: int = 400
    min_visible_chars: int = 25
    invisible_ratio_threshold: float = 0.80
    norm_res_px: float = 1000.0
    norm_contrast_std: float = 55.0
    norm_sharpness_var: float = 400.0
    skew_search_range_deg: int = 8
    orient_confidence_ratio: float = 1.25
    skew_apply_min_deg: float = 1.0


class TriageResult(BaseModel):
    """Deterministic per-page triage and quality record."""

    model_config = ConfigDict(frozen=True)

    page_no: int
    page_type: PageType = "OTHER"
    route: PageRoute = "IMAGE"
    quality_score: float = Field(ge=0.0, le=1.0)
    contrast_std: float
    sharpness_score: float
    ink_ratio: float
    noise_score: float = 0.0
    skew_deg: float = 0.0
    orientation_deg: int = 0
    orientation_confident: bool = False
    effective_dpi: int = 200
    script: ScriptType = "UNKNOWN"
    quality_too_low: bool = False
    is_blank: bool = False


def detect_script(text: str) -> ScriptType:
    """Classify text layer script (Latin vs Devanagari) by Unicode character ranges."""
    if not text or not text.strip():
        return "UNKNOWN"
    has_dev = bool(_DEVANAGARI_RE.search(text))
    has_lat = bool(_LATIN_RE.search(text))
    if has_dev and has_lat:
        return "MIXED"
    if has_dev:
        return "DEVANAGARI"
    if has_lat:
        return "LATIN"
    return "UNKNOWN"


def guess_page_type(text: str, *, numeric_density: float = 0.0) -> PageType:
    """Rule-based keyword & numeric-density page-type guess (no ML)."""
    if not text or not text.strip():
        return "OTHER"
    for ptype, pattern in _PAGE_TYPE_RULES:
        if pattern.search(text):
            if ptype == "COVER" and numeric_density > 0.25:
                continue
            return ptype
    if numeric_density >= 0.30:
        return "NOTES"
    return "OTHER"


def _estimate_skew(binary: np.ndarray, search_deg: int) -> float:
    from PIL import Image as _Img  # type: ignore[import-untyped]

    if float(binary.sum()) < 40.0:
        return 0.0
    thumb = _Img.fromarray((binary * 255).astype(np.uint8), mode="L")
    thumb.thumbnail((360, 360))
    best_deg = 0.0
    best_var = -1.0
    for deg in range(-search_deg, search_deg + 1):
        rot = thumb.rotate(float(deg), resample=_Img.Resampling.BILINEAR, fillcolor=0)
        arr = np.asarray(rot, dtype=np.float32) / 255.0
        var = float(np.var(arr.sum(axis=1)))
        if var > best_var:
            best_var = var
            best_deg = float(deg)
    return best_deg


def _estimate_orientation(binary: np.ndarray, conf_ratio: float) -> tuple[int, bool]:
    """Conservative 0/90 orientation check via horizontal vs vertical projection variance."""
    if float(binary.sum()) < 50.0:
        return 0, False
    h_var = float(np.var(binary.sum(axis=1)))
    v_var = float(np.var(binary.sum(axis=0)))
    if v_var > h_var * conf_ratio:
        return 90, True
    if h_var >= v_var:
        return 0, h_var > v_var * conf_ratio
    return 0, False


def _estimate_noise(arr: np.ndarray) -> float:
    if arr.shape[0] < 4 or arr.shape[1] < 4:
        return 0.0
    dx = np.abs(arr[:, 1:] - arr[:, :-1])
    dy = np.abs(arr[1:, :] - arr[:-1, :])
    high_freq = float((dx > 18).mean() + (dy > 18).mean()) / 2.0
    return round(min(1.0, high_freq * 4.0), 4)


class OcrPageTriage:
    """Configurable, deterministic ``O1`` triage & quality scorer."""

    def __init__(self, config: TriageConfig | None = None) -> None:
        self.config = config if config is not None else TriageConfig()

    def triage_image(
        self,
        page_no: int,
        png_bytes: bytes,
        *,
        dpi: int = 200,
        text_hint: str = "",
    ) -> TriageResult:
        cfg = self.config
        with Image.open(BytesIO(png_bytes)) as src:
            gray = ImageOps.grayscale(src)
        w, h = gray.size
        arr = np.asarray(gray, dtype=np.float32)

        ink_ratio = float((arr < 235.0).mean()) if arr.size else 0.0
        contrast_std = float(arr.std()) if arr.size else 0.0

        if arr.shape[0] >= 3 and arr.shape[1] >= 3:
            lap = (
                -4.0 * arr[1:-1, 1:-1]
                + arr[:-2, 1:-1]
                + arr[2:, 1:-1]
                + arr[1:-1, :-2]
                + arr[1:-1, 2:]
            )
            sharpness = float(lap.var())
        else:
            sharpness = 0.0

        if ink_ratio < cfg.blank_ink_ratio:
            return TriageResult(
                page_no=page_no,
                page_type="OTHER",
                route="SKIP",
                quality_score=0.0,
                contrast_std=round(contrast_std, 2),
                sharpness_score=round(sharpness, 2),
                ink_ratio=round(ink_ratio, 5),
                noise_score=0.0,
                skew_deg=0.0,
                orientation_deg=0,
                orientation_confident=False,
                effective_dpi=dpi,
                script=detect_script(text_hint),
                quality_too_low=True,
                is_blank=True,
            )

        binary = (arr < 200.0).astype(np.float32)
        skew_deg = _estimate_skew(binary, cfg.skew_search_range_deg)
        orient_deg, orient_conf = _estimate_orientation(binary, cfg.orient_confidence_ratio)
        noise = _estimate_noise(arr)

        res_score = min(1.0, min(w, h) / cfg.norm_res_px)
        dpi_score = min(1.0, float(dpi) / 200.0)
        contrast_score = min(1.0, contrast_std / cfg.norm_contrast_std)
        sharp_score = min(1.0, sharpness / cfg.norm_sharpness_var)
        skew_penalty = min(0.25, abs(skew_deg) * 0.025)
        quality = max(
            0.0,
            min(
                1.0,
                round(
                    0.25 * res_score
                    + 0.15 * dpi_score
                    + 0.30 * contrast_score
                    + 0.30 * sharp_score
                    - skew_penalty,
                    3,
                ),
            ),
        )
        too_low = quality < cfg.min_quality_score or min(w, h) < cfg.min_dimension_px
        num_tokens = len(_NUMBER_TOKEN_RE.findall(text_hint))
        all_tokens = max(len(text_hint.split()), 1)
        ptype = guess_page_type(text_hint, numeric_density=num_tokens / all_tokens)
        return TriageResult(
            page_no=page_no,
            page_type=ptype,
            route="IMAGE",
            quality_score=quality,
            contrast_std=round(contrast_std, 2),
            sharpness_score=round(sharpness, 2),
            ink_ratio=round(ink_ratio, 5),
            noise_score=noise,
            skew_deg=skew_deg,
            orientation_deg=orient_deg,
            orientation_confident=orient_conf,
            effective_dpi=dpi,
            script=detect_script(text_hint),
            quality_too_low=too_low,
            is_blank=False,
        )

    def triage_pdf_page(self, pdf_bytes: bytes, page_no: int, *, dpi: int = 200) -> TriageResult:
        """Probe one PDF page via ``pdfplumber`` for text-layer routing, script & type."""
        import pdfplumber

        cfg = self.config
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            if page_no < 1 or page_no > len(pdf.pages):
                raise IndexError(f"Page {page_no} out of range (total {len(pdf.pages)}).")
            page = pdf.pages[page_no - 1]
            chars = page.chars or []
            total_chars = 0
            invisible_chars = 0
            visible_parts: list[str] = []
            for ch in chars:
                txt = str(ch.get("text", ""))
                if not txt.strip():
                    continue
                total_chars += 1
                render_mode = ch.get("rendering_mode")
                color = ch.get("non_stroking_color")
                is_white = color in ((1,), (1, 1, 1), (1.0,), (1.0, 1.0, 1.0))
                if render_mode == 3 or is_white:
                    invisible_chars += 1
                else:
                    visible_parts.append(txt)

            full_text = page.extract_text() or ""
            visible_chars = max(0, total_chars - invisible_chars)
            inv_ratio = (invisible_chars / total_chars) if total_chars > 0 else 0.0
            script = detect_script(full_text)
            num_tokens = len(_NUMBER_TOKEN_RE.findall(full_text))
            all_tokens = max(len(full_text.split()), 1)
            ptype = guess_page_type(full_text, numeric_density=num_tokens / all_tokens)

            if visible_chars >= cfg.min_visible_chars and inv_ratio < cfg.invisible_ratio_threshold:
                return TriageResult(
                    page_no=page_no,
                    page_type=ptype,
                    route="TEXT_LAYER",
                    quality_score=1.0,
                    contrast_std=0.0,
                    sharpness_score=0.0,
                    ink_ratio=0.0,
                    effective_dpi=dpi,
                    script=script,
                    quality_too_low=False,
                    is_blank=False,
                )

            return TriageResult(
                page_no=page_no,
                page_type=ptype,
                route="IMAGE",
                quality_score=0.8 if inv_ratio < cfg.invisible_ratio_threshold else 0.6,
                contrast_std=0.0,
                sharpness_score=0.0,
                ink_ratio=0.0,
                effective_dpi=dpi,
                script=script,
                quality_too_low=False,
                is_blank=False,
            )

    @staticmethod
    def persist(con: sqlite3.Connection, job_id: str, result: TriageResult) -> None:
        con.execute(
            "UPDATE ocr_page SET route = ?, page_type = ?, quality_score = ?, "
            "state = 'PAGE_TRIAGED' WHERE job_id = ? AND page_no = ?",
            (result.route, result.page_type, result.quality_score, job_id, result.page_no),
        )


def triage_page_image(
    page_no: int,
    png_bytes: bytes,
    *,
    config: TriageConfig | None = None,
) -> TriageResult:
    """Backward-compatible helper delegating to :class:`OcrPageTriage`."""
    return OcrPageTriage(config=config).triage_image(page_no, png_bytes)
