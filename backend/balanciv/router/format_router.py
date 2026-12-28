"""Block ``B1`` format router: magic-byte sniffing, per-page PDF routing & ParserPlan."""

from __future__ import annotations

import csv
import re
import zipfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from balanciv.errors import error_payload
from balanciv.kernel.ids import sha256_bytes
from balanciv.router.sheet_classifier import SheetClassification

SourceFormat = Literal[
    "CSV",
    "TSV",
    "FIXED_WIDTH",
    "XLSX",
    "XLSM",
    "XLSB",
    "XLS",
    "ODS",
    "TALLY_XML",
    "XBRL",
    "IXBRL",
    "PDF",
    "ZIP",
    "UNKNOWN",
]

PdfPageRouteType = Literal["TEXT_LAYER", "IMAGE", "MIXED"]

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt\b")
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".emf"})
_FIXED_WIDTH_SPLIT_RE = re.compile(r"\s{2,}")
_TEXT_MIN_VISIBLE_CHARS = 25
_IMAGE_AREA_MIXED_THRESHOLD = Decimal("0.15")
_MAX_SNIFF_BYTES = 131_072
_MAX_ZIP_ENTRIES_PROBE = 2000


class PageRoute(BaseModel):
    """Per-page PDF routing decision (never classifies hybrid PDFs as a single block)."""

    model_config = ConfigDict(frozen=True)

    page: int
    route: PdfPageRouteType
    text_chars: int
    font_count: int
    has_images: bool
    invisible_text_ratio: Decimal = Decimal("0")
    reason: str = ""


