"""Tests for Fix 4: universal financial document ingestion (PDF, XBRL, TSV, XLSX)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from balanciv.api.app import create_app
from balanciv.engine.ingest import (
    SCANNED_PDF_ERROR,
    ingest_document,
    ingest_file,
    is_xbrl_document,
)
from balanciv.engine.ingest.common import (
    build_published_statement_row,
    detect_scale_from_text,
)
from balanciv.engine.model import AccountingFramework, Scale, SourceRef
from balanciv.engine.ratios import compute_ratios
from balanciv.engine.statements import build_statements


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pdf(lines: Sequence[str]) -> bytes:
    """Build a minimal valid single-page PDF in pure Python bytes (no extra deps)."""
    if lines:
        ops = ["BT", "/F1 9 Tf", "40 760 Td", "13 TL"]
        for idx, line in enumerate(lines):
            escaped = _pdf_escape(line)
            ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
        ops.append("ET")
        stream_bytes = "\n".join(ops).encode("latin-1")
    else:
        stream_bytes = b""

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


def _create_project(client: TestClient) -> str:
    resp = client.post(
        "/api/projects",
        json={
            "name": "Universal Ingest Co",
            "entity_name": "Universal Ingest Pvt Ltd",
            "default_framework": "IND_AS_SCH_III",
        },
    )
    assert resp.status_code == 201
    return str(resp.json()["id"])


def test_digital_trial_balance_pdf_engine_and_api(tmp_path: Path) -> None:
    pdf_bytes = _make_pdf(
        [
            "Trial Balance FY2025-26",
            "Code  Account Name                Debit       Credit",
            "1001  Cash and Cash Equivalents   500000      0",
            "1101  Trade Receivables           300000      0",
            "5001  Cost of Goods Sold          600000      0",
            "2001  Trade Payables              0           200000",
            "3001  Share Capital               0           200000",
            "3101  Retained Earnings           0           0",
            "4001  Revenue from Operations     0           1000000",
        ]
    )
    pdf_path = tmp_path / "tb_fy26.pdf"
    pdf_path.write_bytes(pdf_bytes)

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "TRIAL_BALANCE"
    assert res.detected_scale is Scale.UNITS
    assert len(res.rows) == 7
    assert all(row.source_ref.page == 1 for row in res.rows)

    _pnl, bs, _cf, checks, _exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        document_mode=res.document_mode,
    )
    by_code = {c.code: c for c in checks}
    assert by_code["TB_BALANCE"].passed is True
    assert by_code["BS_TALLY"].passed is True
    assert bs["TOTAL_ASSETS"].figure.value is not None
    assert bs["TOTAL_ASSETS"].figure.value.amount == Decimal("800000")

    app = create_app(tmp_path / "test.db")
    with TestClient(app) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("tb_fy26.pdf", pdf_bytes, "application/pdf")},
        )
        assert upload.status_code == 201
        payload = upload.json()
        assert payload["run"]["source_format"] == "PDF"
        assert payload["run"]["document_mode"] == "TRIAL_BALANCE"
        assert payload["run"]["detected_scale"] == "UNITS"


def test_digital_published_statement_pdf_with_ratios_and_powerbi_pro(tmp_path: Path) -> None:
    pdf_bytes = _make_pdf(
        [
            "Financial Statements (Rs. in Lakhs)",
            "Particulars                     FY2024-25    FY2025-26",
            "Revenue from Operations          1,000.00     1,200.00",
            "Cost of Goods Sold                 600.00       700.00",
            "Other Operating Expenses           (50.00)      (60.00)",
            "Cash and Cash Equivalents          500.00       800.00",
            "Trade Receivables                  300.00       350.00",
            "Inventories                        200.00       250.00",
            "Property, Plant and Equipment    1,000.00     1,100.00",
            "Trade Payables                     400.00       450.00",
            "Borrowings                         500.00       450.00",
            "Share Capital                      500.00       500.00",
            "Retained Earnings                  150.00       540.00",
            "Total Assets                     2,000.00     2,500.00",
            "Net Profit                         450.00       560.00",
        ]
    )
    pdf_path = tmp_path / "published_fy25_26.pdf"
    pdf_path.write_bytes(pdf_bytes)

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.LAKHS
    # Subtotal lines ("Total Assets", "Net Profit") are skipped.
    names = {row.account_name for row in res.rows}
    assert "Total Assets" not in names
    assert "Net Profit" not in names
    # Bracketed negative parsed accurately via Decimal.
    opex_fy25 = [
        r
        for r in res.rows
        if r.account_name == "Other Operating Expenses" and r.period == "FY2024-25"
    ]
    assert len(opex_fy25) == 1
    assert opex_fy25[0].credit.value is not None
    assert opex_fy25[0].credit.value.amount == Decimal("50")

    prior_bs = None
    for period in ("FY2024-25", "FY2025-26"):
        pnl, bs, cf, checks, _exc = build_statements(
            res.rows,
            framework=AccountingFramework.IND_AS_SCH_III,
            period=period,
            document_mode=res.document_mode,
        )
        by_code = {c.code: c for c in checks}
        assert by_code["TB_BALANCE"].status == "NOT_APPLICABLE"
        assert by_code["TB_BALANCE"].passed is False
        assert by_code["TB_BALANCE"].difference is None
        assert "Skipped raw trial balance" in by_code["TB_BALANCE"].message
        assert "TRIAL_BALANCE_UNBALANCED" not in by_code
        assert by_code["BS_TALLY"].passed is True
        ratios = compute_ratios(pnl, bs, cf, prior_bs)
        assert len(ratios) > 0
        prior_bs = bs

    app = create_app(tmp_path / "test.db")
    with TestClient(app) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("published_fy25_26.pdf", pdf_bytes, "application/pdf")},
        )
        assert upload.status_code == 201
        run_id = upload.json()["run"]["id"]
        assert upload.json()["run"]["document_mode"] == "PUBLISHED_STATEMENT"
        assert upload.json()["run"]["detected_scale"] == "LAKHS"

        pbi = client.post(f"/api/runs/{run_id}/export/powerbi-pro?fy_start_month=4")
        assert pbi.status_code == 200
        with ZipFile(BytesIO(pbi.content)) as zf:
            members = set(zf.namelist())
            assert "semantic_model/definition/tables/dim_calendar.tmdl" in members
            assert "semantic_model/definition/tables/_measures.tmdl" in members


def test_scanned_pdf_runs_ocr_and_reports_no_tables_on_blank_page(tmp_path: Path) -> None:
    empty_pdf = _make_pdf([])
    pdf_path = tmp_path / "scanned.pdf"
    pdf_path.write_bytes(empty_pdf)

    with pytest.raises(ValueError, match="OCR_NO_FINANCIAL_TABLES"):
        ingest_document(pdf_path)
    assert "SCANNED_PDF_UNSUPPORTED" in SCANNED_PDF_ERROR

    app = create_app(tmp_path / "test.db")
    with TestClient(app) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("scanned.pdf", empty_pdf, "application/pdf")},
        )
        assert upload.status_code == 422
        body = upload.json()
        assert body["error"]["code"] == "OCR_NO_FINANCIAL_TABLES"
        assert "Local OCR" in body["error"]["message"]


def test_xbrl_and_ixbrl_auto_routing_and_decimal_math(tmp_path: Path) -> None:
    xbrl_xml = """<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl
  xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31"
  xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
  <xbrli:context id="FY26_DUR">
    <xbrli:period>
      <xbrli:startDate>2025-04-01</xbrli:startDate>
      <xbrli:endDate>2026-03-31</xbrli:endDate>
    </xbrli:period>
  </xbrli:context>
  <xbrli:context id="FY26_INST">
    <xbrli:period>
      <xbrli:instant>2026-03-31</xbrli:instant>
    </xbrli:period>
  </xbrli:context>
  <xbrli:unit id="INR">
    <xbrli:measure>iso4217:INR</xbrli:measure>
  </xbrli:unit>
  <ind-as:RevenueFromOperations contextRef="FY26_DUR" unitRef="INR" scale="5">
    125.5
  </ind-as:RevenueFromOperations>
  <ind-as:CostOfMaterialsConsumed contextRef="FY26_DUR" unitRef="INR" scale="5">
    75.5
  </ind-as:CostOfMaterialsConsumed>
  <ind-as:CashAndCashEquivalents contextRef="FY26_INST" unitRef="INR" scale="5">
    50
  </ind-as:CashAndCashEquivalents>
  <ind-as:EquityShareCapital contextRef="FY26_INST" unitRef="INR" scale="5">
    0
  </ind-as:EquityShareCapital>
