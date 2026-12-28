"""Hardened Tally XML sanitiser and adapter (R06 + SEC-001, zero sign hardcoding)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from lxml import etree  # type: ignore[import-untyped]

from balanciv.errors import error_payload
from balanciv.extractors.models import ExtractionResult
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.router.format_router import detect_text_encoding

PARSER_NAME = "tally_xml_adapter"
PARSER_VERSION = "1.0"

_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)
# Invalid XML 1.0 character references (decimal and hex), excluding \t (9), \n (10), \r (13).
_INVALID_CHAR_REF_RE = re.compile(
    r"&#(?:0*(?:[0-8]|1[124-9]|2[0-9]|3[01])|x0*(?:[0-8bBcCeEfF]|1[0-9a-fA-F]));"
)
_RAW_CTRL_BYTES_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_UNSAFE_DTD_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class TallySecurityError(ValueError):
    """Raised when an XML payload attempts XXE, DTD, or entity expansion."""


def decode_tally(raw: bytes) -> tuple[bytes, dict[str, Any]]:
    """Decode & sanitise Tally XML bytes (R06), preserving exact raw SHA-256 metadata."""
    raw_sha = sha256_bytes(raw)
    detected = detect_text_encoding(raw) or "utf-8-sig"
    text: str | None = None
    used_enc = detected
    for enc in (detected, "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "cp1252"):
        try:
            text = raw.decode(enc)
            used_enc = enc
            break
        except (LookupError, UnicodeDecodeError):
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
        used_enc = "utf-8-replace"

    text = text.lstrip("\ufeff")
    decl_stripped = False
    if _XML_DECL_RE.match(text):
        text = _XML_DECL_RE.sub("", text, count=1)
        decl_stripped = True

    text, refs_stripped = _INVALID_CHAR_REF_RE.subn("", text)
    text, ctrl_stripped = _RAW_CTRL_BYTES_RE.subn("", text)

    clean_bytes = ('<?xml version="1.0" encoding="utf-8"?>' + text.lstrip()).encode("utf-8")
    meta: dict[str, Any] = {
        "raw_sha256": raw_sha,
        "detected_encoding": used_enc,
        "xml_decl_stripped": decl_stripped,
        "char_refs_stripped": refs_stripped,
        "raw_ctrl_stripped": ctrl_stripped,
    }
    return clean_bytes, meta


def safe_parse(raw: bytes) -> tuple[etree._Element, dict[str, Any]]:
    """Sanitise and strictly parse Tally XML blocking XXE, external entities & huge trees."""
    clean_bytes, meta = decode_tally(raw)
    if _UNSAFE_DTD_RE.search(clean_bytes):
        raise TallySecurityError("SEC-001: DOCTYPE/ENTITY declarations are forbidden in Tally XML.")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        load_dtd=False,
        recover=False,
    )
    root = etree.fromstring(clean_bytes, parser=parser)
    return root, meta


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", maxsplit=1)[-1]
    return tag


def _child_text(element: etree._Element, target: str) -> str:
    target_cf = target.casefold()
    for child in element:
        if _local_name(child.tag).casefold() == target_cf and child.text:
            return child.text.strip()
    return ""


def _resolve_parent_chain(name: str, group_parents: dict[str, str]) -> str:
    chain: list[str] = []
    seen: set[str] = set()
    current = name
    while current and current.casefold() not in seen:
        seen.add(current.casefold())
        parent = group_parents.get(current.casefold(), "")
        if not parent:
            break
        chain.append(parent)
        current = parent
    return " > ".join(chain)


def extract_tally_xml(
    data: bytes,
    *,
    filename: str = "tally.xml",
) -> ExtractionResult:
    """Extract Tally ``Group`` parent chains and raw ``Ledger`` rows into ``TableBlock``s."""
    digest = sha256_bytes(data)
    try:
        root, sanitize_meta = safe_parse(data)
    except TallySecurityError as exc:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="TALLY_XML",
            tables=(),
            warnings=(error_payload("ERR-004", message=str(exc)),),
        )
    except (etree.XMLSyntaxError, ValueError) as exc:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="TALLY_XML",
            tables=(),
            warnings=(
                error_payload(
                    "ERR-001",
                    message=f"Tally XML parse failed: {type(exc).__name__}: {exc}",
                ),
            ),
        )

    groups: list[tuple[str, str, str, str]] = []
    group_parents: dict[str, str] = {}
    ledgers: list[tuple[str, str, str, str, str]] = []

    for el in root.iter():
        lname = _local_name(el.tag).casefold()
        if lname == "group":
            name = (el.get("NAME") or _child_text(el, "NAME")).strip()
            if not name:
                continue
            parent = _child_text(el, "PARENT")
            is_rev = _child_text(el, "ISREVENUE")
            is_sub = _child_text(el, "ISSUBLEDGER")
            groups.append((name, parent, is_rev, is_sub))
            group_parents[name.casefold()] = parent
        elif lname == "ledger":
            name = (el.get("NAME") or _child_text(el, "NAME")).strip()
            if not name:
                continue
            parent = _child_text(el, "PARENT")
            opening = _child_text(el, "OPENINGBALANCE")
            closing = _child_text(el, "CLOSINGBALANCE")
            is_deemed_pos = _child_text(el, "ISDEEMEDPOSITIVE")
            ledgers.append((name, parent, opening, closing, is_deemed_pos))

    meta_pairs = tuple((k, str(v)) for k, v in sorted(sanitize_meta.items()))
    tables: list[TableBlock] = []

    # Groups table preserving Parent hierarchy.
    if groups:
        g_headers = ("Name", "Parent", "ParentChain", "IsRevenue", "IsSubLedger")
        g_cells: list[Cell] = []
        for col_i, h in enumerate(g_headers, start=1):
            g_cells.append(
                Cell(
                    cell_id=cell_id(digest, "groups", 1, col_i),
                    evidence_id=evidence_id(digest, f"groups:R1C{col_i}", h),
                    row=1,
                    col=col_i,
                    raw_text=h,
                    bold=True,
                )
            )
        for r_idx, (name, parent, is_rev, is_sub) in enumerate(groups, start=2):
            parent_chain = _resolve_parent_chain(name, group_parents)
            vals = (name, parent, parent_chain, is_rev, is_sub)
            for col_i, val in enumerate(vals, start=1):
                if val == "":
                    continue
                g_cells.append(
                    Cell(
                        cell_id=cell_id(digest, "groups", r_idx, col_i),
                        evidence_id=evidence_id(digest, f"groups:R{r_idx}C{col_i}", val),
                        row=r_idx,
                        col=col_i,
                        raw_text=val,
                    )
                )
        tables.append(
            TableBlock(
                table_id=f"tbl_{sha256_text(f'{digest}:groups')[:16]}",
                blob_sha256=digest,
                sheet_or_page="groups",
                headers=g_headers,
                cells=tuple(g_cells),
                confidence=Decimal("1.0"),
                parser_name=PARSER_NAME,
                parser_version=PARSER_VERSION,
                sheet="groups",
                title="Tally Groups",
                source=filename,
                header_row_count=1,
                metadata=meta_pairs,
            )
        )

    # Ledgers table — keeps raw signed strings & IsDeemedPositive (NO hardcoded sign flip).
    if ledgers:
        l_headers = (
            "Name",
            "Parent",
            "ParentChain",
            "OpeningBalance",
            "ClosingBalance",
            "IsDeemedPositive",
        )
        l_cells: list[Cell] = []
        for col_i, h in enumerate(l_headers, start=1):
            l_cells.append(
                Cell(
                    cell_id=cell_id(digest, "ledgers", 1, col_i),
                    evidence_id=evidence_id(digest, f"ledgers:R1C{col_i}", h),
                    row=1,
                    col=col_i,
                    raw_text=h,
                    bold=True,
                )
            )
        for r_idx, (name, parent, opening, closing, deemed_pos) in enumerate(ledgers, start=2):
            direct_parent_chain = (
                f"{parent} > {_resolve_parent_chain(parent, group_parents)}"
                if _resolve_parent_chain(parent, group_parents)
                else parent
            )
            l_vals = (name, parent, direct_parent_chain, opening, closing, deemed_pos)
            for col_i, val in enumerate(l_vals, start=1):
                if val == "":
                    continue
                extra_meta: tuple[tuple[str, str], ...] = ()
                if col_i in (4, 5):
                    extra_meta = (("is_deemed_positive", deemed_pos),)
                l_cells.append(
                    Cell(
                        cell_id=cell_id(digest, "ledgers", r_idx, col_i),
                        evidence_id=evidence_id(digest, f"ledgers:R{r_idx}C{col_i}", val),
                        row=r_idx,
                        col=col_i,
                        raw_text=val,
                        metadata=extra_meta,
                    )
                )
        tables.append(
            TableBlock(
                table_id=f"tbl_{sha256_text(f'{digest}:ledgers')[:16]}",
                blob_sha256=digest,
                sheet_or_page="ledgers",
                headers=l_headers,
                cells=tuple(l_cells),
                confidence=Decimal("1.0"),
                parser_name=PARSER_NAME,
                parser_version=PARSER_VERSION,
                sheet="ledgers",
                title="Tally Ledgers",
                source=filename,
                header_row_count=1,
                metadata=meta_pairs,
            )
        )

    warnings: list[dict[str, Any]] = []
    if not tables:
        warnings.append(
            error_payload("ERR-001", message="No Tally Group or Ledger elements found.")
        )

    return ExtractionResult(
        blob_sha256=digest,
        source_format="TALLY_XML",
        tables=tuple(tables),
        warnings=tuple(warnings),
        metadata=meta_pairs,
    )
