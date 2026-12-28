"""LLM layer — the ONLY package allowed to import ``anthropic``.

Receives structured data with provenance and returns schema-validated
proposals (mapping candidates, commentary, formula drafts). Never performs
arithmetic. Defaults to ``LLM_PROVIDER=mock`` (no external calls).
"""

from balanciv.ai.gateway import (
    AiGateway,
    AiResponseEnvelope,
    AiSafetyError,
    strip_prompt_injections,
    validate_no_money_fields,
)
from balanciv.ai.nl_query import (
    QuerySecurityError,
    ReadOnlyQueryResult,
    execute_readonly_query,
    validate_select_sql,
)
from balanciv.ai.proposals import (
    CopilotAnswer,
    MappingProposal,
    StandardPassage,
    answer_standards_query,
    calibrate_confidence,
    detect_statistical_anomalies,
    reconcile_column_role_suggestion,
    render_note_template,
    retrieve_mapping_proposals,
    validate_explanation_citations,
)

__all__ = [
    "AiGateway",
    "AiResponseEnvelope",
    "AiSafetyError",
    "CopilotAnswer",
    "MappingProposal",
    "QuerySecurityError",
    "ReadOnlyQueryResult",
    "StandardPassage",
    "answer_standards_query",
    "calibrate_confidence",
    "detect_statistical_anomalies",
    "execute_readonly_query",
    "reconcile_column_role_suggestion",
    "render_note_template",
    "retrieve_mapping_proposals",
    "strip_prompt_injections",
    "validate_explanation_citations",
    "validate_no_money_fields",
    "validate_select_sql",
]
