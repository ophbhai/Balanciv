"""Block ``B4`` Semantic Compiler package (depends strictly on ``balanciv.kernel``)."""

from balanciv.compiler.column_roles import solve_column_roles
from balanciv.compiler.compiler import SemanticCompiler
from balanciv.compiler.constraints import (
    build_constraints,
    build_tie_constraint,
    compute_interval_tolerance_minor,
    run_bounded_ocr_resolve,
)
from balanciv.compiler.mode_detector import ModeDetectionResult, detect_document_mode
from balanciv.compiler.models import (
    ColumnAssignment,
    ColumnRole,
    CompiledConstraint,
    CompiledDocument,
    CompiledTable,
    CompilerFlag,
    DashPolicy,
    DocMode,
    MemoFact,
    NullPolicySummary,
    OcrResolveClient,
    PeriodKey,
    RowType,
    ScaleDecision,
    TallyCalibrationResult,
    TypedCell,
    TypedRow,
    ValueKind,
)
from balanciv.compiler.null_policy import apply_null_policy
from balanciv.compiler.period_keys import normalize_period_key
from balanciv.compiler.row_typing import classify_and_verify_rows
from balanciv.compiler.scale_resolver import (
    SCALE_POW10,
    classify_value_kind,
    detect_scale_from_text,
    resolve_cell_scale,
    resolve_table_scale,
    scale_money_value,
)
from balanciv.compiler.tally_calibration import calibrate_tally_signs

__all__ = [
    "ColumnAssignment",
    "ColumnRole",
    "CompiledConstraint",
    "CompiledDocument",
    "CompiledTable",
    "CompilerFlag",
    "DashPolicy",
    "DocMode",
    "MemoFact",
    "ModeDetectionResult",
    "NullPolicySummary",
    "OcrResolveClient",
    "PeriodKey",
    "RowType",
    "SCALE_POW10",
    "ScaleDecision",
    "SemanticCompiler",
    "TallyCalibrationResult",
    "TypedCell",
    "TypedRow",
    "ValueKind",
    "apply_null_policy",
    "build_constraints",
    "build_tie_constraint",
    "calibrate_tally_signs",
    "classify_and_verify_rows",
    "classify_value_kind",
    "compute_interval_tolerance_minor",
    "detect_document_mode",
    "detect_scale_from_text",
    "normalize_period_key",
    "resolve_cell_scale",
    "resolve_table_scale",
    "run_bounded_ocr_resolve",
    "scale_money_value",
    "solve_column_roles",
]