</xbrli:xbrl>
"""
    for filename in ("filing.xbrl", "filing.xml"):
        path = tmp_path / filename
        path.write_text(xbrl_xml, encoding="utf-8")
        assert is_xbrl_document(path) is True
        res = ingest_document(path)
        assert res.source_format == "XBRL"
        assert res.document_mode == "PUBLISHED_STATEMENT"
        rev = next(r for r in res.rows if r.account_code == "4001")
        assert rev.period == "FY2025-26"
        assert rev.credit.value is not None
        assert rev.credit.value.amount == Decimal("12550000")

    ixbrl_xhtml = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
  <head>
    <ix:header><ix:resources>
      <xbrli:context id="C1"><xbrli:period>
        <xbrli:endDate>2026-03-31</xbrli:endDate>
      </xbrli:period></xbrli:context>
      <xbrli:unit id="U1"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
    </ix:resources></ix:header>
  </head>
  <body>
    <ix:nonFraction name="ind-as:RevenueFromOperations" contextRef="C1"
      unitRef="U1" scale="3">2,500</ix:nonFraction>
  </body>
</html>
"""
    xhtml_path = tmp_path / "filing.xhtml"
    xhtml_path.write_text(ixbrl_xhtml, encoding="utf-8")
    xhtml_res = ingest_document(xhtml_path)
    assert xhtml_res.source_format == "XBRL"
    assert xhtml_res.rows[0].credit.value is not None
    assert xhtml_res.rows[0].credit.value.amount == Decimal("2500000")

    app = create_app(tmp_path / "xbrl.db")
    with TestClient(app) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("filing.xbrl", xbrl_xml.encode("utf-8"), "application/xml")},
        )
        assert upload.status_code == 201
        run_meta = upload.json()["run"]
        assert run_meta["source_format"] == "XBRL"
        assert run_meta["document_mode"] == "PUBLISHED_STATEMENT"
        fetched = client.get(f"/api/runs/{run_meta['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["run"]["source_format"] == "XBRL"


def test_tally_xml_zero_regression(tmp_path: Path) -> None:
    xml_path = (
        Path(__file__).resolve().parent / "fixtures" / "tally_sample.xml"
    )
    if not xml_path.exists():
        sample = """<TrialBalance>
  <LedgerEntries>
    <LedgerEntry>
      <Code>1001</Code>
      <Name>Cash and Cash Equivalents</Name>
      <Type>Asset</Type>
      <Currency>INR</Currency>
      <Debit_FY25>1000</Debit_FY25>
      <Credit_FY25>0</Credit_FY25>
      <Debit_FY26>1200</Debit_FY26>
      <Credit_FY26>0</Credit_FY26>
    </LedgerEntry>
    <LedgerEntry>
      <Code>3001</Code>
      <Name>Share Capital</Name>
      <Type>Equity</Type>
      <Currency>INR</Currency>
      <Debit_FY25>0</Debit_FY25>
      <Credit_FY25>1000</Credit_FY25>
      <Debit_FY26>0</Debit_FY26>
      <Credit_FY26>1200</Credit_FY26>
    </LedgerEntry>
  </LedgerEntries>
</TrialBalance>
"""
        xml_path = tmp_path / "tally.xml"
        xml_path.write_text(sample, encoding="utf-8")

    assert is_xbrl_document(xml_path) is False
    res = ingest_document(xml_path)
    assert res.source_format == "TALLY_XML"
    assert res.document_mode == "TRIAL_BALANCE"
    compat_rows, compat_exc = ingest_file(xml_path)
    assert len(compat_rows) == len(res.rows)
    assert len(compat_exc) == len(res.exceptions)


def test_tsv_ingestion_and_api_metadata(tmp_path: Path) -> None:
    tsv_text = (
        "fiscal_year\taccount_code\taccount_name\tdebit\tcredit\tcurrency\n"
        "FY2025-26\t1001\tCash and Cash Equivalents\t500000\t0\tINR\n"
        "FY2025-26\t3001\tShare Capital\t0\t500000\tINR\n"
    )
    tsv_path = tmp_path / "tb.tsv"
    tsv_path.write_text(tsv_text, encoding="utf-8-sig")

    res = ingest_document(tsv_path)
    assert res.source_format == "TSV"
    assert res.document_mode == "TRIAL_BALANCE"
    assert len(res.rows) == 2

    app = create_app(tmp_path / "tsv.db")
    with TestClient(app) as client:
        project_id = _create_project(client)
        upload = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("tb.tsv", tsv_text.encode("utf-8"), "text/tab-separated-values")},
        )
        assert upload.status_code == 201
        assert upload.json()["run"]["source_format"] == "TSV"
        assert upload.json()["run"]["document_mode"] == "TRIAL_BALANCE"


