"""Power BI Project (PBIP) + Enhanced Report (PBIR) executive dashboard generator.

Generates a ready-to-open ``pbip/`` bundle containing:
- ``Balanciv.pbip`` project descriptor
- ``Balanciv.SemanticModel/`` (TMDL database, model, shared ``FolderPath`` parameter,
  single-path ``relationships.tmdl``, 8 CSV table partitions, and 3 calculated tables)
- ``Balanciv.Report/`` (PBIR 4.0 report, corporate executive theme, and 3 non-overlapping
  ``1280x720`` pages: Executive Overview, Financial Statements, Ratios & Audit Trail)

Every generated JSON and TMDL file is UTF-8 without BOM with LF line endings.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from balanciv.exports.config import PowerBITable
from balanciv.exports.powerbi_pro import (
    _render_dim_calendar_tmdl,
    _render_dim_statement_layout_tmdl,
    _render_measures_tmdl,
)

CANVAS_WIDTH = 1280
CANVAS_HEIGHT = 720

_PBIP_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json"
)
_PBISM_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/"
    "definitionProperties/1.0.0/schema.json"
)
_PBIR_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definitionProperties/1.0.0/schema.json"
)
_VERSION_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"
    "versionMetadata/1.0.0/schema.json"
)
_REPORT_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"
    "report/1.2.0/schema.json"
)
_PAGES_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"
    "pagesMetadata/1.0.0/schema.json"
)
_PAGE_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"
    "page/1.3.0/schema.json"
)
_VISUAL_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"
    "visualContainer/1.3.0/schema.json"
)

CSV_TABLE_ORDER: tuple[PowerBITable, ...] = (
    "fact_pnl",
    "fact_balance_sheet",
    "fact_cash_flow",
    "fact_ratios",
    "fact_audit_trail",
    "dim_accounts",
    "dim_periods",
    "dim_statement_lines",
)

# Maps M type -> (TMDL dataType, optional formatString)
_M_TO_TMDL_TYPE: Mapping[str, tuple[str, str | None]] = {
    "type text": ("string", None),
    "Currency.Type": ("decimal", "#,##0.00"),
    "type number": ("double", "0.00"),
    "Int64.Type": ("int64", "0"),
    "type logical": ("boolean", None),
    "type date": ("dateTime", "yyyy-mm-dd"),
}

_CURRENCY_TMDL_FORMATS: Mapping[str, str] = {
    "INR": "₹#,##0.00",
    "USD": "$#,##0.00",
    "EUR": "€#,##0.00",
    "GBP": "£#,##0.00",
}


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _tmdl_bytes(text: str) -> bytes:
    return (text.rstrip("\n") + "\n").encode("utf-8")


def _field_column(entity: str, prop: str) -> dict[str, Any]:
    return {
        "Column": {
            "Expression": {"SourceRef": {"Entity": entity}},
            "Property": prop,
        }
    }


def _field_measure(entity: str, prop: str) -> dict[str, Any]:
    return {
        "Measure": {
            "Expression": {"SourceRef": {"Entity": entity}},
            "Property": prop,
        }
    }


def _projection(field: dict[str, Any], entity: str, prop: str) -> dict[str, Any]:
    return {
        "field": field,
        "queryRef": f"{entity}.{prop}",
        "nativeQueryRef": prop,
    }


def _position(x: int, y: int, width: int, height: int, z: int, tab_order: int) -> dict[str, Any]:
    return {
        "x": x,
        "y": y,
        "z": z,
        "width": width,
        "height": height,
        "tabOrder": tab_order,
    }


def _title_object(text: str) -> dict[str, Any]:
    return {
        "title": [
            {
                "properties": {
                    "show": {"expr": {"Literal": {"Value": "true"}}},
                    "text": {"expr": {"Literal": {"Value": f"'{text}'"}}} ,
                }
            }
        ]
    }


def _card_visual(
    name: str,
    title: str,
    entity: str,
    measure: str,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": "card",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            _projection(_field_measure(entity, measure), entity, measure)
                        ]
                    }
                }
            },
            "objects": _title_object(title),
        },
    }


def _slicer_visual(
    name: str,
    title: str,
    entity: str,
    column: str,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": "slicer",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            _projection(_field_column(entity, column), entity, column)
                        ]
                    }
                }
            },
            "objects": _title_object(title),
        },
    }


def _textbox_visual(
    name: str,
    heading: str,
    subtitle: str,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": "textbox",
            "objects": {
                "general": [
                    {
                        "properties": {
                            "paragraphs": [
                                {
                                    "textRuns": [
                                        {
                                            "value": heading,
                                            "textStyle": {
                                                "fontFamily": "Segoe UI Semibold",
                                                "fontSize": "16pt",
                                                "color": "#0F172A",
                                            },
                                        }
                                    ]
                                },
                                {
                                    "textRuns": [
                                        {
                                            "value": subtitle,
                                            "textStyle": {
                                                "fontFamily": "Segoe UI",
                                                "fontSize": "9.5pt",
                                                "color": "#475569",
                                            },
                                        }
                                    ]
                                },
                            ]
                        }
                    }
                ]
            },
        },
    }


def _cartesian_visual(
    name: str,
    visual_type: str,
    title: str,
    cat_entity: str,
    cat_col: str,
    series: Sequence[tuple[str, str]],
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": visual_type,
            "query": {
                "queryState": {
                    "Category": {
                        "projections": [
                            _projection(
                                _field_column(cat_entity, cat_col), cat_entity, cat_col
                            )
                        ]
                    },
                    "Y": {
                        "projections": [
                            _projection(_field_measure(ent, msr), ent, msr)
                            for ent, msr in series
                        ]
                    },
                }
            },
            "objects": _title_object(title),
        },
    }


def _matrix_visual(
    name: str,
    title: str,
    rows: Sequence[tuple[str, str]],
    columns: Sequence[tuple[str, str]],
    values: Sequence[tuple[str, str]],
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": "pivotTable",
            "query": {
                "queryState": {
                    "Rows": {
                        "projections": [
                            _projection(_field_column(ent, col), ent, col) for ent, col in rows
                        ]
                    },
                    "Columns": {
                        "projections": [
                            _projection(_field_column(ent, col), ent, col)
                            for ent, col in columns
                        ]
                    },
                    "Values": {
                        "projections": [
                            _projection(_field_measure(ent, msr), ent, msr)
                            for ent, msr in values
                        ]
                    },
                }
            },
            "objects": _title_object(title),
        },
    }


def _table_visual(
    name: str,
    title: str,
    columns: Sequence[tuple[str, str]],
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    z: int,
    tab: int,
) -> dict[str, Any]:
    return {
        "$schema": _VISUAL_SCHEMA,
        "name": name,
        "position": _position(x, y, w, h, z, tab),
        "visual": {
            "visualType": "tableEx",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            _projection(_field_column(ent, col), ent, col)
                            for ent, col in columns
                        ]
                    }
                }
            },
            "objects": _title_object(title),
        },
    }


def _executive_theme_payload() -> dict[str, Any]:
    return {
        "name": "Balanciv Executive",
        "dataColors": [
            "#1E3A8A",
            "#0F172A",
            "#059669",
            "#DC2626",
            "#475569",
            "#3B82F6",
            "#10B981",
            "#64748B",
        ],
        "background": "#FFFFFF",
        "foreground": "#0F172A",
        "tableAccent": "#1E3A8A",
        "good": "#059669",
        "neutral": "#475569",
        "bad": "#DC2626",
        "textClasses": {
            "callout": {
                "fontFace": "Segoe UI Semibold",
                "fontSize": 20,
                "color": "#0F172A",
            },
            "title": {
                "fontFace": "Segoe UI Semibold",
                "fontSize": 11,
                "color": "#0F172A",
            },
            "header": {
                "fontFace": "Segoe UI Semibold",
                "fontSize": 10,
                "color": "#0F172A",
            },
            "label": {
                "fontFace": "Segoe UI",
                "fontSize": 9,
                "color": "#475569",
            },
        },
        "visualStyles": {
            "page": {
                "*": {
                    "background": [
                        {
                            "color": {"solid": {"color": "#F8FAFC"}},
                            "transparency": 0,
                        }
                    ]
                }
            },
            "*": {
                "*": {
                    "background": [
                        {
                            "show": True,
                            "color": {"solid": {"color": "#FFFFFF"}},
                            "transparency": 0,
                        }
                    ],
                    "border": [
                        {
                            "show": True,
                            "color": {"solid": {"color": "#E2E8F0"}},
                            "radius": 8,
                        }
                    ],
                    "visualHeader": [{"show": False}],
                    "padding": [{"top": 8, "bottom": 8, "left": 10, "right": 10}],
                }
            },
            "clusteredColumnChart": {
                "*": {
                    "categoryAxis": [
                        {
                            "labelColor": {"solid": {"color": "#475569"}},
                            "gridlineShow": False,
                        }
                    ],
                    "valueAxis": [
                        {
                            "labelColor": {"solid": {"color": "#475569"}},
                            "gridlineColor": {"solid": {"color": "#E2E8F0"}},
                            "gridlineShow": True,
                        }
                    ],
                }
            },
            "lineChart": {
                "*": {
                    "categoryAxis": [
                        {
                            "labelColor": {"solid": {"color": "#475569"}},
                            "gridlineShow": False,
                        }
                    ],
                    "valueAxis": [
                        {
                            "labelColor": {"solid": {"color": "#475569"}},
                            "gridlineColor": {"solid": {"color": "#E2E8F0"}},
                            "gridlineShow": True,
                        }
                    ],
                }
            },
        },
    }


def _render_csv_table_tmdl(
    table_name: str,
    columns: Sequence[tuple[str, str]],
    *,
    currency: str | None = None,
) -> str:
    money_fmt = _CURRENCY_TMDL_FORMATS.get((currency or "").upper(), "#,##0.00")
    col_blocks: list[str] = []
    for col_name, m_type in columns:
        tmdl_type, default_fmt = _M_TO_TMDL_TYPE.get(m_type, ("string", None))
        fmt = money_fmt if m_type == "Currency.Type" else default_fmt
        lines = [
            f"\tcolumn {col_name}",
            f"\t\tdataType: {tmdl_type}",
        ]
        if fmt is not None:
            lines.append(f"\t\tformatString: {fmt}")
        summarize = (
            "sum"
            if m_type == "Currency.Type"
            else "none"
        )
        lines.extend(
            (
                f"\t\tsummarizeBy: {summarize}",
                f"\t\tsourceColumn: {col_name}",
            )
        )
        col_blocks.append("\n".join(lines))

    type_pairs = ", ".join(f'{{"{col}", {m_type}}}' for col, m_type in columns)
    body = "\n\n".join(col_blocks)
    return f"""table {table_name}

