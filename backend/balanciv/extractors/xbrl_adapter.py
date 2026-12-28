"""Block ``B2`` MCA XBRL / iXBRL adapter with R01 full-amount guard & context filtering."""

from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from lxml import etree  # type: ignore[import-untyped]

from balanciv.errors import error_payload
from balanciv.extractors.models import ExtractionResult
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock

PARSER_NAME = "xbrl_adapter"
PARSER_VERSION = "1.0"

_UNSAFE_DTD_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_META_LOCAL_NAMES = frozenset(
    {
        "xbrl",
        "context",
        "unit",
        "schemaRef".casefold(),
        "linkbaseRef".casefold(),
        "roleRef".casefold(),
        "arcroleRef".casefold(),
        "footnoteLink".casefold(),
        "header",
        "references",
        "resources",
        "hidden",
    }
)
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d+)?$")


@dataclass(frozen=True, slots=True)
class XbrlContext:
    context_id: str
    period_type: str  # "instant" | "duration" | "unknown"
    period_label: str
    is_dimensional: bool
    basis: str  # "standalone" | "consolidated" | "unspecified"
    dimensions: tuple[str, ...] = ()


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", maxsplit=1)[-1]
    if ":" in tag:
        return tag.rsplit(":", maxsplit=1)[-1]
    return tag


def _prefix(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        ns = tag.split("}", maxsplit=1)[0].lstrip("{")
        return ns
    if ":" in tag:
        return tag.split(":", maxsplit=1)[0]
    return ""


def _safe_parse_xml(data: bytes) -> etree._Element:
    if _UNSAFE_DTD_RE.search(data):
        raise ValueError("SEC-001: DOCTYPE/ENTITY declarations are forbidden in XBRL.")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        load_dtd=False,
        recover=False,
    )
    return etree.fromstring(data, parser=parser)


def _detect_basis_from_text(text: str) -> str:
    low = text.casefold()
    if "consolidated" in low:
        return "consolidated"
    if "standalone" in low:
        return "standalone"
    return "unspecified"


def _parse_contexts(root: etree._Element) -> dict[str, XbrlContext]:
    contexts: dict[str, XbrlContext] = {}
    for el in root.iter():
        if _local_name(el.tag).casefold() != "context":
            continue
        ctx_id = el.get("id", "").strip()
        if not ctx_id:
            continue

        period_type = "unknown"
        period_label = ctx_id
        dimensions: list[str] = []
        basis_hint = _detect_basis_from_text(ctx_id)

        for sub in el.iter():
            lname = _local_name(sub.tag).casefold()
            if lname == "instant" and sub.text:
                period_type = "instant"
                period_label = sub.text.strip()
            elif lname == "startdate" and sub.text:
                period_type = "duration"
                start = sub.text.strip()
                period_label = f"{start}..{period_label}" if period_label != ctx_id else start
            elif lname == "enddate" and sub.text:
                period_type = "duration"
                end = sub.text.strip()
                if ".." in period_label:
                    start_part = period_label.split("..", maxsplit=1)[0]
                    period_label = f"{start_part}..{end}"
                elif period_label != ctx_id:
                    period_label = f"{period_label}..{end}"
                else:
                    period_label = end
            elif lname in {"explicitmember", "typedmember"}:
                dim_name = sub.get("dimension", "").strip()
                dim_val = "".join(sub.itertext()).strip()
                entry = f"{dim_name}={dim_val}" if dim_name else dim_val
                if entry:
                    dimensions.append(entry)
                if basis_hint == "unspecified":
                    basis_hint = _detect_basis_from_text(entry)

        contexts[ctx_id] = XbrlContext(
            context_id=ctx_id,
            period_type=period_type,
            period_label=period_label,
            is_dimensional=bool(dimensions),
            basis=basis_hint,
            dimensions=tuple(dimensions),
        )
    return contexts


def _extract_taxonomy_refs(root: etree._Element) -> tuple[list[str], list[str]]:
    schemas: list[str] = []
    linkbases: list[str] = []
    for el in root.iter():
        lname = _local_name(el.tag).casefold()
        href = ""
        for attr_key, attr_val in el.attrib.items():
            if _local_name(attr_key).casefold() == "href":
                href = str(attr_val).strip()
                break
        if not href:
            continue
        if lname == "schemaref":
            schemas.append(href)
        elif lname == "linkbaseref":
            role = ""
            for attr_key, attr_val in el.attrib.items():
                if _local_name(attr_key).casefold() == "role":
                    role = str(attr_val).strip()
                    break
            linkbases.append(f"{role}:{href}" if role else href)
    return schemas, linkbases


