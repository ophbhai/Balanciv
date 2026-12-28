"""Block ``B2`` Excel / Calc adapter (``openpyxl``, ``python-calamine``, ``xlrd``)."""

from __future__ import annotations

import zipfile
from decimal import Decimal
from io import BytesIO
from typing import Any

from lxml import etree  # type: ignore[import-untyped]

from balanciv.errors import error_payload
from balanciv.extractors.models import ExtractionResult, extract_scale_hint
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes, sha256_text
from balanciv.kernel.schemas import Cell, TableBlock
from balanciv.router.sheet_classifier import SheetClassification, classify_sheet

PARSER_NAME = "excel_adapter"
PARSER_VERSION = "1.0"
_SAFE_XML_PARSER = etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    huge_tree=False,
    load_dtd=False,
    recover=False,
)


def _cell_raw_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _build_table_from_matrix(
    *,
    digest: str,
    filename: str,
    sheet_name: str,
    table_index: int,
    rows: list[list[str]],
    parser_name: str,
    extra_cells: dict[tuple[int, int], Cell] | None = None,
    hidden_rows: tuple[int, ...] = (),
    hidden_cols: tuple[int, ...] = (),
    confidence: Decimal = Decimal("1.0"),
) -> TableBlock:
    max_cols = max((len(r) for r in rows), default=0)
    scale_hint: str | None = None
    for row in rows[:10]:
        hint = extract_scale_hint(" ".join(row))
        if hint is not None:
            scale_hint = hint
            break

    cells: list[Cell] = []
    for r_idx, row in enumerate(rows, start=1):
        for c_idx in range(1, max_cols + 1):
            override = extra_cells.get((r_idx, c_idx)) if extra_cells else None
            if override is not None:
                cells.append(override)
                continue
            raw_val = row[c_idx - 1] if c_idx - 1 < len(row) else ""
            if raw_val == "":
                continue
            cells.append(
                Cell(
                    cell_id=cell_id(digest, sheet_name, r_idx, c_idx),
                    evidence_id=evidence_id(digest, f"{sheet_name}:R{r_idx}C{c_idx}", raw_val),
                    row=r_idx,
                    col=c_idx,
                    raw_text=raw_val,
                    hidden=(r_idx in hidden_rows) or (c_idx in hidden_cols),
                )
            )
    headers = tuple(rows[0][i] if rows and i < len(rows[0]) else "" for i in range(max_cols))
    return TableBlock(
        table_id=f"tbl_{sha256_text(f'{digest}:{sheet_name}:{table_index}')[:16]}",
        blob_sha256=digest,
        sheet_or_page=sheet_name,
        headers=headers,
        cells=tuple(cells),
        confidence=confidence,
        parser_name=parser_name,
        parser_version=PARSER_VERSION,
        sheet=sheet_name,
        title=sheet_name,
        scale_hint=scale_hint,
        source=filename,
        hidden_rows=hidden_rows,
        hidden_cols=hidden_cols,
    )


