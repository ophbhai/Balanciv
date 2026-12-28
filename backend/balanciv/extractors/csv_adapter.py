"""Block ``B2`` CSV / TSV / Fixed-Width digital adapter (preserves 1-based physical rows)."""

from __future__ import annotations

import csv
import re
from decimal import Decimal
from typing import Any

from balanciv.errors import error_payload
from balanciv.extractors.models import ExtractionResult, extract_scale_hint
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.router.format_router import detect_text_encoding

PARSER_NAME = "csv_adapter"
PARSER_VERSION = "1.0"
_FIXED_WIDTH_SPLIT_RE = re.compile(r"\s{2,}")


def _decode_bytes(data: bytes, encoding_hint: str | None) -> tuple[str, str]:
    candidates: list[str] = []
    if encoding_hint:
        candidates.append(encoding_hint)
    detected = detect_text_encoding(data)
    if detected and detected not in candidates:
        candidates.append(detected)
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            text = data.decode(enc)
            if enc == "utf-8-sig" and text.startswith("\ufeff"):
                text = text.lstrip("\ufeff")
            return text, enc
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def _detect_delimiter(lines: list[str], source_format: str) -> str | None:
    if source_format == "FIXED_WIDTH":
        return None
    if source_format == "TSV":
        return "\t"

    sample = "\n".join(line for line in lines[:25] if line.strip())
    if sample:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            return dialect.delimiter
        except csv.Error:
            pass

    best_delim: str | None = None
    best_score = 0
    for delim in (",", "\t", ";", "|"):
        try:
            rows = list(csv.reader(lines[:20], delimiter=delim))
        except csv.Error:
            continue
        widths = [len(r) for r in rows if any(c.strip() for c in r)]
        multi = [w for w in widths if w >= 2]
        if not multi:
            continue
        modal = max(set(multi), key=multi.count)
        score = sum(1 for w in multi if w == modal) * modal
        if score > best_score:
            best_score = score
            best_delim = delim
    return best_delim


def _parse_fixed_width_rows(raw_lines: list[str]) -> list[tuple[int, list[str]]]:
    parsed: list[tuple[int, list[str]]] = []
    for row_idx, line in enumerate(raw_lines, start=1):
        stripped = line.rstrip("\r\n")
        if not stripped.strip():
            continue
        cols = [part.strip() for part in _FIXED_WIDTH_SPLIT_RE.split(stripped.strip())]
        parsed.append((row_idx, cols))
    return parsed


def extract_csv(
    data: bytes,
    *,
    filename: str = "input.csv",
    source_format: str = "CSV",
    encoding_hint: str | None = None,
) -> ExtractionResult:
    """Extract delimited or fixed-width text into a single ``TableBlock``."""
    digest = sha256_bytes(data)
    warnings: list[dict[str, Any]] = []
    if not data:
        warnings.append(error_payload("ERR-001", message="Empty CSV/text payload."))
        return ExtractionResult(
            blob_sha256=digest,
            source_format=source_format,
            tables=(),
            warnings=tuple(warnings),
        )

    text, used_encoding = _decode_bytes(data, encoding_hint)
    raw_lines = text.splitlines()
    delim = _detect_delimiter(raw_lines, source_format)

    physical_rows: list[tuple[int, list[str]]] = []
    used_mode = "delimited"
    if delim is not None:
        # Preserve exact 1-based physical line index (handles quoted multi-line fields cleanly).
        reader = csv.reader(raw_lines, delimiter=delim)
        try:
            for row_idx, row in enumerate(reader, start=1):
                if any(cell.strip() for cell in row):
                    physical_rows.append((row_idx, list(row)))
        except csv.Error as exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=f"Delimited CSV parse warning ({exc}); fell back to fixed-width.",
                )
            )
            physical_rows = _parse_fixed_width_rows(raw_lines)
            used_mode = "fixed_width"
    else:
        physical_rows = _parse_fixed_width_rows(raw_lines)
        used_mode = "fixed_width"

    if not physical_rows:
        warnings.append(error_payload("ERR-001", message="No non-empty rows found in text file."))
        return ExtractionResult(
            blob_sha256=digest,
            source_format=source_format,
            tables=(),
            warnings=tuple(warnings),
            metadata=(("encoding", used_encoding), ("mode", used_mode)),
        )

    max_cols = max(len(cols) for _r, cols in physical_rows)
    scale_hint: str | None = None
    for _r, cols in physical_rows[:8]:
        hint = extract_scale_hint(" ".join(cols))
        if hint is not None:
            scale_hint = hint
            break

    cells: list[Cell] = []
    sheet_label = filename
    for phys_row, cols in physical_rows:
        for col_idx in range(1, max_cols + 1):
            raw_val = cols[col_idx - 1] if col_idx - 1 < len(cols) else ""
            if raw_val == "":
                continue
            ev_id = evidence_id(digest, f"{sheet_label}:R{phys_row}C{col_idx}", raw_val)
            cid = cell_id(digest, sheet_label, phys_row, col_idx)
            cells.append(
                Cell(
                    cell_id=cid,
                    evidence_id=ev_id,
                    row=phys_row,
                    col=col_idx,
                    raw_text=raw_val,
                )
            )

    first_row_cols = physical_rows[0][1]
    headers = tuple(first_row_cols[i] if i < len(first_row_cols) else "" for i in range(max_cols))
    table_id = f"tbl_{sha256_text(f'{digest}:{sheet_label}:0')[:16]}"
    block = TableBlock(
        table_id=table_id,
        blob_sha256=digest,
        sheet_or_page=sheet_label,
        headers=headers,
        cells=tuple(cells),
        confidence=Decimal("1.0") if used_mode == "delimited" else Decimal("0.85"),
        parser_name=PARSER_NAME,
        parser_version=PARSER_VERSION,
        sheet=sheet_label,
        title=filename,
        scale_hint=scale_hint,
        source=filename,
        metadata=(
            ("encoding", used_encoding),
            ("mode", used_mode),
            ("delimiter", repr(delim) if delim is not None else "FIXED_WIDTH"),
        ),
    )
    return ExtractionResult(
        blob_sha256=digest,
        source_format=source_format,
        tables=(block,),
        warnings=tuple(warnings),
        metadata=(("encoding", used_encoding), ("mode", used_mode)),
    )
