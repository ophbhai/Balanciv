"""Pure, stateless, zero-I/O Shared Kernel ``K`` for Balanciv.

Contract: ZERO imports from any other ``balanciv`` module, ZERO filesystem/DB/network
I/O, and ZERO ``float`` arithmetic for monetary values.
"""

from balanciv.kernel.ids import (
    canonical_json,
    cell_id,
    evidence_id,
    sha256_bytes,
    sha256_text,
)
from balanciv.kernel.money import (
    MINOR_EXP,
    D,
    RoundingTolerance,
    allocate,
    q,
    quantum_minor,
    reconcile,
    tax_line,
    to_base_minor,
)
from balanciv.kernel.numeric import ParsedAmount, parse_amount
from balanciv.kernel.schemas import (
    Cell,
    Constraint,
    EngineProvider,
    ModelManifestEntry,
    Resolution,
    ScaleInfo,
    TableBlock,
    Term,
)
from balanciv.kernel.textnorm import expand_abbreviations, normalize_text

__all__ = [
    "MINOR_EXP",
    "Cell",
    "Constraint",
    "D",
    "EngineProvider",
    "ModelManifestEntry",
    "ParsedAmount",
    "Resolution",
    "RoundingTolerance",
    "ScaleInfo",
    "TableBlock",
    "Term",
    "allocate",
    "canonical_json",
    "cell_id",
    "evidence_id",
    "expand_abbreviations",
    "normalize_text",
    "parse_amount",
    "q",
    "quantum_minor",
    "reconcile",
    "sha256_bytes",
    "sha256_text",
    "tax_line",
    "to_base_minor",
]
