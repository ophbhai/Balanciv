"""Tests for Fix 5: real-world blind-test parser hardening."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from balanciv.api.app import create_app
from balanciv.engine.ingest import (
    MergedSourceFile,
    ingest_document,
    ingest_merged_files,
)
from balanciv.engine.ingest.common import (
    canonicalize_period_label,
    detect_scale_from_text,
    synthetic_account_code,
)
from balanciv.engine.model import AccountingFramework, Scale
from balanciv.engine.statements import build_statements


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pdf(lines: Sequence[str]) -> bytes:
    ops = ["BT", "/F1 9 Tf", "40 760 Td", "13 TL"]
    for idx, line in enumerate(lines):
        escaped = _pdf_escape(line)
        ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
    ops.append("ET")
    stream_bytes = "\n".join(ops).encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def test_csv_blank_account_code_and_alternate_headers(tmp_path: Path) -> None:
    csv_text = (
        "Trial Balance FY 2023-24\n"
        "account_code,Particulars,Debit Amount,Credit Amount\n"
        ",Cash and Cash Equivalents,550000,0\n"
        ",Cost of Goods Sold,100000,0\n"
        ",Trade Payables,0,50000\n"
        ",Share Capital,0,300000\n"
        ",Retained Earnings,0,200000\n"
        ",Revenue from Operations,0,100000\n"
        ",,,\n"
        ",Total,650000,650000\n"
        ",Closing Balance,650000,650000\n"
    )
    csv_path = tmp_path / "blank_codes_fy24.csv"
    csv_path.write_text(csv_text, encoding="utf-8")

    res = ingest_document(csv_path)
    assert res.document_mode == "TRIAL_BALANCE"
    assert len(res.rows) == 6
    assert all(r.account_code.startswith("AUTO_") for r in res.rows)
    assert len({r.account_code for r in res.rows}) == 6
    assert all(r.period == "FY2023-24" for r in res.rows)
    assert any(e.code == "SYNTHETIC_ACCOUNT_CODE" for e in res.exceptions)
    assert any(e.code == "SUMMARY_ROW_SKIPPED" for e in res.exceptions)

    # Same synthetic codes across a second period.
    csv_fy25 = tmp_path / "blank_codes_fy25.csv"
    csv_fy25.write_text(
        csv_text.replace("FY 2023-24", "FY 2024-25"), encoding="utf-8"
    )
    res_25 = ingest_document(csv_fy25)
    assert [r.account_code for r in res_25.rows] == [r.account_code for r in res.rows]
    assert res.rows[0].account_code == synthetic_account_code("Cash and Cash Equivalents")

    _pnl, _bs, _cf, checks, _exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2023-24",
        document_mode=res.document_mode,
    )
    by_code = {c.code: c for c in checks}
    assert by_code["TB_BALANCE"].passed is True
    assert by_code["BS_TALLY"].passed is True


def test_tally_xml_dsp_tb_report_schema(tmp_path: Path) -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <SVTODATE>20250331</SVTODATE>
  <DSPACCNAME><DSPDISPNAME>Cash and Cash Equivalents</DSPDISPNAME></DSPACCNAME>
  <DSPACCINFO>
    <DSPCLDRAMT><DSPCLDRAMTA>-250000.50</DSPCLDRAMTA></DSPCLDRAMT>
    <DSPCLCRAMT><DSPCLCRAMTA>0</DSPCLCRAMTA></DSPCLCRAMT>
  </DSPACCINFO>
  <DSPACCNAME><DSPDISPNAME>Share Capital</DSPDISPNAME></DSPACCNAME>
  <DSPACCINFO>
    <DSPCLAMT><DSPCLAMTA>250000.50</DSPCLAMTA></DSPCLAMT>
  </DSPACCINFO>
  <DSPACCNAME><DSPDISPNAME>Grand Total</DSPDISPNAME></DSPACCNAME>
  <DSPACCINFO>
    <DSPCLAMT><DSPCLAMTA>0</DSPCLAMTA></DSPCLAMT>
  </DSPACCINFO>
</ENVELOPE>
"""
    xml_path = tmp_path / "dsp_tb.xml"
    xml_path.write_text(xml_text, encoding="utf-8")

    res = ingest_document(xml_path)
    assert res.source_format == "TALLY_XML"
    assert len(res.rows) == 2
    by_name = {r.account_name: r for r in res.rows}
    assert by_name["Cash and Cash Equivalents"].period == "FY2024-25"
    assert by_name["Cash and Cash Equivalents"].debit.value is not None
    assert by_name["Cash and Cash Equivalents"].debit.value.amount == Decimal("250000.5")
    assert by_name["Share Capital"].credit.value is not None
    assert by_name["Share Capital"].credit.value.amount == Decimal("250000.5")


