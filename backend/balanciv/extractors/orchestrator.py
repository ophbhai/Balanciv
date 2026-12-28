"""Block ``B2`` extraction orchestrator coordinating ``B1`` plans, adapters & safe ZIPs."""

from __future__ import annotations

import zipfile
from io import BytesIO
from typing import Any

from balanciv.errors import error_payload
from balanciv.extractors.csv_adapter import extract_csv
from balanciv.extractors.excel_adapter import extract_excel
from balanciv.extractors.models import (
    DeferredOcrPage,
    ExtractionResult,
    NoopOcrClient,
    OcrClient,
    TextLine,
)
from balanciv.extractors.pdf_digital_adapter import extract_pdf_digital
from balanciv.extractors.tally_xml_adapter import extract_tally_xml
from balanciv.extractors.xbrl_adapter import extract_xbrl
from balanciv.governor import ResourceGovernor
from balanciv.kernel.ids import sha256_bytes
from balanciv.kernel.schemas import TableBlock
from balanciv.router import ParserPlan, SheetClassification, route_document
from balanciv.trust.scanner import (
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    DEFAULT_MAX_ZIP_RATIO,
    _is_unsafe_zip_member,
)

_HEAVY_BYTES_THRESHOLD = 5 * 1024 * 1024
_MAX_ZIP_DEPTH = 2


def extract_document(
    filename: str,
    data: bytes,
    *,
    plan: ParserPlan | None = None,
    governor: ResourceGovernor | None = None,
    ocr_client: OcrClient | None = None,
    _depth: int = 0,
) -> ExtractionResult:
    """Route and extract immutable bytes using per-unit fault isolation and ``RG`` gating."""
    digest = sha256_bytes(data)
    active_plan = plan if plan is not None else route_document(filename, data)
    active_ocr: OcrClient = ocr_client if ocr_client is not None else NoopOcrClient()
    warnings: list[dict[str, Any]] = list(active_plan.warnings)

    if active_plan.password_protected:
        return ExtractionResult(
            blob_sha256=digest,
            source_format=active_plan.source_format,
            tables=(),
            warnings=tuple(warnings),
        )

    is_heavy = len(data) >= _HEAVY_BYTES_THRESHOLD or (
        active_plan.source_format == "PDF" and len(active_plan.page_routes) >= 10
    )
    job_slot_id = f"b2-{digest[:12]}"
    reserved_slot = False
    if governor is not None and is_heavy:
        decision = governor.acquire_heavy_slot(job_slot_id)
        if not decision.allowed:
            warnings.append(
                error_payload(
                    "ERR-014",
                    message=f"Extraction deferred by Resource Governor: {decision.reason}",
                    extra={"governor_state": decision.state},
                )
            )
            return ExtractionResult(
                blob_sha256=digest,
                source_format=active_plan.source_format,
                tables=(),
                warnings=tuple(warnings),
            )
        reserved_slot = True

    try:
        fmt = active_plan.source_format
        if fmt in {"CSV", "TSV", "FIXED_WIDTH"}:
            res = extract_csv(
                data,
                filename=filename,
                source_format=fmt,
                encoding_hint=active_plan.encoding_hint,
            )
        elif fmt in {"XLSX", "XLSM", "XLSB", "XLS", "ODS"}:
            res = extract_excel(data, filename=filename, source_format=fmt)
        elif fmt == "TALLY_XML":
            res = extract_tally_xml(data, filename=filename)
        elif fmt in {"XBRL", "IXBRL"}:
            res = extract_xbrl(data, filename=filename, is_ixbrl=(fmt == "IXBRL"))
        elif fmt == "PDF":
            res = extract_pdf_digital(
                data,
                filename=filename,
                page_routes=active_plan.page_routes,
                ocr_client=active_ocr,
            )
        elif fmt == "ZIP":
            res = _extract_zip_archive(
                filename,
                data,
                digest=digest,
                governor=governor,
                ocr_client=active_ocr,
                depth=_depth,
            )
        else:
            # UNKNOWN format: route cleanly to Grid Rescue without raising.
            return ExtractionResult(
                blob_sha256=digest,
                source_format="UNKNOWN",
                tables=(),
                warnings=tuple(warnings),
                metadata=(("rescue_required", "true"),),
            )

        merged_warnings = tuple([*warnings, *res.warnings])
        return ExtractionResult(
            blob_sha256=digest,
            source_format=res.source_format,
            tables=res.tables,
            text_lines=res.text_lines,
            warnings=merged_warnings,
            deferred_pages=res.deferred_pages,
            sheet_classifications=res.sheet_classifications,
            metadata=res.metadata,
        )
    finally:
        if reserved_slot and governor is not None:
            governor.release_heavy_slot(job_slot_id)


