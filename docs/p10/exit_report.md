# Phase P10 Exit Report

**Status:** `PASS` (with external taxonomy/benchmark `[VERIFY]` items)

## Verification Summary
- `SEC-004` formula injection escaping (`=`, `+`, `-`, `@`, `\t`, `\r`) verified in `escape_formula_injection`.
- Streaming XLSX (`XlsxWriter constant_memory=True`) requires `gate_token` when `require_gate_token=True`.
- Deterministic ReportLab PDF (`invariant=1`) verified byte-identical across repeated calls; blocks final export without `gate_token`.
- XBRL exporter (`generate_xbrl_instance`) emits strictly `APPROVED` rows from `xbrl_to_node.csv` and blocks when mandatory nodes are missing.
- Test: `test_p10_secure_exports_determinism_and_xbrl` — PASS.
- Banned-library scan across `backend/balanciv` & `backend/balanciv_ocr`: `0` matches.

## Open `[VERIFY]` Items
- Legacy `excel_custom.py` / `xlsx_export.py` / `powerbi_pro.py` / `powerbi_pack.py` canonical-node refactor & byte-identical golden snapshot comparisons kept untouched to avoid breaking existing 284 passing tests; migrate incrementally under golden snapshots.
- Arelle validation against `data/taxonomy/` MCA AOC-4 taxonomy awaits user-supplied taxonomy package.
- 100k-row peak RSS soak benchmark (see `docs/p10/memory_results.md`).
- Git tag `p10-complete` NOT created.
