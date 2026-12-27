"""Single-dispatch function for trial balance ingestion.

``ingest_file(path: Path, ...)`` supports ``.csv``, ``.xlsx``, and ``.xml`` (TallyPrime)
extensions.  Returns ``(ledger_rows: list[LedgerRow], exceptions: list[AuditException])``.

Usage::

    from balanciv.engine.ingest import ingest_file
    rows, exc = ingest_file(Path("indian_sme_tb_valid.csv"))
"""

from __future__ import annotations

from pathlib import Path

from balanciv.engine.ingest.csv_ingest import ingest_csv
from balanciv.engine.ingest.merge import (
    MergedIngestResult,
    MergedSourceFile,
    MergeValidationError,
    aggregate_same_period_balances,
    ingest_merged_files,
)
from balanciv.engine.ingest.tally_xml import ingest_tally_xml
from balanciv.engine.ingest.xlsx_ingest import ingest_xlsx

__all__ = [
    "MergedIngestResult",
    "MergedSourceFile",
    "MergeValidationError",
    "UNSUPPORTED_EXT_MSG",
    "aggregate_same_period_balances",
    "ingest_file",
    "ingest_merged_files",
]

UNSUPPORTED_EXT_MSG = (
    "Unsupported file extension. "
    "Supported extensions are: .csv, .xlsx, .xml (TallyPrime Trial Balance)."
)


def ingest_file(path: Path, /) -> tuple[list, list]:
    """Ingest a trial balance file, dispatching to the correct reader by extension.

    Parameters:
        path: ``Path`` to the trial balance file (``.csv``, ``.xlsx``, or ``.xml``).

    Returns:
        ``(ledger_rows, exceptions)`` where ``ledger_rows`` is a ``list[LedgerRow]``
        and ``exceptions`` is a ``list[AuditException]``.

    Raises:
        ValueError: If the file extension is not supported.
        FileNotFoundError: If the path does not exist.
    """
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    ext = path.suffix.lower()
    if ext == ".csv":
        return ingest_csv(path)
    elif ext == ".xlsx":
        return ingest_xlsx(path)
    elif ext == ".xml":
        return ingest_tally_xml(path)
    else:
        raise ValueError(
            f"{UNSUPPORTED_EXT_MSG} Got extension: {ext}."
        )