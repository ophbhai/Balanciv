"""Regression tests for real-world CSV, Tally XML, PDF, XBRL, and period normalization."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from balanciv.engine.ingest import SCANNED_PDF_ERROR, ingest_document
from balanciv.engine.ingest.common import (
    detect_scale_from_text,
    normalize_period_label,
    synthetic_account_code,
)
from balanciv.engine.model import AccountingFramework, Scale
from balanciv.engine.statements import build_statements


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pdf(lines: Sequence[str]) -> bytes:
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


def test_blank_code_csv_title_rows_section_header_and_filename_period(
    tmp_path: Path,
) -> None:
    csv_text = (
        "Sample Enterprise Pvt Ltd\n"
        "Detailed Trial Balance Export\n"
        "Generated from accounting software\n"
        "\n"
        "acct_no,head,debit,credit\n"
        ",Current Assets,,\n"
        ",Cash and Cash Equivalents,500000,0\n"
        ",Trade Receivables,100000,0\n"
        ",Share Capital,0,400000\n"
        ",Retained Earnings,0,200000\n"
        ",Total Debits,600000,0\n"
        ",Total,600000,600000\n"
    )
    path = tmp_path / "export_FY2023-24.csv"
    path.write_text(csv_text, encoding="utf-8")

    res = ingest_document(path)
    assert res.document_mode == "TRIAL_BALANCE"
    assert len(res.rows) == 4
    assert all(r.period == "FY2023-24" for r in res.rows)
    expected_cash_code = (
        "AUTO_"
        + hashlib.sha1(b"cash and cash equivalents", usedforsecurity=False)
        .hexdigest()[:8]
        .upper()
    )
    assert synthetic_account_code("Cash and Cash Equivalents") == expected_cash_code
    assert res.rows[0].account_code == expected_cash_code
    assert all(r.account_name != "Current Assets" for r in res.rows)
    assert all(r.account_name not in {"Total", "Total Debits"} for r in res.rows)


def test_tally_xml_all_schemas_and_generic_fallback(tmp_path: Path) -> None:
    # 1. DSPACCNAME / DSPACCINFO
    dsp_path = tmp_path / "report_FY2024-25.xml"
    dsp_path.write_text(
        "<ENVELOPE>"
        "<DSPACCNAME><DSPDISPNAME>Cash and Cash Equivalents</DSPDISPNAME></DSPACCNAME>"
        "<DSPACCINFO><DSPCLDRAMT><DSPCLDRAMTA>-125000</DSPCLDRAMTA></DSPCLDRAMT></DSPACCINFO>"
        "<DSPACCNAME><DSPDISPNAME>Share Capital</DSPDISPNAME></DSPACCNAME>"
        "<DSPACCINFO><DSPCLCRAMT><DSPCLCRAMTA>125000</DSPCLCRAMTA></DSPCLCRAMT></DSPACCINFO>"
        "</ENVELOPE>",
        encoding="utf-8",
    )
    dsp_res = ingest_document(dsp_path)
    assert len(dsp_res.rows) == 2
    assert all(r.period == "FY2024-25" for r in dsp_res.rows)

    # 2. TALLYMESSAGE / LEDGER
    ledger_path = tmp_path / "masters_FY2023-24.xml"
    ledger_path.write_text(
        "<ENVELOPE><TALLYMESSAGE>"
        '<LEDGER NAME="Cash"><BALANCE>-90000</BALANCE></LEDGER>'
        '<LEDGER NAME="Share Capital"><CLOSINGBALANCE>90000</CLOSINGBALANCE></LEDGER>'
        "</TALLYMESSAGE></ENVELOPE>",
        encoding="utf-8",
    )
    ledger_res = ingest_document(ledger_path)
    assert len(ledger_res.rows) == 2
    assert all(r.period == "FY2023-24" for r in ledger_res.rows)

    # 3. ALLLEDGERENTRIES.LIST
    voucher_path = tmp_path / "vouchers_FY2024-25.xml"
    voucher_path.write_text(
        "<ENVELOPE><VOUCHER><DATE>20240601</DATE>"
        "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash</LEDGERNAME><AMOUNT>-75000</AMOUNT>"
        "</ALLLEDGERENTRIES.LIST>"
        "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Revenue</LEDGERNAME><AMOUNT>75000</AMOUNT>"
        "</ALLLEDGERENTRIES.LIST>"
        "</VOUCHER></ENVELOPE>",
        encoding="utf-8",
    )
    voucher_res = ingest_document(voucher_path)
    assert len(voucher_res.rows) == 2

    # 4. Generic XML Ledger Fallback
    generic_path = tmp_path / "generic_export_FY2025-26.xml"
    generic_path.write_text(
        "<CustomLedgerDump>"
        "<Item><AccountName>Cash</AccountName><Debit>50000</Debit><Credit>0</Credit></Item>"
        "<Item><AccountName>Share Capital</AccountName><Debit>0</Debit>"
        "<Credit>50000</Credit></Item>"
        "</CustomLedgerDump>",
        encoding="utf-8",
    )
    generic_res = ingest_document(generic_path)
    assert len(generic_res.rows) == 2
    assert all(r.period == "FY2025-26" for r in generic_res.rows)


def test_borderless_pdf_note_col_three_fy_and_scanned_guard(tmp_path: Path) -> None:
    pdf_bytes = _make_pdf(
        [
            "Consolidated Financial Statements (Rs. in Crores)",
            "Particulars                    Note   FY2023-24   FY2024-25   FY2025-26",
            "Revenue from Operations         12     1,000.00    1,200.00    1,500.00",
            "Other Income                    13        50.00       60.00       70.00",
            "Other Equity                    14     (273.85)    (150.00)       40.00",
            "Profit/(Loss) before tax                 200.00      300.00      400.00",
            "Total Comprehensive Income               180.00      250.00      350.00",
        ]
    )
    pdf_path = tmp_path / "borderless_3fy.pdf"
    pdf_path.write_bytes(pdf_bytes)

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    assert detect_scale_from_text("Amounts (₹ in Mn)") is Scale.MILLIONS
    assert {r.period for r in res.rows} == {"FY2023-24", "FY2024-25", "FY2025-26"}
    names = {r.account_name for r in res.rows}
    assert "Profit/(Loss) before tax" not in names
    assert "Total Comprehensive Income" not in names
    eq_24 = next(
        r for r in res.rows if r.account_name == "Other Equity" and r.period == "FY2023-24"
    )
    assert eq_24.debit.value is not None
    assert eq_24.debit.value.amount == Decimal("273.85")

    near_empty_pdf = _make_pdf(["Page 1"])
    scan_path = tmp_path / "near_empty.pdf"
    scan_path.write_bytes(near_empty_pdf)
    with pytest.raises(ValueError, match="OCR_NO_FINANCIAL_TABLES"):
        ingest_document(scan_path)
    assert "SCANNED_PDF_UNSUPPORTED" in SCANNED_PDF_ERROR


def test_period_normalization_variants() -> None:
    for raw in (
        "FY 2023-24",
        "FY2023-24",
        "FY2023\u201324",
        "2023-24",
        "2023-2024",
        "FY23-24",
        "Year ended 31 March 2024",
        "As at 31 March 2024",
    ):
        assert normalize_period_label(raw) == "FY2023-24", raw


def test_published_xlsx_and_xbrl_subtotals_and_negative_other_equity(
    tmp_path: Path,
) -> None:
    # XLSX with subtotals + negative Other Equity
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Balance Sheet (₹ in Crores)"])
    ws.append(["Particulars", "As at 31 March 2024"])
    ws.append(["Cash and Cash Equivalents", 100])
    ws.append(["Right-of-Use Assets", 50])
    ws.append(["Trade Payables", 40])
    ws.append(["Lease Liabilities", 30])
    ws.append(["Equity Share Capital", 120])
    ws.append(["Other Equity", -40])
    ws.append(["Total Equity and Liabilities", 150])
    ws.append(["Profit/(Loss) for the year", 10])
    ws.append(["Total Comprehensive Income", 10])
    xlsx_path = tmp_path / "distressed.xlsx"
    wb.save(str(xlsx_path))
    wb.close()

    res = ingest_document(xlsx_path)
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    names = {r.account_name for r in res.rows}
    assert "Total Equity and Liabilities" not in names
    assert "Profit/(Loss) for the year" not in names
    assert "Total Comprehensive Income" not in names

    _pnl, bs, _cf, checks, _exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2023-24",
        document_mode=res.document_mode,
    )
    assert bs["RETAINED_EARNINGS"].figure.value is not None
    assert bs["RETAINED_EARNINGS"].figure.value.amount == Decimal("-40")
    sign_check = next(c for c in checks if c.code == "SIGN_CHECK")
    assert sign_check.passed is True

    # XBRL dimensional vs primary non-dimensional context preference
    xbrl_path = tmp_path / "dim_vs_primary.xbrl"
    xbrl_path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        b'xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<xbrli:context id="SEG"><xbrli:entity><xbrli:identifier>X</xbrli:identifier>'
        b"<xbrli:segment><xbrldi:explicitMember dimension='d'>m</xbrldi:explicitMember>"
        b"</xbrli:segment></xbrli:entity>"
        b"<xbrli:period><xbrli:endDate>2024-03-31</xbrli:endDate></xbrli:period></xbrli:context>"
        b'<xbrli:context id="PRI"><xbrli:entity><xbrli:identifier>X</xbrli:identifier>'
        b"</xbrli:entity>"
        b"<xbrli:period><xbrli:endDate>2024-03-31</xbrli:endDate></xbrli:period></xbrli:context>"
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<ind-as:RevenueFromOperations contextRef="SEG" unitRef="INR">200'
        b"</ind-as:RevenueFromOperations>"
        b'<ind-as:RevenueFromOperations contextRef="PRI" unitRef="INR">1000'
        b"</ind-as:RevenueFromOperations>"
        b'<ind-as:OtherEquity contextRef="PRI" unitRef="INR">-500'
        b"</ind-as:OtherEquity>"
        b"</xbrli:xbrl>"
    )
    xbrl_res = ingest_document(xbrl_path)
    rev_rows = [r for r in xbrl_res.rows if r.account_code == "4001"]
    assert len(rev_rows) == 1
    assert rev_rows[0].credit.value is not None
    assert rev_rows[0].credit.value.amount == Decimal("1000")
    oe_row = next(r for r in xbrl_res.rows if r.account_code == "3101")
    assert oe_row.debit.value is not None
    assert oe_row.debit.value.amount == Decimal("500")


def _make_positioned_pdf(items: Sequence[tuple[int, int, str]]) -> bytes:
    """Build a valid PDF placing each ``(x, y, text)`` at exact coordinates."""
    ops = ["BT", "/F1 9 Tf"]
    for x_pos, y_pos, text in items:
        ops.append(f"1 0 0 1 {x_pos} {y_pos} Tm ({_pdf_escape(text)}) Tj")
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


def test_generic_xbrl_camelcase_auto_mapping_zero_unmapped(tmp_path: Path) -> None:
    from balanciv.engine.ingest.xbrl_ingest import split_camel_case

    assert (
        split_camel_case("CostOfMaterialsConsumed") == "Cost Of Materials Consumed"
    )
    assert (
        split_camel_case("OtherNonCurrentFinancialLiabilities")
        == "Other Non Current Financial Liabilities"
    )

    xbrl_bytes = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<xbrli:context id="D26"><xbrli:period>'
        b"<xbrli:startDate>2025-04-01</xbrli:startDate>"
        b"<xbrli:endDate>2026-03-31</xbrli:endDate>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:context id="I26"><xbrli:period>'
        b"<xbrli:instant>2026-03-31</xbrli:instant>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<ind-as:RevenueFromOperations contextRef="D26" unitRef="INR">1000'
        b"</ind-as:RevenueFromOperations>"
        b'<ind-as:OtherIncome contextRef="D26" unitRef="INR">50</ind-as:OtherIncome>'
        b'<ind-as:EmployeeBenefitExpense contextRef="D26" unitRef="INR">200'
        b"</ind-as:EmployeeBenefitExpense>"
        b'<ind-as:DepreciationAndAmortisationExpense contextRef="D26" unitRef="INR">100'
        b"</ind-as:DepreciationAndAmortisationExpense>"
        b'<ind-as:FinanceCosts contextRef="D26" unitRef="INR">150</ind-as:FinanceCosts>'
        b'<ind-as:NetworkOperatingAndOtherExpenses contextRef="D26" unitRef="INR">700'
        b"</ind-as:NetworkOperatingAndOtherExpenses>"
        b'<ind-as:TaxExpense contextRef="D26" unitRef="INR">0</ind-as:TaxExpense>'
        b'<ind-as:ProfitLossBeforeTax contextRef="D26" unitRef="INR">-100'
        b"</ind-as:ProfitLossBeforeTax>"
        b'<ind-as:PropertyPlantAndEquipment contextRef="I26" unitRef="INR">800'
        b"</ind-as:PropertyPlantAndEquipment>"
        b'<ind-as:IntangibleAssets contextRef="I26" unitRef="INR">200</ind-as:IntangibleAssets>'
        b'<ind-as:CashAndCashEquivalents contextRef="I26" unitRef="INR">100'
        b"</ind-as:CashAndCashEquivalents>"
        b'<ind-as:EquityShareCapital contextRef="I26" unitRef="INR">500</ind-as:EquityShareCapital>'
        b'<ind-as:OtherEquity contextRef="I26" unitRef="INR">-300</ind-as:OtherEquity>'
        b'<ind-as:Borrowings contextRef="I26" unitRef="INR">600</ind-as:Borrowings>'
        b'<ind-as:TradePayables contextRef="I26" unitRef="INR">300</ind-as:TradePayables>'
        b'<ind-as:Assets contextRef="I26" unitRef="INR">1100</ind-as:Assets>'
        b"</xbrli:xbrl>"
    )
    path = tmp_path / "indas_full.xbrl"
    path.write_bytes(xbrl_bytes)
    res = ingest_document(path)
    names = {r.account_name for r in res.rows}
    assert "Profit Loss Before Tax" not in names
    assert "Assets" not in names

    pnl, _bs, _cf, _checks, exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        document_mode=res.document_mode,
    )
    unmapped = [e for e in exc if e.code == "UNMAPPED_ACCOUNT"]
    assert len(unmapped) == 0
    assert pnl["PROFIT_BEFORE_TAX"].figure.value is not None
    # 1000 + 50 - 200 - 100 - 150 - 700 = -100
    assert pnl["PROFIT_BEFORE_TAX"].figure.value.amount == Decimal("-100")


def test_pdf_word_clustering_multiline_wrapped_headers_and_note_column(
    tmp_path: Path,
) -> None:
    pdf_bytes = _make_positioned_pdf(
        [
            (40, 760, "Standalone Financial Statements (Rs. in Crores)"),
            # Multi-line stacked headers above data rows
            (370, 730, "Year ended"),
            (485, 730, "Year ended"),
            (40, 716, "Particulars"),
            (295, 716, "Note"),
            (360, 716, "31 March 2025"),
            (475, 716, "31 March 2026"),
            # Data rows with Note column + Indian commas + bracketed negatives
            (40, 696, "Revenue from Operations"),
            (300, 696, "12"),
            (380, 696, "1,000.50"),
            (495, 696, "1,250.75"),
            (40, 680, "Other Expenses"),
            (300, 680, "14"),
            (385, 680, "(275.25)"),
            (500, 680, "(310.00)"),
            (40, 664, "Property, Plant and Equipment"),
            (300, 664, "4"),
            (390, 664, "500.00"),
            (505, 664, "620.00"),
            (40, 648, "Total Assets"),
            (385, 648, "1,225.25"),
            (500, 648, "1,560.75"),
        ]
    )
    pdf_path = tmp_path / "multiline_hdr.pdf"
    pdf_path.write_bytes(pdf_bytes)

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    assert {r.period for r in res.rows} == {"FY2024-25", "FY2025-26"}
    assert all(r.account_name != "Total Assets" for r in res.rows)
    rev_26 = next(
        r
        for r in res.rows
        if r.account_name == "Revenue from Operations" and r.period == "FY2025-26"
    )
    assert rev_26.credit.value is not None
    assert rev_26.credit.value.amount == Decimal("1250.75")
    exp_25 = next(
        r for r in res.rows if r.account_name == "Other Expenses" and r.period == "FY2024-25"
    )
    assert exp_25.credit.value is not None
    assert exp_25.credit.value.amount == Decimal("275.25")


def _make_pdf_with_ops(ops: Sequence[str]) -> bytes:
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


def test_fake_numeric_periods_rejected_and_multisheet_xlsx_hygiene(tmp_path: Path) -> None:
    from balanciv.engine.ingest.common import parse_period_label, parse_published_period_header

    for bogus in ("8300", "8570", "6741", "1000", "1899", "2100", "12.5", "1,234"):
        assert parse_period_label(bogus) is None, bogus
        assert parse_published_period_header(bogus) is None, bogus

    assert parse_published_period_header("31-Mar-26") == "FY2025-26"
    assert parse_published_period_header("31.03.2026") == "FY2025-26"
    assert parse_published_period_header("31/03/2026") == "FY2025-26"
    assert parse_published_period_header("FY 25-26") == "FY2025-26"
    assert parse_published_period_header("FY26") == "FY2025-26"
    assert parse_published_period_header("2026") == "2026"

    # CSV row with bogus numeric headers must NOT accept 8300/8570/6741 as periods.
    csv_path = tmp_path / "bogus_nums.csv"
    csv_path.write_text(
        "Item,8300,8570,6741\n"
        "Revenue,100,200,300\n",
        encoding="utf-8",
    )
    bogus_res = ingest_document(csv_path)
    assert not ({r.period for r in bogus_res.rows} & {"8300", "8570", "6741"})

    # Multi-sheet XLSX with Cover, Key Ratios, P&L, and Balance Sheet.
    wb = Workbook()
    ws_cover = wb.active
    assert ws_cover is not None
    ws_cover.title = "Cover"
    ws_cover.append(["Annual Report Summary", "8300", "8570", "6741"])
    ws_cover.append(["Reference ID", 8300, 8570, 6741])

    ws_ratios = wb.create_sheet("Key Ratios")
    ws_ratios.append(["Metric", "FY2023-24", "FY2024-25", "FY2025-26"])
    ws_ratios.append(["ROE %", 10, 12, 14])

    ws_pnl = wb.create_sheet("Profit & Loss")
    ws_pnl.append(["Statement of Profit and Loss (Rs. in Crores)"])
    ws_pnl.append(["Particulars", "FY2023-24", "FY2024-25", "FY2025-26"])
    ws_pnl.append(["Revenue from Operations", 100, 120, 150])
    ws_pnl.append(["Other Expenses", 60, 70, 80])

    ws_bs = wb.create_sheet("Balance Sheet")
    ws_bs.append(["Balance Sheet (Rs. in Crores)"])
    ws_bs.append(["Particulars", "31.03.2024", "31/03/2025", "31-Mar-26"])
    ws_bs.append(["Cash and Cash Equivalents", 100, 150, 220])
    ws_bs.append(["Share Capital", 60, 60, 60])
    ws_bs.append(["Other Equity", 0, 40, 90])

    xlsx_path = tmp_path / "multisheet_hygiene.xlsx"
    wb.save(str(xlsx_path))
    wb.close()

    res = ingest_document(xlsx_path)
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert {r.period for r in res.rows} == {"FY2023-24", "FY2024-25", "FY2025-26"}
    assert all(r.account_name != "ROE %" for r in res.rows)


def test_pdf_ruled_title_box_and_centre_aligned_headers_tier3_takeover(
    tmp_path: Path,
) -> None:
    # Draw a ruled 1-column title box on page 1 so Tier 1 returns a non-financial box,
    # while centre-aligned headers sit well left of right-aligned Indian numbers below.
    ops = [
        "0.5 w",
        "40 742 530 28 re S",
        "BT",
        "/F1 10 Tf",
        "1 0 0 1 180 752 Tm (Annual Financial Statements - Rs. in Lakhs) Tj",
        "/F1 9 Tf",
        # Centre-aligned headers shifted relative to right-aligned numeric values
        "1 0 0 1 40 712 Tm (Particulars) Tj",
        "1 0 0 1 268 712 Tm (Note) Tj",
        "1 0 0 1 340 712 Tm (31-Mar-25) Tj",
        "1 0 0 1 452 712 Tm (31-Mar-26) Tj",
        # Right-aligned numeric rows (shifted right of centred headers)
        "1 0 0 1 40 692 Tm (Revenue from Operations) Tj",
        "1 0 0 1 275 692 Tm (10) Tj",
        "1 0 0 1 380 692 Tm (1,25,000.50) Tj",
        "1 0 0 1 492 692 Tm (1,45,000.75) Tj",
        "1 0 0 1 40 676 Tm (Other Expenses) Tj",
        "1 0 0 1 275 676 Tm (12) Tj",
        "1 0 0 1 388 676 Tm ((25,000.50)) Tj",
        "1 0 0 1 500 676 Tm ((30,000.25)) Tj",
        "ET",
    ]
    pdf_path = tmp_path / "ruled_box_centred_hdr.pdf"
    pdf_path.write_bytes(_make_pdf_with_ops(ops))

    res = ingest_document(pdf_path)
    assert res.source_format == "PDF"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.LAKHS
    assert {r.period for r in res.rows} == {"FY2024-25", "FY2025-26"}
    rev_25 = next(
        r
        for r in res.rows
        if r.account_name == "Revenue from Operations" and r.period == "FY2024-25"
    )
    assert rev_25.credit.value is not None
    assert rev_25.credit.value.amount == Decimal("125000.5")

    # Verify actionable diagnostic message when a digital PDF has zero financial rows.
    diag_pdf = tmp_path / "narrative_only.pdf"
    diag_pdf.write_bytes(
        _make_pdf(
            [
                "Board of Directors narrative commentary for FY2025-26",
                "This page contains prose with no financial tables at all.",
            ]
        )
    )
    with pytest.raises(ValueError, match=r"pages=1.*text_chars=.*period_headers_found=True"):
        ingest_document(diag_pdf)


def test_xbrl_filters_non_statement_facts_and_maps_ind_as_lines(tmp_path: Path) -> None:
    xbrl_bytes = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:ind-as="http://www.mca.gov.in/xbrl/ind-as/2020-03-31" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<xbrli:context id="D26"><xbrli:period>'
        b"<xbrli:startDate>2025-04-01</xbrli:startDate>"
        b"<xbrli:endDate>2026-03-31</xbrli:endDate>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:context id="I26"><xbrli:period>'
        b"<xbrli:instant>2026-03-31</xbrli:instant>"
        b"</xbrli:period></xbrli:context>"
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<xbrli:unit id="INRPerShare">'
        b"<xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure>"
        b"</xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>xbrli:shares"
        b"</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>"
        # P&L + BS facts
        b'<ind-as:RevenueFromOperations contextRef="D26" unitRef="INR">2000'
        b"</ind-as:RevenueFromOperations>"
        b'<ind-as:OtherExpenses contextRef="D26" unitRef="INR">1200</ind-as:OtherExpenses>'
        b'<ind-as:DeferredTaxExpense contextRef="D26" unitRef="INR">100'
        b"</ind-as:DeferredTaxExpense>"
        b'<ind-as:RightOfUseAssets contextRef="I26" unitRef="INR">500</ind-as:RightOfUseAssets>'
        b'<ind-as:CashAndCashEquivalents contextRef="I26" unitRef="INR">300'
        b"</ind-as:CashAndCashEquivalents>"
        b'<ind-as:EquityShareCapital contextRef="I26" unitRef="INR">400'
        b"</ind-as:EquityShareCapital>"
        b'<ind-as:OtherEquity contextRef="I26" unitRef="INR">-100</ind-as:OtherEquity>'
        b'<ind-as:LeaseLiabilities contextRef="I26" unitRef="INR">200</ind-as:LeaseLiabilities>'
        b'<ind-as:OtherNonCurrentFinancialLiabilities contextRef="I26" unitRef="INR">300'
        b"</ind-as:OtherNonCurrentFinancialLiabilities>"
        # Non-statement noise & subtotals (MUST be filtered out)
        b'<ind-as:BasicEarningsLossPerShare contextRef="D26" unitRef="INRPerShare">14.5'
        b"</ind-as:BasicEarningsLossPerShare>"
        b'<ind-as:CashFlowsFromUsedInOperatingActivities contextRef="D26" unitRef="INR">900'
        b"</ind-as:CashFlowsFromUsedInOperatingActivities>"
        b'<ind-as:TotalAssets contextRef="I26" unitRef="INR">800</ind-as:TotalAssets>'
        b'<ind-as:ProfitLossBeforeTax contextRef="D26" unitRef="INR">800'
        b"</ind-as:ProfitLossBeforeTax>"
        b"</xbrli:xbrl>"
    )
    path = tmp_path / "indas_clean.xbrl"
    path.write_bytes(xbrl_bytes)
    res = ingest_document(path)
    names = {r.account_name for r in res.rows}
    assert "Basic Earnings Loss Per Share" not in names
    assert "Cash Flows From Used In Operating Activities" not in names
    assert "Total Assets" not in names
    assert "Profit Loss Before Tax" not in names

    pnl, bs, _cf, _checks, exc = build_statements(
        res.rows,
        framework=AccountingFramework.IND_AS_SCH_III,
        period="FY2025-26",
        document_mode=res.document_mode,
    )
    assert [e for e in exc if e.code == "UNMAPPED_ACCOUNT"] == []
    assert pnl["PROFIT_BEFORE_TAX"].figure.value is not None
    assert pnl["PROFIT_BEFORE_TAX"].figure.value.amount == Decimal("800")
    assert pnl["TAX_EXPENSE"].figure.value is not None
    assert pnl["TAX_EXPENSE"].figure.value.amount == Decimal("100")
    assert bs["RETAINED_EARNINGS"].figure.value is not None
    assert bs["RETAINED_EARNINGS"].figure.value.amount == Decimal("-100")
    assert bs["FIXED_ASSETS_PPE"].figure.value is not None
    assert bs["FIXED_ASSETS_PPE"].figure.value.amount == Decimal("500")
    assert bs["NON_CURRENT_LEASE_LIABILITIES"].figure.value is not None
    assert bs["NON_CURRENT_LEASE_LIABILITIES"].figure.value.amount == Decimal("200")
    assert bs["OTHER_NON_CURRENT_LIABILITIES"].figure.value is not None
    assert bs["OTHER_NON_CURRENT_LIABILITIES"].figure.value.amount == Decimal("300")
    assert bs["LONG_TERM_LIABILITIES"].figure.value is not None
    assert bs["LONG_TERM_LIABILITIES"].figure.value.amount == Decimal("500")


def test_ocr_numeric_cell_hygiene() -> None:
    from balanciv.engine.ingest.ocr_pdf import normalize_ocr_numeric_cell

    assert normalize_ocr_numeric_cell("1, 25,000") == "1,25,000"
    assert normalize_ocr_numeric_cell("1O,25O.5O") == "10,250.50"
    assert normalize_ocr_numeric_cell("(l,250)") == "(1,250)"
    assert normalize_ocr_numeric_cell("-1,250") == "-1,250"
    assert normalize_ocr_numeric_cell("\u22121,250") == "\u22121,250"
    assert normalize_ocr_numeric_cell("Other Operating Expenses") == "Other Operating Expenses"
    assert normalize_ocr_numeric_cell("Loan from Bank") == "Loan from Bank"


def test_scanned_image_pdf_local_ocr_end_to_end(tmp_path: Path) -> None:
    """Render a 2-year financial table onto a PIL image-only PDF and verify local OCR."""
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    width, height = 2200, 1200
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    title_font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    body_font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    if font_path.exists():
        title_font = ImageFont.truetype(str(font_path), 44)
        body_font = ImageFont.truetype(str(font_path), 36)
    else:
        title_font = ImageFont.load_default()
        body_font = ImageFont.load_default()

    draw.text(
        (90, 60),
        "Statement of Profit and Loss (Rs. in Crores)",
        fill="black",
        font=title_font,
    )
    rows = [
        ("Particulars", "FY2023-24", "FY2024-25"),
        ("Revenue from Operations", "12,500", "14,250"),
        ("Cost of Goods Sold", "7,000", "8,000"),
        ("Other Expenses", "(1,250)", "(1,500)"),
        ("Cash and Cash Equivalents", "3,500", "4,200"),
        ("Share Capital", "5,000", "5,000"),
        ("Other Equity", "(1,250)", "(800)"),
    ]
    y = 180
    col_x = (90, 1260, 1740)
    # Draw crisp table grid lines for TableFormer + RapidOCR accuracy.
    draw.rectangle([70, 160, 2100, 160 + len(rows) * 110], outline="black", width=3)
    for row_idx, (label, v1, v2) in enumerate(rows):
        row_top = y + row_idx * 110
        if row_idx > 0:
            draw.line([(70, row_top - 15), (2100, row_top - 15)], fill="black", width=2)
        draw.text((col_x[0], row_top + 10), label, fill="black", font=body_font)
        draw.text((col_x[1], row_top + 10), v1, fill="black", font=body_font)
        draw.text((col_x[2], row_top + 10), v2, fill="black", font=body_font)
    draw.line([(1220, 160), (1220, 160 + len(rows) * 110)], fill="black", width=2)
    draw.line([(1700, 160), (1700, 160 + len(rows) * 110)], fill="black", width=2)

    pdf_buf = BytesIO()
    image.save(pdf_buf, format="PDF", resolution=200.0)
    scanned_path = tmp_path / "scanned_fs.pdf"
    scanned_path.write_bytes(pdf_buf.getvalue())

    res = ingest_document(scanned_path)
    assert res.source_format == "PDF (OCR)"
    assert res.document_mode == "PUBLISHED_STATEMENT"
    assert res.detected_scale is Scale.CRORES
    assert any(
        e.code == "OCR_EXTRACTED"
        and e.severity.value == "WARNING"
        and "local OCR" in e.message
        for e in res.exceptions
    )
    assert {"FY2023-24", "FY2024-25"} <= {r.period for r in res.rows}
    rev_24 = next(
        r
        for r in res.rows
        if "revenue" in r.account_name.casefold() and r.period == "FY2023-24"
    )
    assert rev_24.credit.value is not None
    assert rev_24.credit.value.amount == Decimal("12500")
    oe_24 = next(
        r
        for r in res.rows
        if "other equity" in r.account_name.casefold() and r.period == "FY2023-24"
    )
    assert oe_24.debit.value is not None
    assert oe_24.debit.value.amount == Decimal("1250")


def test_indian_tb_schedule_iii_synonyms_and_suspense_guard() -> None:
    from balanciv.engine.mapping import CANONICAL_LINE_ITEMS, map_account_to_line, map_ledger_rows
    from balanciv.engine.model import Currency, SourceRef, ledger_row_from_text

    cases = [
        ("Cash in hand", "CASH_AND_CASH_EQUIVALENTS", "DEBIT"),
        ("Petty cash", "CASH_AND_CASH_EQUIVALENTS", "DEBIT"),
        ("Bank - current accounts", "CASH_AND_CASH_EQUIVALENTS", "DEBIT"),
        ("Current account", "CASH_AND_CASH_EQUIVALENTS", "DEBIT"),
        ("Bank balance", "CASH_AND_CASH_EQUIVALENTS", "DEBIT"),
        ("Prepaid expenses", "PREPAID_EXPENSES", "DEBIT"),
        ("Prepayments", "PREPAID_EXPENSES", "DEBIT"),
        ("Other receivables", "OTHER_RECEIVABLES", "DEBIT"),
        ("Receivables - others", "OTHER_RECEIVABLES", "DEBIT"),
        ("Deferred charges", "OTHER_NON_CURRENT_ASSETS", "DEBIT"),
        ("Deferred expenditure", "OTHER_NON_CURRENT_ASSETS", "DEBIT"),
        ("Securities premium", "RETAINED_EARNINGS", "CREDIT"),
        ("Share premium", "RETAINED_EARNINGS", "CREDIT"),
        ("Other reserves and comprehensive income", "RETAINED_EARNINGS", "CREDIT"),
        ("OCI", "RETAINED_EARNINGS", "CREDIT"),
        ("Other comprehensive income", "RETAINED_EARNINGS", "CREDIT"),
        ("Accrued expenses", "ACCRUED_EXPENSES", "CREDIT"),
        ("Expenses payable", "ACCRUED_EXPENSES", "CREDIT"),
        ("Accruals", "ACCRUED_EXPENSES", "CREDIT"),
        ("Current maturities of long-term debt", "CURRENT_BORROWINGS", "CREDIT"),
        ("Current maturities", "CURRENT_BORROWINGS", "CREDIT"),
        ("Interest and finance charges", "INTEREST_EXPENSE", "DEBIT"),
        ("Finance cost", "INTEREST_EXPENSE", "DEBIT"),
        ("Share of JV and associates", "SHARE_OF_JV_ASSOCIATES", "CREDIT"),
        ("Share of profit of associates", "SHARE_OF_JV_ASSOCIATES", "CREDIT"),
    ]
    for name, expected_key, expected_nb in cases:
        canonical, conf, nb = map_account_to_line(name, None)
        assert canonical == expected_key, f"{name}: got {canonical}"
        assert canonical in CANONICAL_LINE_ITEMS
        assert conf > 0
        assert nb is not None and nb.value == expected_nb
        # Share of JV/associates must NEVER be forced into REVENUE.
        if "associate" in name.casefold() or "jv" in name.casefold():
            assert canonical != "REVENUE"

    # Suspense MUST remain unmapped even when paired with an auto-mappable name/code.
    for suspense_name in ("Suspense account", "Suspense", "Branch Suspense A/c"):
        canonical, conf, nb = map_account_to_line(suspense_name, "3101")
        assert canonical is None
        assert conf == 0.0
        assert nb is None

    # Verify negative OCI/securities premium sign preservation, deferred charges note,
    # and suspense warning flag inside map_ledger_rows.
    ref = SourceRef(file_name="tb.csv", row=1)
    rows = [
        ledger_row_from_text(
            account_code="A1",
            account_name="Other reserves and comprehensive income",
            period="FY2025-26",
            debit_text="250",
            credit_text="0",
            source_ref=ref,
            currency=Currency.INR,
            scale=Scale.UNITS,
        ),
        ledger_row_from_text(
            account_code="A2",
            account_name="Deferred charges",
            period="FY2025-26",
            debit_text="100",
            credit_text="0",
            source_ref=ref,
            currency=Currency.INR,
            scale=Scale.UNITS,
        ),
        ledger_row_from_text(
            account_code="A3",
            account_name="Suspense account",
            period="FY2025-26",
            debit_text="50",
            credit_text="0",
            source_ref=ref,
            currency=Currency.INR,
            scale=Scale.UNITS,
        ),
    ]
    mapped, exceptions = map_ledger_rows(rows)
    oci_line = next(m for m in mapped if m.code == "RETAINED_EARNINGS")
    assert oci_line.figure.value is not None
    assert oci_line.figure.value.amount == Decimal("-250")
    exc_codes = {e.code for e in exceptions}
    assert "DEFERRED_CHARGES_NOTE" in exc_codes
    assert "SUSPENSE_ACCOUNT_FLAG" in exc_codes
    assert "UNMAPPED_ACCOUNT" in exc_codes


def test_conjunction_punctuation_normalization_and_current_receivables() -> None:
    from balanciv.engine.ingest.common import synthetic_account_code
    from balanciv.engine.mapping import map_account_to_line

    variants = (
        ("Trade and other current receivables", "TRADE_RECEIVABLES"),
        ("Trade & other current receivables", "TRADE_RECEIVABLES"),
        ("  TRADE,  &   Other   Current Receivables  ", "TRADE_RECEIVABLES"),
        ("Other current receivables", "OTHER_RECEIVABLES"),
    )
    for label, expected in variants:
        code = synthetic_account_code(label)
        canonical, conf, nb = map_account_to_line(label, code)
        assert canonical == expected, label
        assert conf >= 0.9
        assert nb is not None and nb.value == "DEBIT"

    # Conjunction normalization also matches exact existing rules with '&'.
    canonical, conf, nb = map_account_to_line(
        "Cash & Cash Equivalents", synthetic_account_code("Cash & Cash Equivalents")
    )
    assert canonical == "CASH_AND_CASH_EQUIVALENTS"
    assert conf == 1.0
    assert nb is not None and nb.value == "DEBIT"




