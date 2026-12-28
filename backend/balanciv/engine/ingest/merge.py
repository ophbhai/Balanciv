"""Deterministic multi-file trial balance ingestion, validation, and consolidation.

Rules enforced:
- 100% deterministic Python ``Decimal`` math via existing ingest & Money primitives.
- Zero balancing plugs, zero silent currency/scale mixing, zero silent coercions.
- Preserves exact ``SourceRef(file_name, row=...)`` on every merged row so audit
  traces cite every contributing file and row number.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from balanciv.engine.ingest.common import (
    SUPPORTED_EXTENSIONS,
    UNSUPPORTED_EXT_MSG,
    DocumentMode,
    IngestResult,
)
from balanciv.engine.ingest.csv_ingest import ingest_csv_document
from balanciv.engine.ingest.pdf_ingest import ingest_pdf
from balanciv.engine.ingest.tally_xml import ingest_tally_xml
from balanciv.engine.ingest.xbrl_ingest import ingest_xbrl, is_xbrl_document
from balanciv.engine.ingest.xlsx_ingest import ingest_spreadsheet_document
from balanciv.engine.model import (
    EXCEPTION_CODES,
    AuditException,
    ComputationTrace,
    Figure,
    LedgerRow,
    SourceRef,
)
from balanciv.engine.money import Currency, Money, Scale

SUPPORTED_MERGE_EXTENSIONS = SUPPORTED_EXTENSIONS


class MergeValidationError(ValueError):
    """Raised when merged trial balance files violate strict validation rules."""


@dataclass(frozen=True, slots=True)
class MergedSourceFile:
    """In-memory uploaded trial balance file preserving its original filename."""

    filename: str
    content: bytes


@dataclass(frozen=True, slots=True)
class MergedIngestResult:
    """Unified multi-file ingestion result with full per-file/per-row provenance."""

    rows: tuple[LedgerRow, ...]
    exceptions: tuple[AuditException, ...]
    source_filenames: tuple[str, ...]
    periods: tuple[str, ...]
    currency: Currency
    scale: Scale
    document_mode: DocumentMode = "TRIAL_BALANCE"


def _ingest_single_source(
    source: MergedSourceFile,
    *,
    temp_root: Path,
    index: int,
) -> IngestResult:
    cleaned_name = source.filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1].strip()
    if cleaned_name in {"", ".", ".."}:
        raise MergeValidationError("Each uploaded file must have a valid filename.")
    ext = Path(cleaned_name).suffix.casefold()
    if ext not in SUPPORTED_EXTENSIONS:
        raise MergeValidationError(
            f"Unsupported file extension for {cleaned_name!r}. {UNSUPPORTED_EXT_MSG}"
        )
    if not source.content:
        raise MergeValidationError(f"Uploaded file {cleaned_name!r} is empty.")

    # Place each file in its own numbered subfolder so identical filenames never collide
    # while keeping Path.name equal to the original user-facing source_filename.
    file_dir = temp_root / f"src_{index:03d}"
    file_dir.mkdir(parents=True, exist_ok=True)
    input_path = file_dir / cleaned_name
    input_path.write_bytes(source.content)

    if ext in {".csv", ".tsv"}:
        return ingest_csv_document(input_path)
    if ext in {".xlsx", ".xls"}:
        return ingest_spreadsheet_document(input_path)
    if ext in {".xml", ".xbrl", ".xhtml"}:
        if is_xbrl_document(input_path):
            return ingest_xbrl(input_path)
        xml_rows, xml_exceptions = ingest_tally_xml(input_path)
        return IngestResult(
            rows=tuple(xml_rows),
            exceptions=tuple(xml_exceptions),
            source_format="TALLY_XML",
            document_mode="TRIAL_BALANCE",
            detected_scale=Scale.UNITS,
        )
    return ingest_pdf(input_path)


def _row_currencies_and_scales(
    rows: Sequence[LedgerRow],
) -> tuple[set[Currency], set[Scale]]:
    currencies: set[Currency] = set()
    scales: set[Scale] = set()
    for row in rows:
        for figure in (row.debit, row.credit):
            if figure.value is not None:
                currencies.add(figure.value.currency)
                scales.add(figure.value.scale)
    return currencies, scales


def ingest_merged_files(
    files: Sequence[MergedSourceFile],
    *,
    preparsed_results: Mapping[int, IngestResult] | None = None,
) -> MergedIngestResult:
    """Ingest, strictly validate, and deterministically merge 2+ trial balance files.

    Raises:
        MergeValidationError: If fewer than 2 files are supplied, any file is empty,
            unsupported, or contains no rows, or if files mix currencies or scale units.
    """
    if len(files) < 2:
        raise MergeValidationError(
            "At least 2 trial balance files are required for a merged report."
        )

    all_rows: list[tuple[int, LedgerRow]] = []
    all_exceptions: list[AuditException] = []
    source_filenames: list[str] = []
    document_modes: list[DocumentMode] = []
    currencies_by_file: dict[str, set[Currency]] = {}
    scales_by_file: dict[str, set[Scale]] = {}

    with tempfile.TemporaryDirectory(prefix="balanciv-merge-") as temporary_directory:
        temp_root = Path(temporary_directory)
        for index, source in enumerate(files):
            cleaned_name = source.filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1].strip()
            if preparsed_results is not None and index in preparsed_results:
                ingested = preparsed_results[index]
            else:
                ingested = _ingest_single_source(
                    source, temp_root=temp_root, index=index
                )
            rows = list(ingested.rows)
            exceptions = list(ingested.exceptions)
            document_modes.append(ingested.document_mode)
            if not rows:
                raise MergeValidationError(
                    f"Uploaded file {cleaned_name!r} did not contain any trial balance rows."
                )
            for row in rows:
                if not row.period.strip():
                    raise MergeValidationError(
                        f"Missing reporting period in {cleaned_name!r} "
                        f"(row {row.source_ref.row})."
                    )
            file_currencies, file_scales = _row_currencies_and_scales(rows)
            label = cleaned_name if cleaned_name not in currencies_by_file else (
                f"{cleaned_name} (#{index + 1})"
            )
            currencies_by_file[label] = file_currencies
            scales_by_file[label] = file_scales
            source_filenames.append(cleaned_name)
            for row in rows:
                all_rows.append((index, row))
            all_exceptions.extend(exceptions)

    all_currencies = sorted(
        {cur.value for cur_set in currencies_by_file.values() for cur in cur_set}
    )
    if len(all_currencies) > 1:
        detail = "; ".join(
            f"{name}: {', '.join(sorted(c.value for c in cur_set))}"
            for name, cur_set in currencies_by_file.items()
            if cur_set
        )
        raise MergeValidationError(
            f"Conflicting currencies across uploaded files ({detail}). "
            "All files in a merged report must share the same currency."
        )

    all_scales = sorted(
        {sc.value for sc_set in scales_by_file.values() for sc in sc_set}
    )
    if len(all_scales) > 1:
        detail = "; ".join(
            f"{name}: {', '.join(sorted(s.value for s in sc_set))}"
            for name, sc_set in scales_by_file.items()
            if sc_set
        )
        raise MergeValidationError(
            f"Conflicting scale units across uploaded files ({detail}). "
            "All files in a merged report must share the same scale unit."
        )

    resolved_currency = Currency(all_currencies[0]) if all_currencies else Currency.INR
    resolved_scale = Scale(all_scales[0]) if all_scales else Scale.UNITS

    # Sort deterministically: chronological period -> upload order -> row -> code -> name.
    all_rows.sort(
        key=lambda item: (
            item[1].period,
            item[0],
            item[1].source_ref.row or 0,
            item[1].account_code,
            item[1].account_name,
        )
    )
    ordered_rows = tuple(row for _idx, row in all_rows)
    ordered_periods = tuple(sorted({row.period for row in ordered_rows}))
    merged_mode: DocumentMode = (
        "PUBLISHED_STATEMENT"
        if document_modes and all(mode == "PUBLISHED_STATEMENT" for mode in document_modes)
        else "TRIAL_BALANCE"
    )
    return MergedIngestResult(
        rows=ordered_rows,
        exceptions=tuple(all_exceptions),
        source_filenames=tuple(source_filenames),
        periods=ordered_periods,
        currency=resolved_currency,
        scale=resolved_scale,
        document_mode=merged_mode,
    )


def _sum_side_figures(
    figures: Sequence[Figure],
    *,
    label: str,
) -> Figure:
    """Deterministically sum debit or credit figures without coercing None to 0."""
    sources: list[SourceRef] = []
    exceptions: list[AuditException] = []
    for figure in figures:
        for src in figure.source_refs:
            if src not in sources:
                sources.append(src)
        for exc in figure.exceptions:
            if exc not in exceptions:
                exceptions.append(exc)

    if any(figure.value is None for figure in figures):
        if not exceptions:
            exceptions.append(
                AuditException(
                    code="MISSING_VALUE",
                    severity=EXCEPTION_CODES["MISSING_VALUE"],
                    message=f"Cannot consolidate {label}: one or more contributing values missing.",
                    source_ref=sources[0] if sources else None,
                )
            )
        return Figure(
            value=None,
            trace=ComputationTrace(
                formula_label=label,
                input_refs=tuple(src.location for src in sources),
            ),
            source_refs=tuple(sources),
            exceptions=tuple(exceptions),
        )

    values = tuple(fig.value for fig in figures if fig.value is not None)
    currency = values[0].currency
    scale = values[0].scale
    total = sum((value.amount for value in values), Decimal("0"))
    return Figure(
        value=Money(total, currency, scale),
        trace=ComputationTrace(
            formula_label=label,
            input_refs=tuple(src.location for src in sources),
            input_values=values,
        ),
        source_refs=tuple(sources),
        exceptions=tuple(exceptions),
    )


def aggregate_same_period_balances(rows: Sequence[LedgerRow]) -> tuple[LedgerRow, ...]:
    """Sum exact Decimal debit/credit amounts for matching (period, code, name) rows.

    Preserves every contributing ``SourceRef`` (file + row) on the resulting figures.
    """
    grouped: dict[tuple[str, str, str], list[LedgerRow]] = {}
    for row in rows:
        key = (row.period, row.account_code, row.account_name)
        grouped.setdefault(key, []).append(row)

    consolidated: list[LedgerRow] = []
    for (period, code, name), group in grouped.items():
        if len(group) == 1:
            consolidated.append(group[0])
            continue
        debit = _sum_side_figures(
            [item.debit for item in group],
            label=f"Consolidated debit for {name} ({period})",
        )
        credit = _sum_side_figures(
            [item.credit for item in group],
            label=f"Consolidated credit for {name} ({period})",
        )
        consolidated.append(
            LedgerRow(
                account_code=code,
                account_name=name,
                period=period,
                debit=debit,
                credit=credit,
                source_ref=group[0].source_ref,
            )
        )
    return tuple(consolidated)
