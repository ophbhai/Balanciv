"""Phase P3 tests: B1 routing, sheet classifier, B2 digital adapters, Tally R06, XBRL R01, PDF."""

from __future__ import annotations

import zipfile
from io import BytesIO
from typing import Any

import openpyxl
import pytest

from balanciv.extractors import (
    TallySecurityError,
    decode_tally,
    extract_csv,
    extract_document,
    extract_excel,
    extract_tally_xml,
    extract_xbrl,
    safe_parse,
)
from balanciv.kernel.ids import sha256_bytes
from balanciv.kernel.schemas import TableBlock
from balanciv.router import classify_sheet, route_document


def _make_xlsx_bytes(sheets: dict[str, list[list[Any]]], *, add_image: bool = False) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        assert ws is not None
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    raw = buf.getvalue()
    if add_image:
        out = BytesIO()
        with zipfile.ZipFile(BytesIO(raw), "r") as zin, zipfile.ZipFile(out, "w") as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("xl/media/logo.png", b"\x89PNG\r\n\x1a\n")
        return out.getvalue()
    return raw


def _build_hybrid_pdf_bytes() -> bytes:
    """Create a minimal deterministic 2-page PDF: page 1 text table + title, page 2 raster."""
    from PIL import Image  # type: ignore[import-untyped]

    # Small crisp black/white raster image for page 2 (zero text layer).
    img = Image.new("RGB", (600, 800), (255, 255, 255))
    for y in range(100, 400, 40):
        for x in range(40, 560):
            img.putpixel((x, y), (0, 0, 0))
    jpeg_buf = BytesIO()
    img.save(jpeg_buf, format="JPEG", quality=80)
    jpeg_bytes = jpeg_buf.getvalue()

    # Page 1: real vector text + horizontal/vertical grid lines so pdfplumber.find_tables hits.
    p1_stream = (
        b"BT /F1 12 Tf 50 760 Td (Statement of Profit and Loss - Rs. in Crores) Tj ET\n"
        b"0.8 w\n"
        b"50 700 m 500 700 l S 50 670 m 500 670 l S 50 640 m 500 640 l S\n"
        b"50 700 m 50 640 l S 300 700 m 300 640 l S 500 700 m 500 640 l S\n"
        b"BT /F1 10 Tf 60 680 Td (Particulars) Tj ET\n"
        b"BT /F1 10 Tf 310 680 Td (FY 2024-25) Tj ET\n"
        b"BT /F1 10 Tf 60 650 Td (Revenue from operations) Tj ET\n"
        b"BT /F1 10 Tf 310 650 Td (12,500) Tj ET\n"
    )
    p2_stream = b"q 500 0 0 700 50 50 cm /Im1 Do Q\n"

    objs: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(p1_stream)} >> stream\n".encode("ascii")
            + p1_stream
            + b"endstream endobj\n"
        ),
        (
            b"6 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /XObject << /Im1 7 0 R >> >> /Contents 8 0 R >> endobj\n"
        ),
        (
            (
                f"7 0 obj << /Type /XObject /Subtype /Image /Width 600 /Height 800 "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                f"/Length {len(jpeg_bytes)} >> stream\n"
            ).encode("ascii")
            + jpeg_bytes
            + b"\nendstream endobj\n"
        ),
        (
            f"8 0 obj << /Length {len(p2_stream)} >> stream\n".encode("ascii")
            + p2_stream
            + b"endstream endobj\n"
        ),
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def test_router_renamed_extension_encodings_password_garbage_and_zip_bomb() -> None:
    # Renamed CSV saved as .xlsx routes by content with ERR-002 mismatch warning.
    csv_bytes = b"Account Code,Ledger Name,Debit,Credit\n1001,Cash,500,0\n1002,Capital,0,500\n"
    plan_renamed = route_document("fake.xlsx", csv_bytes)
    assert plan_renamed.source_format == "CSV"
    assert any(w["code"] == "ERR-002" for w in plan_renamed.warnings)
    ext_renamed = extract_document("fake.xlsx", csv_bytes, plan=plan_renamed)
    assert len(ext_renamed.tables) == 1
    assert ext_renamed.tables[0].cells[0].row == 1

    # UTF-8-BOM, UTF-16 LE BOM, and cp1252 CSVs preserve 1-based physical rows across blank lines.
    raw_csv_text = "Title Line (in Lakhs)\n\nAccount,Debit,Credit\nSales,0,1000\n"
    for label, encoded in (
        ("bom.csv", raw_csv_text.encode("utf-8-sig")),
        ("u16.csv", raw_csv_text.encode("utf-16")),
        ("cp.csv", "Account,Amount\nCafé Expenses,250\n".encode("cp1252")),
    ):
        res = extract_csv(encoded, filename=label)
        assert len(res.tables) == 1
        rows = sorted({c.row for c in res.tables[0].cells})
        if label != "cp.csv":
            # Line 2 is blank, so physical row numbers MUST be 1, 3, 4.
            assert rows == [1, 3, 4]
            assert res.tables[0].scale_hint is not None

    # Password-protected PDF and encrypted OLE XLSX emit ERR-003.
    enc_pdf = b"%PDF-1.7\n1 0 obj << /Encrypt 2 0 R >> endobj\n%%EOF"
    assert route_document("locked.pdf", enc_pdf).warnings[0]["code"] == "ERR-003"
    assert route_document("locked.pdf", enc_pdf).password_protected is True

    ole_enc = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"EncryptedPackage"
    assert route_document("locked.xlsx", ole_enc).warnings[0]["code"] == "ERR-003"

    # Random binary garbage routes safely to UNKNOWN -> Grid Rescue with ERR-001.
    garbage = bytes(range(256)) * 4
    plan_unk = route_document("mystery.bin", garbage)
    assert plan_unk.source_format == "UNKNOWN"
    assert plan_unk.rescue_required is True
    assert plan_unk.warnings[0]["code"] == "ERR-001"
    ext_unk = extract_document("mystery.bin", garbage, plan=plan_unk)
    assert ext_unk.tables == ()
    assert dict(ext_unk.metadata).get("rescue_required") == "true"

    # ZIP bomb rejected cleanly by B2 orchestrator via B0 scanner.
    bomb_buf = BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.csv", b"0" * 500_000)
    bomb_plan = route_document("bomb.zip", bomb_buf.getvalue())
    bomb_res = extract_document("bomb.zip", bomb_buf.getvalue(), plan=bomb_plan)
    assert any(w["code"] == "ERR-004" for w in bomb_res.warnings)

    # Valid ZIP recursively extracts nested CSV + XLSX in deterministic order.
    good_zip = BytesIO()
    xlsx_data = _make_xlsx_bytes({"Balance Sheet": [["Particulars", "Amount"], ["Cash", 100]]})
    with zipfile.ZipFile(good_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("b_bs.xlsx", xlsx_data)
        zf.writestr("a_tb.csv", csv_bytes)
    good_res = extract_document("pack.zip", good_zip.getvalue())
    assert [t.source for t in good_res.tables] == ["a_tb.csv", "b_bs.xlsx"]


def test_corrupt_sheet_in_multisheet_xlsx_survives_and_embedded_images_flagged() -> None:
    xlsx_bytes = _make_xlsx_bytes(
        {
            "Balance Sheet": [["Particulars", "FY25"], ["Total Assets", 1000]],
            "CorruptSheet": [["Particulars", "FY25"], ["Bad", 999]],
        },
        add_image=True,
    )
    plan = route_document("mixed.xlsx", xlsx_bytes)
    assert plan.source_format == "XLSX"
    assert plan.has_embedded_images is True

    # Corrupt xl/worksheets/sheet2.xml with malformed XML while leaving sheet1.xml valid.
    tampered = BytesIO()
    with zipfile.ZipFile(BytesIO(xlsx_bytes), "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
        for item in zin.infolist():
            if item.filename == "xl/worksheets/sheet2.xml":
                zout.writestr(item, b"<worksheet><broken>")
            else:
                zout.writestr(item, zin.read(item.filename))

    res = extract_excel(tampered.getvalue(), filename="tampered.xlsx", source_format="XLSX")
    assert any(t.sheet == "Balance Sheet" for t in res.tables)
    assert any(w["code"] == "ERR-002" for w in res.warnings)


def test_sheet_classifier_categories_and_preflight_flags() -> None:
    assert classify_sheet("Cover").sheet_class == "IGNORE"
    assert classify_sheet("Note 3 - PPE").sheet_class == "NOTE_SCHEDULE"
    assert classify_sheet("Depreciation Schedule").sheet_class == "NOTE_SCHEDULE"
    assert (
        classify_sheet(
            "Trial Balance", [["Account", "Debit", "Credit"], ["Cash", "100", "0"]]
        ).sheet_class
        == "TRIAL_BALANCE"
    )
    assert (
        classify_sheet(
            "Cash Flow", [["Operating Activities", "10"], ["Investing Activities", "-5"]]
        ).sheet_class
        == "PRIMARY_CF"
    )
    assert (
        classify_sheet(
            "Statement of Profit and Loss",
            [["Revenue from operations", "100"], ["Profit before tax", "20"]],
        ).sheet_class
        == "PRIMARY_PNL"
    )
    assert (
        classify_sheet(
            "Balance Sheet", [["Total Assets", "500"], ["Current Liabilities", "100"]]
        ).sheet_class
        == "PRIMARY_BS"
    )
    ambiguous = classify_sheet("Sheet1", [["Item", "Amount"], ["Misc", "42"]])
    assert ambiguous.needs_preflight is True


def test_tally_xml_r06_sanitiser_xxe_block_and_parent_chain() -> None:
    raw_xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        "<ENVELOPE><BODY><DATA><TALLYMESSAGE>"
        '<GROUP NAME="Custom Ops"><PARENT>Direct Expenses</PARENT>'
        "<ISREVENUE>Yes</ISREVENUE></GROUP>"
        '<LEDGER NAME="Power &#4;&#x0B; Charges\x07">'
        "<PARENT>Custom Ops</PARENT>"
        "<OPENINGBALANCE>-100.00</OPENINGBALANCE>"
        "<CLOSINGBALANCE>-500.50</CLOSINGBALANCE>"
        "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
        "</LEDGER>"
        "</TALLYMESSAGE></DATA></BODY></ENVELOPE>"
    )
    raw_bytes = raw_xml.encode("utf-16")
    cleaned, meta = decode_tally(raw_bytes)
    assert meta["detected_encoding"].startswith("utf-16")
    assert meta["xml_decl_stripped"] is True
    assert meta["char_refs_stripped"] == 2
    assert meta["raw_ctrl_stripped"] == 1
    assert meta["raw_sha256"] == sha256_bytes(raw_bytes)
    assert b"&#4;" not in cleaned and b"&#x0B;" not in cleaned

    root, _ = safe_parse(raw_bytes)
    assert root.tag == "ENVELOPE"

    res = extract_tally_xml(raw_bytes, filename="tally_u16.xml")
    assert res.source_format == "TALLY_XML"
    ledger_tbl = next(t for t in res.tables if t.sheet == "ledgers")
    row2 = {c.col: c for c in ledger_tbl.cells if c.row == 2}
    # Parent chain preserved, raw signed closing balance untouched (NO hardcoded sign flip).
    assert "Direct Expenses" in row2[3].raw_text
    assert row2[5].raw_text == "-500.50"
    assert dict(row2[5].metadata)["is_deemed_positive"] == "Yes"

    # XXE / entity expansion payload MUST be blocked with ERR-004.
    xxe = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b"<ENVELOPE><LEDGER NAME='&xxe;'/></ENVELOPE>"
    )
    with pytest.raises(TallySecurityError):
        safe_parse(xxe)
    xxe_res = extract_tally_xml(xxe, filename="evil.xml")
    assert xxe_res.tables == ()
    assert xxe_res.warnings[0]["code"] == "ERR-004"


