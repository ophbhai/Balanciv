"""Phase P4 regression (T1, T3, Tally R02) and metamorphic invariance tests."""

from __future__ import annotations

from io import BytesIO
from typing import Any

import openpyxl

from balanciv.compiler import SemanticCompiler
from balanciv.extractors import extract_excel
from balanciv.grid import normalize_grid, normalize_grids
from balanciv.kernel.schemas import Cell, TableBlock


def _cell(row: int, col: int, text: str, **kwargs: object) -> Cell:
    return Cell(
        cell_id=f"c_{row}_{col}",
        evidence_id=f"e_{row}_{col}",
        row=row,
        col=col,
        raw_text=text,
        **kwargs,  # type: ignore[arg-type]
    )


def _xlsx_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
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
    return buf.getvalue()


def test_t1_published_statement_regression_note_eps_memo_and_broken_subtotal() -> None:
    pnl_rows = [
        ["Statement of Profit and Loss (INR in Millions)", "", "", "", ""],
        ["Particulars", "Note", "FY 2024-25", "FY 2023-24", "FY 2022-23"],
        ["Revenue from operations", "31", "4,20,000", "4,00,000", "3,80,000"],
        ["Other income", "32", "10,000", "8,000", "6,000"],
        ["Total income", "", "4,30,000", "4,08,000", "3,86,000"],
        ["Earnings per equity share", "", "", "", ""],
        ["Basic (in Rs.)", "", "1.25", "-0.50", "-1.10"],
        ["Diluted (in Rs.)", "", "1.25", "-0.50", "-1.10"],
    ]
    bs_rows = [
        ["Balance Sheet (INR in Millions)", "", "", "", ""],
        [
            "Particulars",
            "Note",
            "As at 31 March 2025",
            "As at 31 March 2024",
            "As at 31 March 2023",
        ],
        ["ASSETS", "", "", "", ""],
        ["Property, plant and equipment", "8", "50,000", "48,000", "46,000"],
        ["Trade receivables", "9", "20,000", "18,000", "15,000"],
        ["Total assets", "", "70,000", "66,000", "61,000"],
    ]
    cf_rows = [
        ["Cash Flow Statement (INR in Millions)", "", "", "", ""],
        ["Particulars", "Note", "FY 2024-25", "FY 2023-24", "FY 2022-23"],
        ["Net cash from operating activities (A)", "", "95,000", "82,000", "70,000"],
        ["Memo: cash interest paid (already included in C)", "", "12,000", "11,000", "10,000"],
    ]
    raw = _xlsx_bytes({"Profit and Loss": pnl_rows, "Balance Sheet": bs_rows, "Cash Flow": cf_rows})
    extracted = extract_excel(raw, filename="T1_VI_Published_Financials.xlsx", source_format="XLSX")
    grids = normalize_grids(extracted.tables)
    doc = SemanticCompiler().compile(grids)

    assert doc.doc_mode == "PUBLISHED_STATEMENT"

    pnl_tbl = next(t for t in doc.tables if t.sheet_or_page == "Profit and Loss")
    roles = {c.col: c.role for c in pnl_tbl.column_assignments}
    assert roles[1] == "particulars"
    assert roles[2] == "note_ref"  # Note column NEVER swapped with particulars!

    rev = next(r for r in pnl_tbl.typed_rows if r.label == "Revenue from operations")
    assert rev.row_type == "LEDGER" and rev.value_kind == "MONEY"
    assert rev.note_ref == "31"
    rev_fy25 = next(c for c in rev.cells if c.col == 3)
    assert rev_fy25.scale_pow10 == 6  # MILLIONS!
    assert rev_fy25.amount_minor == 420_000 * (10**6) * 100
    assert rev_fy25.verification_level == "V2" and rev_fy25.level_basis == "SOURCE_EXACT"

    tot_inc = next(r for r in pnl_tbl.typed_rows if r.label == "Total income")
    assert tot_inc.row_type == "SUBTOTAL"
    assert tot_inc.subtotal_verified is True
    assert tot_inc.is_aggregatable is False

    # EPS rows isolated as PER_SHARE inside memo_facts (unscaled, amount_minor=None).
    basic_eps = next(r for r in pnl_tbl.typed_rows if "Basic" in r.label)
    assert basic_eps.row_type == "MEMO" and basic_eps.value_kind == "PER_SHARE"
    assert all(c.amount_minor is None for c in basic_eps.cells)
    assert any("Basic" in mf.label and mf.value_kind == "PER_SHARE" for mf in doc.memo_facts)

    cf_tbl = next(t for t in doc.tables if t.sheet_or_page == "Cash Flow")
    cfo = next(r for r in cf_tbl.typed_rows if "Net cash from operating" in r.label)
    assert cfo.row_type == "SUBTOTAL"
    memo = next(r for r in cf_tbl.typed_rows if r.label.startswith("Memo:"))
    assert memo.row_type == "MEMO" and memo.is_aggregatable is False

    # Deliberately break a subtotal -> MUST be UNVERIFIED + SUBTOTAL_MISMATCH (never LEDGER!).
    broken_pnl = [row[:] for row in pnl_rows]
    broken_pnl[4][2] = "9,99,999"
    b_raw = _xlsx_bytes({"Profit and Loss": broken_pnl})
    b_doc = SemanticCompiler().compile(
        normalize_grids(extract_excel(b_raw, filename="broken.xlsx").tables)
    )
    b_tot = next(r for r in b_doc.typed_rows if r.label == "Total income")
    assert b_tot.row_type == "UNVERIFIED"
    assert b_tot.subtotal_verified is False
    assert b_tot.is_aggregatable is False
    assert any(f.code == "SUBTOTAL_MISMATCH" for f in b_doc.flags)


