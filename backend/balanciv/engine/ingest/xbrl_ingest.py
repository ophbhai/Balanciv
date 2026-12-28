"""Generic XBRL / iXBRL deterministic parser using CamelCase splitting & full mapper."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET

from balanciv.engine.ingest.common import (
    IngestResult,
    build_published_statement_row,
    canonicalize_period_label,
    is_statement_subtotal_label,
    parse_messy_amount_text,
    synthetic_account_code,
)
from balanciv.engine.mapping import map_account_to_line
from balanciv.engine.model import (
    AuditException,
    Currency,
    LedgerRow,
    NormalBalance,
    Scale,
    SourceRef,
)

# Standard default account codes for canonical targets (keeps Balance Sheet & P&L tidy).
_CANONICAL_DEFAULT_CODES: Mapping[str, tuple[str, NormalBalance]] = {
    "CASH_AND_CASH_EQUIVALENTS": ("1001", NormalBalance.DEBIT),
    "TRADE_RECEIVABLES": ("1101", NormalBalance.DEBIT),
    "INVENTORIES": ("1201", NormalBalance.DEBIT),
    "FIXED_ASSETS_PPE": ("1501", NormalBalance.DEBIT),
    "INTANGIBLE_ASSETS": ("1601", NormalBalance.DEBIT),
    "TRADE_PAYABLES": ("2001", NormalBalance.CREDIT),
    "BORROWINGS": ("2101", NormalBalance.CREDIT),
    "SHARE_CAPITAL": ("3001", NormalBalance.CREDIT),
    "RETAINED_EARNINGS": ("3101", NormalBalance.CREDIT),
    "REVENUE": ("4001", NormalBalance.CREDIT),
    "COST_OF_GOODS_SOLD": ("5001", NormalBalance.DEBIT),
    "EMPLOYEE_BENEFITS": ("5101", NormalBalance.DEBIT),
    "DEPRECIATION_AMORTIZATION": ("5201", NormalBalance.DEBIT),
    "INTEREST_EXPENSE": ("5301", NormalBalance.DEBIT),
    "TAX_EXPENSE": ("5401", NormalBalance.DEBIT),
    "OTHER_OPERATING_EXPENSES": ("5501", NormalBalance.DEBIT),
}

# Subtotal / summary XBRL concepts excluded from leaf aggregation so they are never
# double-counted or flagged as unmapped exceptions.
_XBRL_SUBTOTAL_CONCEPTS: frozenset[str] = frozenset(
    {
        "profitlossbeforetax",
        "profitbeforetax",
        "profitbeforeexceptional",
        "incomelossbeforetax",
        "profitlossbeforeexceptionalitemsandtax",
        "profitlossforperiod",
        "profitlossfortheyear",
        "profitloss",
        "profitfortheyear",
        "profitfortheperiod",
        "profitlossfromcontinuingoperations",
        "profitlossfromdiscontinuedoperations",
        "netincome",
        "netprofit",
        "totalincome",
        "totalrevenue",
        "totalexpenses",
        "totalcomprehensiveincome",
        "totalcomprehensiveincomeforperiod",
        "othercomprehensiveincome",
        "assets",
        "totalassets",
        "equityandliabilities",
        "totalequityandliabilities",
        "totalequity",
        "equity",
        "liabilities",
        "totalliabilities",
        "currentassets",
        "noncurrentassets",
        "totalcurrentassets",
        "totalnoncurrentassets",
        "currentliabilities",
        "noncurrentliabilities",
        "totalcurrentliabilities",
        "totalnoncurrentliabilities",
        "basicearningspershare",
        "dilutedearningspershare",
        "earningspershare",
    }
)

# Non-monetary, disclosure, per-share, ratio, count, and cash-flow summary XBRL tags
# (Balanciv computes Cash Flow and Ratios deterministically from P&L + Balance Sheet).
_XBRL_NON_MONETARY_HINTS = (
    "earningspershare",
    "basicearnings",
    "dilutedearnings",
    "numberofshares",
    "weightedaverage",
    "facevalue",
    "nominalvalue",
    "parvalue",
    "percentage",
    "currentratio",
    "quickratio",
    "debtequityratio",
    "debttoequityratio",
    "decimalplaces",
    "pershare",
    "nameofcompany",
    "companyname",
    "corporateidentitynumber",
    "rounding",
    "levelofrounding",
    "cashflow",
    "cashflowsfrom",
    "netcash",
    "disclosure",
)
_NON_MONETARY_UNIT_TOKENS = frozenset(
    {"shares", "pure", "pershare", "inrpershare", "usdpershare", "eurpershare", "gbppershare"}
)
_NON_MONETARY_WORD_RE = re.compile(r"\b(?:ratio|margin|date|cin|address)\b", re.IGNORECASE)

_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_CAMEL_SPLIT_1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_SPLIT_2 = re.compile(r"([a-z0-9])([A-Z])")
_DIMENSIONAL_TAGS = frozenset({"segment", "scenario", "explicitmember", "typedmember"})
_XBRL_NS_HINTS = (
    "xbrl.org",
    "in-bse",
    "in-capmkt",
    "ind-as",
    "ifrs-full",
    "us-gaap",
    "inlinexbrl",
)


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", maxsplit=1)[1]
    if ":" in tag:
        return tag.rsplit(":", maxsplit=1)[1]
    return tag


def split_camel_case(tag: str) -> str:
    """Split a CamelCase XBRL concept tag into clean human-readable words."""
    local = _local_name(tag).replace("_", " ").replace("-", " ").strip()
    step1 = _CAMEL_SPLIT_1.sub(r"\1 \2", local)
    step2 = _CAMEL_SPLIT_2.sub(r"\1 \2", step1)
    return " ".join(step2.split())


def is_xbrl_document(path: Path) -> bool:
    """Return True if an XML/XBRL/XHTML file is an XBRL or iXBRL instance document."""
    ext = path.suffix.casefold()
    if ext in {".xbrl", ".xhtml"}:
        return True
    try:
        head = path.read_text(encoding="utf-8-sig", errors="ignore")[:8192]
    except OSError:
        return False
    head_lower = head.casefold()
    if "<trialbalance" in head_lower or "<ledgerentries" in head_lower:
        return False
    if "<xbrl" in head_lower or ":xbrl" in head_lower or "nonfraction" in head_lower:
        return True
    return any(hint in head_lower for hint in _XBRL_NS_HINTS)


def _period_from_iso(end_iso: str) -> str:
    match = _ISO_RE.match(end_iso.strip())
    if match is None:
        return end_iso.strip()
    year_n, month_n, day_n = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        date(year_n, month_n, day_n)
    except ValueError:
        return end_iso.strip()
    if month_n == 3 and day_n == 31:
        return f"FY{year_n - 1}-{str(year_n)[-2:]}"
    return canonicalize_period_label(end_iso.strip())


def _parse_contexts(root: ET.Element) -> dict[str, tuple[str, bool]]:
    """Return ``{context_id: (canonical_period, is_dimensional)}``."""
    contexts: dict[str, tuple[str, bool]] = {}
    for elem in root.iter():
        if _local_name(elem.tag).casefold() != "context":
            continue
        ctx_id = elem.attrib.get("id")
        if not ctx_id:
            continue
        end_iso = ""
        is_dimensional = False
        for child in elem.iter():
            cname = _local_name(child.tag).casefold()
            if cname in _DIMENSIONAL_TAGS:
                is_dimensional = True
            if (
                not end_iso
                and cname in {"instant", "enddate"}
                and child.text
                and child.text.strip()
            ):
                end_iso = child.text.strip()
        if end_iso:
            contexts[ctx_id] = (_period_from_iso(end_iso), is_dimensional)
    return contexts


def _parse_units(root: ET.Element) -> dict[str, Currency | None]:
    """Map unit IDs to Currency, or ``None`` for non-monetary units (shares/pure/perShare)."""
    units: dict[str, Currency | None] = {}
    for elem in root.iter():
        if _local_name(elem.tag).casefold() != "unit":
            continue
        unit_id = elem.attrib.get("id")
        if not unit_id:
            continue
        uid_lower = unit_id.casefold()
        raw_measures = [
            child.text.strip().casefold()
            for child in elem.iter()
            if _local_name(child.tag).casefold() == "measure" and child.text
        ]
        # Skip dividend/denominator per-share units (e.g., INR / shares) and count units.
        if (
            any(tok in uid_lower for tok in _NON_MONETARY_UNIT_TOKENS)
            or len(raw_measures) > 1
            or any(
                tok in m
                for m in raw_measures
                for tok in ("shares", "pure", "pershare")
            )
        ):
            units[unit_id] = None
            continue
        resolved: Currency | None = None
        for m in raw_measures:
            token = m.rsplit(":", maxsplit=1)[-1].upper()
            try:
                resolved = Currency[token]
                break
            except KeyError:
                continue
        units[unit_id] = resolved
    return units


def ingest_xbrl(path: Path) -> IngestResult:
    """Ingest any XBRL or iXBRL instance document via generic CamelCase auto-mapping."""
    tree = ET.parse(str(path))
    root = tree.getroot()
    contexts = _parse_contexts(root)
    units = _parse_units(root)

    # Keyed by (period, concept_key) so base non-dimensional facts strictly replace
    # dimensional breakdowns without dropping distinct lines sharing a canonical target.
    selected: dict[tuple[str, str], tuple[bool, LedgerRow]] = {}
    exceptions: list[AuditException] = []
    file_name = path.name

    for idx, elem in enumerate(root.iter(), start=1):
        local = _local_name(elem.tag)
        if local.casefold() in {"context", "unit", "schemaref", "measure", "identifier"}:
            continue
        ctx_ref = elem.attrib.get("contextRef", "")
        if not ctx_ref:
            continue
        ctx_info = contexts.get(ctx_ref)
        if ctx_info is None:
            continue
        period, is_dimensional = ctx_info

        # Support iXBRL ix:nonFraction where concept name is in the `name` attribute.
        if local.casefold() == "nonfraction" and "name" in elem.attrib:
            raw_concept = _local_name(elem.attrib["name"])
        else:
            raw_concept = local
        concept_key = raw_concept.casefold()
        if concept_key in _XBRL_SUBTOTAL_CONCEPTS:
            continue
        human_preview = split_camel_case(raw_concept)
        if any(hint in concept_key for hint in _XBRL_NON_MONETARY_HINTS):
            continue
        if _NON_MONETARY_WORD_RE.search(human_preview):
            continue

        unit_ref = elem.attrib.get("unitRef", "")
        if any(tok in unit_ref.casefold() for tok in _NON_MONETARY_UNIT_TOKENS):
            continue
        if unit_ref and unit_ref in units:
            unit_currency = units[unit_ref]
            if unit_currency is None:
                continue
            currency = unit_currency
        elif unit_ref and units:
            continue
        else:
            currency = Currency.INR

        raw_text = ("".join(elem.itertext())).strip()
        if not raw_text:
            continue
        normalized = parse_messy_amount_text(raw_text)
        if not normalized:
            continue
        try:
            amount = Decimal(normalized)
        except InvalidOperation:
            continue
        if elem.attrib.get("sign") == "-":
            amount = -amount

        scale_attr = elem.attrib.get("scale", "").strip()
        if scale_attr:
            try:
                power = int(scale_attr)
                if power != 0:
                    amount = amount * Decimal(1).scaleb(power)
            except ValueError:
                pass

        human_label = split_camel_case(raw_concept)
        if not human_label or is_statement_subtotal_label(human_label):
            continue

        canonical, _conf, mapped_nb = map_account_to_line(human_label, None)
        if canonical is not None and canonical in _CANONICAL_DEFAULT_CODES:
            code, default_nb = _CANONICAL_DEFAULT_CODES[canonical]
            normal_balance = mapped_nb or default_nb
        else:
            code = synthetic_account_code(human_label)
            normal_balance = mapped_nb or NormalBalance.DEBIT

        dedupe = (period, concept_key)
        existing = selected.get(dedupe)
        # Prefer base non-dimensional context over axis/member breakdowns.
        if existing is not None:
            existing_dim, _existing_row = existing
            if not existing_dim or is_dimensional:
                continue

        source_ref = SourceRef(file_name=file_name, row=idx)
        ledger_row = build_published_statement_row(
            account_name=human_label,
            period=period,
            raw_amount_text=format(amount, "f"),
            source_ref=source_ref,
            currency=currency,
            scale=Scale.UNITS,
            account_code_override=code,
            normal_balance_override=normal_balance,
        )
        selected[dedupe] = (is_dimensional, ledger_row)

    rows = [entry[1] for entry in selected.values()]
    for row in rows:
        exceptions.extend(row.exceptions)

    return IngestResult(
        rows=tuple(rows),
        exceptions=tuple(exceptions),
        source_format="XBRL",
        document_mode="PUBLISHED_STATEMENT",
        detected_scale=Scale.UNITS,
    )


__all__ = ["ingest_xbrl", "is_xbrl_document", "split_camel_case"]