def _extract_xlsx_openpyxl(
    data: bytes, filename: str, digest: str
) -> tuple[list[TableBlock], list[SheetClassification], list[dict[str, Any]]]:
    import openpyxl
    from openpyxl.utils import column_index_from_string

    wb_vals = openpyxl.load_workbook(BytesIO(data), data_only=True, read_only=False)
    wb_forms = openpyxl.load_workbook(BytesIO(data), data_only=False, read_only=False)
    tables: list[TableBlock] = []
    classifications: list[SheetClassification] = []
    warnings: list[dict[str, Any]] = []
    try:
        for idx, sheet_name in enumerate(wb_vals.sheetnames):
            try:
                ws_val = wb_vals[sheet_name]
                ws_form = wb_forms[sheet_name]
                is_hidden = ws_val.sheet_state != "visible"

                merge_spans: dict[tuple[int, int], tuple[int, int]] = {}
                for merged in ws_form.merged_cells.ranges:
                    row_span = merged.max_row - merged.min_row + 1
                    col_span = merged.max_col - merged.min_col + 1
                    merge_spans[(merged.min_row, merged.min_col)] = (row_span, col_span)

                hidden_rows = tuple(
                    sorted(
                        int(r_idx)
                        for r_idx, dim in ws_form.row_dimensions.items()
                        if bool(dim.hidden)
                    )
                )
                hidden_cols_list: list[int] = []
                for col_letter, cdim in ws_form.column_dimensions.items():
                    if bool(cdim.hidden):
                        try:
                            hidden_cols_list.append(column_index_from_string(str(col_letter)))
                        except ValueError:
                            continue
                hidden_cols = tuple(sorted(set(hidden_cols_list)))

                max_row = ws_val.max_row or 0
                max_col = ws_val.max_column or 0
                sample_rows: list[list[str]] = []
                cells: list[Cell] = []
                scale_hint: str | None = None

                for r_idx in range(1, max_row + 1):
                    row_strs: list[str] = []
                    for c_idx in range(1, max_col + 1):
                        val_cell = ws_val.cell(r_idx, c_idx)
                        form_cell = ws_form.cell(r_idx, c_idx)
                        raw_cached = _cell_raw_text(val_cell.value)
                        form_val = form_cell.value
                        formula: str | None = None
                        if isinstance(form_val, str) and form_val.startswith("="):
                            formula = form_val
                        raw_text = raw_cached if raw_cached != "" else _cell_raw_text(form_val)
                        row_strs.append(raw_text)

                        span = merge_spans.get((r_idx, c_idx))
                        bold = bool(form_cell.font and form_cell.font.bold)
                        indent_raw = form_cell.alignment.indent if form_cell.alignment else 0
                        indent = int(indent_raw or 0)
                        if raw_text == "" and formula is None and span is None:
                            continue
                        row_span, col_span = span if span is not None else (1, 1)
                        cells.append(
                            Cell(
                                cell_id=cell_id(digest, sheet_name, r_idx, c_idx),
                                evidence_id=evidence_id(
                                    digest, f"{sheet_name}:R{r_idx}C{c_idx}", raw_text
                                ),
                                row=r_idx,
                                col=c_idx,
                                raw_text=raw_text,
                                row_span=row_span,
                                col_span=col_span,
                                bold=bold,
                                indent=indent,
                                hidden=(r_idx in hidden_rows) or (c_idx in hidden_cols),
                                formula=formula,
                            )
                        )
                    if r_idx <= 40:
                        sample_rows.append(row_strs)
                    if scale_hint is None and r_idx <= 10:
                        scale_hint = extract_scale_hint(" ".join(row_strs))

                cls = classify_sheet(sheet_name, sample_rows, hidden=is_hidden)
                classifications.append(cls)
                if not cells:
                    continue
                headers = tuple(sample_rows[0]) if sample_rows else ()
                tables.append(
                    TableBlock(
                        table_id=f"tbl_{sha256_text(f'{digest}:{sheet_name}:{idx}')[:16]}",
                        blob_sha256=digest,
                        sheet_or_page=sheet_name,
                        headers=headers,
                        cells=tuple(cells),
                        confidence=Decimal("1.0"),
                        parser_name=f"{PARSER_NAME}:openpyxl",
                        parser_version=PARSER_VERSION,
                        sheet=sheet_name,
                        title=sheet_name,
                        scale_hint=scale_hint,
                        source=filename,
                        hidden_rows=hidden_rows,
                        hidden_cols=hidden_cols,
                        metadata=(
                            ("sheet_class", cls.sheet_class),
                            ("needs_preflight", str(cls.needs_preflight).lower()),
                        ),
                    )
                )
            except Exception as sheet_exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=(
                            f"Sheet {sheet_name!r} failed during openpyxl extraction: "
                            f"{type(sheet_exc).__name__}: {sheet_exc}"
                        ),
                        extra={"sheet": sheet_name},
                    )
                )
    finally:
        wb_vals.close()
        wb_forms.close()
    return tables, classifications, warnings


def _col_ref_to_index(cell_ref: str) -> int:
    col = 0
    for ch in cell_ref:
        if ch.isalpha():
            col = col * 26 + (ord(ch.upper()) - ord("A") + 1)
        else:
            break
    return max(col, 1)