def test_tally_xml_master_ledger_schema(tmp_path: Path) -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>
  <BODY>
    <DATA>
      <TALLYMESSAGE>
        <LEDGER NAME="Cash and Cash Equivalents">
          <CLOSINGBALANCE>-400000</CLOSINGBALANCE>
        </LEDGER>
      </TALLYMESSAGE>
      <TALLYMESSAGE>
        <LEDGER NAME="Trade Receivables">
          <OPENINGBALANCE>100000 Dr</OPENINGBALANCE>
        </LEDGER>
      </TALLYMESSAGE>
      <TALLYMESSAGE>
        <LEDGER NAME="Share Capital">
          <CLOSINGBALANCE>500000</CLOSINGBALANCE>
        </LEDGER>
      </TALLYMESSAGE>
    </DATA>
  </BODY>
</ENVELOPE>
"""
    xml_path = tmp_path / "masters.xml"
    xml_path.write_text(xml_text, encoding="utf-8")

    res = ingest_document(xml_path)
    assert res.source_format == "TALLY_XML"
    by_name = {r.account_name: r for r in res.rows}
    assert by_name["Cash and Cash Equivalents"].debit.value is not None
    assert by_name["Cash and Cash Equivalents"].debit.value.amount == Decimal("400000")
    assert by_name["Trade Receivables"].debit.value is not None
    assert by_name["Trade Receivables"].debit.value.amount == Decimal("100000")
    assert by_name["Share Capital"].credit.value is not None
    assert by_name["Share Capital"].credit.value.amount == Decimal("500000")


def test_tally_xml_voucher_entries_schema_and_unknown_error(tmp_path: Path) -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <BODY>
    <DATA>
      <VOUCHER>
        <DATE>20240415</DATE>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>Cash and Cash Equivalents</LEDGERNAME>
          <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
          <AMOUNT>-300000.25</AMOUNT>
        </ALLLEDGERENTRIES.LIST>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>Revenue from Operations</LEDGERNAME>
          <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
          <AMOUNT>300000.25</AMOUNT>
        </ALLLEDGERENTRIES.LIST>
      </VOUCHER>
      <VOUCHER>
        <DATE>20240501</DATE>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>Cash and Cash Equivalents</LEDGERNAME>
          <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
          <AMOUNT>100000.75</AMOUNT>
        </ALLLEDGERENTRIES.LIST>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>Revenue from Operations</LEDGERNAME>
          <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
          <AMOUNT>100000.75</AMOUNT>
        </ALLLEDGERENTRIES.LIST>
      </VOUCHER>
    </DATA>
  </BODY>
</ENVELOPE>
"""
    xml_path = tmp_path / "vouchers.xml"
    xml_path.write_text(xml_text, encoding="utf-8")

    res = ingest_document(xml_path)
    assert res.source_format == "TALLY_XML"
    by_name = {r.account_name: r for r in res.rows}
    assert by_name["Cash and Cash Equivalents"].period == "FY2024-25"
    assert by_name["Cash and Cash Equivalents"].debit.value is not None
    assert by_name["Cash and Cash Equivalents"].debit.value.amount == Decimal("400001")
    assert by_name["Revenue from Operations"].credit.value is not None
    assert by_name["Revenue from Operations"].credit.value.amount == Decimal("400001")

    unknown = tmp_path / "unknown.xml"
    unknown.write_text("<CustomRoot><Foo>1</Foo><Bar>2</Bar></CustomRoot>", encoding="utf-8")
    with pytest.raises(ValueError, match=r"CUSTOMROOT.*BAR.*FOO"):
        ingest_document(unknown)


