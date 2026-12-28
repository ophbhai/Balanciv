"""F10 Batch intake isolation, combined-report splitter, layout fingerprint & bank recon."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from balanciv.kernel.ids import canonical_json, sha256_bytes, sha256_text
from balanciv_ocr.triage import guess_page_type

# --- Batch / ZIP per-file isolation ---


@dataclass(frozen=True, slots=True)
class BatchItemResult:
    filename: str
    ok: bool
    result: object | None = None
    error: str | None = None


def process_batch_isolated(
    files: Sequence[tuple[str, bytes]],
    handler: Callable[[str, bytes], object],
) -> list[BatchItemResult]:
    """Process each file independently so one corrupt file never aborts the batch."""
    results: list[BatchItemResult] = []
    for name, content in files:
        try:
            res = handler(name, content)
            results.append(BatchItemResult(name, True, result=res))
        except Exception as exc:
            results.append(BatchItemResult(name, False, error=f"{type(exc).__name__}: {exc}"))
    return results


def unpack_zip_entries(zip_bytes: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return [
            (info.filename, zf.read(info.filename)) for info in zf.infolist() if not info.is_dir()
        ]


# --- Combined annual report splitter ---


def split_combined_report_pages(pages_text: Sequence[str]) -> dict[str, list[int]]:
    """Segment pages into BS, PL, CF, SOCIE, NOTES, AUDITOR, COVER, OTHER (1-based)."""
    sections: dict[str, list[int]] = {}
    for page_no, txt in enumerate(pages_text, start=1):
        ptype = guess_page_type(txt)
        sections.setdefault(ptype, []).append(page_no)
    return sections


# --- Content hash + layout fingerprint duplicate detection ---


@dataclass(frozen=True, slots=True)
class LayoutFingerprint:
    content_sha256: str
    layout_hash: str


def compute_layout_fingerprint(
    content: bytes,
    *,
    page_count: int,
    table_shapes: Sequence[tuple[int, int]],
    header_texts: Sequence[str],
) -> LayoutFingerprint:
    layout = sha256_text(
        canonical_json(
            {
                "pages": page_count,
                "shapes": [list(s) for s in table_shapes],
                "headers": [h.strip().casefold() for h in header_texts],
            }
        )
    )
    return LayoutFingerprint(content_sha256=sha256_bytes(content), layout_hash=layout)


def is_duplicate_or_resaved(
    candidate: LayoutFingerprint,
    existing: Sequence[LayoutFingerprint],
) -> str | None:
    for item in existing:
        if item.content_sha256 == candidate.content_sha256:
            return "EXACT_CONTENT_DUPLICATE"
        if item.layout_hash == candidate.layout_hash:
            return "RESAVED_LAYOUT_DUPLICATE"
    return None


# --- Bank statement reconciliation (feeds TB-007, never auto-posts) ---


@dataclass(frozen=True, slots=True)
class BankReconResult:
    status: str  # PASS | FAIL | UNVERIFIED
    diff_minor: int
    unmatched_bank_refs: tuple[str, ...]
    unmatched_book_refs: tuple[str, ...]
    auto_posted: bool = False


def reconcile_bank_statement(
    books_txns: Mapping[str, int],
    bank_txns: Mapping[str, int] | None,
) -> BankReconResult:
    """Compare books cash ledger vs bank statement entries for ``TB-007``."""
    if bank_txns is None:
        return BankReconResult("UNVERIFIED", 0, (), (), auto_posted=False)
    diff = sum(books_txns.values()) - sum(bank_txns.values())
    unmatched_bank = tuple(
        sorted(k for k in bank_txns if k not in books_txns or books_txns[k] != bank_txns[k])
    )
    unmatched_book = tuple(
        sorted(k for k in books_txns if k not in bank_txns or bank_txns[k] != books_txns[k])
    )
    status = "PASS" if (diff == 0 and not unmatched_bank and not unmatched_book) else "FAIL"
    return BankReconResult(status, diff, unmatched_bank, unmatched_book, auto_posted=False)