def test_xbrl_r01_full_amounts_context_separation_and_err005() -> None:
    xbrl_xml = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl
  xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
  xmlns:ind-as="http://www.icai.org/xbrl/ind-as">
  <xbrli:context id="OneD_Standalone">
    <xbrli:entity><xbrli:identifier scheme="http://www.mca.gov.in">CIN1</xbrli:identifier></xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>2024-04-01</xbrli:startDate>
      <xbrli:endDate>2025-03-31</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:context id="OneI_Standalone">
    <xbrli:entity><xbrli:identifier scheme="http://www.mca.gov.in">CIN1</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
  </xbrli:context>
  <xbrli:context id="OneD_Segment_A">
    <xbrli:entity>
      <xbrli:identifier scheme="http://www.mca.gov.in">CIN1</xbrli:identifier>
      <xbrli:segment>
        <xbrldi:explicitMember dimension="ind-as:SegmentsAxis">ind-as:SegA</xbrldi:explicitMember>
      </xbrli:segment>
    </xbrli:entity>
    <xbrli:period>
      <xbrli:startDate>2024-04-01</xbrli:startDate>
      <xbrli:endDate>2025-03-31</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
  <ind-as:NatureOfReportStandaloneConsolidated
    contextRef="OneD_Standalone">Standalone</ind-as:NatureOfReportStandaloneConsolidated>
  <ind-as:RevenueFromOperations
    contextRef="OneD_Standalone" unitRef="INR" decimals="-5"
    >500000000</ind-as:RevenueFromOperations>
  <ind-as:RevenueFromOperations
    contextRef="OneD_Segment_A" unitRef="INR" decimals="-6"
    >300000000</ind-as:RevenueFromOperations>
  <ind-as:Assets
    contextRef="OneI_Standalone" unitRef="INR" decimals="-7">1200000000</ind-as:Assets>
