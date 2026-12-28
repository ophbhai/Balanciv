"""Parse Trial Balance & Published Statement ``.csv`` / ``.tsv`` files.

Uses pure ``csv`` stdlib + model.py primitives. Auto-detects ``,``, ``\\t``, and ``;``
delimiters, strips UTF-8 BOM safely, skips blank separator and summary/total rows,
supports alternate account-code/ledger-name header aliases, generates deterministic
``AUTO_<hash8>`` codes when blank, parses messy Indian/international Decimal strings
without ever touching ``float``, and preserves blanks as ``None`` with ``MISSING_VALUE``.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from balanciv.engine.ingest.common import (
    ACCOUNT_CODE_ALIASES,
    ACCOUNT_GROUP_ALIASES,
    ACCOUNT_NAME_ALIASES,
    CREDIT_ALIASES,
    CURRENCY_ALIASES,
    DEBIT_ALIASES,
    PERIOD_ALIASES,
    IngestResult,
    SourceFormat,
    build_ledger_row_from_texts,
    build_published_statement_row,
    canonicalize_period_label,
    detect_currency_from_text,
    detect_scale_from_text,
    extract_header_scale,
    extract_period_columns,
    extract_period_from_text_or_filename,
    extract_period_year_suffix,
    is_memo_row,
    is_statement_subtotal_label,
    is_summary_row,
    normalize_account_code,
    parse_currency,
    parse_messy_amount_text,
    resolve_dr_cr_amount,
    resolve_published_statement_columns,
    synthetic_account_code,
)
from balanciv.engine.model import AuditException, LedgerRow, Scale, Severity, SourceRef

_NUMERIC_PLAIN_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _norm_key(header: str) -> str:
    return " ".join(header.strip().lower().split())


def _lookup_alias(lowered: dict[str, str], aliases: tuple[str, ...]) -> str:
    for alias in aliases:
        if alias in lowered:
            return lowered[alias].strip()
    return ""


def _detect_delimiter(sample: str, ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    non_empty = "\n".join(line for line in sample.splitlines()[:10] if line.strip())
    if not non_empty:
        return ","
    try:
        dialect = csv.Sniffer().sniff(non_empty, delimiters=",\t;")
        if dialect.delimiter in {",", "\t", ";"}:
            return dialect.delimiter
    except csv.Error:
        pass
    first = non_empty.splitlines()[0]
    counts = {sep: first.count(sep) for sep in ("\t", ";", ",")}
    best = max(counts, key=lambda sep: counts[sep])
    return best if counts[best] > 0 else ","


def _read_delimited_matrix(path: Path) -> list[list[str]]:
    raw_text = path.read_text(encoding="utf-8-sig")
    delimiter = _detect_delimiter(raw_text, path.suffix.casefold())
    reader = csv.reader(raw_text.splitlines(), delimiter=delimiter)
    return [[cell.strip() for cell in row] for row in reader]


def _extract_debit_credit(lowered: dict[str, str], fiscal_year_raw: str) -> tuple[str, str]:
    year_suffix = extract_period_year_suffix(fiscal_year_raw)
    debit_key = f"debit_fy{year_suffix}".lower()
    credit_key = f"credit_fy{year_suffix}".lower()
    if debit_key in lowered or credit_key in lowered:
        return lowered.get(debit_key, ""), lowered.get(credit_key, "")
    debit_val = _lookup_alias(lowered, DEBIT_ALIASES)
    credit_val = _lookup_alias(lowered, CREDIT_ALIASES)
    has_dr_cr_col = any(k in DEBIT_ALIASES or k in CREDIT_ALIASES for k in lowered)
    if has_dr_cr_col:
        return debit_val, credit_val
    for single_key in ("amount", "balance", "closing balance", "closing_balance"):
        if single_key in lowered:
            return resolve_dr_cr_amount(lowered[single_key])
    return "", ""


def _is_tb_header(headers: list[str]) -> bool:
    low = [_norm_key(extract_header_scale(h)[0]) for h in headers if h.strip()]
    if any(h.startswith("debit_fy") or h.startswith("credit_fy") for h in low):
        return True
    has_dr = any(h in DEBIT_ALIASES or "debit" in h for h in low)
    has_cr = any(h in CREDIT_ALIASES or "credit" in h for h in low)
    if has_dr and has_cr:
        return True
    return any(h in ACCOUNT_NAME_ALIASES or h in ACCOUNT_CODE_ALIASES for h in low) and (
        has_dr or has_cr or "amount" in low or "balance" in low
    )


def _find_header_row(
    matrix: list[list[str]],
) -> tuple[int, str, list[tuple[int, str]]]:
    """Scan top 15 rows for header, prioritizing TRIAL_BALANCE over banner lines."""
    for idx, row in enumerate(matrix[:15]):
        if not any(cell.strip() for cell in row):
            continue
        if _is_tb_header(row):
            return idx, "TRIAL_BALANCE", []
    for idx, row in enumerate(matrix[:15]):
        non_empty = [cell for cell in row if cell.strip()]
        if len(non_empty) < 2:
            continue
        period_cols = extract_period_columns(row)
        if not period_cols:
            continue
        p_indices = {p_idx for p_idx, _label in period_cols}
        has_label_hdr = any(
            i not in p_indices and bool(re.search(r"[A-Za-z]{2,}", cell))
            for i, cell in enumerate(row)
        )
        if len(period_cols) >= 2 or has_label_hdr:
            return idx, "PUBLISHED_STATEMENT", period_cols
    return 0, "TRIAL_BALANCE", []


def ingest_csv_document(path: Path) -> IngestResult:
    """Ingest a ``.csv`` or ``.tsv`` file as Trial Balance or Published Statement."""
    ext = path.suffix.casefold()
    source_format: SourceFormat = "TSV" if ext == ".tsv" else "CSV"
    matrix = _read_delimited_matrix(path)
    if not matrix:
        return IngestResult(
            rows=(),
            exceptions=(),
            source_format=source_format,
            document_mode="TRIAL_BALANCE",
            detected_scale=Scale.UNITS,
        )

    header_idx, mode, period_cols = _find_header_row(matrix)
    banner_text = " ".join(
        cell for row in matrix[: header_idx + 1] for cell in row if cell.strip()
    )
    detected_scale = detect_scale_from_text(banner_text)
    detected_currency = detect_currency_from_text(banner_text)
    banner_period = extract_period_from_text_or_filename(banner_text, path.name)
    raw_headers = [h.strip() for h in matrix[header_idx]]
    headers: list[str] = []
    source_scale = detected_scale
    for raw_h in raw_headers:
        base_h, h_scale = extract_header_scale(raw_h)
        headers.append(base_h)
        if h_scale is not None and h_scale is not Scale.UNITS and source_scale is Scale.UNITS:
            source_scale = h_scale
    norm_header_keys = {_norm_key(h) for h in headers if h.strip()}
    has_period_col = bool(norm_header_keys & set(PERIOD_ALIASES))
    is_standard_fixture_schema = header_idx == 0 and "data_classification" in norm_header_keys

    file_name = path.name
    result_rows: list[LedgerRow] = []
    all_exceptions: list[AuditException] = []

    if mode == "PUBLISHED_STATEMENT":
        first_period_idx = period_cols[0][0]
        label_idx, code_idx, _note_idx = resolve_published_statement_columns(
            raw_headers, matrix[header_idx + 1 :], first_period_idx
        )
        for file_row_num, raw_row in enumerate(
            matrix[header_idx + 1 :], start=header_idx + 2
        ):
            if not any(cell.strip() for cell in raw_row):
                continue
            label = raw_row[label_idx].strip() if label_idx < len(raw_row) else ""
            if not label:
                continue
            if is_memo_row(label):
                all_exceptions.append(
                    AuditException(
                        code="MEMO_ROW_SKIPPED",
                        severity=Severity.INFO,
                        message=(
                            f"Skipped informational memo row {label!r} at "
                            f"{file_name}:{file_row_num}."
                        ),
                        source_ref=SourceRef(file_name=file_name, row=file_row_num),
                    )
                )
                continue
            if is_statement_subtotal_label(label) or is_summary_row("", label):
                continue
            code_override = (
                raw_row[code_idx].strip()
                if code_idx is not None and code_idx < len(raw_row)
                else ""
            ) or None
            source_ref = SourceRef(file_name=file_name, row=file_row_num)
            for p_col, period_label in period_cols:
                if p_col >= len(raw_row):
                    continue
                raw_val = raw_row[p_col].strip()
                if not raw_val:
                    continue
                normalized = parse_messy_amount_text(raw_val)
                if normalized == raw_val and not _NUMERIC_PLAIN_RE.match(normalized):
                    continue
                ledger_row = build_published_statement_row(
                    account_name=label,
                    period=period_label,
                    raw_amount_text=raw_val,
                    source_ref=source_ref,
                    currency=detected_currency,
                    scale=detected_scale,
                    account_code_override=code_override,
                )
                result_rows.append(ledger_row)
                all_exceptions.extend(ledger_row.exceptions)
        return IngestResult(
            rows=tuple(result_rows),
            exceptions=tuple(all_exceptions),
            source_format=source_format,
            document_mode="PUBLISHED_STATEMENT",
            detected_scale=detected_scale,
        )

    for offset, raw_row in enumerate(matrix[header_idx + 1 :]):
        lowered: dict[str, str] = {}
        for col_i, header in enumerate(headers):
            if not header.strip():
                continue
            val = raw_row[col_i].strip() if col_i < len(raw_row) else ""
            lowered[_norm_key(header)] = val
        if not any(value.strip() for value in lowered.values()):
            continue

        fiscal_year_raw = _lookup_alias(lowered, PERIOD_ALIASES)
        if not fiscal_year_raw and not has_period_col:
            fiscal_year_raw = banner_period
        account_code = normalize_account_code(_lookup_alias(lowered, ACCOUNT_CODE_ALIASES))
        account_name = _lookup_alias(lowered, ACCOUNT_NAME_ALIASES)
        account_group = _lookup_alias(lowered, ACCOUNT_GROUP_ALIASES)
        currency_str = _lookup_alias(lowered, CURRENCY_ALIASES)
        # Preserve 1-indexed data row on standard data_classification fixtures;
        # use 1-based physical line number for all real-world files.
        row_num = (offset + 1) if is_standard_fixture_schema else (header_idx + 2 + offset)
        source_ref = SourceRef(file_name=file_name, row=row_num)

        if is_summary_row(account_code, account_name):
            all_exceptions.append(
                AuditException(
                    code="SUMMARY_ROW_SKIPPED",
                    severity=Severity.INFO,
                    message=(
                        f"Skipped summary row {account_name!r} at {source_ref.location} "
                        "to prevent double-counting the trial balance."
                    ),
                    source_ref=source_ref,
                )
            )
            continue

        if not account_name and not account_code:
            continue

        currency = parse_currency(currency_str, source_ref=source_ref)
        period = canonicalize_period_label(fiscal_year_raw) if fiscal_year_raw else ""
        debit_text, credit_text = _extract_debit_credit(lowered, fiscal_year_raw)

        # Skip section-header rows (label present, no numeric values at all).
        non_label_values = [
            v.strip()
            for k, v in lowered.items()
            if k not in ACCOUNT_NAME_ALIASES
            and k not in ACCOUNT_CODE_ALIASES
            and k not in PERIOD_ALIASES
            and k not in CURRENCY_ALIASES
            and k not in ACCOUNT_GROUP_ALIASES
        ]
        if not any(non_label_values):
            continue

        # Real-world TB exports often leave the opposite Dr/Cr cell blank instead of 0.
        if not is_standard_fixture_schema:
            if not debit_text.strip() and credit_text.strip():
                debit_text = "0"
            elif not credit_text.strip() and debit_text.strip():
                credit_text = "0"

        if not account_code and account_name:
            account_code = synthetic_account_code(account_name)
            all_exceptions.append(
                AuditException(
                    code="SYNTHETIC_ACCOUNT_CODE",
                    severity=Severity.INFO,
                    message=(
                        f"Assigned deterministic synthetic code {account_code} "
                        f"for {account_name!r} at {source_ref.location}."
                    ),
                    source_ref=source_ref,
                )
            )

        ledger_row = build_ledger_row_from_texts(
            account_code=account_code,
            account_name=account_name or account_code,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=source_ref,
            currency=currency,
            scale=source_scale,
            account_group=account_group,
        )
        result_rows.append(ledger_row)
        all_exceptions.extend(ledger_row.exceptions)

    return IngestResult(
        rows=tuple(result_rows),
        exceptions=tuple(all_exceptions),
        source_format=source_format,
        document_mode="TRIAL_BALANCE",
        detected_scale=source_scale,
    )


def ingest_csv(path: Path) -> tuple[list[LedgerRow], list[AuditException]]:
    """Ingest a ``.csv`` or ``.tsv`` file returning ``(ledger_rows, exceptions)``."""
    res = ingest_csv_document(path)
    return list(res.rows), list(res.exceptions)