def test_multisheet_published_statement_xlsx(tmp_path: Path) -> None:
    wb = Workbook()
    ws_pnl = wb.active
    assert ws_pnl is not None
    ws_pnl.title = "Profit & Loss"
    ws_pnl.append(["Statement of Profit and Loss (₹ in Crores)"])
    ws_pnl.append(["Particulars", "FY2024-25", "FY2025-26"])
    ws_pnl.append(["Revenue from Operations", 100, 120])
    ws_pnl.append(["Cost of Goods Sold", 60, 70])
    ws_pnl.append(["Total Revenue", 100, 120])

    ws_bs = wb.create_sheet("Balance Sheet")
    ws_bs.append(["Balance Sheet (₹ in Crores)"])
    ws_bs.append(["Particulars", "As at 31 March 2025", "As at 31 March 2026"])
    ws_bs.append(["Cash and Cash Equivalents", 50, 80])
    ws_bs.append(["Property, Plant and Equipment", 90, 110])
    ws_bs.append(["Trade Payables", 40, 40])
    ws_bs.append(["Share Capital", 60, 60])
    ws_bs.append(["Retained Earnings", 0, 40])
    ws_bs.append(["Total Assets", 140, 190])

    xlsx_path = tmp_path / "annual_report.xlsx"
    wb.save(str(xlsx_path))
    wb.close()

    res = ingest_document(xlsx_path)
    assert res.source_format == "XLSX"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    assert detect_scale_from_text("Amounts (₹ in Crores)") is Scale.CRORES
    assert all(r.account_name not in {"Total Revenue", "Total Assets"} for r in res.rows)

    _pnl, _bs, _cf, checks, _exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        document_mode=res.document_mode,
    )
    by_code = {c.code: c for c in checks}
    assert by_code["TB_BALANCE"].status == "NOT_APPLICABLE"
    assert by_code["TB_BALANCE"].passed is False
    assert by_code["TB_BALANCE"].difference is None
    assert by_code["BS_TALLY"].passed is True