def _build_fact_table(
    *,
    digest: str,
    filename: str,
    sheet_name: str,
    title: str,
    facts: list[dict[str, str]],
    engine_label: str,
    extra_meta: tuple[tuple[str, str], ...] = (),
) -> TableBlock:
    headers = (
        "Concept",
        "RawValue",
        "ContextRef",
        "PeriodType",
        "PeriodLabel",
        "Basis",
        "UnitRef",
        "Decimals",
        "IXBRLScale",
        "Dimensions",
    )
    cells: list[Cell] = []
    for c_i, h in enumerate(headers, start=1):
        cells.append(
            Cell(
                cell_id=cell_id(digest, sheet_name, 1, c_i),
                evidence_id=evidence_id(digest, f"{sheet_name}:R1C{c_i}", h),
                row=1,
                col=c_i,
                raw_text=h,
                bold=True,
            )
        )
    for r_i, fact in enumerate(facts, start=2):
        values = (
            fact["concept"],
            fact["raw_value"],
            fact["context_ref"],
            fact["period_type"],
            fact["period_label"],
            fact["basis"],
            fact["unit_ref"],
            fact["decimals"],
            fact["ixbrl_scale"],
            fact["dimensions"],
        )
        # R01: decimals & ixbrl_scale recorded strictly as metadata; RawValue NEVER scaled!
        fact_meta = (
            ("decimals", fact["decimals"]),
            ("ixbrl_scale", fact["ixbrl_scale"]),
            ("unit_ref", fact["unit_ref"]),
            ("context_ref", fact["context_ref"]),
            ("period_type", fact["period_type"]),
            ("basis", fact["basis"]),
            ("is_dimensional", fact["is_dimensional"]),
        )
        for c_i, val in enumerate(values, start=1):
            if val == "":
                continue
            cells.append(
                Cell(
                    cell_id=cell_id(digest, sheet_name, r_i, c_i),
                    evidence_id=evidence_id(digest, f"{sheet_name}:R{r_i}C{c_i}", val),
                    row=r_i,
                    col=c_i,
                    raw_text=val,
                    metadata=fact_meta if c_i == 2 else (),
                )
            )
    return TableBlock(
        table_id=f"tbl_{sha256_text(f'{digest}:{sheet_name}')[:16]}",
        blob_sha256=digest,
        sheet_or_page=sheet_name,
        headers=headers,
        cells=tuple(cells),
        confidence=Decimal("1.0"),
        parser_name=f"{PARSER_NAME}:{engine_label}",
        parser_version=PARSER_VERSION,
        sheet=sheet_name,
        title=title,
        source=filename,
        header_row_count=1,
        metadata=extra_meta,
    )