def test_t3_telecom_trial_balance_dash_policy_rounding_leading_zero_and_footer() -> None:
    tb_block = TableBlock(
        table_id="t3_tb",
        blob_sha256="9" * 64,
        sheet_or_page="Trial Balance",
        headers=(),
        header_row_count=1,
        cells=(
            _cell(1, 1, "Account Code", bold=True),
            _cell(1, 2, "Particulars", bold=True),
            _cell(1, 3, "Debit (in Lakhs)", bold=True),
            _cell(1, 4, "Credit (in Lakhs)", bold=True),
            _cell(2, 1, "0010"),
            _cell(2, 2, "Cash in hand"),
            _cell(2, 3, "5,03,83,100.00"),
            _cell(2, 4, "-"),
            _cell(3, 1, "0020"),
            _cell(3, 2, "Sundry Debtors"),
            _cell(3, 3, "1,000.00"),
            _cell(3, 4, "-"),
            _cell(4, 1, "0030"),
            _cell(4, 2, "Trade Payables"),
            _cell(4, 3, "-"),
            _cell(4, 4, "500.00"),
            _cell(5, 1, "0040"),
            _cell(5, 2, "Capital Account"),
            _cell(5, 3, "-"),
            _cell(5, 4, "1,000.00"),
            _cell(6, 1, "0050"),
            _cell(6, 2, "Bank Accounts"),
            _cell(6, 3, "200.00"),
            _cell(6, 4, "-"),
            _cell(7, 1, "0060"),
            _cell(7, 2, "Sales Accounts"),
            _cell(7, 3, "-"),
            _cell(7, 4, "300.00"),
            # (DASH, DASH) zero-balance ledger
            _cell(8, 1, "0070"),
            _cell(8, 2, "Dormant Deposit"),
            _cell(8, 3, "-"),
            _cell(8, 4, "-"),
            # (number, empty) -> MISSING (not converted!)
            _cell(9, 1, "0080"),
            _cell(9, 2, "Unfinished Entry"),
            _cell(9, 3, "10.00"),
            # (number, NA) -> FORMAT_AMBIGUOUS (not converted!)
            _cell(10, 1, "0090"),
            _cell(10, 2, "Pending Audit"),
            _cell(10, 3, "20.00"),
            _cell(10, 4, "N/A"),
            # V3 Exception: "Rounding off" WITH account_code inside TB -> LEDGER (not CHECK_ROW)!
            _cell(11, 1, "0999"),
            _cell(11, 2, "Rounding off"),
            _cell(11, 3, "0.50"),
            _cell(11, 4, "-"),
            # Grand Total dashes MUST NOT be touched by NullPolicyEngine.
            _cell(12, 2, "Grand Total"),
            _cell(12, 3, "-"),
            _cell(12, 4, "-"),
            # V3 Footer / Signature block numbers MUST be NOISE (never LEDGER).
            _cell(13, 2, "For and on behalf of the Board"),
            _cell(13, 3, "123456"),
            _cell(14, 2, "DIN: 00987654"),
            _cell(14, 3, "2025"),
            _cell(15, 2, "Page 1 of 2"),
            # Additional realistic telecom TB rows (all paired dashes) so AUTO >= 90% triggers.
            _cell(16, 1, "0100"),
            _cell(16, 2, "Spectrum Rights"),
            _cell(16, 3, "450.00"),
            _cell(16, 4, "-"),
            _cell(17, 1, "0110"),
            _cell(17, 2, "Tower Lease Asset"),
            _cell(17, 3, "310.00"),
            _cell(17, 4, "-"),
            _cell(18, 1, "0120"),
            _cell(18, 2, "Network Equipment"),
            _cell(18, 3, "290.00"),
            _cell(18, 4, "-"),
            _cell(19, 1, "0130"),
            _cell(19, 2, "Software Licenses"),
            _cell(19, 3, "80.00"),
            _cell(19, 4, "-"),
            _cell(20, 1, "0140"),
            _cell(20, 2, "Prepaid Expenses"),
            _cell(20, 3, "15.00"),
            _cell(20, 4, "-"),
            _cell(21, 1, "0150"),
            _cell(21, 2, "Deferred Tax Asset"),
            _cell(21, 3, "45.00"),
            _cell(21, 4, "-"),
            _cell(22, 1, "0160"),
            _cell(22, 2, "Security Deposits"),
            _cell(22, 3, "25.00"),
            _cell(22, 4, "-"),
            _cell(23, 1, "0170"),
            _cell(23, 2, "Employee Benefits"),
            _cell(23, 3, "-"),
            _cell(23, 4, "60.00"),
            _cell(24, 1, "0180"),
            _cell(24, 2, "Unearned Revenue"),
            _cell(24, 3, "-"),
            _cell(24, 4, "110.00"),
            _cell(25, 1, "0190"),
            _cell(25, 2, "Accrued Expenses"),
            _cell(25, 3, "-"),
            _cell(25, 4, "95.00"),
            _cell(26, 1, "0200"),
            _cell(26, 2, "Short Term Debt"),
            _cell(26, 3, "-"),
            _cell(26, 4, "400.00"),
            _cell(27, 1, "0210"),
            _cell(27, 2, "Long Term Debt"),
            _cell(27, 3, "-"),
            _cell(27, 4, "850.00"),
            _cell(28, 1, "0220"),
            _cell(28, 2, "License Fee Payable"),
            _cell(28, 3, "-"),
            _cell(28, 4, "210.00"),
            _cell(29, 1, "0230"),
            _cell(29, 2, "Finance Costs"),
            _cell(29, 3, "130.00"),
            _cell(29, 4, "-"),
        ),
    )
    doc = SemanticCompiler(dash_policy="AUTO").compile([normalize_grid(tb_block)])
    assert doc.doc_mode == "TRIAL_BALANCE"

    r2 = next(r for r in doc.typed_rows if r.row_num == 2)
    assert r2.account_code == "0010"  # Leading zero preserved!
    c2_dr = next(c for c in r2.cells if c.col == 3)
    c2_cr = next(c for c in r2.cells if c.col == 4)
    assert c2_dr.scale_pow10 == 5  # LAKHS!
    assert c2_dr.amount_minor == 50383100 * (10**5) * 100
    assert c2_cr.resolved_as == "ZERO_BY_POLICY"
    assert c2_cr.policy_id == "TB_PAIRED_DASH_AS_ZERO"
    assert c2_cr.amount_minor == 0

    r8 = next(r for r in doc.typed_rows if r.row_num == 8)
    assert r8.row_type == "LEDGER"
    assert any(f.code == "ZERO_BALANCE_LEDGER" and f.row == 8 for f in doc.flags)

    assert any(f.code == "MISSING" and f.row == 9 for f in doc.flags)
    assert any(f.code == "FORMAT_AMBIGUOUS" and f.row == 10 for f in doc.flags)
    assert any(f.code == "TB-018" for f in doc.flags)

    # Rounding ledger with account code stays LEDGER!
    r11 = next(r for r in doc.typed_rows if r.row_num == 11)
    assert r11.row_type == "LEDGER" and r11.account_code == "0999"

    # Grand Total dashes untouched by NullPolicyEngine!
    r12 = next(r for r in doc.typed_rows if r.row_num == 12)
    assert r12.row_type == "GRAND_TOTAL"
    assert all(c.resolved_as is None for c in r12.cells)

    # Footer / DIN / Page numbers strictly NOISE!
    for fnum in (13, 14, 15):
        rf = next(r for r in doc.typed_rows if r.row_num == fnum)
        assert rf.row_type == "NOISE" and rf.is_aggregatable is False