def test_deterministic_fallback_code_and_unsupported_extension(tmp_path: Path) -> None:
    ref = SourceRef(file_name="x.pdf", page=1, row=1)
    r1 = build_published_statement_row(
        account_name="Custom Miscellaneous Reserve",
        period="FY2025-26",
        raw_amount_text="100",
        source_ref=ref,
    )
    r2 = build_published_statement_row(
        account_name="Custom Miscellaneous Reserve",
        period="FY2025-26",
        raw_amount_text="100",
        source_ref=ref,
    )
    assert r1.account_code == r2.account_code
    assert r1.account_code.startswith("STMT_")

    bad = tmp_path / "notes.docx"
    bad.write_bytes(b"not supported")
    with pytest.raises(ValueError, match=r"\.pdf"):
        ingest_document(bad)


def test_shared_supported_extensions_constant() -> None:
    from balanciv.engine.ingest import SUPPORTED_EXTENSIONS, UNSUPPORTED_EXT_MSG
    from balanciv.engine.ingest.merge import SUPPORTED_MERGE_EXTENSIONS

    assert SUPPORTED_MERGE_EXTENSIONS is SUPPORTED_EXTENSIONS
    for ext in (".csv", ".tsv", ".xlsx", ".xls", ".xml", ".xbrl", ".pdf"):
        assert ext in SUPPORTED_EXTENSIONS
        assert ext in UNSUPPORTED_EXT_MSG


