"""Single-dispatch module for universal financial document ingestion.

Supports ``.csv``, ``.tsv``, ``.xlsx``, ``.xls``, ``.xml`` (TallyPrime or XBRL),
``.xbrl``, ``.xhtml`` (iXBRL), and digital ``.pdf`` documents.

- ``ingest_document(path)`` returns :class:`IngestResult` with detected
  ``source_format``, ``document_mode`` (``TRIAL_BALANCE`` | ``PUBLISHED_STATEMENT``),
  and ``detected_scale``.
- ``ingest_file(path)`` remains 100% backward-compatible, returning
  ``(list[LedgerRow], list[AuditException])``.
"""

from __future__ import annotations

from pathlib import Path

from balanciv.engine.ingest.common import (
    SUPPORTED_EXTENSIONS,
    UNSUPPORTED_EXT_MSG,
    DocumentMode,
    IngestResult,
    SourceFormat,
)
from balanciv.engine.ingest.csv_ingest import ingest_csv_document
from balanciv.engine.ingest.merge import (
    MergedIngestResult,
    MergedSourceFile,
    MergeValidationError,
    aggregate_same_period_balances,
    ingest_merged_files,
)
from balanciv.engine.ingest.pdf_ingest import SCANNED_PDF_ERROR, ingest_pdf
from balanciv.engine.ingest.tally_xml import ingest_tally_xml
from balanciv.engine.ingest.xbrl_ingest import ingest_xbrl, is_xbrl_document
from balanciv.engine.ingest.xlsx_ingest import ingest_spreadsheet_document
from balanciv.engine.model import Scale

__all__ = [
    "DocumentMode",
    "IngestResult",
    "MergedIngestResult",
    "MergedSourceFile",
    "MergeValidationError",
    "SCANNED_PDF_ERROR",
    "SUPPORTED_EXTENSIONS",
    "SourceFormat",
    "UNSUPPORTED_EXT_MSG",
    "aggregate_same_period_balances",
    "ingest_document",
    "ingest_file",
    "ingest_merged_files",
    "ingest_pdf",
    "ingest_xbrl",
    "is_xbrl_document",
]

def ingest_document(path: Path, /) -> IngestResult:
    """Ingest a financial document and auto-detect format, mode, and scale."""
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"{UNSUPPORTED_EXT_MSG} Got extension: {ext}.")
    if ext in {".csv", ".tsv"}:
        return ingest_csv_document(path)
    if ext in {".xlsx", ".xls"}:
        return ingest_spreadsheet_document(path)
    if ext in {".xml", ".xbrl", ".xhtml"}:
        if is_xbrl_document(path):
            return ingest_xbrl(path)
        rows, exceptions = ingest_tally_xml(path)
        return IngestResult(
            rows=tuple(rows),
            exceptions=tuple(exceptions),
            source_format="TALLY_XML",
            document_mode="TRIAL_BALANCE",
            detected_scale=Scale.UNITS,
        )
    return ingest_pdf(path)


def ingest_file(path: Path, /) -> tuple[list, list]:
    """Backward-compatible wrapper returning ``(ledger_rows, exceptions)``."""
    result = ingest_document(path)
    return list(result.rows), list(result.exceptions)