def test_tally_sign_calibration_r02_picks_convention_and_flags_ambiguous() -> None:
    def _make_tally_tb(sign: int, deemed_pos_debit: str) -> TableBlock:
        return TableBlock(
            table_id="tally_cal",
            blob_sha256="7" * 64,
            sheet_or_page="ledgers",
            headers=(),
            header_row_count=1,
            metadata=(("raw_ctrl_stripped", "0"),),
            cells=(
                _cell(1, 1, "Name", bold=True),
                _cell(1, 2, "Parent", bold=True),
                _cell(1, 3, "ClosingBalance", bold=True),
                _cell(2, 1, "Petty Cash"),
                _cell(2, 2, "Cash-in-Hand"),
                _cell(2, 3, str(sign * 100), metadata=(("is_deemed_positive", deemed_pos_debit),)),
                _cell(3, 1, "Customer A"),
                _cell(3, 2, "Sundry Debtors"),
                _cell(3, 3, str(sign * 200), metadata=(("is_deemed_positive", deemed_pos_debit),)),
                _cell(4, 1, "Owner Equity"),
                _cell(4, 2, "Capital Account"),
                _cell(4, 3, str(-sign * 300), metadata=(("is_deemed_positive", "No"),)),
            ),
        )

    doc_b = SemanticCompiler().compile([normalize_grid(_make_tally_tb(-1, "Yes"))])
    assert doc_b.tally_calibration is not None
    assert doc_b.tally_calibration.convention == "TALLY_NEGATIVE_DEBIT"
    assert doc_b.tally_calibration.verified is True

    doc_a = SemanticCompiler().compile([normalize_grid(_make_tally_tb(1, "No"))])
    assert doc_a.tally_calibration is not None
    assert doc_a.tally_calibration.convention == "STANDARD_POSITIVE_DEBIT"
    assert doc_a.tally_calibration.verified is True

    # Anchorless Tally TB marks AMBIGUOUS / UNVERIFIED + emits TB-016.
    anchorless = TableBlock(
        table_id="tally_unk",
        blob_sha256="8" * 64,
        sheet_or_page="ledgers",
        headers=(),
        header_row_count=1,
        metadata=(("raw_ctrl_stripped", "0"),),
        cells=(
            _cell(1, 1, "Name", bold=True),
            _cell(1, 2, "Parent", bold=True),
            _cell(1, 3, "ClosingBalance", bold=True),
            _cell(2, 1, "Alpha"),
            _cell(2, 2, "Custom Bucket"),
            _cell(2, 3, "-100"),
            _cell(3, 1, "Beta"),
            _cell(3, 2, "Custom Bucket"),
            _cell(3, 3, "100"),
        ),
    )
    doc_amb = SemanticCompiler().compile([normalize_grid(anchorless)])
    assert doc_amb.tally_calibration is not None
    assert doc_amb.tally_calibration.convention == "AMBIGUOUS"
    assert doc_amb.tally_calibration.verified is False
    assert any(f.code == "TB-016" for f in doc_amb.flags)