{body}

\tpartition {table_name} = m
\t\tmode: import
\t\tsource =
\t\t\t\tlet
\t\t\t\t    Source = Csv.Document(
\t\t\t\t        File.Contents(FolderPath & "\\{table_name}.csv"),
\t\t\t\t        [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]
\t\t\t\t    ),
\t\t\t\t    Headers = Table.PromoteHeaders(Source, [PromoteAllScalars=false]),
\t\t\t\t    Typed = Table.TransformColumnTypes(Headers, {{{type_pairs}}}, "en-US")
\t\t\t\tin
\t\t\t\t    Typed
"""


def _render_relationships_tmdl() -> str:
    # In TMDL relationships.tmdl, fromColumn is ALWAYS the many (*) side
    # and toColumn is ALWAYS the one (1) side.
    rels: tuple[tuple[str, str, str], ...] = (
        ("rel_periods_calendar", "dim_periods.period_end_date", "dim_calendar.date"),
        ("rel_pnl_periods", "fact_pnl.period", "dim_periods.period"),
        ("rel_bs_periods", "fact_balance_sheet.period", "dim_periods.period"),
        ("rel_cf_periods", "fact_cash_flow.period", "dim_periods.period"),
        ("rel_ratios_periods", "fact_ratios.period", "dim_periods.period"),
        ("rel_audit_periods", "fact_audit_trail.period", "dim_periods.period"),
        ("rel_pnl_layout", "fact_pnl.canonical_code", "dim_statement_layout.line_key"),
        (
            "rel_bs_layout",
            "fact_balance_sheet.canonical_code",
            "dim_statement_layout.line_key",
        ),
        (
            "rel_cf_layout",
            "fact_cash_flow.canonical_code",
            "dim_statement_layout.line_key",
        ),
        ("rel_audit_accounts", "fact_audit_trail.account_code", "dim_accounts.account_code"),
    )
    blocks = [
        (
            f"relationship {rel_id}\n"
            f"\tfromColumn: {from_col}\n"
            f"\ttoColumn: {to_col}\n"
            "\tcrossFilteringBehavior: oneDirection"
        )
        for rel_id, from_col, to_col in rels
    ]
    return "\n\n".join(blocks) + "\n"


def _render_model_tmdl() -> str:
    refs = "\n".join(
        f"ref table {name}"
        for name in (
            *CSV_TABLE_ORDER,
            "dim_calendar",
            "dim_statement_layout",
            "_measures",
        )
    )
    return (
        "model Model\n"
        "\tculture: en-US\n"
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3\n\n"
        f"{refs}\n"
    )


def _page_definition(page_id: str, display_name: str) -> dict[str, Any]:
    return {
        "$schema": _PAGE_SCHEMA,
        "name": page_id,
        "displayName": display_name,
        "displayOption": "FitToPage",
        "width": CANVAS_WIDTH,
        "height": CANVAS_HEIGHT,
    }


def _build_pages_and_visuals(
    entity_name: str,
    framework_value: str,
) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    exec_visuals = [
        _textbox_visual(
            "title_exec",
            f"{entity_name} — Executive Overview",
            f"Balanciv Financial Model · {framework_value}",
            x=24,
            y=16,
            w=920,
            h=52,
            z=1000,
            tab=100,
        ),
        _slicer_visual(
            "slicer_period_exec",
            "Reporting Period",
            "dim_periods",
            "period",
            x=960,
            y=16,
            w=296,
            h=52,
            z=2000,
            tab=200,
        ),
        _card_visual(
            "kpi_rev", "Revenue", "_measures", "Revenue",
            x=24, y=84, w=233, h=104, z=3000, tab=300,
        ),
        _card_visual(
            "kpi_ebitda", "EBITDA", "_measures", "EBITDA",
            x=273, y=84, w=233, h=104, z=3100, tab=310,
        ),
        _card_visual(
            "kpi_ni", "Net Income", "_measures", "Net Income",
            x=522, y=84, w=233, h=104, z=3200, tab=320,
        ),
        _card_visual(
            "kpi_gm", "Gross Margin %", "_measures", "Gross Margin %",
            x=771, y=84, w=233, h=104, z=3300, tab=330,
        ),
        _card_visual(
            "kpi_cr", "Current Ratio", "_measures", "Current Ratio",
            x=1020, y=84, w=236, h=104, z=3400, tab=340,
        ),
        _cartesian_visual(
            "chart_perf",
            "clusteredColumnChart",
            "Revenue, EBITDA & Net Income",
            "dim_periods",
            "period",
            (
                ("_measures", "Revenue"),
                ("_measures", "EBITDA"),
                ("_measures", "Net Income"),
            ),
            x=24, y=204, w=608, h=376, z=4000, tab=400,
        ),
        _cartesian_visual(
            "chart_margins",
            "lineChart",
            "Profitability Margins (%)",
            "dim_periods",
            "period",
            (
                ("_measures", "Gross Margin %"),
                ("_measures", "EBITDA Margin %"),
                ("_measures", "Net Margin %"),
            ),
            x=648, y=204, w=608, h=376, z=4100, tab=410,
        ),
        _card_visual(
            "kpi_ocf", "Operating Cash Flow", "_measures", "Operating Cash Flow",
            x=24, y=596, w=296, h=104, z=5000, tab=500,
        ),
        _card_visual(
            "kpi_fcf", "Free Cash Flow", "_measures", "Free Cash Flow",
            x=336, y=596, w=296, h=104, z=5100, tab=510,
        ),
        _card_visual(
            "kpi_nwc", "Net Working Capital", "_measures", "Net Working Capital",
            x=648, y=596, w=296, h=104, z=5200, tab=520,
        ),
        _card_visual(
            "kpi_net_debt", "Net Debt", "_measures", "Net Debt",
            x=960, y=596, w=296, h=104, z=5300, tab=530,
        ),
    ]

    stmt_visuals = [
        _textbox_visual(
            "title_stmt",
            "Financial Statements",
            f"Structured P&L, Balance Sheet & Indirect Cash Flow · {framework_value}",
            x=24,
            y=16,
            w=600,
            h=52,
            z=1000,
            tab=100,
        ),
        _slicer_visual(
            "slicer_period_stmt",
            "Reporting Period",
            "dim_periods",
            "period",
            x=640, y=16, w=296, h=52, z=2000, tab=200,
        ),
        _slicer_visual(
            "slicer_stmt_type",
            "Statement Type",
            "dim_statement_layout",
            "statement_type",
            x=952, y=16, w=304, h=52, z=2100, tab=210,
        ),
        _matrix_visual(
            "matrix_statements",
            "Financial Statement Schedule",
            rows=(
                ("dim_statement_layout", "section"),
                ("dim_statement_layout", "display_label"),
            ),
            columns=(("dim_periods", "period"),),
            values=(("_measures", "Statement Amount"),),
            x=24, y=84, w=952, h=616, z=3000, tab=300,
        ),
        _card_visual(
            "stmt_kpi_gp", "Gross Profit", "_measures", "Gross Profit",
            x=992, y=84, w=264, h=110, z=4000, tab=400,
        ),
        _card_visual(
            "stmt_kpi_ni", "Net Income", "_measures", "Net Income",
            x=992, y=210, w=264, h=110, z=4100, tab=410,
        ),
        _card_visual(
            "stmt_kpi_ta", "Total Assets", "_measures", "Total Assets",
            x=992, y=336, w=264, h=110, z=4200, tab=420,
        ),
        _card_visual(
            "stmt_kpi_ocf", "Operating Cash Flow", "_measures", "Operating Cash Flow",
            x=992, y=462, w=264, h=110, z=4300, tab=430,
        ),
        _card_visual(
            "stmt_kpi_fcf", "Free Cash Flow", "_measures", "Free Cash Flow",
            x=992, y=588, w=264, h=110, z=4400, tab=440,
        ),
    ]

    ratios_visuals = [
        _textbox_visual(
            "title_ratios",
            "Ratios & Audit Trail",
            "Scorecard metrics with full ledger-level provenance",
            x=24,
            y=16,
            w=600,
            h=52,
            z=1000,
            tab=100,
        ),
        _slicer_visual(
            "slicer_ratio_cat",
            "Ratio Category",
            "fact_ratios",
            "category",
            x=640, y=16, w=296, h=52, z=2000, tab=200,
        ),
        _slicer_visual(
            "slicer_period_ratios",
            "Reporting Period",
            "dim_periods",
            "period",
            x=952, y=16, w=304, h=52, z=2100, tab=210,
        ),
        _matrix_visual(
            "matrix_ratios",
            "Financial Ratio Scorecard",
            rows=(("fact_ratios", "category"), ("fact_ratios", "ratio_name")),
            columns=(("dim_periods", "period"),),
            values=(("_measures", "Formatted Ratio Value"),),
            x=24, y=84, w=1232, h=292, z=3000, tab=300,
        ),
        _table_visual(
            "table_audit",
            "Ledger Audit Trail",
            (
                ("fact_audit_trail", "period"),
                ("fact_audit_trail", "account_code"),
                ("fact_audit_trail", "ledger_name"),
                ("fact_audit_trail", "mapped_key"),
                ("fact_audit_trail", "debit_amount"),
                ("fact_audit_trail", "credit_amount"),
            ),
            x=24, y=392, w=1232, h=308, z=4000, tab=400,
        ),
    ]

    return {
        "exec_overview": (_page_definition("exec_overview", "Executive Overview"), exec_visuals),
        "financial_statements": (
            _page_definition("financial_statements", "Financial Statements"),
            stmt_visuals,
        ),
        "ratios_audit": (_page_definition("ratios_audit", "Ratios & Audit Trail"), ratios_visuals),
    }


def build_pbip_project_files(
    *,
    entity_name: str,
    framework_value: str,
    table_column_types: Mapping[str, tuple[tuple[str, str], ...]],
    fy_start_month: int = 4,
    start_year: int | None = None,
    end_year: int | None = None,
    currency: str | None = None,
) -> dict[str, bytes]:
    """Return ``{zip_relpath: utf8_bytes}`` for a complete openable ``pbip/`` project."""
    files: dict[str, bytes] = {}

    # 1. PBIP project descriptor
    files["pbip/Balanciv.pbip"] = _json_bytes(
        {
            "$schema": _PBIP_SCHEMA,
            "version": "1.0",
            "artifacts": [{"report": {"path": "Balanciv.Report"}}],
            "settings": {"enableAutoRecovery": True},
        }
    )

    # 2. Semantic Model (TMDL)
    sm = "pbip/Balanciv.SemanticModel"
    files[f"{sm}/definition.pbism"] = _json_bytes(
        {
            "$schema": _PBISM_SCHEMA,
            "version": "4.2",
            "settings": {},
        }
    )
    files[f"{sm}/definition/database.tmdl"] = _tmdl_bytes(
        "database\n\tcompatibilityLevel: 1600"
    )
    files[f"{sm}/definition/model.tmdl"] = _tmdl_bytes(_render_model_tmdl())
    files[f"{sm}/definition/expressions.tmdl"] = _tmdl_bytes(
        'expression FolderPath = "C:\\path\\to\\extracted\\powerbi" '
        'meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]'
    )
    files[f"{sm}/definition/relationships.tmdl"] = _tmdl_bytes(_render_relationships_tmdl())

    for table_name in CSV_TABLE_ORDER:
        cols = table_column_types[table_name]
        files[f"{sm}/definition/tables/{table_name}.tmdl"] = _tmdl_bytes(
            _render_csv_table_tmdl(table_name, cols, currency=currency)
        )

    files[f"{sm}/definition/tables/dim_calendar.tmdl"] = _tmdl_bytes(
        _render_dim_calendar_tmdl(fy_start_month, start_year=start_year, end_year=end_year)
    )
    files[f"{sm}/definition/tables/dim_statement_layout.tmdl"] = _tmdl_bytes(
        _render_dim_statement_layout_tmdl()
    )
    files[f"{sm}/definition/tables/_measures.tmdl"] = _tmdl_bytes(
        _render_measures_tmdl(currency)
    )

    # 3. Enhanced Report Format (PBIR) + Corporate Executive Theme
    rpt = "pbip/Balanciv.Report"
    files[f"{rpt}/definition.pbir"] = _json_bytes(
        {
            "$schema": _PBIR_SCHEMA,
            "version": "4.0",
            "datasetReference": {
                "byPath": {"path": "../Balanciv.SemanticModel"},
                "byConnection": None,
            },
        }
    )
    files[f"{rpt}/definition/version.json"] = _json_bytes(
        {
            "$schema": _VERSION_SCHEMA,
            "version": "2.0.0",
        }
    )
    theme_filename = "balanciv_executive_theme.json"
    files[f"{rpt}/StaticResources/RegisteredResources/{theme_filename}"] = _json_bytes(
        _executive_theme_payload()
    )
    files[f"{rpt}/definition/report.json"] = _json_bytes(
        {
            "$schema": _REPORT_SCHEMA,
            "themeCollection": {
                "baseTheme": {
                    "name": "CY24SU10",
                    "reportVersionAtImport": "5.59",
                    "type": "SharedResources",
                },
                "customTheme": {
                    "name": theme_filename,
                    "reportVersionAtImport": "5.59",
                    "type": "RegisteredResources",
                },
            },
            "resourcePackages": [
                {
                    "name": "RegisteredResources",
                    "type": "RegisteredResources",
                    "items": [
                        {
                            "name": theme_filename,
                            "path": theme_filename,
                            "type": "CustomTheme",
                        }
                    ],
                }
            ],
        }
    )

    pages = _build_pages_and_visuals(entity_name, framework_value)
    page_order = list(pages.keys())
    files[f"{rpt}/definition/pages/pages.json"] = _json_bytes(
        {
            "$schema": _PAGES_SCHEMA,
            "pageOrder": page_order,
            "activePageName": page_order[0],
        }
    )
    for page_id, (page_def, visuals) in pages.items():
        files[f"{rpt}/definition/pages/{page_id}/page.json"] = _json_bytes(page_def)
        for visual in visuals:
            visual_name = str(visual["name"])
            files[
                f"{rpt}/definition/pages/{page_id}/visuals/{visual_name}/visual.json"
            ] = _json_bytes(visual)

    return files


def write_pbip_project(
    out_dir: Path,
    *,
    entity_name: str,
    framework_value: str,
    table_column_types: Mapping[str, tuple[tuple[str, str], ...]],
    fy_start_month: int = 4,
    start_year: int | None = None,
    end_year: int | None = None,
    currency: str | None = None,
) -> list[Path]:
    """Materialize the PBIP + PBIR report bundle under ``out_dir`` and return written paths."""
    file_map = build_pbip_project_files(
        entity_name=entity_name,
        framework_value=framework_value,
        table_column_types=table_column_types,
        fy_start_month=fy_start_month,
        start_year=start_year,
        end_year=end_year,
        currency=currency,
    )
    written: list[Path] = []
    for relpath, content in file_map.items():
        target = Path(out_dir) / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        written.append(target)
    return written


__all__ = [
    "CANVAS_HEIGHT",
    "CANVAS_WIDTH",
    "CSV_TABLE_ORDER",
    "build_pbip_project_files",
    "write_pbip_project",
]