def _extract_zip_archive(
    filename: str,
    data: bytes,
    *,
    digest: str,
    governor: ResourceGovernor | None,
    ocr_client: OcrClient,
    depth: int,
) -> ExtractionResult:
    """Safely extract nested ZIP archives bounded by ``B0`` scanner limits."""
    if depth >= _MAX_ZIP_DEPTH:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="ZIP",
            tables=(),
            warnings=(
                error_payload(
                    "ERR-004",
                    message=f"Nested ZIP depth exceeded limit ({_MAX_ZIP_DEPTH}).",
                ),
            ),
        )

    tables: list[TableBlock] = []
    text_lines: list[TextLine] = []
    warnings: list[dict[str, Any]] = []
    deferred: list[DeferredOcrPage] = []
    classifications: list[SheetClassification] = []

    try:
        with zipfile.ZipFile(BytesIO(data), mode="r") as zf:
            infos = zf.infolist()
            if len(infos) > DEFAULT_MAX_ZIP_ENTRIES:
                return ExtractionResult(
                    blob_sha256=digest,
                    source_format="ZIP",
                    tables=(),
                    warnings=(
                        error_payload(
                            "ERR-004",
                            message=(
                                f"SEC-002: Archive contains {len(infos)} entries "
                                f"(limit {DEFAULT_MAX_ZIP_ENTRIES})."
                            ),
                        ),
                    ),
                )
            total_uncompressed = 0
            for info in infos:
                if _is_unsafe_zip_member(info.filename):
                    return ExtractionResult(
                        blob_sha256=digest,
                        source_format="ZIP",
                        tables=(),
                        warnings=(
                            error_payload(
                                "ERR-004",
                                message=(
                                    "SEC-002: Unsafe path traversal entry detected: "
                                    f"{info.filename!r}."
                                ),
                            ),
                        ),
                    )
                if info.flag_bits & 0x1:
                    return ExtractionResult(
                        blob_sha256=digest,
                        source_format="ZIP",
                        tables=(),
                        warnings=(
                            error_payload(
                                "ERR-003",
                                message="SEC-003: Encrypted ZIP/archive entry detected.",
                            ),
                        ),
                    )
                total_uncompressed += info.file_size
            if total_uncompressed > DEFAULT_MAX_UNCOMPRESSED_BYTES:
                return ExtractionResult(
                    blob_sha256=digest,
                    source_format="ZIP",
                    tables=(),
                    warnings=(
                        error_payload(
                            "ERR-004",
                            message=(
                                f"SEC-002: Uncompressed archive size {total_uncompressed} bytes "
                                f"exceeds limit {DEFAULT_MAX_UNCOMPRESSED_BYTES} bytes."
                            ),
                        ),
                    ),
                )
            ratio = total_uncompressed / max(len(data), 1)
            if ratio > DEFAULT_MAX_ZIP_RATIO:
                return ExtractionResult(
                    blob_sha256=digest,
                    source_format="ZIP",
                    tables=(),
                    warnings=(
                        error_payload(
                            "ERR-004",
                            message=(
                                f"SEC-002: Suspicious compression ratio ({ratio:.1f}x > "
                                f"{DEFAULT_MAX_ZIP_RATIO}x); potential zip bomb."
                            ),
                        ),
                    ),
                )

            members = sorted(
                (info for info in infos if not info.is_dir()),
                key=lambda info: info.filename,
            )
            for info in members:
                try:
                    member_bytes = zf.read(info.filename)
                    sub = extract_document(
                        info.filename,
                        member_bytes,
                        governor=governor,
                        ocr_client=ocr_client,
                        _depth=depth + 1,
                    )
                    tables.extend(sub.tables)
                    text_lines.extend(sub.text_lines)
                    warnings.extend(sub.warnings)
                    deferred.extend(sub.deferred_pages)
                    classifications.extend(sub.sheet_classifications)
                except Exception as exc:
                    warnings.append(
                        error_payload(
                            "ERR-002",
                            message=(
                                f"ZIP entry {info.filename!r} failed: "
                                f"{type(exc).__name__}: {exc}"
                            ),
                            extra={"member": info.filename},
                        )
                    )
    except zipfile.BadZipFile as exc:
        warnings.append(error_payload("ERR-001", message=f"Invalid ZIP archive: {exc}"))

    return ExtractionResult(
        blob_sha256=digest,
        source_format="ZIP",
        tables=tuple(tables),
        text_lines=tuple(text_lines),
        warnings=tuple(warnings),
        deferred_pages=tuple(deferred),
        sheet_classifications=tuple(classifications),
    )