def test_borderless_digital_pdf_published_statement(tmp_path: Path) -> None:
    pdf_bytes = _make_pdf(
        [
            "Standalone Financial Statements (Rs. in Crores)",
            "Particulars                          FY 2023-24      FY 2024-25",
            "Revenue from Operations                1,200.50        1,450.25",
            "Other Operating Expenses                 (80.50)         (90.25)",
            "Property, Plant and Equipment            500.00          620.00",
            "Intangible Assets                          -               -",
            "Total Revenue                          1,200.50        1,450.25",
        ]
    )
    pdf_path = tmp_path / "borderless.pdf"
    pdf_path.write_bytes(pdf_bytes)

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    assert detect_scale_from_text("₹ in crore") is Scale.CRORES
    assert {r.period for r in res.rows} == {"FY2023-24", "FY2024-25"}
    rev_24 = next(
        r
        for r in res.rows
        if r.account_name == "Revenue from Operations" and r.period == "FY2023-24"
    )
    assert rev_24.credit.value is not None
    assert rev_24.credit.value.amount == Decimal("1200.5")
    opex_24 = next(
        r
        for r in res.rows
        if r.account_name == "Other Operating Expenses" and r.period == "FY2023-24"
    )
    assert opex_24.credit.value is not None
    assert opex_24.credit.value.amount == Decimal("80.5")


def test_canonical_period_normalization_and_cross_format_merge(tmp_path: Path) -> None:
    for variant in (
        "FY 2023-24",
        "FY2023\u201324",
        "FY2023\u201424",
        "FY2023-2024",
        "2023-24",
        "FY24",
        "2024-03-31",
        "20240331",
    ):
        assert canonicalize_period_label(variant) == "FY2023-24", variant

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Statement of Profit and Loss"])
    ws.append(["Particulars", "FY 2023-24"])
    ws.append(["Revenue from Operations", 1000])
    xlsx_path = tmp_path / "fy24.xlsx"
    wb.save(str(xlsx_path))
    wb.close()

    xbrl_bytes = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<xbrli:context id="C24"><xbrli:period>'
        b"<xbrli:instant>2024-03-31</xbrli:instant>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<ind-as:CashAndCashEquivalents contextRef="C24" unitRef="INR">500'
        b"</ind-as:CashAndCashEquivalents>"
        b"</xbrli:xbrl>"
    )

    merged = ingest_merged_files(
        [
            MergedSourceFile(filename="fy24.xlsx", content=xlsx_path.read_bytes()),
            MergedSourceFile(filename="fy24.xbrl", content=xbrl_bytes),
        ]
    )
    assert merged.periods == ("FY2023-24",)


def test_api_error_prefix_is_generic_financial_document(tmp_path: Path) -> None:
    app = create_app(tmp_path / "err_prefix.db")
    with TestClient(app) as client:
        project_id = client.post(
            "/api/projects",
            json={
                "name": "Err Prefix Co",
                "entity_name": "Err Prefix Pvt Ltd",
                "default_framework": "IND_AS_SCH_III",
            },
        ).json()["id"]
        resp = client.post(
            f"/api/projects/{project_id}/runs",
            files={
                "file": (
                    "empty_tables.pdf",
                    _make_pdf(["Just a cover note page with descriptive text only."]),
                    "application/pdf",
                )
            },
        )
        assert resp.status_code == 422
        message = resp.json()["error"]["message"]
        assert message.startswith("Could not process file:")
        assert not message.startswith("Could not process trial balance:")
