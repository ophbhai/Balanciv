"""Block ``B2`` digital PDF adapter (``TEXT_LAYER`` only; OCR delegated via ``OcrClient``)."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from typing import Any

from balanciv.errors import error_payload
from balanciv.extractors.models import (
    DeferredOcrPage,
    ExtractionResult,
    NoopOcrClient,
    OcrClient,
    TextLine,
    extract_scale_hint,
)
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.router.format_router import PageRoute

PARSER_NAME = "pdf_digital_adapter"
PARSER_VERSION = "1.0"


def _int_bbox(
    raw_bbox: tuple[float, float, float, float] | None,
) -> tuple[int, int, int, int] | None:
    if raw_bbox is None:
        return None
    return tuple(int(round(v)) for v in raw_bbox)  # type: ignore[return-value]


def _overlaps_any(
    line_bbox: tuple[float, float, float, float],
    table_bboxes: list[tuple[float, float, float, float]],
) -> bool:
    lx0, ltop, lx1, lbottom = line_bbox
    l_mid_y = (ltop + lbottom) / 2.0
    l_mid_x = (lx0 + lx1) / 2.0
    for tx0, ttop, tx1, tbottom in table_bboxes:
        if tx0 - 2 <= l_mid_x <= tx1 + 2 and ttop - 2 <= l_mid_y <= tbottom + 2:
            return True
    return False


def _extract_non_table_lines(
    page: Any,
    *,
    digest: str,
    page_num: int,
    filename: str,
    table_bboxes: list[tuple[float, float, float, float]],
) -> list[TextLine]:
    raw_lines = page.extract_text_lines(layout=False, strip=True) or []
    result: list[TextLine] = []
    for idx, line in enumerate(raw_lines, start=1):
        txt = str(line.get("text", "")).strip()
        if not txt:
            continue
        bbox_f = (
            float(line.get("x0", 0.0)),
            float(line.get("top", 0.0)),
            float(line.get("x1", 0.0)),
            float(line.get("bottom", 0.0)),
        )
        if _overlaps_any(bbox_f, table_bboxes):
            continue
        lid = f"ln_{sha256_text(f'{digest}:p{page_num}:{idx}:{txt}')[:16]}"
        result.append(
            TextLine(
                line_id=lid,
                text=txt,
                page=page_num,
                bbox=_int_bbox(bbox_f),
                source=filename,
            )
        )
    return result


def extract_pdf_digital(
    data: bytes,
    *,
    filename: str = "document.pdf",
    page_routes: tuple[PageRoute, ...] = (),
    ocr_client: OcrClient | None = None,
) -> ExtractionResult:
    """Extract digital PDF tables & non-table ``TextLine``s; delegate ``IMAGE`` pages via stub."""
    import pdfplumber

    digest = sha256_bytes(data)
    active_ocr: OcrClient = ocr_client if ocr_client is not None else NoopOcrClient()
    route_map = {pr.page: pr for pr in page_routes}

    tables: list[TableBlock] = []
    text_lines: list[TextLine] = []
    deferred_pages: list[DeferredOcrPage] = []
    warnings: list[dict[str, Any]] = []

    try:
        pdf_ctx = pdfplumber.open(BytesIO(data))
    except Exception as exc:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="PDF",
            tables=(),
            warnings=(
                error_payload(
                    "ERR-001",
                    message=f"Could not open PDF document: {type(exc).__name__}: {exc}",
                ),
            ),
        )

    with pdf_ctx as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            route_info = route_map.get(page_num)
            route_type = route_info.route if route_info is not None else "TEXT_LAYER"

            if route_type == "IMAGE":
                reason = route_info.reason if route_info is not None else "image_page"
                deferred_pages.append(
                    DeferredOcrPage(page=page_num, route="IMAGE", reason=reason)
                )
                ocr_tables = active_ocr.submit_page(
                    blob_sha256=digest,
                    page=page_num,
                    data=data,
                    reason=reason,
                )
                tables.extend(ocr_tables)
                continue

            try:
                found_tables = page.find_tables() or []
                table_bboxes: list[tuple[float, float, float, float]] = []
                page_lines: list[TextLine] = []

                for tbl_idx, tbl in enumerate(found_tables):
                    bbox_f = tuple(float(v) for v in tbl.bbox)
                    if len(bbox_f) == 4:
                        table_bboxes.append((bbox_f[0], bbox_f[1], bbox_f[2], bbox_f[3]))
                    raw_rows = tbl.extract() or []
                    cleaned_rows: list[list[str]] = [
                        ["" if c is None else str(c).strip() for c in row]
                        for row in raw_rows
                        if row and any(c is not None and str(c).strip() for c in row)
                    ]
                    if not cleaned_rows:
                        continue
                    max_cols = max(len(r) for r in cleaned_rows)
                    cells: list[Cell] = []
                    sheet_label = f"page_{page_num}"
                    for r_idx, row in enumerate(cleaned_rows, start=1):
                        for c_idx in range(1, max_cols + 1):
                            raw_val = row[c_idx - 1] if c_idx - 1 < len(row) else ""
                            if raw_val == "":
                                continue
                            cells.append(
                                Cell(
                                    cell_id=cell_id(
                                        digest, f"{sheet_label}:t{tbl_idx}", r_idx, c_idx
                                    ),
                                    evidence_id=evidence_id(
                                        digest,
                                        f"{sheet_label}:t{tbl_idx}:R{r_idx}C{c_idx}",
                                        raw_val,
                                    ),
                                    row=r_idx,
                                    col=c_idx,
                                    raw_text=raw_val,
                                    bbox=_int_bbox(
                                        (bbox_f[0], bbox_f[1], bbox_f[2], bbox_f[3])
                                    ),
                                )
                            )
                    if not cells:
                        continue
                    headers = tuple(
                        cleaned_rows[0][i] if i < len(cleaned_rows[0]) else ""
                        for i in range(max_cols)
                    )
                    tables.append(
                        TableBlock(
                            table_id=f"tbl_{sha256_text(f'{digest}:p{page_num}:t{tbl_idx}')[:16]}",
                            blob_sha256=digest,
                            sheet_or_page=sheet_label,
                            headers=headers,
                            cells=tuple(cells),
                            confidence=(
                                Decimal("0.95")
                                if route_type == "TEXT_LAYER"
                                else Decimal("0.80")
                            ),
                            parser_name=PARSER_NAME,
                            parser_version=PARSER_VERSION,
                            page=page_num,
                            bbox=_int_bbox((bbox_f[0], bbox_f[1], bbox_f[2], bbox_f[3])),
                            source=filename,
                        )
                    )

                page_lines = _extract_non_table_lines(
                    page,
                    digest=digest,
                    page_num=page_num,
                    filename=filename,
                    table_bboxes=table_bboxes,
                )
                text_lines.extend(page_lines)

                # Attach nearest preceding scale hint from page text lines onto tables of this page.
                page_scale_hint: str | None = None
                for ln in page_lines:
                    hint = extract_scale_hint(ln.text)
                    if hint is not None:
                        page_scale_hint = hint
                        break
                if page_scale_hint is not None:
                    updated: list[TableBlock] = []
                    for blk in tables:
                        if blk.page == page_num and blk.scale_hint is None:
                            updated.append(
                                TableBlock(
                                    table_id=blk.table_id,
                                    blob_sha256=blk.blob_sha256,
                                    sheet_or_page=blk.sheet_or_page,
                                    headers=blk.headers,
                                    cells=blk.cells,
                                    scale=blk.scale,
                                    confidence=blk.confidence,
                                    parser_name=blk.parser_name,
                                    parser_version=blk.parser_version,
                                    sheet=blk.sheet,
                                    page=blk.page,
                                    title=blk.title,
                                    scale_hint=page_scale_hint,
                                    bbox=blk.bbox,
                                    source=blk.source,
                                    hidden_rows=blk.hidden_rows,
                                    hidden_cols=blk.hidden_cols,
                                    header_row_count=blk.header_row_count,
                                    metadata=blk.metadata,
                                )
                            )
                        else:
                            updated.append(blk)
                    tables = updated

                # For MIXED pages, also notify the OCR stub about image region without running OCR.
                if route_type == "MIXED":
                    reason = route_info.reason if route_info is not None else "mixed_page_images"
                    deferred_pages.append(
                        DeferredOcrPage(page=page_num, route="MIXED", reason=reason)
                    )
                    active_ocr.submit_page(
                        blob_sha256=digest,
                        page=page_num,
                        data=data,
                        reason=reason,
                    )
            except Exception as page_exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=(
                            f"PDF page {page_num} failed during digital extraction: "
                            f"{type(page_exc).__name__}: {page_exc}"
                        ),
                        extra={"page": page_num},
                    )
                )

    return ExtractionResult(
        blob_sha256=digest,
        source_format="PDF",
        tables=tuple(tables),
        text_lines=tuple(text_lines),
        warnings=tuple(warnings),
        deferred_pages=tuple(deferred_pages),
    )