def test_metamorphic_invariance_sheet_shuffle_and_blank_rows() -> None:
    s_pnl = [
        ["Statement of Profit and Loss (INR in Lakhs)", "", ""],
        ["Particulars", "Note", "FY 2024-25"],
        ["Revenue from operations", "21", "1,000.00"],
        ["Other income", "22", "100.00"],
        ["Total income", "", "1,100.00"],
    ]
    s_bs = [
        ["Balance Sheet (INR in Lakhs)", "", ""],
        ["Particulars", "Note", "As at 31 March 2025"],
        ["Cash and cash equivalents", "10", "500.00"],
        ["Trade receivables", "11", "300.00"],
        ["Total assets", "", "800.00"],
    ]
    raw1 = _xlsx_bytes({"PnL": s_pnl, "BS": s_bs})
    # Shuffle sheet order AND inject blank rows inside both sheets.
    raw2 = _xlsx_bytes(
        {
            "BS": [s_bs[0], ["", "", ""], *s_bs[1:3], ["", "", ""], *s_bs[3:]],
            "PnL": [s_pnl[0], ["", "", ""], *s_pnl[1:3], ["", "", ""], *s_pnl[3:]],
        }
    )

    def _signature(
        data: bytes,
    ) -> tuple[str, list[tuple[str, str, str, list[int], list[str]]]]:
        doc = SemanticCompiler().compile(
            normalize_grids(extract_excel(data, filename="meta.xlsx").tables)
        )
        sig_rows = sorted(
            (
                r.label,
                str(r.row_type),
                str(r.value_kind),
                [c.amount_minor for c in r.cells if c.amount_minor is not None],
                [
                    p.period_key.canonical_label
                    for p in doc.period_columns
                    if p.period_key is not None and p.col in {c.col for c in r.cells}
                ],
            )
            for r in doc.typed_rows
            if r.row_type not in {"BLANK", "HEADER"}
        )
        return doc.doc_mode, sig_rows

    assert _signature(raw1) == _signature(raw2)