class ParserPlan(BaseModel):
    """Routing blueprint emitted by Block ``B1`` before any extraction occurs."""

    model_config = ConfigDict(frozen=True)

    source_format: SourceFormat
    filename: str
    blob_sha256: str
    encoding_hint: str | None = None
    ordered_fallbacks: tuple[str, ...]
    page_routes: tuple[PageRoute, ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()
    rescue_required: bool = False
    password_protected: bool = False
    has_embedded_images: bool = False
    sheet_classifications: tuple[SheetClassification, ...] = ()


def detect_text_encoding(data: bytes) -> str | None:
    """Detect probable text encoding from BOM and null-byte patterns."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    sample = data[:4096]
    if b"\x00" in sample:
        even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        half = max(len(sample) // 2, 1)
        if odd_nulls / half > 0.35 and even_nulls / half < 0.05:
            return "utf-16-le"
        if even_nulls / half > 0.35 and odd_nulls / half < 0.05:
            return "utf-16-be"
        return None
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "cp1252"


def _is_mostly_printable_text(text: str) -> bool:
    if not text:
        return False
    sample = text[:8192]
    control_count = sum(
        1 for ch in sample if ord(ch) < 32 and ch not in ("\n", "\r", "\t")
    )
    return (control_count / len(sample)) < 0.05


def _sniff_xml_format(text: str) -> SourceFormat | None:
    head = text[:65536].lstrip()
    if not head.startswith("<") and "<ENVELOPE" not in head.upper() and "<xbrl" not in head.lower():
        return None
    low = head.casefold()
    # Inline XBRL check first (XHTML containing ix: tags).
    if "ix:header" in low or "ix:nonfraction" in low or "ix:references" in low:
        return "IXBRL"
    if (
        "<xbrl" in low
        or "<xbrli:xbrl" in low
        or "http://www.xbrl.org/" in low
        or "https://www.xbrl.org/" in low
        or "ind-as" in low
        or "in-ca-gaap" in low
    ):
        return "XBRL"
    if (
        "<envelope" in low
        or "<tallymessage" in low
        or "<tallyrequest" in low
        or "<exportdata" in low
        or ("<ledger" in low and ("<parent" in low or "closingbalance" in low))
        or ("<group" in low and "<parent" in low)
    ):
        return "TALLY_XML"
    return None


def _sniff_delimited_format(text: str) -> SourceFormat | None:
    lines = [line for line in text.splitlines()[:25] if line.strip()]
    if len(lines) < 2:
        return None

    best_delim: str | None = None
    best_score = 0
    for delim in ("\t", ",", ";", "|"):
        try:
            rows = list(csv.reader(lines[:15], delimiter=delim))
        except csv.Error:
            continue
        widths = [len(row) for row in rows if any(c.strip() for c in row)]
        if len(widths) < 2:
            continue
        multi = [w for w in widths if w >= 2]
        if len(multi) < max(2, len(widths) // 2):
            continue
        modal_width = max(set(multi), key=multi.count)
        consistent = sum(1 for w in multi if w == modal_width)
        score = consistent * modal_width
        if score > best_score:
            best_score = score
            best_delim = delim

    if best_delim == "\t":
        return "TSV"
    if best_delim is not None:
        return "CSV"

    # Fixed-width fallback: >= 3 non-empty lines splitting into >= 2 columns on 2+ spaces.
    fw_widths = [
        len(_FIXED_WIDTH_SPLIT_RE.split(line.strip()))
        for line in lines[:20]
        if len(line.strip()) >= 8
    ]
    fw_multi = [w for w in fw_widths if w >= 2]
    if len(fw_multi) >= 3:
        return "FIXED_WIDTH"
    return None


def _probe_pdf_pages_pdfplumber(data: bytes) -> tuple[list[PageRoute], list[dict[str, Any]]]:
    import pdfplumber

    routes: list[PageRoute] = []
    warnings: list[dict[str, Any]] = []
    with pdfplumber.open(BytesIO(data)) as pdf:
        for idx, page in enumerate(pdf.pages, start=1):
            try:
                chars = page.chars or []
                total_chars = 0
                invisible_chars = 0
                fonts: set[str] = set()
                for ch in chars:
                    txt = str(ch.get("text", ""))
                    if not txt.strip():
                        continue
                    total_chars += 1
                    font_name = ch.get("fontname")
                    if font_name:
                        fonts.add(str(font_name))
                    # PDF rendering mode 3 == invisible OCR overlay text.
                    render_mode = ch.get("rendering_mode")
                    color = ch.get("non_stroking_color")
                    is_white = color in ((1,), (1, 1, 1), (1.0,), (1.0, 1.0, 1.0))
                    if render_mode == 3 or is_white:
                        invisible_chars += 1

                visible_chars = max(0, total_chars - invisible_chars)
                invisible_ratio = (
                    (Decimal(invisible_chars) / Decimal(total_chars)).quantize(Decimal("0.01"))
                    if total_chars > 0
                    else Decimal("0")
                )

                images = page.images or []
                has_images = bool(images)
                page_area = Decimal(str(max(float(page.width or 1) * float(page.height or 1), 1.0)))
                img_area = Decimal("0")
                for img in images:
                    w = max(0.0, float(img.get("x1", 0.0)) - float(img.get("x0", 0.0)))
                    h = max(0.0, float(img.get("bottom", 0.0)) - float(img.get("top", 0.0)))
                    img_area += Decimal(str(w * h))
                image_coverage = img_area / page_area

                if visible_chars < _TEXT_MIN_VISIBLE_CHARS or (
                    total_chars > 0 and invisible_ratio >= Decimal("0.80")
                ):
                    route: PdfPageRouteType = "IMAGE"
                    reason = (
                        "invisible_text_overlay"
                        if invisible_ratio >= Decimal("0.80")
                        else "low_text_density"
                    )
                elif has_images and image_coverage >= _IMAGE_AREA_MIXED_THRESHOLD:
                    route = "MIXED"
                    reason = "text_and_large_raster_image"
                else:
                    route = "TEXT_LAYER"
                    reason = "sufficient_visible_text_layer"

                routes.append(
                    PageRoute(
                        page=idx,
                        route=route,
                        text_chars=visible_chars,
                        font_count=len(fonts),
                        has_images=has_images,
                        invisible_text_ratio=invisible_ratio,
                        reason=reason,
                    )
                )
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=f"Could not inspect PDF page {idx}: {type(exc).__name__}: {exc}",
                        extra={"page": idx},
                    )
                )
                routes.append(
                    PageRoute(
                        page=idx,
                        route="IMAGE",
                        text_chars=0,
                        font_count=0,
                        has_images=True,
                        reason="page_probe_failed",
                    )
                )
    return routes, warnings


def _probe_pdf_pages_pypdfium(data: bytes) -> list[PageRoute]:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    routes: list[PageRoute] = []
    doc = pdfium.PdfDocument(data)
    try:
        for idx in range(len(doc)):
            page = doc[idx]
            try:
                textpage = page.get_textpage()
                try:
                    raw = textpage.get_text_range() or ""
                finally:
                    textpage.close()
                visible_chars = sum(1 for ch in raw if not ch.isspace())
                has_images = visible_chars < _TEXT_MIN_VISIBLE_CHARS
                route: PdfPageRouteType = (
                    "TEXT_LAYER" if visible_chars >= _TEXT_MIN_VISIBLE_CHARS else "IMAGE"
                )
                routes.append(
                    PageRoute(
                        page=idx + 1,
                        route=route,
                        text_chars=visible_chars,
                        font_count=1 if visible_chars > 0 else 0,
                        has_images=has_images,
                        reason="pypdfium_fallback_probe",
                    )
                )
            finally:
                page.close()
    finally:
        doc.close()
    return routes


def route_document(filename: str, data: bytes) -> ParserPlan:
    """Inspect immutable bytes and build a ``ParserPlan`` without extracting any tables."""
    digest = sha256_bytes(data)
    if not data:
        return ParserPlan(
            source_format="UNKNOWN",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("grid_rescue",),
            warnings=(error_payload("ERR-001", message="File is empty (0 bytes)."),),
            rescue_required=True,
        )

    ext = Path(filename).suffix.casefold()

    # 1. PDF magic bytes (ignores misleading extension).
    if data.lstrip().startswith(b"%PDF-"):
        if _PDF_ENCRYPT_RE.search(data):
            return ParserPlan(
                source_format="PDF",
                filename=filename,
                blob_sha256=digest,
                ordered_fallbacks=(),
                warnings=(
                    error_payload(
                        "ERR-003",
                        message="Password-protected or encrypted PDF detected.",
                    ),
                ),
                rescue_required=True,
                password_protected=True,
            )
        warnings: list[dict[str, Any]] = []
        routes: list[PageRoute] = []
        try:
            routes, warnings = _probe_pdf_pages_pdfplumber(data)
        except Exception as exc:
            exc_name = type(exc).__name__.casefold()
            if "password" in exc_name or "encrypt" in str(exc).casefold():
                return ParserPlan(
                    source_format="PDF",
                    filename=filename,
                    blob_sha256=digest,
                    ordered_fallbacks=(),
                    warnings=(
                        error_payload(
                            "ERR-003",
                            message="Password-protected PDF cannot be routed without decryption.",
                        ),
                    ),
                    rescue_required=True,
                    password_protected=True,
                )
            try:
                routes = _probe_pdf_pages_pypdfium(data)
            except Exception as fallback_exc:
                return ParserPlan(
                    source_format="UNKNOWN",
                    filename=filename,
                    blob_sha256=digest,
                    ordered_fallbacks=("grid_rescue",),
                    warnings=(
                        error_payload(
                            "ERR-001",
                            message=(
                                f"PDF structure probe failed: {type(exc).__name__}; "
                                f"fallback failed: {type(fallback_exc).__name__}."
                            ),
                        ),
                    ),
                    rescue_required=True,
                )
        has_images = any(r.has_images for r in routes)
        return ParserPlan(
            source_format="PDF",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("pdf_digital",),
            page_routes=tuple(routes),
            warnings=tuple(warnings),
            rescue_required=not routes,
            has_embedded_images=has_images,
        )

    # 2. OLE Compound File (.xls or password-protected .xlsx/.xls).
    if data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data or b"EncryptionInfo" in data:
            return ParserPlan(
                source_format="XLSX" if ext in {".xlsx", ".xlsm"} else "XLS",
                filename=filename,
                blob_sha256=digest,
                ordered_fallbacks=(),
                warnings=(
                    error_payload(
                        "ERR-003",
                        message="Password-protected Excel workbook detected.",
                    ),
                ),
                rescue_required=True,
                password_protected=True,
            )
        return ParserPlan(
            source_format="XLS",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("calamine", "xlrd"),
        )

    # 3. ZIP / OOXML / ODS archive (ignores renamed extensions like CSV-as-.xlsx).
    if data.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(BytesIO(data), mode="r") as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_ZIP_ENTRIES_PROBE:
                    return ParserPlan(
                        source_format="ZIP",
                        filename=filename,
                        blob_sha256=digest,
                        ordered_fallbacks=("grid_rescue",),
                        warnings=(
                            error_payload(
                                "ERR-004",
                                message="Archive exceeds safe entry limit during routing.",
                            ),
                        ),
                        rescue_required=True,
                    )
                if any(info.flag_bits & 0x1 for info in infos):
                    return ParserPlan(
                        source_format="ZIP",
                        filename=filename,
                        blob_sha256=digest,
                        ordered_fallbacks=(),
                        warnings=(
                            error_payload(
                                "ERR-003",
                                message="Encrypted ZIP archive detected.",
                            ),
                        ),
                        rescue_required=True,
                        password_protected=True,
                    )
                names = {info.filename.replace("\\", "/").casefold() for info in infos}
                has_media_images = any(
                    name.startswith("xl/media/")
                    and Path(name).suffix.casefold() in _IMAGE_EXTS
                    for name in names
                )
                zip_warnings: list[dict[str, Any]] = []
                if has_media_images:
                    zip_warnings.append(
                        error_payload(
                            "ERR-002",
                            message=(
                                "Workbook contains embedded images under xl/media/; "
                                "image content is flagged for optional OCR review."
                            ),
                        )
                    )
                if "mimetype" in names:
                    try:
                        mime = zf.read("mimetype").decode("ascii", errors="ignore").strip()
                    except (KeyError, OSError):
                        mime = ""
                    if "opendocument.spreadsheet" in mime:
                        return ParserPlan(
                            source_format="ODS",
                            filename=filename,
                            blob_sha256=digest,
                            ordered_fallbacks=("calamine",),
                            warnings=tuple(zip_warnings),
                            has_embedded_images=has_media_images,
                        )
                if "xl/workbook.bin" in names:
                    return ParserPlan(
                        source_format="XLSB",
                        filename=filename,
                        blob_sha256=digest,
                        ordered_fallbacks=("calamine",),
                        warnings=tuple(zip_warnings),
                        has_embedded_images=has_media_images,
                    )
                if "xl/workbook.xml" in names:
                    is_macro = "xl/vbaproject.bin" in names
                    return ParserPlan(
                        source_format="XLSM" if is_macro else "XLSX",
                        filename=filename,
                        blob_sha256=digest,
                        ordered_fallbacks=("openpyxl", "calamine"),
                        warnings=tuple(zip_warnings),
                        has_embedded_images=has_media_images,
                    )
                return ParserPlan(
                    source_format="ZIP",
                    filename=filename,
                    blob_sha256=digest,
                    ordered_fallbacks=("zip_orchestrator",),
                    warnings=tuple(zip_warnings),
                )
        except zipfile.BadZipFile:
            return ParserPlan(
                source_format="UNKNOWN",
                filename=filename,
                blob_sha256=digest,
                ordered_fallbacks=("grid_rescue",),
                warnings=(error_payload("ERR-001", message="Corrupt ZIP/OOXML container."),),
                rescue_required=True,
            )

    # 4. Text / XML / XBRL / Tally / CSV / TSV / Fixed-width probe.
    encoding = detect_text_encoding(data[:_MAX_SNIFF_BYTES])
    if encoding is None:
        return ParserPlan(
            source_format="UNKNOWN",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("grid_rescue",),
            warnings=(
                error_payload(
                    "ERR-001",
                    message="Unrecognized binary content; routed to Grid Rescue.",
                ),
            ),
            rescue_required=True,
        )

    try:
        sample_text = data[:_MAX_SNIFF_BYTES].decode(encoding, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return ParserPlan(
            source_format="UNKNOWN",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("grid_rescue",),
            warnings=(
                error_payload("ERR-001", message="Could not decode file text safely."),
            ),
            rescue_required=True,
        )

    if not _is_mostly_printable_text(sample_text):
        return ParserPlan(
            source_format="UNKNOWN",
            filename=filename,
            blob_sha256=digest,
            ordered_fallbacks=("grid_rescue",),
            warnings=(
                error_payload(
                    "ERR-001",
                    message="Binary or corrupted stream detected; routed to Grid Rescue.",
                ),
            ),
            rescue_required=True,
        )

    xml_fmt = _sniff_xml_format(sample_text)
    if xml_fmt is not None:
        fallbacks = ("xbrl",) if xml_fmt in {"XBRL", "IXBRL"} else ("tally_xml",)
        return ParserPlan(
            source_format=xml_fmt,
            filename=filename,
            blob_sha256=digest,
            encoding_hint=encoding,
            ordered_fallbacks=fallbacks,
        )

    delim_fmt = _sniff_delimited_format(sample_text)
    if delim_fmt is not None:
        warnings_list: list[dict[str, Any]] = []
        if ext in {".xlsx", ".xlsm", ".xls", ".pdf", ".xml", ".xbrl"}:
            warnings_list.append(
                error_payload(
                    "ERR-002",
                    message=(
                        f"File extension {ext!r} does not match detected content format "
                        f"{delim_fmt}; routed by content inspection."
                    ),
                )
            )
        return ParserPlan(
            source_format=delim_fmt,
            filename=filename,
            blob_sha256=digest,
            encoding_hint=encoding,
            ordered_fallbacks=("csv",),
            warnings=tuple(warnings_list),
        )

    return ParserPlan(
        source_format="UNKNOWN",
        filename=filename,
        blob_sha256=digest,
        encoding_hint=encoding,
        ordered_fallbacks=("grid_rescue",),
        warnings=(
            error_payload(
                "ERR-001",
                message="Could not determine a structured financial format; routed to Grid Rescue.",
            ),
        ),
        rescue_required=True,
    )