def test_merge_and_batch_routes_accept_universal_formats(tmp_path: Path) -> None:
    tsv_fy25 = (
        b"fiscal_year\taccount_code\taccount_name\tdebit\tcredit\tcurrency\n"
        b"FY2024-25\t1001\tCash and Cash Equivalents\t500000\t0\tINR\n"
        b"FY2024-25\t3001\tShare Capital\t0\t300000\tINR\n"
        b"FY2024-25\t3101\tRetained Earnings\t0\t200000\tINR\n"
    )
    pdf_fy26 = _make_pdf(
        [
            "Trial Balance FY2025-26",
            "Code  Account Name                Debit       Credit",
            "1001  Cash and Cash Equivalents   600000      0",
            "3001  Share Capital               0           300000",
            "3101  Retained Earnings           0           300000",
        ]
    )
    scanned_pdf = _make_pdf([])
    xbrl_fy25 = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<xbrli:context id="C25"><xbrli:period>'
        b"<xbrli:instant>2025-03-31</xbrli:instant>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<ind-as:CashAndCashEquivalents contextRef="C25" unitRef="INR">500000'
        b"</ind-as:CashAndCashEquivalents>"
        b'<ind-as:EquityShareCapital contextRef="C25" unitRef="INR">500000'
        b"</ind-as:EquityShareCapital>"
        b"</xbrli:xbrl>"
    )
    pub_pdf_fy26 = _make_pdf(
        [
            "Financial Statements",
            "Particulars                     FY2025-26",
            "Cash and Cash Equivalents          600000",
            "Share Capital                      600000",
        ]
    )

    app = create_app(tmp_path / "merge_universal.db")
    with TestClient(app) as client:
        project_id = _create_project(client)

        # 1. Merge TSV + digital PDF (case-insensitive extensions)
        merged_resp = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("fy25_tb.TSV", tsv_fy25, "text/tab-separated-values")),
                ("files", ("fy26_tb.PDF", pdf_fy26, "application/pdf")),
            ],
        )
        assert merged_resp.status_code == 201
        merged_json = merged_resp.json()
        assert merged_json["run"]["source_format"] == "MERGED"
        assert merged_json["run"]["document_mode"] == "TRIAL_BALANCE"
        periods = {s["period"] for s in merged_json["statements"]}
        assert periods == {"FY2024-25", "FY2025-26"}

        # 2. Merge XBRL + Published Statement PDF -> stays PUBLISHED_STATEMENT
        merged_pub = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("fy25.XBRL", xbrl_fy25, "application/xml")),
                ("files", ("fy26_stmt.pdf", pub_pdf_fy26, "application/pdf")),
            ],
        )
        assert merged_pub.status_code == 201
        assert merged_pub.json()["run"]["document_mode"] == "PUBLISHED_STATEMENT"

        # 3. Merge with blank scanned PDF -> runs local OCR -> OCR_NO_FINANCIAL_TABLES (422)
        scanned_merge = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("fy25_tb.tsv", tsv_fy25, "text/tab-separated-values")),
                ("files", ("scanned.pdf", scanned_pdf, "application/pdf")),
            ],
        )
        assert scanned_merge.status_code == 422
        assert scanned_merge.json()["error"]["code"] == "OCR_NO_FINANCIAL_TABLES"
        assert "Local OCR" in scanned_merge.json()["error"]["message"]

        # 4. Separate/batch single upload route accepts .XLS (reaches xlrd, not extension reject)
        xls_single = client.post(
            f"/api/projects/{project_id}/runs",
            files={"file": ("legacy.XLS", b"not-a-real-xls", "application/vnd.ms-excel")},
        )
        assert xls_single.status_code == 422
        assert "Unsupported file extension" not in xls_single.json()["error"]["message"]
        assert "Invalid legacy .xls workbook" in xls_single.json()["error"]["message"]

        # 5. Merge route accepts .xls (reaches xlrd, not extension reject)
        xls_merge = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("fy25_tb.tsv", tsv_fy25, "text/tab-separated-values")),
                ("files", ("legacy.xls", b"not-a-real-xls", "application/vnd.ms-excel")),
            ],
        )
        assert xls_merge.status_code == 422
        assert "Unsupported file extension" not in xls_merge.json()["error"]["message"]
        assert "Invalid legacy .xls workbook" in xls_merge.json()["error"]["message"]

        # 6. Merge route rejects unsupported .docx with unified extension message
        docx_merge = client.post(
            f"/api/projects/{project_id}/runs/merged",
            files=[
                ("files", ("fy25_tb.tsv", tsv_fy25, "text/tab-separated-values")),
                ("files", ("notes.docx", b"docx", "application/octet-stream")),
            ],
        )
        assert docx_merge.status_code == 422
        assert ".pdf" in docx_merge.json()["error"]["message"]
        assert ".xbrl" in docx_merge.json()["error"]["message"]