def _extract_xlsx_xml_salvage(
    data: bytes, filename: str, digest: str
) -> tuple[list[TableBlock], list[SheetClassification], list[dict[str, Any]]]:
    """Per-sheet safe XML salvage so one corrupted sheet XML never kills valid sheets."""
    tables: list[TableBlock] = []
    classifications: list[SheetClassification] = []
    warnings: list[dict[str, Any]] = []

    with zipfile.ZipFile(BytesIO(data), mode="r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            try:
                ss_root = etree.fromstring(zf.read("xl/sharedStrings.xml"), parser=_SAFE_XML_PARSER)
                for si in ss_root.findall("{*}si"):
                    shared_strings.append("".join(t.text or "" for t in si.iter("{*}t")))
            except etree.XMLSyntaxError as exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=f"Corrupt sharedStrings.xml: {exc}",
                    )
                )

        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            try:
                rels_root = etree.fromstring(
                    zf.read("xl/_rels/workbook.xml.rels"), parser=_SAFE_XML_PARSER
                )
                rid_to_target: dict[str, str] = {}
                for rel in rels_root.findall("{*}Relationship"):
                    rid = rel.get("Id")
                    tgt = rel.get("Target", "").lstrip("/")
                    if rid and tgt:
                        rid_to_target[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                wb_root = etree.fromstring(zf.read("xl/workbook.xml"), parser=_SAFE_XML_PARSER)
                r_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
                for sh in wb_root.iter("{*}sheet"):
                    sh_name = sh.get("name", "Sheet")
                    rid = sh.get(r_ns, "")
                    target = rid_to_target.get(rid, "")
                    if target in names:
                        sheet_targets.append((sh_name, target))
            except etree.XMLSyntaxError as exc:
                warnings.append(error_payload("ERR-002", message=f"Corrupt workbook.xml: {exc}"))

        if not sheet_targets:
            for member in sorted(n for n in names if n.startswith("xl/worksheets/sheet")):
                sheet_targets.append((member.rsplit("/", maxsplit=1)[-1], member))

        for idx, (sheet_name, member) in enumerate(sheet_targets):
            try:
                ws_root = etree.fromstring(zf.read(member), parser=_SAFE_XML_PARSER)
                cells: list[Cell] = []
                rows_map: dict[int, dict[int, str]] = {}
                for row_el in ws_root.iter("{*}row"):
                    r_attr = row_el.get("r")
                    r_idx = int(r_attr) if r_attr and r_attr.isdigit() else 1
                    row_dict = rows_map.setdefault(r_idx, {})
                    for c_el in row_el.findall("{*}c"):
                        ref = c_el.get("r", "A1")
                        c_idx = _col_ref_to_index(ref)
                        c_type = c_el.get("t", "")
                        val_el = c_el.find("{*}v")
                        inline_el = c_el.find("{*}is")
                        raw_val = ""
                        if c_type == "s" and val_el is not None and val_el.text:
                            ss_i = int(val_el.text)
                            if 0 <= ss_i < len(shared_strings):
                                raw_val = shared_strings[ss_i]
                        elif c_type == "inlineStr" and inline_el is not None:
                            raw_val = "".join(t.text or "" for t in inline_el.iter("{*}t"))
                        elif val_el is not None and val_el.text is not None:
                            raw_val = val_el.text
                        if raw_val == "":
                            continue
                        row_dict[c_idx] = raw_val
                        cells.append(
                            Cell(
                                cell_id=cell_id(digest, sheet_name, r_idx, c_idx),
                                evidence_id=evidence_id(
                                    digest, f"{sheet_name}:R{r_idx}C{c_idx}", raw_val
                                ),
                                row=r_idx,
                                col=c_idx,
                                raw_text=raw_val,
                            )
                        )
                sample_rows: list[list[str]] = []
                for r_num in sorted(rows_map)[:40]:
                    rmap = rows_map[r_num]
                    max_c = max(rmap) if rmap else 0
                    sample_rows.append([rmap.get(c, "") for c in range(1, max_c + 1)])
                cls = classify_sheet(sheet_name, sample_rows)
                classifications.append(cls)
                if not cells:
                    continue
                scale_hint = None
                for sr in sample_rows[:10]:
                    scale_hint = extract_scale_hint(" ".join(sr))
                    if scale_hint is not None:
                        break
                headers = tuple(sample_rows[0]) if sample_rows else ()
                tables.append(
                    TableBlock(
                        table_id=f"tbl_{sha256_text(f'{digest}:{sheet_name}:{idx}')[:16]}",
                        blob_sha256=digest,
                        sheet_or_page=sheet_name,
                        headers=headers,
                        cells=tuple(cells),
                        confidence=Decimal("0.90"),
                        parser_name=f"{PARSER_NAME}:xml_salvage",
                        parser_version=PARSER_VERSION,
                        sheet=sheet_name,
                        title=sheet_name,
                        scale_hint=scale_hint,
                        source=filename,
                        metadata=(
                            ("sheet_class", cls.sheet_class),
                            ("salvaged", "true"),
                        ),
                    )
                )
            except Exception as sheet_exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=(
                            f"Corrupt sheet {sheet_name!r} skipped: "
                            f"{type(sheet_exc).__name__}: {sheet_exc}"
                        ),
                        extra={"sheet": sheet_name},
                    )
                )
    return tables, classifications, warnings


def _extract_calamine(
    data: bytes, filename: str, digest: str
) -> tuple[list[TableBlock], list[SheetClassification], list[dict[str, Any]]]:
    from python_calamine import CalamineWorkbook  # type: ignore[import-untyped]

    wb = CalamineWorkbook.from_filelike(BytesIO(data))
    tables: list[TableBlock] = []
    classifications: list[SheetClassification] = []
    warnings: list[dict[str, Any]] = []
    for idx, sheet_name in enumerate(wb.sheet_names):
        try:
            sheet = wb.get_sheet_by_name(sheet_name)
            raw_rows = sheet.to_python()
            str_rows = [[_cell_raw_text(val) for val in row] for row in raw_rows]
            cls = classify_sheet(sheet_name, str_rows[:40])
            classifications.append(cls)
            if not any(any(cell for cell in row) for row in str_rows):
                continue
            tables.append(
                _build_table_from_matrix(
                    digest=digest,
                    filename=filename,
                    sheet_name=sheet_name,
                    table_index=idx,
                    rows=str_rows,
                    parser_name=f"{PARSER_NAME}:calamine",
                )
            )
        except Exception as sheet_exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=(
                        f"Sheet {sheet_name!r} failed during calamine extraction: "
                        f"{type(sheet_exc).__name__}: {sheet_exc}"
                    ),
                    extra={"sheet": sheet_name},
                )
            )
    return tables, classifications, warnings


