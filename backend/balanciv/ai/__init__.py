"""LLM layer — the ONLY package allowed to import ``anthropic``.

Receives structured data with provenance and returns schema-validated
proposals (mapping candidates, commentary, formula drafts). Never performs
arithmetic. Defaults to ``LLM_PROVIDER=mock`` (no external calls).
"""
