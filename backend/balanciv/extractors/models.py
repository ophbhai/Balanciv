"""Shared Block ``B2`` extraction result types and ``OcrClient`` protocol stub."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from balanciv.kernel.schemas import TableBlock
from balanciv.router.sheet_classifier import SheetClassification

_SCALE_HINT_RE = re.compile(
    r"\b(?:(?:rs\.?|inr|₹|amounts?|figures?)\s*)?(?:in\s+)?"
    r"(crores?|crs?\.?|lakhs?|lacs?|millions?|mn|thousands?|'000s?)\b",
    re.IGNORECASE,
)


def extract_scale_hint(text: str) -> str | None:
    """Extract raw scale wording hint without applying any numeric multiplier."""
    match = _SCALE_HINT_RE.search(text)
    if match is None:
        return None
    return match.group(0).strip()


@dataclass(frozen=True, slots=True)
class TextLine:
    """One non-table text line (title, unit banner, footnote) with provenance bbox."""

    line_id: str
    text: str
    page: int | None = None
    sheet: str | None = None
    bbox: tuple[int, int, int, int] | None = None
    source: str = ""


@dataclass(frozen=True, slots=True)
class DeferredOcrPage:
    """Marker recording a PDF page delegated out of ``B2`` for P5-P7 OCR."""

    page: int
    route: str
    reason: str


@runtime_checkable
class OcrClient(Protocol):
    """Boundary stub ensuring Block ``B2`` never loads or runs OCR models directly."""

    def submit_page(
        self,
        *,
        blob_sha256: str,
        page: int,
        data: bytes,
        reason: str,
    ) -> list[TableBlock]: ...


class NoopOcrClient:
    """Default ``OcrClient`` stub recording deferred pages without executing OCR."""

    def __init__(self) -> None:
        self.submitted_pages: list[tuple[str, int, str]] = []

    def submit_page(
        self,
        *,
        blob_sha256: str,
        page: int,
        data: bytes,
        reason: str,
    ) -> list[TableBlock]:
        _ = data
        self.submitted_pages.append((blob_sha256, page, reason))
        return []


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """Unified output emitted by Block ``B2`` adapters and the orchestrator."""

    blob_sha256: str
    source_format: str
    tables: tuple[TableBlock, ...]
    text_lines: tuple[TextLine, ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()
    deferred_pages: tuple[DeferredOcrPage, ...] = ()
    sheet_classifications: tuple[SheetClassification, ...] = ()
    metadata: tuple[tuple[str, str], ...] = ()
