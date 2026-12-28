"""Bridge connecting Block ``B2``'s ``OcrClient`` stub protocol to ``S-OCR`` ``OcrClient``."""

from __future__ import annotations

from balanciv.kernel.schemas import TableBlock
from balanciv_ocr.contracts import OcrClient as SocrClient
from balanciv_ocr.contracts import OcrRequest


class SocrClientBridge:
    """Routes ``B2`` deferred image pages cleanly through ``S-OCR`` ``submit/status/result``."""

    def __init__(self, client: SocrClient, *, filename: str = "document.pdf") -> None:
        self._client = client
        self._filename = filename
        self.job_ids: list[str] = []

    def submit_page(
        self,
        *,
        blob_sha256: str,
        page: int,
        data: bytes,
        reason: str,
    ) -> list[TableBlock]:
        _ = reason
        req = OcrRequest(
            document_id=f"b2_{blob_sha256[:16]}",
            filename=self._filename,
            blob_sha256=blob_sha256,
            page_numbers=(page,),
        )
        status = self._client.submit(req, data)
        self.job_ids.append(status.job_id)
        _ = self._client.status(status.job_id)
        result = self._client.result(status.job_id)
        return list(result.tables)
