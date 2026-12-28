"""2-stage local OCR pipeline for scanned / image-only PDFs.

- Stage A (Primary): IBM Docling ``DocumentConverter`` with ``TableFormerMode.ACCURATE``
  + ``RapidOcrOptions(force_full_page_ocr=True)`` (cached module-level singleton, CPU/ONNX-safe).
- Stage B (Fallback): ``pypdfium2`` page rendering (~274–300 DPI, ``scale=3.8``) + cached
  ``RapidOCR()`` word-coordinate extraction fed into Balanciv's Tier-3 reconstructor.

All heavy ML/OCR imports are lazy so digital PDFs incur zero startup overhead.
Zero ``float`` arithmetic touches any financial amount.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from balanciv.engine.ingest.common import (
    DocumentMode,
    IngestResult,
    canonicalize_period_label,
    detect_currency_from_text,
    detect_scale_from_text,
)
from balanciv.engine.model import AuditException, Currency, LedgerRow, Scale, Severity, SourceRef

OCR_WARNING_DOCLING = (
    "Extracted via local OCR (Docling) — please review figures against the source scan"
)
OCR_WARNING_RAPIDOCR = (
    "Extracted via local OCR (RapidOCR fallback) — please review figures against the source scan"
)
OCR_NO_TABLES_ERROR = (
    "OCR_NO_FINANCIAL_TABLES: Local OCR (Docling TableFormer + RapidOCR fallback) ran on this "
    "scanned PDF but found no Trial Balance or Financial Statement tables."
)

_OCR_RENDER_SCALE = Decimal("3.8")
_OCR_ALLOWED_CHARS_RE = re.compile(r"^[0-9OoIl,\.\s\(\)\-\u2013\u2014\u2212\+₹RsINR$DrCr]+$")
_COMMA_SPACE_RE = re.compile(r",\s+(?=\d)")
_DECIMAL_SPACE_RE = re.compile(r"(?<=\d)\s*\.\s*(?=\d)")
_DIGIT_O_RE = re.compile(r"(?<=\d)[Oo]|[Oo](?=\d|[,\.])")
_DIGIT_LI_RE = re.compile(r"(?<=\d)[lI]|[lI](?=\d|[,\.])")
_FY_BANNER_RE = re.compile(r"(FY\s*\d{4}\s*[-/\u2013\u2014]\s*\d{2,4})", re.IGNORECASE)

_DOCLING_CONVERTER: Any | None = None
_RAPID_OCR_ENGINE: Any | None = None


def normalize_ocr_numeric_cell(raw: str) -> str:
    """Fix common OCR digit/comma confusions inside numeric cells ONLY.

    - Repairs stray spaces inside Indian/international commas (``1, 25,000`` -> ``1,25,000``).
    - Repairs ``O``/``o`` -> ``0`` and ``l``/``I`` -> ``1`` when adjacent to digits.
    - STRICTLY preserves negative signs, Unicode minus, accounting parentheses ``(...)``,
      and ``Dr``/``Cr`` suffixes. Pure text labels are returned untouched.
    """
    stripped = raw.strip()
    if not stripped:
        return ""
    if not any(ch.isdigit() for ch in stripped) and stripped not in {"(O)", "(o)", "(l)", "(I)"}:
        return stripped
    # Only touch tokens composed strictly of numeric/currency/sign/OCR-confusion glyphs.
    if not _OCR_ALLOWED_CHARS_RE.match(stripped):
        return stripped
    # Reject words like "Rs" or "INR" with no digits.
    stripped_alpha = re.sub(r"\b(?:Rs\.?|INR|Dr\.?|Cr\.?)\b", "", stripped, flags=re.I)
    if re.search(r"[A-Za-z]{2,}", stripped_alpha):
        return stripped

    cleaned = _COMMA_SPACE_RE.sub(",", stripped)
    cleaned = _DECIMAL_SPACE_RE.sub(".", cleaned)
    # Apply repeatedly for adjacent confusions like "1OO" or "(ll,250)".
    for _ in range(3):
        updated = _DIGIT_O_RE.sub("0", cleaned)
        updated = _DIGIT_LI_RE.sub("1", updated)
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = cleaned.replace("(O)", "(0)").replace("(o)", "(0)")
    cleaned = cleaned.replace("(l)", "(1)").replace("(I)", "(1)")
    return cleaned


def _get_docling_converter() -> Any:
    """Return cached singleton IBM Docling converter (TableFormer ACCURATE + RapidOCR)."""
    global _DOCLING_CONVERTER
    if _DOCLING_CONVERTER is not None:
        return _DOCLING_CONVERTER

    from docling.datamodel.base_models import InputFormat  # type: ignore[import-untyped]
    from docling.datamodel.pipeline_options import (  # type: ignore[import-untyped]
        OcrMode,
        PdfPipelineOptions,
        RapidOcrOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import (  # type: ignore[import-untyped]
        DocumentConverter,
        PdfFormatOption,
    )

    pipeline_options = PdfPipelineOptions(
        do_ocr=True,
        do_table_structure=True,
        ocr_options=RapidOcrOptions(
            mode=OcrMode.FULL_PAGE,
            backend="onnxruntime",
        ),
        table_structure_options=TableStructureOptions(
            mode=TableFormerMode.ACCURATE,
            do_cell_matching=True,
        ),
    )
    _DOCLING_CONVERTER = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )
    return _DOCLING_CONVERTER


def _get_rapid_ocr() -> Any:
    """Return cached singleton RapidOCR engine."""
    global _RAPID_OCR_ENGINE
    if _RAPID_OCR_ENGINE is not None:
        return _RAPID_OCR_ENGINE
    from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

    _RAPID_OCR_ENGINE = RapidOCR()
    return _RAPID_OCR_ENGINE


def _table_to_grid(table: Any) -> list[list[str]]:
    """Extract a 2D string grid preserving TableFormer row/column structure."""
    data = getattr(table, "data", None)
    grid = getattr(data, "grid", None)
    if grid:
        rows: list[list[str]] = []
        for row_cells in grid:
            row_texts = [
                normalize_ocr_numeric_cell(str(getattr(cell, "text", "") or ""))
                for cell in row_cells
            ]
            rows.append(row_texts)
        return rows
    # Fallback to export_to_dataframe when raw grid is unavailable.
    export_df = getattr(table, "export_to_dataframe", None)
    if callable(export_df):
        df = export_df()
        header = [str(col) for col in df.columns]
        body = [
            [normalize_ocr_numeric_cell(str(val)) for val in row]
            for row in df.values.tolist()
        ]
        return [header, *body]
    return []


class _OcrPageAdapter:
    """Minimal page adapter exposing ``extract_words()`` and ``width`` in 72-DPI PDF points."""

    def __init__(self, words: list[dict[str, object]], width: Decimal) -> None:
        self._words = words
        self.width = width

    def extract_words(self) -> list[dict[str, object]]:
        return self._words


def _ocr_results_to_word_dicts(
    ocr_items: Sequence[Any],
    *,
    render_scale: Decimal,
) -> tuple[list[dict[str, object]], str]:
    """Convert RapidOCR ``(bbox, text, confidence)`` items into PDF-point word dicts."""
    words: list[dict[str, object]] = []
    text_parts: list[str] = []
    for item in ocr_items:
        if not item or len(item) < 2:
            continue
        bbox, raw_text = item[0], str(item[1] or "").strip()
        if not raw_text:
            continue
        cleaned_text = normalize_ocr_numeric_cell(raw_text)
        text_parts.append(cleaned_text)
        try:
            xs = [Decimal(str(pt[0])) for pt in bbox]
            ys = [Decimal(str(pt[1])) for pt in bbox]
        except (TypeError, IndexError, ValueError):
            continue
        x0 = min(xs) / render_scale
        x1 = max(xs) / render_scale
        top = min(ys) / render_scale
        # Split multi-token OCR boxes proportionally across horizontal width.
        tokens = cleaned_text.split()
        if len(tokens) == 1:
            words.append({"text": tokens[0], "x0": x0, "x1": x1, "top": top})
        else:
            total_chars = max(sum(len(t) for t in tokens) + (len(tokens) - 1), 1)
            span = x1 - x0
            cursor = Decimal("0")
            for tok in tokens:
                tok_len = Decimal(len(tok))
                w_x0 = x0 + (span * cursor / Decimal(total_chars))
                w_x1 = x0 + (span * (cursor + tok_len) / Decimal(total_chars))
                words.append({"text": tok, "x0": w_x0, "x1": w_x1, "top": top})
                cursor += tok_len + Decimal("1")
    return words, " ".join(text_parts)


def run_scanned_pdf_ocr(
    path: Path,
    *,
    parse_table_fn: Callable[..., tuple[list[LedgerRow], list[AuditException], str | None]],
    extract_word_coords_fn: Callable[..., tuple[list[LedgerRow], list[AuditException], str | None]],
) -> IngestResult:
    """Run Stage A (Docling TableFormer) and Stage B (pypdfium2 + RapidOCR fallback)."""
    file_name = path.name
    doc_scale = Scale.UNITS
    doc_currency = Currency.INR
    fallback_period = "FY2025-26"

    # ---- Stage A: IBM Docling TableFormer Accurate + RapidOCR ----
    try:
        converter = _get_docling_converter()
        conversion = converter.convert(str(path))
        document = conversion.document
        full_text = ""
        export_md = getattr(document, "export_to_markdown", None)
        if callable(export_md):
            full_text = str(export_md() or "")

        if full_text:
            detected_scale = detect_scale_from_text(full_text)
            if detected_scale is not Scale.UNITS:
                doc_scale = detected_scale
            doc_currency = detect_currency_from_text(full_text)
            fy_hit = _FY_BANNER_RE.search(full_text)
            if fy_hit is not None:
                fallback_period = canonicalize_period_label(fy_hit.group(1))

        stage_a_rows: list[LedgerRow] = []
        stage_a_exc: list[AuditException] = []
        stage_a_mode: str | None = None
        for table in getattr(document, "tables", ()) or ():
            grid = _table_to_grid(table)
            if not grid:
                continue
            prov = getattr(table, "prov", None)
            page_num = int(getattr(prov[0], "page_no", 1)) if prov else 1
            t_rows, t_exc, t_mode = parse_table_fn(
                grid,
                file_name=file_name,
                page_num=page_num,
                default_currency=doc_currency,
                default_scale=doc_scale,
                fallback_period=fallback_period,
            )
            if t_rows:
                if t_mode is not None and stage_a_mode is None:
                    stage_a_mode = t_mode
                stage_a_rows.extend(t_rows)
                stage_a_exc.extend(t_exc)

        if stage_a_rows:
            final_mode_a: DocumentMode = (
                "PUBLISHED_STATEMENT"
                if stage_a_mode == "PUBLISHED_STATEMENT"
                else "TRIAL_BALANCE"
            )
            warning = AuditException(
                code="OCR_EXTRACTED",
                severity=Severity.WARNING,
                message=OCR_WARNING_DOCLING,
                source_ref=SourceRef(file_name=file_name, page=1, row=1),
            )
            return IngestResult(
                rows=tuple(stage_a_rows),
                exceptions=(warning, *stage_a_exc),
                source_format="PDF (OCR)",
                document_mode=final_mode_a,
                detected_scale=doc_scale,
            )
    except Exception:
        # Stage A unavailable or failed on this scan -> proceed cleanly to Stage B.
        pass

    # ---- Stage B: pypdfium2 (~274–300 DPI) + RapidOCR -> Tier-3 Word Coordinates ----
    import numpy as np  # type: ignore[import-untyped]
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    ocr_engine = _get_rapid_ocr()
    pdf_doc = pdfium.PdfDocument(str(path))
    stage_b_rows: list[LedgerRow] = []
    stage_b_exc: list[AuditException] = []
    stage_b_mode: str | None = None
    try:
        for page_idx in range(len(pdf_doc)):
            page_num = page_idx + 1
            page = pdf_doc[page_idx]
            bitmap = page.render(scale=float(_OCR_RENDER_SCALE))
            try:
                pil_image = bitmap.to_pil()
            finally:
                bitmap.close()
            img_array = np.array(pil_image)
            ocr_result, _elapsed = ocr_engine(img_array)
            if not ocr_result:
                continue
            words, page_text = _ocr_results_to_word_dicts(
                ocr_result, render_scale=_OCR_RENDER_SCALE
            )
            if not words:
                continue
            page_scale = detect_scale_from_text(page_text)
            if page_scale is not Scale.UNITS:
                doc_scale = page_scale
            if page_num == 1:
                doc_currency = detect_currency_from_text(page_text)
                fy_hit = _FY_BANNER_RE.search(page_text)
                if fy_hit is not None:
                    fallback_period = canonicalize_period_label(fy_hit.group(1))
            pdf_width_pts = Decimal(str(pil_image.width)) / _OCR_RENDER_SCALE
            adapter = _OcrPageAdapter(words=words, width=pdf_width_pts)
            w_rows, w_exc, w_mode = extract_word_coords_fn(
                adapter,
                file_name=file_name,
                page_num=page_num,
                default_currency=doc_currency,
                default_scale=doc_scale,
                fallback_period=fallback_period,
            )
            if w_rows:
                if w_mode is not None and stage_b_mode is None:
                    stage_b_mode = w_mode
                stage_b_rows.extend(w_rows)
                stage_b_exc.extend(w_exc)
    finally:
        pdf_doc.close()

    if stage_b_rows:
        final_mode_b: DocumentMode = (
            "PUBLISHED_STATEMENT"
            if stage_b_mode == "PUBLISHED_STATEMENT"
            else "TRIAL_BALANCE"
        )
        warning_b = AuditException(
            code="OCR_EXTRACTED",
            severity=Severity.WARNING,
            message=OCR_WARNING_RAPIDOCR,
            source_ref=SourceRef(file_name=file_name, page=1, row=1),
        )
        return IngestResult(
            rows=tuple(stage_b_rows),
            exceptions=(warning_b, *stage_b_exc),
            source_format="PDF (OCR)",
            document_mode=final_mode_b,
            detected_scale=doc_scale,
        )

    raise ValueError(OCR_NO_TABLES_ERROR)


__all__ = [
    "OCR_NO_TABLES_ERROR",
    "OCR_WARNING_DOCLING",
    "OCR_WARNING_RAPIDOCR",
    "normalize_ocr_numeric_cell",
    "run_scanned_pdf_ocr",
]
