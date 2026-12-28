"""F6 Test infrastructure: corpus anonymiser, metamorphic transforms, chaos & CI tier manifest."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from balanciv.kernel.ids import canonical_json, sha256_text
from balanciv.learning.loop import anonymise_for_learning

CI_TIERS: dict[str, tuple[str, ...]] = {
    "fast": ("unit", "architecture", "security", "kernel"),
    "nightly": ("corpus", "mutation", "chaos", "differential", "metamorphic"),
    "weekly": ("load_1m_rows", "concurrency_50_reviewers", "ocr_soak_500_pages"),
}


@dataclass(frozen=True, slots=True)
class CorpusEntry:
    entry_id: str
    category: str  # published | tally | scanned
    provenance: str
    consent_ref: str
    sha256: str


def anonymise_corpus_record(
    text: str,
    amounts: Mapping[str, Decimal],
    *,
    entity_names: Sequence[str] = (),
    scale_factor: Decimal = Decimal("1.25"),
) -> tuple[str, dict[str, Decimal]]:
    """Anonymise identifiers and uniformly scale amounts to preserve exact arithmetic."""
    safe_text = anonymise_for_learning(text, entity_names=entity_names)
    scaled = {
        k: (v * scale_factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for k, v in amounts.items()
    }
    return safe_text, scaled


def metamorphic_shuffle_rows(
    rows: Sequence[tuple[str, Decimal]],
    *,
    seed: int = 7,
) -> list[tuple[str, Decimal]]:
    """Shuffle ledger row order deterministically for metamorphic invariance checks."""
    out = list(rows)
    random.Random(seed).shuffle(out)
    return out


def generate_chaos_payloads() -> dict[str, bytes]:
    """Generate deterministic malformed/chaos payloads covering truncated ZIP, BOM & mixed enc."""
    return {
        "empty": b"",
        "truncated_zip": b"PK\x03\x04truncated",
        "invalid_utf8": b"\xff\xfe\x00\x00bad\x80\x81",
        "encrypted_pdf": b"%PDF-1.4\n/Encrypt 1 0 R\n%%EOF",
        "null_bytes": b"Account,Debit,Credit\nCash\x00,100,0\n",
    }


def differential_compare(
    digital_values: Mapping[str, int],
    ocr_values: Mapping[str, int],
    *,
    tolerance_minor: int = 0,
) -> list[str]:
    """Compare digital vs rasterized-OCR outputs; return flagged mismatch keys."""
    mismatches: list[str] = []
    for key in sorted(set(digital_values) | set(ocr_values)):
        if key not in digital_values or key not in ocr_values:
            mismatches.append(f"MISSING:{key}")
        elif abs(digital_values[key] - ocr_values[key]) > tolerance_minor:
            mismatches.append(f"DIFF:{key}:{digital_values[key]}!={ocr_values[key]}")
    return mismatches


def replay_digest(items: Sequence[object]) -> str:
    return sha256_text(canonical_json(list(items)))
