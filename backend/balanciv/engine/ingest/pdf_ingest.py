"""Deterministic digital PDF financial document ingestion using pdfplumber.

Pipeline when selectable text is present (>= 20 non-whitespace chars across pages):
1. Tier 1: ``page.extract_tables()`` (ruled/bordered tables).
2. Tier 2: Generic word-coordinate clustering extractor (``page.extract_words()``)
   that groups words by y-coordinate (±3.5pt), clusters numeric right-edge ``x1``
   columns (±14pt), reconstructs multi-line stacked headers (up to 4 visual lines
   above the first data row), auto-detects and skips ``Note`` / ``Sch.`` columns,
   and handles wrapped multi-line line-item descriptions.
3. Tier 3: Integrity-guarded ``vertical_strategy="text"`` table extraction fallback.

Scanned/image-only PDFs (< 20 non-whitespace chars and no non-empty tables) raise
``SCANNED_PDF_UNSUPPORTED`` clearly. Zero OCR, zero ML, zero float arithmetic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pdfplumber  # type: ignore[import-untyped]

from balanciv.engine.ingest.common import (
    DocumentMode,
    IngestResult,
    build_ledger_row_from_texts,
    build_published_statement_row,
    canonicalize_period_label,
    detect_currency_from_text,
    detect_scale_from_text,
    extract_period_columns,
    is_statement_subtotal_label,
    is_summary_row,
    normalize_account_code,
    parse_messy_amount_text,
    parse_published_period_header,
    resolve_dr_cr_amount,
    synthetic_account_code,
)
from balanciv.engine.model import AuditException, Currency, LedgerRow, Scale, SourceRef

SCANNED_PDF_ERROR = (
    "SCANNED_PDF_UNSUPPORTED: This PDF appears to be a scanned image without selectable text. "
    "Please upload a digital PDF, Excel, CSV, or Tally XML."
)

_BORDERLESS_TABLE_SETTINGS: dict[str, object] = {
    "vertical_strategy": "text",
    "horizontal_strategy": "text",
    "snap_tolerance": 3,
    "join_tolerance": 3,
}

_NUMERIC_TOKEN_RE = re.compile(
    r"^(?:\(\s*[-−+]?\s*(?:₹|Rs\.?|INR|\$)?\s*[\d,]+(?:\.\d+)?\s*\)"
    r"|[-−+]?\s*(?:₹|Rs\.?|INR|\$)?\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:Dr|Cr)\.?)?"
    r"|[-\u2013\u2014]|NIL|N/A)$",
    re.IGNORECASE,
)
_NOTE_REF_RE = re.compile(r"^\d{1,2}(?:\([a-z0-9]+\)|\.[a-z0-9]+)?$", re.IGNORECASE)
_NOTE_HEADER_RE = re.compile(r"\b(?:notes?|sch\.?|schedule)\b", re.IGNORECASE)
_SECTION_ONLY_RE = re.compile(
    r"^(?:assets|non[- ]current assets|current assets|equity|equity and liabilities|"
    r"liabilities|non[- ]current liabilities|current liabilities|income|revenue|"
    r"expenses|particulars|page\s+\d+|statement of .+|balance sheet)$",
    re.IGNORECASE,
)
_Y_TOL = Decimal("3.5")
_X1_CLUSTER_TOL = Decimal("14")


@dataclass(frozen=True, slots=True)
class _Word:
    text: str
    x0: Decimal
    x1: Decimal
    top: Decimal


def _clean_cell(cell: object) -> str:
    if cell is None:
        return ""
    return " ".join(str(cell).split()).strip()


def _is_numeric_token(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    return _NUMERIC_TOKEN_RE.match(stripped) is not None


def _is_financial_data_token(text: str) -> bool:
    """Return True if token looks like an amount/dash (excluding bare 4-digit years)."""
    if not _is_numeric_token(text):
        return False
    cleaned = text.strip()
    if re.fullmatch(r"20\d{2}|19\d{2}", cleaned):
        return False
    return True


def _detect_tb_columns(
    headers: Sequence[str],
) -> tuple[int | None, int | None, int | None, int | None]:
    code_idx: int | None = None
    name_idx: int | None = None
    debit_idx: int | None = None
    credit_idx: int | None = None
    for idx, raw in enumerate(headers):
        h = raw.casefold().strip()
        if not h:
            continue
        if code_idx is None and ("code" in h or h in {"gl", "acct", "account no"}):
            code_idx = idx
        elif name_idx is None and any(
            tok in h for tok in ("particular", "account", "ledger", "name", "description")
        ):
            name_idx = idx
        elif debit_idx is None and ("debit" in h or h == "dr" or h.startswith("dr ")):
            debit_idx = idx
        elif credit_idx is None and ("credit" in h or h == "cr" or h.startswith("cr ")):
            credit_idx = idx
    return code_idx, name_idx, debit_idx, credit_idx


def _table_cells_look_intact(table: Sequence[Sequence[object]]) -> bool:
    """Reject torn text-strategy tables that slice numbers/words across columns."""
    cleaned_rows = [[_clean_cell(c) for c in row] for row in table]
    non_empty = [row for row in cleaned_rows if any(row)]
    if not non_empty:
        return False
    for row in non_empty:
        for cell in row:
            if not cell:
                continue
            if re.match(r"^\.\d+", cell) or re.search(r"\d+\.\s*$", cell):
                return False
            if cell.count("(") != cell.count(")"):
                return False
            nums = re.findall(r"\d[\d,]*(?:\.\d+)?", cell)
            if len(nums) >= 2 and not re.search(r"[A-Za-z]{3,}", cell):
                return False
    return True


def _parse_table_rows(
    table: Sequence[Sequence[object]],
    *,
    file_name: str,
    page_num: int,
    default_currency: Currency,
    default_scale: Scale,
    fallback_period: str,
) -> tuple[list[LedgerRow], list[AuditException], str | None]:
    """Parse one extracted table into TB or Published Statement rows."""
    cleaned_rows = [[_clean_cell(c) for c in row] for row in table]
    non_empty = [row for row in cleaned_rows if any(row)]
    if not non_empty:
        return [], [], None

    header_idx: int | None = None
    mode: str | None = None
    tb_cols: tuple[int | None, int | None, int | None, int | None] = (None, None, None, None)
    period_cols: list[tuple[int, str]] = []

    for r_idx, row in enumerate(non_empty[:6]):
        cand_tb = _detect_tb_columns(row)
        if cand_tb[2] is not None and cand_tb[3] is not None:
            header_idx = r_idx
            mode = "TRIAL_BALANCE"
            tb_cols = cand_tb
            break
    if header_idx is None:
        for r_idx, row in enumerate(non_empty[:6]):
            if len([c for c in row if c.strip()]) < 2:
                continue
            cand_periods = extract_period_columns(row)
            if cand_periods:
                header_idx = r_idx
                mode = "PUBLISHED_STATEMENT"
                period_cols = cand_periods
                break

    if header_idx is None or mode is None:
        return [], [], None

    header_text = " ".join(non_empty[header_idx])
    detected_scale = detect_scale_from_text(header_text)
    scale = detected_scale if detected_scale is not Scale.UNITS else default_scale
    rows_out: list[LedgerRow] = []
    exc_out: list[AuditException] = []

    if mode == "TRIAL_BALANCE":
        code_idx, name_idx, debit_idx, credit_idx = tb_cols
        assert debit_idx is not None and credit_idx is not None
        effective_name_idx = name_idx if name_idx is not None else 0
        for row_offset, row in enumerate(non_empty[header_idx + 1 :], start=1):
            if row == non_empty[header_idx]:
                continue
            code = (
                normalize_account_code(row[code_idx])
                if code_idx is not None and code_idx < len(row)
                else ""
            )
            name = row[effective_name_idx] if effective_name_idx < len(row) else ""
            if not name and not code:
                continue
            if is_summary_row(code, name):
                continue
            debit_text = row[debit_idx] if debit_idx < len(row) else ""
            credit_text = row[credit_idx] if credit_idx < len(row) else ""
            if not debit_text and not credit_text:
                continue
            ref = SourceRef(file_name=file_name, page=page_num, row=row_offset)
            ledger_row = build_ledger_row_from_texts(
                account_code=code or synthetic_account_code(name or f"PDF_{row_offset:03d}"),
                account_name=name or code,
                period=fallback_period,
                debit_text=debit_text or "0",
                credit_text=credit_text or "0",
                source_ref=ref,
                currency=default_currency,
                scale=scale,
            )
            rows_out.append(ledger_row)
            exc_out.extend(ledger_row.exceptions)
    else:
        first_period_idx = period_cols[0][0]
        if first_period_idx == 0:
            return [], [], None
        header_cells = non_empty[header_idx]
        first_hdr = header_cells[0].casefold() if header_cells else ""
        has_code_col = first_period_idx >= 2 and any(
            tok in first_hdr for tok in ("code", "gl", "sr", "sno", "sl", "acct")
        )
        for row_offset, row in enumerate(non_empty[header_idx + 1 :], start=1):
            if row == header_cells:
                continue
            if has_code_col:
                label = row[1] if len(row) > 1 else ""
            else:
                label = " ".join(part for part in row[:first_period_idx] if part).strip()
            if not label or is_statement_subtotal_label(label) or is_summary_row("", label):
                continue
            for p_col, period_label in period_cols:
                if p_col >= len(row):
                    continue
                raw_val = row[p_col].strip()
                if not raw_val:
                    continue
                normalized = parse_messy_amount_text(raw_val)
                if normalized == raw_val and not re.match(r"^-?\d+(?:\.\d+)?$", normalized):
                    continue
                ref = SourceRef(file_name=file_name, page=page_num, row=row_offset)
                ledger_row = build_published_statement_row(
                    account_name=label,
                    period=period_label,
                    raw_amount_text=raw_val,
                    source_ref=ref,
                    currency=default_currency,
                    scale=scale,
                )
                rows_out.append(ledger_row)
                exc_out.extend(ledger_row.exceptions)

    return rows_out, exc_out, mode



def _group_words_into_lines(raw_words: Sequence[dict[str, object]]) -> list[list[_Word]]:
    """Group pdfplumber words into visual horizontal lines (±3.5pt y-tolerance)."""
    words: list[_Word] = []
    for raw in raw_words:
        text = str(raw.get("text", "")).strip()
        if not text:
            continue
        words.append(
            _Word(
                text=text,
                x0=Decimal(str(raw.get("x0", 0))),
                x1=Decimal(str(raw.get("x1", 0))),
                top=Decimal(str(raw.get("top", 0))),
            )
        )
    words.sort(key=lambda w: (w.top, w.x0))
    lines: list[tuple[Decimal, list[_Word]]] = []
    for word in words:
        placed = False
        for idx, (anchor_y, bucket) in enumerate(lines):
            if abs(word.top - anchor_y) <= _Y_TOL:
                bucket.append(word)
                lines[idx] = (anchor_y, bucket)
                placed = True
                break
        if not placed:
            lines.append((word.top, [word]))
    result: list[list[_Word]] = []
    for _y, bucket in lines:
        bucket.sort(key=lambda w: w.x0)
        result.append(bucket)
    return result


def _merge_split_numeric_words(line: list[_Word]) -> list[_Word]:
    """Merge trailing ``Dr``/``Cr`` or currency symbols adjacent to numbers."""
    merged: list[_Word] = []
    for word in line:
        if merged and word.text.casefold().rstrip(".") in {"dr", "cr"}:
            prev = merged[-1]
            if _is_numeric_token(prev.text) and (word.x0 - prev.x1) <= Decimal("10"):
                merged[-1] = _Word(
                    text=f"{prev.text} {word.text}",
                    x0=prev.x0,
                    x1=word.x1,
                    top=prev.top,
                )
                continue
        if merged and merged[-1].text in {"₹", "Rs.", "Rs", "INR", "$"}:
            prev = merged[-1]
            if _is_numeric_token(word.text) and (word.x0 - prev.x1) <= Decimal("10"):
                merged[-1] = _Word(
                    text=f"{prev.text}{word.text}",
                    x0=prev.x0,
                    x1=word.x1,
                    top=prev.top,
                )
                continue
        merged.append(word)
    return merged


def _cluster_numeric_columns(
    lines: Sequence[list[_Word]],
    page_width: Decimal,
) -> list[Decimal]:
    """Cluster numeric token right-edges (``x1``) into vertical bands (±14pt)."""
    min_x1 = page_width * Decimal("0.22")
    clusters: list[list[Decimal]] = []
    for line in lines:
        line_text = " ".join(w.text for w in line)
        # Exclude header-like lines from column clustering.
        if re.search(
            r"\b(?:FY\s*\d{2}|debit|credit|particulars|year\s+ended|as\s+at)\b",
            line_text,
            re.I,
        ):
            continue
        has_alpha_label = any(re.search(r"[A-Za-z]{2,}", w.text) for w in line)
        if not has_alpha_label:
            continue
        for word in line:
            if word.x1 < min_x1 or not _is_financial_data_token(word.text):
                continue
            matched = False
            for cluster in clusters:
                center = sum(cluster, Decimal("0")) / Decimal(len(cluster))
                if abs(word.x1 - center) <= _X1_CLUSTER_TOL:
                    cluster.append(word.x1)
                    matched = True
                    break
            if not matched:
                clusters.append([word.x1])

    # Keep genuine columns (at least 2 data points, or 1 if document is very tiny).
    strong = [
        sum(c, Decimal("0")) / Decimal(len(c)) for c in clusters if len(c) >= 2
    ]
    if not strong:
        strong = [sum(c, Decimal("0")) / Decimal(len(c)) for c in clusters]
    strong.sort()
    return strong


def _nearest_col(x1: Decimal, cols: Sequence[Decimal], tol: Decimal = Decimal("18")) -> int | None:
    best_idx: int | None = None
    best_dist = tol + Decimal("1")
    for idx, col_x in enumerate(cols):
        dist = abs(x1 - col_x)
        if dist <= tol and dist < best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx


def _reconstruct_stacked_headers(
    header_lines: Sequence[list[_Word]],
    cols: Sequence[Decimal],
) -> list[str]:
    """Reconstruct multi-line stacked column headers (up to 4 visual lines)."""
    if not cols:
        return []
    # Compute midpoint boundaries between adjacent numeric columns.
    bounds: list[tuple[Decimal, Decimal]] = []
    for idx, col_x in enumerate(cols):
        left = (
            (cols[idx - 1] + col_x) / Decimal("2")
            if idx > 0
            else col_x - Decimal("50")
        )
        right = (
            (col_x + cols[idx + 1]) / Decimal("2")
            if idx + 1 < len(cols)
            else col_x + Decimal("40")
        )
        bounds.append((left, right))

    col_words: list[list[str]] = [[] for _ in cols]
    for line in header_lines:
        for word in line:
            if word.text.casefold() in {"particulars", "description", "account", "ledger", "code"}:
                continue
            center = (word.x0 + word.x1) / Decimal("2")
            for col_idx, (left, right) in enumerate(bounds):
                if left <= center <= right:
                    col_words[col_idx].append(word.text)
                    break
    return [" ".join(tokens).strip() for tokens in col_words]


def _extract_period_headers_from_window(
    header_lines: Sequence[list[_Word]],
) -> tuple[list[str], bool]:
    """Detect stacked period headers or Debit/Credit headers left-to-right.

    Does not require headers to sit inside a tight ``x1`` tolerance — handles
    centre-aligned, left-aligned, and multi-line wrapped headers up to 4 lines tall.
    """
    all_text = " ".join(w.text for ln in header_lines for w in ln)
    low_all = all_text.casefold()
    if re.search(r"\bdebit\b|\bdr\b", low_all) and re.search(r"\bcredit\b|\bcr\b", low_all):
        return ["Debit", "Credit"], True

    # Build horizontal phrase clusters per line (split on >10pt gaps, skip Note/Particulars).
    phrases_by_line: list[list[tuple[Decimal, Decimal, str]]] = []
    for line in header_lines:
        row_phrases: list[tuple[Decimal, Decimal, str]] = []
        current_words: list[_Word] = []
        for word in line:
            wt = word.text.strip()
            if not wt:
                continue
            if current_words and (word.x0 - current_words[-1].x1) > Decimal("10"):
                phrase_text = " ".join(w.text for w in current_words)
                row_phrases.append(
                    (current_words[0].x0, current_words[-1].x1, phrase_text)
                )
                current_words = [word]
            else:
                current_words.append(word)
        if current_words:
            phrase_text = " ".join(w.text for w in current_words)
            row_phrases.append((current_words[0].x0, current_words[-1].x1, phrase_text))
        phrases_by_line.append(row_phrases)

    # Stack vertically overlapping phrases (top-to-bottom) into logical column headers.
    stacks: list[tuple[Decimal, Decimal, list[str]]] = []
    for row_phrases in phrases_by_line:
        for x0, x1, text in row_phrases:
            if re.fullmatch(
                r"(?:particulars|description|account|accounts|ledger|code|notes?|sch\.?|schedule)",
                text.strip().rstrip("."),
                re.IGNORECASE,
            ):
                continue
            center = (x0 + x1) / Decimal("2")
            matched_idx: int | None = None
            best_dist = Decimal("9999")
            for s_idx, (sx0, sx1, _parts) in enumerate(stacks):
                overlap = min(x1, sx1) - max(x0, sx0)
                s_center = (sx0 + sx1) / Decimal("2")
                dist = abs(center - s_center)
                if overlap >= Decimal("-6") and dist < best_dist:
                    best_dist = dist
                    matched_idx = s_idx
            if matched_idx is not None:
                sx0, sx1, parts = stacks[matched_idx]
                parts.append(text)
                stacks[matched_idx] = (min(sx0, x0), max(sx1, x1), parts)
            else:
                stacks.append((x0, x1, [text]))

    stacks.sort(key=lambda item: (item[0] + item[1]) / Decimal("2"))
    detected_periods: list[str] = []
    for _x0, _x1, parts in stacks:
        combined = " ".join(parts).strip()
        if _NOTE_HEADER_RE.fullmatch(combined):
            continue
        parsed = parse_published_period_header(combined)
        if parsed is not None:
            detected_periods.append(canonicalize_period_label(parsed))
            continue
        # Handle 2+ distinct FY tokens joined on one tight line.
        embedded = re.findall(
            r"(?:FY\s*\d{4}\s*[-/\u2013\u2014]\s*\d{2,4}"
            r"|FY\s*\d{2}\s*[-/\u2013\u2014]\s*\d{2}"
            r"|\b\d{4}\s*[-/\u2013\u2014]\s*\d{2}\b"
            r"|\bFY\s*\d{2}\b"
            r"|\b\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}\b"
            r"|\b\d{1,2}[-\s]+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*[-\s,]+\d{2,4}\b)",
            combined,
            re.IGNORECASE,
        )
        for tok in embedded:
            tok_parsed = parse_published_period_header(tok)
            if tok_parsed is not None:
                detected_periods.append(canonicalize_period_label(tok_parsed))
    return detected_periods, False


def _extract_via_word_coordinates(
    page: Any,
    *,
    file_name: str,
    page_num: int,
    default_currency: Currency,
    default_scale: Scale,
    fallback_period: str,
) -> tuple[list[LedgerRow], list[AuditException], str | None]:
    """Generic word-coordinate table & published-statement reconstructor."""
    raw_words = page.extract_words() or []
    if not raw_words:
        return [], [], None
    page_width = Decimal(str(page.width))
    lines = [_merge_split_numeric_words(ln) for ln in _group_words_into_lines(raw_words)]
    cols = _cluster_numeric_columns(lines, page_width)
    if not cols:
        return [], [], None

    # Locate the first real data row mapping into >= 1 numeric column band.
    first_data_idx: int | None = None
    for idx, line in enumerate(lines):
        line_text = " ".join(w.text for w in line)
        if re.search(
            r"\b(?:FY\s*\d{2}|debit|credit|particulars|year\s+ended|for\s+the\s+year|as\s+at)\b",
            line_text,
            re.I,
        ):
            continue
        if not any(re.search(r"[A-Za-z]{2,}", w.text) for w in line):
            continue
        mapped = {
            c
            for w in line
            if _is_financial_data_token(w.text)
            for c in [_nearest_col(w.x1, cols)]
            if c is not None
        }
        if mapped:
            first_data_idx = idx
            break

    if first_data_idx is None:
        return [], [], None

    # Reconstruct stacked headers from up to 4 visual lines immediately above first data row.
    header_window = lines[max(0, first_data_idx - 4) : first_data_idx]
    headers = _reconstruct_stacked_headers(header_window, cols)
    detected_hdrs, is_tb_hdr = _extract_period_headers_from_window(header_window)

    # Identify and skip Note / Notes / Schedule columns to the left of the rightmost K bands.
    keep_indices: list[int] = []
    if detected_hdrs:
        k_count = len(detected_hdrs)
        non_note_indices = [
            idx
            for idx, hdr in enumerate(headers)
            if not _NOTE_HEADER_RE.search(hdr)
        ]
        # Pair the K detected headers left-to-right with the K rightmost non-note numeric bands.
        if len(non_note_indices) >= k_count:
            keep_indices = non_note_indices[-k_count:]
        elif len(cols) >= k_count:
            keep_indices = list(range(len(cols) - k_count, len(cols)))
        else:
            keep_indices = non_note_indices or list(range(len(cols)))
    else:
        for idx, hdr in enumerate(headers):
            h_low = hdr.casefold()
            is_explicit_data_col = (
                "debit" in h_low
                or "credit" in h_low
                or h_low in {"dr", "cr"}
                or parse_published_period_header(hdr) is not None
            )
            if _NOTE_HEADER_RE.search(hdr) and not is_explicit_data_col:
                continue
            col_vals: list[str] = []
            for line in lines[first_data_idx:]:
                for w in line:
                    if _is_numeric_token(w.text) and _nearest_col(w.x1, cols) == idx:
                        col_vals.append(w.text.strip())
            nonzero_note_matches = sum(
                1 for v in col_vals if v != "0" and _NOTE_REF_RE.match(v)
            )
            looks_like_notes = (
                not is_explicit_data_col
                and len(col_vals) >= 2
                and nonzero_note_matches * 5 >= len(col_vals) * 3
                and len(cols) >= 3
            )
            if looks_like_notes:
                continue
            keep_indices.append(idx)

    if not keep_indices:
        return [], [], None

    active_cols = [cols[i] for i in keep_indices]
    note_col_set = set(range(len(cols))) - set(keep_indices)
    first_col_min_x = active_cols[0] - Decimal("55")

    dr_idx: int | None = None
    cr_idx: int | None = None
    period_cols: list[tuple[int, str]] = []
    mode: str | None = None

    if is_tb_hdr and len(active_cols) >= 2:
        mode = "TRIAL_BALANCE"
        dr_idx, cr_idx = 0, 1
    elif detected_hdrs and not is_tb_hdr:
        # Pair K detected period headers left-to-right with the K active rightmost bands.
        mode = "PUBLISHED_STATEMENT"
        pair_count = min(len(detected_hdrs), len(active_cols))
        period_cols = [
            (idx, detected_hdrs[idx]) for idx in range(pair_count)
        ]
    else:
        active_headers = [headers[i] for i in keep_indices]
        for idx, hdr in enumerate(active_headers):
            h = hdr.casefold()
            if dr_idx is None and ("debit" in h or h == "dr" or h.startswith("dr ")):
                dr_idx = idx
            elif cr_idx is None and ("credit" in h or h == "cr" or h.startswith("cr ")):
                cr_idx = idx
        if dr_idx is not None and cr_idx is not None:
            mode = "TRIAL_BALANCE"
        else:
            for idx, hdr in enumerate(active_headers):
                parsed = parse_published_period_header(hdr)
                if parsed is not None:
                    period_cols.append((idx, canonicalize_period_label(parsed)))
            if period_cols:
                mode = "PUBLISHED_STATEMENT"

    if mode is None:
        return [], [], None

    # Sanity guard for proportional-font PDFs where shifting x1 coordinates shattered
    # columns into extra noisy bands.
    if mode == "PUBLISHED_STATEMENT" and len(active_cols) > len(period_cols) + 1:
        return [], [], None

    rows_out: list[LedgerRow] = []
    exc_out: list[AuditException] = []
    pending_label_parts: list[str] = []
    data_row_counter = 0

    for line in lines[first_data_idx:]:
        values_by_col: dict[int, str] = {}
        label_tokens: list[str] = []
        active_num_words: list[_Word] = []
        for word in line:
            all_col_hit = _nearest_col(word.x1, cols) if _is_numeric_token(word.text) else None
            if all_col_hit in note_col_set and _NOTE_REF_RE.match(word.text.strip()):
                continue
            col_hit = _nearest_col(word.x1, active_cols) if _is_numeric_token(word.text) else None
            if _is_numeric_token(word.text) and (
                word.x1 >= first_col_min_x or col_hit is not None or all_col_hit is not None
            ):
                active_num_words.append(word)
            if col_hit is not None:
                values_by_col[col_hit] = word.text.strip()
            elif word.x0 < first_col_min_x or (
                not values_by_col and not _is_numeric_token(word.text)
            ):
                label_tokens.append(word.text)

        # Proportional-font PDFs sometimes shift single-line Tj strings sideways; if x1
        # matching missed columns while exact trailing numeric count is present, align
        # trailing numeric tokens left-to-right against active columns and drop them from label.
        if values_by_col and len(values_by_col) < len(active_cols):
            trailing_nums = [
                w
                for w in line
                if _is_numeric_token(w.text)
            ]
            if len(trailing_nums) >= len(active_cols):
                chosen = trailing_nums[-len(active_cols) :]
                if len(trailing_nums) >= len(cols) and note_col_set:
                    chosen_all = trailing_nums[-len(cols) :]
                    chosen = [chosen_all[i] for i in keep_indices]
                    label_end_x = chosen_all[0].x0
                else:
                    label_end_x = chosen[0].x0
                values_by_col = {i: w.text.strip() for i, w in enumerate(chosen)}
                label_tokens = [
                    w.text for w in line if w.x0 < label_end_x and not (
                        _is_numeric_token(w.text) and w in chosen
                    )
                ]
        elif (
            len(active_num_words) == len(active_cols)
            and len(values_by_col) == len(active_cols)
        ):
            pass

        raw_label = " ".join(label_tokens).strip(" .:")
        if not values_by_col:
            # Track wrapped description continuation lines (ignore headings & page markers).
            if (
                raw_label
                and not _SECTION_ONLY_RE.match(raw_label)
                and not re.fullmatch(r"(?:page\s*)?\d+", raw_label, re.I)
            ):
                pending_label_parts.append(raw_label)
            else:
                pending_label_parts.clear()
            continue

        full_label = " ".join([*pending_label_parts, raw_label]).strip()
        pending_label_parts.clear()
        if not full_label or re.fullmatch(r"(?:page\s*)?\d+", full_label, re.I):
            continue

        data_row_counter += 1
        ref = SourceRef(file_name=file_name, page=page_num, row=data_row_counter)

        if mode == "TRIAL_BALANCE":
            assert dr_idx is not None and cr_idx is not None
            parts = full_label.split(None, 1)
            if (
                len(parts) == 2
                and re.match(r"^[A-Za-z0-9_-]{2,}$", parts[0])
                and any(ch.isdigit() for ch in parts[0])
            ):
                code, name = normalize_account_code(parts[0]), parts[1]
            else:
                code, name = synthetic_account_code(full_label), full_label
            if is_summary_row(code, name):
                continue
            dr_raw = values_by_col.get(dr_idx, "0")
            cr_raw = values_by_col.get(cr_idx, "0")
            if dr_raw.casefold().endswith(("dr", "cr")):
                dr_raw, _ = resolve_dr_cr_amount(dr_raw)
            if cr_raw.casefold().endswith(("dr", "cr")):
                _, cr_raw = resolve_dr_cr_amount(cr_raw)
            lr = build_ledger_row_from_texts(
                account_code=code,
                account_name=name,
                period=fallback_period,
                debit_text=dr_raw,
                credit_text=cr_raw,
                source_ref=ref,
                currency=default_currency,
                scale=default_scale,
            )
            rows_out.append(lr)
            exc_out.extend(lr.exceptions)
        else:
            if is_statement_subtotal_label(full_label) or is_summary_row("", full_label):
                continue
            for p_col, period_label in period_cols:
                raw_val = values_by_col.get(p_col)
                if raw_val is None:
                    continue
                norm = parse_messy_amount_text(raw_val)
                if not norm:
                    continue
                try:
                    Decimal(norm)
                except InvalidOperation:
                    continue
                lr = build_published_statement_row(
                    account_name=full_label,
                    period=period_label,
                    raw_amount_text=raw_val,
                    source_ref=ref,
                    currency=default_currency,
                    scale=default_scale,
                )
                rows_out.append(lr)
                exc_out.extend(lr.exceptions)

    return rows_out, exc_out, mode


_TEXT_NUMBER_RE = re.compile(
    r"(?:\(\s*[\d,₹Rs\.\s]+\s*\)"
    r"|[-−+]?\s*(?:₹|Rs\.?|INR|\$)?\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:Dr|Cr)\.?)?"
    r"|(?<=\s)(?:[-\u2013\u2014]|NIL|N/A)(?=\s|$))"
)
_NAMED_DATE_TOKEN_RE = re.compile(
    r"(?:\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*,?\s+\d{4}\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}\b)",
    re.IGNORECASE,
)


def _parse_text_lines(
    page_text: str,
    *,
    file_name: str,
    page_num: int,
    default_currency: Currency,
    default_scale: Scale,
    fallback_period: str,
) -> tuple[list[LedgerRow], list[AuditException], str | None]:
    """Tier-3 fallback for proportional-font single-stream aligned PDF text."""
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    if not lines:
        return [], [], None

    mode: str | None = None
    period_labels: list[str] = []
    header_line_idx = -1
    has_note_col = False
    for idx, ln in enumerate(lines[:15]):
        low = ln.casefold()
        if "debit" in low and "credit" in low:
            mode = "TRIAL_BALANCE"
            header_line_idx = idx
            has_note_col = bool(re.search(r"\bnotes?\b", low))
            break
    if mode is None:
        for idx, ln in enumerate(lines[:15]):
            found_fy = re.findall(
                r"(?:FY\s*\d{4}\s*[-/\u2013\u2014]\s*\d{2,4}"
                r"|FY\s*\d{2}\s*[-/\u2013\u2014]\s*\d{2}"
                r"|\b\d{4}\s*[-/\u2013\u2014]\s*\d{2}\b"
                r"|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
                ln,
                re.IGNORECASE,
            )
            if not found_fy:
                found_fy = _NAMED_DATE_TOKEN_RE.findall(ln)
            if found_fy:
                period_labels = [
                    canonicalize_period_label(parse_published_period_header(tok) or tok)
                    for tok in found_fy
                ]
                mode = "PUBLISHED_STATEMENT"
                header_line_idx = idx
                has_note_col = bool(re.search(r"\bnotes?\b", ln.casefold()))
                break

    if mode is None:
        return [], [], None

    rows_out: list[LedgerRow] = []
    exc_out: list[AuditException] = []
    for row_offset, ln in enumerate(lines[header_line_idx + 1 :], start=1):
        matches = list(_TEXT_NUMBER_RE.finditer(ln))
        if not matches:
            continue
        if mode == "TRIAL_BALANCE" and len(matches) >= 2:
            d_match, c_match = matches[-2], matches[-1]
            label_part = ln[: d_match.start()].strip()
            parts = label_part.split(None, 1)
            if (
                len(parts) == 2
                and re.match(r"^[A-Za-z0-9_-]{2,}$", parts[0])
                and any(ch.isdigit() for ch in parts[0])
            ):
                code, name = parts[0], parts[1]
            else:
                code, name = synthetic_account_code(label_part), label_part
            if not name or is_summary_row(code, name):
                continue
            ref = SourceRef(file_name=file_name, page=page_num, row=row_offset)
            dr_raw, cr_raw = d_match.group(0).strip(), c_match.group(0).strip()
            if dr_raw.casefold().endswith(("dr", "cr")):
                dr_raw, _ = resolve_dr_cr_amount(dr_raw)
            if cr_raw.casefold().endswith(("dr", "cr")):
                _, cr_raw = resolve_dr_cr_amount(cr_raw)
            lr = build_ledger_row_from_texts(
                account_code=normalize_account_code(code),
                account_name=name,
                period=fallback_period,
                debit_text=dr_raw,
                credit_text=cr_raw,
                source_ref=ref,
                currency=default_currency,
                scale=default_scale,
            )
            rows_out.append(lr)
            exc_out.extend(lr.exceptions)
        elif mode == "PUBLISHED_STATEMENT" and len(matches) >= len(period_labels):
            value_matches = matches[-len(period_labels) :]
            label_end = value_matches[0].start()
            if has_note_col and len(matches) >= len(period_labels) + 1:
                note_candidate = matches[-len(period_labels) - 1]
                if re.fullmatch(r"\d{1,2}(?:\.\d+)?", note_candidate.group(0).strip()):
                    label_end = note_candidate.start()
            label_part = ln[:label_end].strip(" .:")
            if (
                not label_part
                or re.fullmatch(r"(?:page\s*)?\d+", label_part, re.IGNORECASE)
                or is_statement_subtotal_label(label_part)
                or is_summary_row("", label_part)
            ):
                continue
            for p_idx, m in enumerate(value_matches):
                ref = SourceRef(file_name=file_name, page=page_num, row=row_offset)
                lr = build_published_statement_row(
                    account_name=label_part,
                    period=period_labels[p_idx],
                    raw_amount_text=m.group(0).strip(),
                    source_ref=ref,
                    currency=default_currency,
                    scale=default_scale,
                )
                rows_out.append(lr)
                exc_out.extend(lr.exceptions)

    return rows_out, exc_out, mode


def ingest_pdf(path: Path) -> IngestResult:
    """Ingest a digital Trial Balance or Published Financial Statement PDF."""
    file_name = path.name
    all_rows: list[LedgerRow] = []
    all_exceptions: list[AuditException] = []
    detected_mode: str | None = None
    doc_scale = Scale.UNITS
    doc_currency = Currency.INR
    total_non_ws_chars = 0
    pages_scanned = 0
    saw_non_empty_table = False
    found_period_headers = False
    found_dr_cr_headers = False
    fallback_period = "FY2025-26"

    with pdfplumber.open(str(path)) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            pages_scanned += 1
            page_text = page.extract_text() or ""
            tables = page.extract_tables() or []
            total_non_ws_chars += len("".join(page_text.split()))
            if re.search(
                r"\b(?:FY\s*\d{2}|20\d{2}|19\d{2}|31[\s\./-]+(?:03|mar))",
                page_text,
                re.IGNORECASE,
            ):
                found_period_headers = True
            if re.search(r"\bdebit\b", page_text, re.I) and re.search(
                r"\bcredit\b", page_text, re.I
            ):
                found_dr_cr_headers = True
            for tbl in tables:
                if any(_clean_cell(c) for row in tbl for c in row):
                    saw_non_empty_table = True
            if not page_text.strip() and not saw_non_empty_table:
                continue

            page_scale = detect_scale_from_text(page_text)
            if page_scale is not Scale.UNITS:
                doc_scale = page_scale
            if page_num == 1:
                doc_currency = detect_currency_from_text(page_text)
                fy_hit = re.search(
                    r"(FY\s*\d{4}\s*[-/\u2013\u2014]\s*\d{2,4})", page_text, re.IGNORECASE
                )
                if fy_hit is not None:
                    fallback_period = canonicalize_period_label(fy_hit.group(1))

            # Pick the candidate with the most valid financial rows
            # (tie-break: Tier 1 ruled > Tier 3 word-coords > Tier 2 text > layout lines).
            candidates: list[
                tuple[int, int, list[LedgerRow], list[AuditException], str | None]
            ] = []

            # Tier 1: standard ruled/bordered tables.
            t1_rows: list[LedgerRow] = []
            t1_exc: list[AuditException] = []
            t1_mode: str | None = None
            for tbl in tables:
                t_rows, t_exc, t_mode = _parse_table_rows(
                    tbl,
                    file_name=file_name,
                    page_num=page_num,
                    default_currency=doc_currency,
                    default_scale=doc_scale,
                    fallback_period=fallback_period,
                )
                if t_rows:
                    if t_mode is not None and t1_mode is None:
                        t1_mode = t_mode
                    t1_rows.extend(t_rows)
                    t1_exc.extend(t_exc)
            if t1_rows:
                candidates.append((len(t1_rows), 4, t1_rows, t1_exc, t1_mode))

            if page_text.strip():
                has_tb_text_header = any(
                    "debit" in ln.casefold() and "credit" in ln.casefold()
                    for ln in page_text.splitlines()[:10]
                )
                # Tier 2: integrity-guarded text-strategy borderless tables.
                t2_rows: list[LedgerRow] = []
                t2_exc: list[AuditException] = []
                t2_mode: str | None = None
                text_tables = (
                    page.extract_tables(table_settings=_BORDERLESS_TABLE_SETTINGS) or []
                )
                for tbl in text_tables:
                    if not _table_cells_look_intact(tbl):
                        continue
                    t_rows, t_exc, t_mode = _parse_table_rows(
                        tbl,
                        file_name=file_name,
                        page_num=page_num,
                        default_currency=doc_currency,
                        default_scale=doc_scale,
                        fallback_period=fallback_period,
                    )
                    if has_tb_text_header and t_mode == "PUBLISHED_STATEMENT":
                        continue
                    if t_rows:
                        if t_mode is not None and t2_mode is None:
                            t2_mode = t_mode
                        t2_rows.extend(t_rows)
                        t2_exc.extend(t_exc)
                if t2_rows:
                    candidates.append((len(t2_rows), 2, t2_rows, t2_exc, t2_mode))

                # Tier 3a: generic word-coordinate layout reconstruction.
                w_rows, w_exc, w_mode = _extract_via_word_coordinates(
                    page,
                    file_name=file_name,
                    page_num=page_num,
                    default_currency=doc_currency,
                    default_scale=doc_scale,
                    fallback_period=fallback_period,
                )
                if w_rows:
                    candidates.append((len(w_rows), 3, w_rows, w_exc, w_mode))

                # Tier 3b: proportional-font single-stream layout-text line parser.
                layout_text = page.extract_text(layout=True) or page_text
                l_rows, l_exc, l_mode = _parse_text_lines(
                    layout_text,
                    file_name=file_name,
                    page_num=page_num,
                    default_currency=doc_currency,
                    default_scale=doc_scale,
                    fallback_period=fallback_period,
                )
                if l_rows:
                    candidates.append((len(l_rows), 1, l_rows, l_exc, l_mode))

            if candidates:
                candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
                _count, _prio, best_rows, best_exc, best_mode = candidates[0]
                if best_mode is not None and detected_mode is None:
                    detected_mode = best_mode
                all_rows.extend(best_rows)
                all_exceptions.extend(best_exc)

    if total_non_ws_chars < 20 and not saw_non_empty_table:
        from balanciv.engine.ingest.ocr_pdf import run_scanned_pdf_ocr

        return run_scanned_pdf_ocr(
            path,
            parse_table_fn=_parse_table_rows,
            extract_word_coords_fn=_extract_via_word_coordinates,
        )
    if not all_rows:
        raise ValueError(
            "Could not extract financial line items from PDF "
            f"(pages={pages_scanned}, text_chars={total_non_ws_chars}, "
            f"period_headers_found={found_period_headers}, "
            f"debit_credit_headers_found={found_dr_cr_headers}). "
            "Ensure the PDF contains a clear Trial Balance or comparative "
            "financial statement table."
        )

    final_mode: DocumentMode = (
        "PUBLISHED_STATEMENT"
        if detected_mode == "PUBLISHED_STATEMENT"
        else "TRIAL_BALANCE"
    )
    return IngestResult(
        rows=tuple(all_rows),
        exceptions=tuple(all_exceptions),
        source_format="PDF",
        document_mode=final_mode,
        detected_scale=doc_scale,
    )


__all__ = ["SCANNED_PDF_ERROR", "ingest_pdf"]