def extract_xbrl(
    data: bytes,
    *,
    filename: str = "instance.xbrl",
    is_ixbrl: bool = False,
) -> ExtractionResult:
    """Parse XBRL / iXBRL with strict R01 full-amount guard and non-dimensional face filtering."""
    digest = sha256_bytes(data)
    arelle_available = importlib.util.find_spec("arelle") is not None
    engine_label = "lxml"
    warnings: list[dict[str, Any]] = []

    try:
        root = _safe_parse_xml(data)
    except ValueError as exc:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="IXBRL" if is_ixbrl else "XBRL",
            tables=(),
            warnings=(error_payload("ERR-004", message=str(exc)),),
        )
    except etree.XMLSyntaxError as exc:
        return ExtractionResult(
            blob_sha256=digest,
            source_format="IXBRL" if is_ixbrl else "XBRL",
            tables=(),
            warnings=(
                error_payload(
                    "ERR-001",
                    message=f"XBRL XML parse failed: {type(exc).__name__}: {exc}",
                ),
            ),
        )

    contexts = _parse_contexts(root)
    schema_refs, linkbase_refs = _extract_taxonomy_refs(root)
    if not schema_refs:
        warnings.append(
            error_payload(
                "ERR-005",
                message=(
                    "XBRL taxonomy schemaRef could not be resolved; "
                    "continuing with raw instance facts and context metadata."
                ),
            )
        )

    # Detect report-level standalone/consolidated indicator fact when present.
    global_basis = "unspecified"
    raw_facts: list[dict[str, str]] = []
    for el in root.iter():
        lname = _local_name(el.tag)
        lname_cf = lname.casefold()
        if lname_cf in _META_LOCAL_NAMES:
            continue

        if is_ixbrl or lname_cf == "nonfraction":
            if lname_cf != "nonfraction":
                continue
            concept = el.get("name", "").strip()
            ctx_ref = el.get("contextRef", "").strip()
            unit_ref = el.get("unitRef", "").strip()
            decimals_attr = el.get("decimals", "").strip()
            ix_scale = el.get("scale", "").strip()
            sign_attr = el.get("sign", "").strip()
            raw_val = "".join(el.itertext()).strip()
            if sign_attr == "-" and raw_val and not raw_val.startswith("-"):
                raw_val = f"-{raw_val}"
        else:
            ctx_ref = el.get("contextRef", "").strip()
            if not ctx_ref:
                continue
            concept = lname
            unit_ref = el.get("unitRef", "").strip()
            decimals_attr = el.get("decimals", "").strip()
            ix_scale = ""
            raw_val = (el.text or "").strip()

        if not raw_val:
            continue
        if "natureofreportstandaloneconsolidated" in concept.casefold():
            detected = _detect_basis_from_text(raw_val)
            if detected != "unspecified":
                global_basis = detected
            continue
        # Only keep numeric or explicitly unit-tagged facts inside statement blocks.
        if not unit_ref and not _NUMERIC_TEXT_RE.match(raw_val):
            continue

        ctx = contexts.get(
            ctx_ref,
            XbrlContext(
                context_id=ctx_ref,
                period_type="unknown",
                period_label=ctx_ref,
                is_dimensional=False,
                basis="unspecified",
            ),
        )
        raw_facts.append(
            {
                "concept": concept,
                "raw_value": raw_val,
                "context_ref": ctx_ref,
                "period_type": ctx.period_type,
                "period_label": ctx.period_label,
                "basis": ctx.basis,
                "unit_ref": unit_ref,
                "decimals": decimals_attr,
                "ixbrl_scale": ix_scale,
                "dimensions": "; ".join(ctx.dimensions),
                "is_dimensional": "true" if ctx.is_dimensional else "false",
            }
        )

    # Apply report-level basis where context did not specify one.
    if global_basis != "unspecified":
        for fact in raw_facts:
            if fact["basis"] == "unspecified":
                fact["basis"] = global_basis

    # Separate non-dimensional face facts (instant vs duration) from dimensional/segment facts.
    face_duration: list[dict[str, str]] = []
    face_instant: list[dict[str, str]] = []
    dimensional_facts: list[dict[str, str]] = []
    for fact in raw_facts:
        if fact["is_dimensional"] == "true":
            dimensional_facts.append(fact)
        elif fact["period_type"] == "instant":
            face_instant.append(fact)
        else:
            face_duration.append(fact)

    shared_meta: tuple[tuple[str, str], ...] = (
        ("taxonomy_refs", "; ".join(schema_refs)),
        ("linkbase_refs", "; ".join(linkbase_refs)),
        ("arelle_available", str(arelle_available).lower()),
        ("r01_full_amount", "true"),
        ("global_basis", global_basis),
    )

    tables: list[TableBlock] = []
    if face_duration:
        tables.append(
            _build_fact_table(
                digest=digest,
                filename=filename,
                sheet_name="xbrl_face_duration",
                title="XBRL Face Facts (Duration, Non-Dimensional)",
                facts=face_duration,
                engine_label=engine_label,
                extra_meta=shared_meta
                + (("scope", "face_non_dimensional"), ("period_type", "duration")),
            )
        )
    if face_instant:
        tables.append(
            _build_fact_table(
                digest=digest,
                filename=filename,
                sheet_name="xbrl_face_instant",
                title="XBRL Face Facts (Instant, Non-Dimensional)",
                facts=face_instant,
                engine_label=engine_label,
                extra_meta=shared_meta
                + (("scope", "face_non_dimensional"), ("period_type", "instant")),
            )
        )
    if dimensional_facts:
        tables.append(
            _build_fact_table(
                digest=digest,
                filename=filename,
                sheet_name="xbrl_dimensional_context",
                title="XBRL Dimensional / Segment Facts (Excluded from Face Totals)",
                facts=dimensional_facts,
                engine_label=engine_label,
                extra_meta=shared_meta + (("scope", "dimensional_excluded"),),
            )
        )

    if not tables:
        warnings.append(
            error_payload("ERR-001", message="No numeric XBRL facts extracted.")
        )

    return ExtractionResult(
        blob_sha256=digest,
        source_format="IXBRL" if is_ixbrl else "XBRL",
        tables=tuple(tables),
        warnings=tuple(warnings),
        metadata=shared_meta,
    )