</xbrli:xbrl>
"""
    res = extract_xbrl(xbrl_xml, filename="mca.xbrl")
    # Missing schemaRef triggers ERR-005 cleanly.
    assert any(w["code"] == "ERR-005" for w in res.warnings)

    dur = next(t for t in res.tables if t.sheet == "xbrl_face_duration")
    inst = next(t for t in res.tables if t.sheet == "xbrl_face_instant")
    dim = next(t for t in res.tables if t.sheet == "xbrl_dimensional_context")

    # R01: decimals="-5"/"-7" MUST NEVER multiply values; recorded strictly as metadata!
    dur_vals = [c for c in dur.cells if c.row == 2 and c.col == 2]
    assert len(dur_vals) == 1
    assert dur_vals[0].raw_text == "500000000"
    assert dict(dur_vals[0].metadata)["decimals"] == "-5"
    assert dict(dur_vals[0].metadata)["basis"] == "standalone"

    inst_vals = [c for c in inst.cells if c.row == 2 and c.col == 2]
    assert inst_vals[0].raw_text == "1200000000"
    assert dict(inst_vals[0].metadata)["decimals"] == "-7"

    # Dimensional segment revenue is excluded from face tables (no double counting).
    assert len([c for c in dur.cells if c.row >= 2 and c.col == 1]) == 1
    assert len([c for c in dim.cells if c.row >= 2 and c.col == 1]) == 1


def test_hybrid_pdf_routes_text_and_image_pages_via_ocr_stub() -> None:
    pdf_bytes = _build_hybrid_pdf_bytes()
    plan = route_document("hybrid.pdf", pdf_bytes)
    assert plan.source_format == "PDF"
    assert len(plan.page_routes) == 2
    assert plan.page_routes[0].route == "TEXT_LAYER"
    assert plan.page_routes[1].route == "IMAGE"

    class _RecordingOcrClient:
        def __init__(self) -> None:
            self.calls: list[tuple[int, str]] = []

        def submit_page(
            self, *, blob_sha256: str, page: int, data: bytes, reason: str
        ) -> list[TableBlock]:
            _ = blob_sha256, data
            self.calls.append((page, reason))
            return []

    stub = _RecordingOcrClient()
    res = extract_document("hybrid.pdf", pdf_bytes, plan=plan, ocr_client=stub)
    assert len(res.tables) >= 1
    assert res.tables[0].page == 1
    assert res.tables[0].scale_hint is not None
    assert any("Crores" in ln.text for ln in res.text_lines)
    assert stub.calls and stub.calls[0][0] == 2
    assert any(dp.page == 2 and dp.route == "IMAGE" for dp in res.deferred_pages)
