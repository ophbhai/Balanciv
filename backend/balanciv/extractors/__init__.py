"""Block ``B2`` extraction orchestrator and digital format adapters."""

from balanciv.extractors.csv_adapter import extract_csv
from balanciv.extractors.excel_adapter import extract_excel
from balanciv.extractors.models import (
    DeferredOcrPage,
    ExtractionResult,
    NoopOcrClient,
    OcrClient,
    TextLine,
    extract_scale_hint,
)
from balanciv.extractors.orchestrator import extract_document
from balanciv.extractors.pdf_digital_adapter import extract_pdf_digital
from balanciv.extractors.tally_xml_adapter import (
    TallySecurityError,
    decode_tally,
    extract_tally_xml,
    safe_parse,
)
from balanciv.extractors.xbrl_adapter import extract_xbrl

__all__ = [
    "DeferredOcrPage",
    "ExtractionResult",
    "NoopOcrClient",
    "OcrClient",
    "TallySecurityError",
    "TextLine",
    "decode_tally",
    "extract_csv",
    "extract_document",
    "extract_excel",
    "extract_pdf_digital",
    "extract_scale_hint",
    "extract_tally_xml",
    "extract_xbrl",
    "safe_parse",
]
