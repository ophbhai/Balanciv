"""Parse Tally / TallyPrime XML exports using stdlib ``xml.etree.ElementTree``.

Supports case-insensitive tag matching across all 4 standard Tally XML schemas:
1. ``<LedgerEntries>`` / ``<LedgerEntry>`` (Balanciv/TallyPrime multi-FY TB schema)
2. ``<DSPACCNAME>`` / ``<DSPACCINFO>`` (Tally Trial Balance Report export)
3. ``<TALLYMESSAGE>`` / ``<LEDGER>`` (Tally Master / Ledger export)
4. ``<ALLLEDGERENTRIES.LIST>`` / ``<LEDGERENTRIES.LIST>`` (Tally Voucher / Entry list)

No ``float`` ever touches an amount. Unsigned single-balance Tally amounts follow
Tally's sign convention (negative = Debit, positive = Credit); explicit ``Dr``/``Cr``
suffixes are routed via ``resolve_dr_cr_amount``.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET

from balanciv.engine.ingest.common import (
    build_ledger_row_from_texts,
    canonicalize_period_label,
    extract_period_from_text_or_filename,
    is_summary_row,
    parse_currency,
    parse_messy_amount_text,
    resolve_dr_cr_amount,
    synthetic_account_code,
)
from balanciv.engine.model import AuditException, Currency, LedgerRow, Scale, SourceRef

_FY_TAGS: tuple[tuple[str, str, str], ...] = (
    ("FY2024-25", "DEBIT_FY25", "CREDIT_FY25"),
    ("FY2025-26", "DEBIT_FY26", "CREDIT_FY26"),
)
_DR_CR_RE = re.compile(r"\b(DR|CR)\.?$", re.IGNORECASE)


def _local_upper(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", maxsplit=1)[1].upper()
    if ":" in tag:
        return tag.rsplit(":", maxsplit=1)[1].upper()
    return tag.upper()


def _child_text(element: ET.Element, *tag_names: str) -> str:
    targets = {name.upper() for name in tag_names}
    for child in element:
        if _local_upper(child.tag) in targets:
            return (child.text or "").strip()
    return ""


def _descendant_text(element: ET.Element, *tag_names: str) -> str:
    targets = {name.upper() for name in tag_names}
    for node in element.iter():
        if _local_upper(node.tag) in targets and node.text and node.text.strip():
            return node.text.strip()
    return ""


def _attr_ci(element: ET.Element, name: str) -> str:
    target = name.upper()
    for key, val in element.attrib.items():
        if key.upper() == target:
            return val.strip()
    return ""


def _strip_zeros(dec: Decimal) -> str:
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _tally_signed_to_dr_cr(raw: str) -> tuple[str, str]:
    """Convert Tally amount (negative=Debit, positive=Credit, or Dr/Cr suffix)."""
    cleaned = raw.strip()
    if not cleaned:
        return "0", "0"
    if _DR_CR_RE.search(cleaned):
        return resolve_dr_cr_amount(cleaned)
    normalized = parse_messy_amount_text(cleaned)
    if not normalized or normalized == "0":
        return "0", "0"
    try:
        dec = Decimal(normalized)
    except InvalidOperation:
        return cleaned, ""
    if dec < 0:
        return _strip_zeros(-dec), "0"
    return "0", _strip_zeros(dec)


def _abs_amount_text(raw: str) -> str:
    normalized = parse_messy_amount_text(raw)
    if not normalized:
        return "0"
    try:
        dec = Decimal(normalized)
    except InvalidOperation:
        return normalized
    return _strip_zeros(abs(dec))


def _detect_document_period(root: ET.Element, file_name: str = "") -> str:
    for tag in (
        "SVTODATE",
        "TODATE",
        "ENDINGAT",
        "SVFROMDATE",
        "PERIOD",
        "FINANCIALYEAR",
        "FISCALYEAR",
    ):
        raw = _descendant_text(root, tag)
        if raw:
            return canonicalize_period_label(raw)
    return extract_period_from_text_or_filename("", file_name)


def _detect_document_currency(root: ET.Element, file_name: str) -> Currency:
    raw = _descendant_text(root, "BASECURRENCY", "CURRENCY")
    if raw:
        try:
            return parse_currency(raw, source_ref=SourceRef(file_name=file_name, row=1))
        except ValueError:
            return Currency.INR
    return Currency.INR


def _parse_ledger_entries_schema(
    ledger_entries: ET.Element, file_name: str
) -> tuple[list[LedgerRow], list[AuditException]]:
    result_rows: list[LedgerRow] = []
    all_exceptions: list[AuditException] = []
    entries = [c for c in ledger_entries if _local_upper(c.tag) == "LEDGERENTRY"]
    for row_idx, entry in enumerate(entries, start=1):
        code = _child_text(entry, "CODE", "ACCOUNT_CODE", "LEDGERCODE")
        name = _child_text(entry, "NAME", "ACCOUNT_NAME", "LEDGERNAME")
        currency_text = _child_text(entry, "CURRENCY")
        source_ref = SourceRef(file_name=file_name, row=row_idx)
        if is_summary_row(code, name):
            continue
        currency = parse_currency(currency_text, source_ref=source_ref)
        resolved_code = code or (synthetic_account_code(name) if name else "")
        for period, debit_tag, credit_tag in _FY_TAGS:
            debit_text = _child_text(entry, debit_tag)
            credit_text = _child_text(entry, credit_tag)
            if not debit_text and not credit_text:
                continue
            ledger_row = build_ledger_row_from_texts(
                account_code=resolved_code,
                account_name=name or resolved_code,
                period=period,
                debit_text=debit_text,
                credit_text=credit_text,
                source_ref=source_ref,
                currency=currency,
                scale=Scale.UNITS,
            )
            result_rows.append(ledger_row)
            all_exceptions.extend(ledger_row.exceptions)
    return result_rows, all_exceptions


def _parse_dsp_tb_schema(
    root: ET.Element, file_name: str
) -> tuple[list[LedgerRow], list[AuditException]]:
    """Parse Tally TB report (<DSPACCNAME><DSPDISPNAME> + <DSPACCINFO>)."""
    period = _detect_document_period(root, file_name)
    currency = _detect_document_currency(root, file_name)
    rows: list[LedgerRow] = []
    exceptions: list[AuditException] = []

    pairs: list[tuple[str, ET.Element]] = []
    for parent in root.iter():
        children = list(parent)
        idx = 0
        while idx < len(children):
            elem = children[idx]
            if _local_upper(elem.tag) == "DSPACCNAME":
                name = _descendant_text(elem, "DSPDISPNAME", "NAME")
                if (
                    name
                    and idx + 1 < len(children)
                    and _local_upper(children[idx + 1].tag) == "DSPACCINFO"
                ):
                    pairs.append((name, children[idx + 1]))
                    idx += 2
                    continue
            idx += 1

    for row_idx, (name, info) in enumerate(pairs, start=1):
        if is_summary_row("", name):
            continue
        dr_raw = _descendant_text(info, "DSPCLDRAMTA", "DSPDRAMT", "DSPDRAMTA")
        cr_raw = _descendant_text(info, "DSPCLCRAMTA", "DSPCRAMT", "DSPCRAMTA")
        if dr_raw or cr_raw:
            debit_text = _abs_amount_text(dr_raw) if dr_raw else "0"
            credit_text = _abs_amount_text(cr_raw) if cr_raw else "0"
        else:
            single_raw = _descendant_text(info, "DSPCLAMTA", "DSPCLAMT", "DSPOPAMTA", "DSPOPAMT")
            if not single_raw:
                continue
            debit_text, credit_text = _tally_signed_to_dr_cr(single_raw)

        ref = SourceRef(file_name=file_name, row=row_idx)
        row = build_ledger_row_from_texts(
            account_code=synthetic_account_code(name),
            account_name=name,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=ref,
            currency=currency,
            scale=Scale.UNITS,
        )
        rows.append(row)
        exceptions.extend(row.exceptions)
    return rows, exceptions


def _parse_tally_ledger_masters_schema(
    root: ET.Element, file_name: str
) -> tuple[list[LedgerRow], list[AuditException]]:
    """Parse Tally Master export (<TALLYMESSAGE><LEDGER NAME="...">)."""
    period = _detect_document_period(root, file_name)
    currency = _detect_document_currency(root, file_name)
    rows: list[LedgerRow] = []
    exceptions: list[AuditException] = []

    ledgers = [elem for elem in root.iter() if _local_upper(elem.tag) == "LEDGER"]
    for row_idx, ledger in enumerate(ledgers, start=1):
        name = _attr_ci(ledger, "NAME") or _descendant_text(ledger, "NAME")
        if not name or is_summary_row("", name):
            continue
        code = _child_text(ledger, "LEDGERCODE", "CODE", "ALIAS") or synthetic_account_code(name)
        bal_raw = (
            _child_text(ledger, "CLOSINGBALANCE")
            or _child_text(ledger, "OPENINGBALANCE")
            or _child_text(ledger, "BALANCE")
        )
        if not bal_raw:
            continue
        debit_text, credit_text = _tally_signed_to_dr_cr(bal_raw)
        ref = SourceRef(file_name=file_name, row=row_idx)
        row = build_ledger_row_from_texts(
            account_code=code,
            account_name=name,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=ref,
            currency=currency,
            scale=Scale.UNITS,
        )
        rows.append(row)
        exceptions.extend(row.exceptions)
    return rows, exceptions


def _parse_voucher_entries_schema(
    root: ET.Element, file_name: str
) -> tuple[list[LedgerRow], list[AuditException]]:
    """Parse Tally Voucher/Entry lists by summing Decimal amounts per (period, ledger)."""
    default_period = _detect_document_period(root, file_name)
    currency = _detect_document_currency(root, file_name)

    entry_items: list[tuple[str, str, Decimal, int]] = []
    vouchers = [elem for elem in root.iter() if _local_upper(elem.tag) == "VOUCHER"]
    entry_counter = 0

    def _collect_entry_list(container: ET.Element, period_label: str) -> None:
        nonlocal entry_counter
        all_list = [
            node for node in container.iter() if _local_upper(node.tag) == "ALLLEDGERENTRIES.LIST"
        ]
        target_nodes = all_list or [
            node for node in container.iter() if _local_upper(node.tag) == "LEDGERENTRIES.LIST"
        ]
        for node in target_nodes:
            entry_counter += 1
            name = _child_text(node, "LEDGERNAME", "NAME")
            amt_raw = _child_text(node, "AMOUNT")
            if not name or not amt_raw or is_summary_row("", name):
                continue
            if _DR_CR_RE.search(amt_raw):
                dr_s, cr_s = resolve_dr_cr_amount(amt_raw)
                signed = Decimal(cr_s or "0") - Decimal(dr_s or "0")
            else:
                norm = parse_messy_amount_text(amt_raw)
                if not norm:
                    continue
                try:
                    signed = Decimal(norm)
                except InvalidOperation:
                    continue
                deemed_pos = _child_text(node, "ISDEEMEDPOSITIVE").casefold()
                if deemed_pos == "yes" and signed > 0:
                    signed = -signed
                elif deemed_pos == "no" and signed < 0:
                    signed = -signed
            entry_items.append((period_label, name, signed, entry_counter))

    if vouchers:
        for voucher in vouchers:
            date_raw = _child_text(voucher, "DATE", "EFFECTIVEDATE")
            period_label = canonicalize_period_label(date_raw) if date_raw else default_period
            _collect_entry_list(voucher, period_label)
    else:
        _collect_entry_list(root, default_period)

    totals: dict[tuple[str, str], Decimal] = {}
    first_row: dict[tuple[str, str], int] = {}
    for period_label, name, signed, row_idx in entry_items:
        key = (period_label, name)
        totals[key] = totals.get(key, Decimal("0")) + signed
        first_row.setdefault(key, row_idx)

    rows: list[LedgerRow] = []
    exceptions: list[AuditException] = []
    for (period_label, name), net in totals.items():
        if net < 0:
            debit_text, credit_text = _strip_zeros(-net), "0"
        else:
            debit_text, credit_text = "0", _strip_zeros(net)
        ref = SourceRef(file_name=file_name, row=first_row[(period_label, name)])
        row = build_ledger_row_from_texts(
            account_code=synthetic_account_code(name),
            account_name=name,
            period=period_label,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=ref,
            currency=currency,
            scale=Scale.UNITS,
        )
        rows.append(row)
        exceptions.extend(row.exceptions)
    return rows, exceptions


_GENERIC_NAME_TAGS = ("NAME", "LEDGERNAME", "ACCOUNTNAME", "ACCOUNT", "PARTICULARS")
_GENERIC_DR_TAGS = ("DEBIT", "DR", "DEBITAMOUNT", "CLOSINGDEBIT")
_GENERIC_CR_TAGS = ("CREDIT", "CR", "CREDITAMOUNT", "CLOSINGCREDIT")
_GENERIC_BAL_TAGS = ("CLOSINGBALANCE", "OPENINGBALANCE", "BALANCE", "AMOUNT")


def _parse_generic_xml_schema(
    root: ET.Element, file_name: str
) -> tuple[list[LedgerRow], list[AuditException]]:
    """Fallback parser for repeating generic XML ledger/account elements."""
    period = _detect_document_period(root, file_name)
    currency = _detect_document_currency(root, file_name)
    rows: list[LedgerRow] = []
    exceptions: list[AuditException] = []
    row_idx = 0

    for elem in root.iter():
        if elem is root:
            continue
        name = (
            _attr_ci(elem, "NAME")
            or _attr_ci(elem, "LEDGERNAME")
            or _child_text(elem, *_GENERIC_NAME_TAGS)
        )
        if not name or is_summary_row("", name):
            continue
        dr_raw = _child_text(elem, *_GENERIC_DR_TAGS) or _attr_ci(elem, "DEBIT")
        cr_raw = _child_text(elem, *_GENERIC_CR_TAGS) or _attr_ci(elem, "CREDIT")
        bal_raw = _child_text(elem, *_GENERIC_BAL_TAGS) or _attr_ci(elem, "BALANCE")
        if not (dr_raw or cr_raw or bal_raw):
            continue
        row_idx += 1
        code = (
            _child_text(elem, "CODE", "ACCOUNT_CODE", "LEDGERCODE")
            or _attr_ci(elem, "CODE")
            or synthetic_account_code(name)
        )
        if dr_raw or cr_raw:
            debit_text = _abs_amount_text(dr_raw) if dr_raw else "0"
            credit_text = _abs_amount_text(cr_raw) if cr_raw else "0"
        else:
            debit_text, credit_text = _tally_signed_to_dr_cr(bal_raw)
        ref = SourceRef(file_name=file_name, row=row_idx)
        row = build_ledger_row_from_texts(
            account_code=code,
            account_name=name,
            period=period,
            debit_text=debit_text,
            credit_text=credit_text,
            source_ref=ref,
            currency=currency,
            scale=Scale.UNITS,
        )
        rows.append(row)
        exceptions.extend(row.exceptions)
    return rows, exceptions


def ingest_tally_xml(path: Path) -> tuple[list[LedgerRow], list]:
    """Ingest any supported Tally / TallyPrime XML export schema."""
    tree = ET.parse(str(path))
    root = tree.getroot()
    file_name = path.name

    ledger_entries = next(
        (node for node in root.iter() if _local_upper(node.tag) == "LEDGERENTRIES"),
        None,
    )
    if ledger_entries is not None:
        return _parse_ledger_entries_schema(ledger_entries, file_name)

    tag_set = {_local_upper(node.tag) for node in root.iter()}
    if "DSPACCNAME" in tag_set and "DSPACCINFO" in tag_set:
        return _parse_dsp_tb_schema(root, file_name)
    if "LEDGER" in tag_set and (
        "TALLYMESSAGE" in tag_set
        or any(
            _descendant_text(n, "CLOSINGBALANCE", "OPENINGBALANCE", "BALANCE")
            for n in root.iter()
            if _local_upper(n.tag) == "LEDGER"
        )
    ):
        return _parse_tally_ledger_masters_schema(root, file_name)
    if "ALLLEDGERENTRIES.LIST" in tag_set or "LEDGERENTRIES.LIST" in tag_set:
        return _parse_voucher_entries_schema(root, file_name)

    generic_rows, generic_exc = _parse_generic_xml_schema(root, file_name)
    if generic_rows:
        return generic_rows, generic_exc

    sample_children = sorted({_local_upper(child.tag) for child in root})[:8]
    raise ValueError(
        f"{file_name}: Unrecognized Tally XML schema "
        f"(root=<{_local_upper(root.tag)}>, children={sample_children}). "
        "Expected <LedgerEntries>, <DSPACCNAME>/<DSPACCINFO>, "
        "<TALLYMESSAGE>/<LEDGER>, or <ALLLEDGERENTRIES.LIST>/<LEDGERENTRIES.LIST>."
    )
