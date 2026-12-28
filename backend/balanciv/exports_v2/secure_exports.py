"""P10 secure canonical exports: SEC-004 formula escaping, streaming XLSX & ReportLab PDF."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from io import BytesIO
from typing import Any

import xlsxwriter  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def escape_formula_injection(value: str) -> str:
    """SEC-004: neutralize spreadsheet formula injection on untrusted data-origin strings."""
    if value and value.startswith(_INJECTION_PREFIXES):
        return f"'{value}"
    return value


def build_streaming_xlsx(
    headers: Sequence[str],
    rows: Sequence[Sequence[str | int | Decimal]],
    *,
    sheet_name: str = "Trial Balance",
    gate_token: str | None = None,
    require_gate_token: bool = True,
) -> bytes:
    """Write large workbooks using XlsxWriter ``constant_memory=True`` (no external links)."""
    if require_gate_token and not gate_token:
        raise PermissionError("Final Excel export blocked: missing export_gate_token.")

    buf = BytesIO()
    wb = xlsxwriter.Workbook(buf, {"constant_memory": True, "in_memory": True})
    wb.set_properties({"created": None, "author": "Balanciv"})
    ws = wb.add_worksheet(sheet_name[:31])
    for c_idx, h in enumerate(headers):
        ws.write_string(0, c_idx, escape_formula_injection(str(h)))
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, val in enumerate(row):
            if isinstance(val, Decimal):
                ws.write_string(r_idx, c_idx, format(val, "f"))
            elif isinstance(val, int) and not isinstance(val, bool):
                ws.write_number(r_idx, c_idx, val)
            else:
                ws.write_string(r_idx, c_idx, escape_formula_injection(str(val)))
    wb.close()
    return buf.getvalue()


def build_deterministic_pdf_pack(
    *,
    entity_name: str,
    period_label: str,
    statement_lines: Sequence[tuple[str, str]],
    level_counts: dict[str, int],
    gate_token: str | None = None,
    watermarked_draft: bool = False,
) -> bytes:
    """Deterministic ReportLab PDF financial pack (invariant=1 disables variable timestamps)."""
    if not watermarked_draft and not gate_token:
        raise PermissionError("Final PDF export blocked: missing export_gate_token.")

    buf = BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
    pdf.setAuthor("Balanciv")
    pdf.setTitle(f"{entity_name} - {period_label}")
    width, height = A4
    y = height - 60

    if watermarked_draft:
        pdf.saveState()
        pdf.setFont("Helvetica-Bold", 42)
        pdf.setFillGray(0.85)
        pdf.drawCentredString(width / 2, height / 2, "DRAFT - UNVERIFIED")
        pdf.restoreState()

    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(50, y, f"Balanciv Financial Pack — {entity_name}")
    y -= 22
    pdf.setFont("Helvetica", 11)
    pdf.drawString(50, y, f"Period: {period_label}")
    y -= 18
    pdf.drawString(50, y, f"Verification Levels: {level_counts}")
    y -= 28

    pdf.setFont("Helvetica", 10)
    for label, amount_str in statement_lines:
        if y < 60:
            pdf.showPage()
            y = height - 60
            pdf.setFont("Helvetica", 10)
        pdf.drawString(50, y, label[:60])
        pdf.drawRightString(width - 50, y, amount_str)
        y -= 16
    pdf.save()
    return buf.getvalue()


def generate_xbrl_instance(
    *,
    entity_identifier: str,
    period_start: str,
    period_end: str,
    approved_mappings: dict[str, dict[str, Any]],
    postings_minor: dict[str, int],
    mandatory_nodes: Sequence[str] = (),
) -> str:
    """P10.3 XBRL instance exporter using APPROVED ``xbrl_to_node.csv`` rows only."""
    missing = [n for n in mandatory_nodes if n not in postings_minor]
    if missing:
        raise ValueError(f"Missing mandatory XBRL elements: {missing}")

    node_to_concept = {
        str(meta["proposed_node_key"]): concept
        for concept, meta in approved_mappings.items()
        if str(meta.get("status", "")).upper() == "APPROVED"
    }
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">',
        '  <xbrli:context id="OneD">',
        '    <xbrli:entity><xbrli:identifier scheme="urn:balanciv">'
        f"{entity_identifier}</xbrli:identifier></xbrli:entity>",
        "    <xbrli:period>"
        f"<xbrli:startDate>{period_start}</xbrli:startDate>"
        f"<xbrli:endDate>{period_end}</xbrli:endDate></xbrli:period>",
        "  </xbrli:context>",
        '  <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>',
    ]
    for node_key, minor in sorted(postings_minor.items()):
        concept = node_to_concept.get(node_key)
        if not concept:
            continue
        rupees = Decimal(minor).scaleb(-2)
        lines.append(
            f'  <{concept} contextRef="OneD" unitRef="INR" decimals="2">'
            f'{format(rupees, "f")}</{concept}>'
        )
    lines.append("</xbrli:xbrl>")
    return "\n".join(lines)