def _extract_xlrd(
    data: bytes, filename: str, digest: str
) -> tuple[list[TableBlock], list[SheetClassification], list[dict[str, Any]]]:
    import xlrd  # type: ignore[import-untyped]

    wb = xlrd.open_workbook(file_contents=data)
    tables: list[TableBlock] = []
    classifications: list[SheetClassification] = []
    warnings: list[dict[str, Any]] = []
    for idx, sheet_name in enumerate(wb.sheet_names()):
        try:
            ws = wb.sheet_by_name(sheet_name)
            str_rows = [
                [_cell_raw_text(ws.cell_value(r, c)) for c in range(ws.ncols)]
                for r in range(ws.nrows)
            ]
            cls = classify_sheet(sheet_name, str_rows[:40])
            classifications.append(cls)
            if not str_rows:
                continue
            tables.append(
                _build_table_from_matrix(
                    digest=digest,
                    filename=filename,
                    sheet_name=sheet_name,
                    table_index=idx,
                    rows=str_rows,
                    parser_name=f"{PARSER_NAME}:xlrd",
                )
            )
        except Exception as sheet_exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=(
                        f"Sheet {sheet_name!r} failed during xlrd extraction: "
                        f"{type(sheet_exc).__name__}: {sheet_exc}"
                    ),
                    extra={"sheet": sheet_name},
                )
            )
    return tables, classifications, warnings


def extract_excel(
    data: bytes,
    *,
    filename: str = "workbook.xlsx",
    source_format: str = "XLSX",
) -> ExtractionResult:
    """Extract XLSX/XLSM/XLSB/ODS/XLS workbooks with per-sheet fault isolation."""
    digest = sha256_bytes(data)
    warnings: list[dict[str, Any]] = []
    tables: list[TableBlock] = []
    classifications: list[SheetClassification] = []

    if source_format in {"XLSX", "XLSM"}:
        try:
            tables, classifications, warnings = _extract_xlsx_openpyxl(data, filename, digest)
        except Exception as exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=(
                        f"openpyxl workbook open failed ({type(exc).__name__}: {exc}); "
                        "attempting per-sheet fallback."
                    ),
                )
            )
            try:
                tables, classifications, c_warn = _extract_calamine(data, filename, digest)
                warnings.extend(c_warn)
            except Exception as cal_exc:
                warnings.append(
                    error_payload(
                        "ERR-002",
                        message=(
                            f"calamine fallback failed ({type(cal_exc).__name__}: {cal_exc}); "
                            "attempting XML sheet salvage."
                        ),
                    )
                )
                try:
                    tables, classifications, s_warn = _extract_xlsx_xml_salvage(
                        data, filename, digest
                    )
                    warnings.extend(s_warn)
                except Exception as salv_exc:
                    warnings.append(
                        error_payload(
                            "ERR-001",
                            message=(
                                f"Workbook extraction failed completely: "
                                f"{type(salv_exc).__name__}: {salv_exc}"
                            ),
                        )
                    )
    elif source_format in {"XLSB", "ODS"}:
        try:
            tables, classifications, warnings = _extract_calamine(data, filename, digest)
        except Exception as exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=f"{source_format} calamine extraction failed: {type(exc).__name__}",
                )
            )
    elif source_format == "XLS":
        try:
            tables, classifications, warnings = _extract_calamine(data, filename, digest)
        except Exception as exc:
            warnings.append(
                error_payload(
                    "ERR-002",
                    message=f"XLS calamine failed ({type(exc).__name__}); falling back to xlrd.",
                )
            )
            try:
                tables, classifications, x_warn = _extract_xlrd(data, filename, digest)
                warnings.extend(x_warn)
            except Exception as xlrd_exc:
                warnings.append(
                    error_payload(
                        "ERR-001",
                        message=f"XLS xlrd fallback failed: {type(xlrd_exc).__name__}: {xlrd_exc}",
                    )
                )
    else:
        warnings.append(
            error_payload("ERR-002", message=f"Unsupported spreadsheet format: {source_format}.")
        )

    return ExtractionResult(
        blob_sha256=digest,
        source_format=source_format,
        tables=tuple(tables),
        warnings=tuple(warnings),
        sheet_classifications=tuple(classifications),
    )
