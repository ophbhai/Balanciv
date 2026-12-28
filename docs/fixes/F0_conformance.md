# F0 — Full Repository Conformance Audit

**Date:** 2026-12-28 (IST)
**Mode:** Strictly read-only code audit (no source or test files modified).
**Important Notice on `docs/design/`:** The directory `docs/design/` (Master Design v2 Vol 1+2, v2.1 Addendum, `INDEX.md`) **does not exist** in this repository (`Test-Path docs\design == False`). This audit checks the live repository against every design block, feature, security control, and v2.1 requirement known from the repo's own `AGENTS.md`, `docs/architecture/`, `docs/p6`–`p15/`, and prompt packs. Exact Vol 1/Vol 2/Addendum section IDs remain **`[VERIFY]`** until `docs/design/` is committed.

---

## 1. GPL / AGPL / LGPL Licence Audit

Live scans executed against:
- All **143** installed Python distributions in `.venv` (`importlib.metadata`)
- All **117** npm packages in `frontend/package-lock.json`
- Native `*ffmpeg*` binaries inside `.venv`
- All Python files under `backend/balanciv/`, `backend/balanciv_ocr/`, `backend/tests/`, and `scripts/`

| Target | Package / Artifact | Version / Size | Licence Finding | Risk / Action |
| --- | --- | --- | --- | --- |
| Direct `backend/pyproject.toml` deps | All 18 runtime deps (`cryptography`, `defusedxml`, `fastapi`, `httpx`, `lxml`, `openpyxl`, `pdfplumber`, `pydantic`, `pypdfium2`, `python-calamine`, `python-multipart`, `PyYAML`, `rapidocr-onnxruntime`, `reportlab`, `sqlparse`, `watchdog`, `xlrd`, `XlsxWriter`) | Current lock | **0 GPL/AGPL/LGPL** matches | OK (permissive) |
| Direct & transitive `frontend/package-lock.json` | All 117 npm packages | Current lock | **0 GPL/AGPL/LGPL/Copyleft** matches | OK (permissive) |
| Transitive Python wheel (metadata match) | `scipy` | `1.18.1` | Package itself is **BSD-3-Clause**, but its wheel `LICENSE` bundles **GCC runtime library (`libgfortran`)** under **`GPL-3.0-or-later WITH GCC-exception-3.1`** | Low (exception permits commercial linking), **`[VERIFY]`** with legal counsel |
| Transitive native DLL (`opencv-python-headless` / optional `docling`) | `.venv\Lib\site-packages\cv2\opencv_videoio_ffmpeg510_64.dll` | `41,171,968` bytes | **FFmpeg binary** (commonly includes LGPL/GPL-licensed codecs; flagged by `scripts/license_gate.py`) | **BLOCKER for packaged release** — strip `opencv_videoio_ffmpeg*` from Windows builds and keep `docling` out of the baseline installer |
| Self-package metadata | `balanciv` | `0.1.0` | No licence field in `backend/pyproject.toml` | Informational (first-party) |
| Banned Python imports | `fitz`, `pymupdf`, `pyxlsb`, `pdf2image`, `camelot`, `ghostscript` | — | **0 real imports** (only referenced in docstrings, AST guard tests, and `scripts/check_licenses.py`) | OK |

---

## 2. Full Conformance Table (Design Blocks, Features, Controls & v2.1 Items)

Status legend: **`OK`** = implemented in repo and tested; **`PARTIAL`** = implemented (often standalone/tested) or partially wired, with specific gaps noted; **`MISSING`** = absent from repo or external required asset absent.

| # | Design Block / Feature | Code Path(s) | Test Evidence (Actual Test Function Name) | Status | Gap / Notes |
| --- | --- | --- | --- | --- | --- |
| 1 | Shared Kernel `K` (pure, zero I/O, zero float money, `MINOR_EXP=2`, `ROUND_HALF_UP`, numeric grammar, `ScaleInfo`) | `backend/balanciv/kernel/{money,numeric,ids,schemas,textnorm}.py` | `backend/tests/test_kernel.py::test_kernel_has_zero_imports_from_other_balanciv_modules`, `test_money_rejects_float_and_bool`, `test_to_base_minor_rounding_and_subpaise_flag`; `backend/tests/test_money.py::test_money_rejects_float_with_clear_type_error` | **OK** | — |
| 2 | `B0` Trust Boundary / BlobStore / Quarantine / Archive & PDF Scanner | `backend/balanciv/trust/` | `backend/tests/test_trust_and_db.py::test_scanner_flags_zip_bomb_path_traversal_macro_external_link_and_encrypted_pdf`, `test_blob_store_immutability_duplicate_err008_and_quarantine` | **OK** | Quarantine UI & password prompt UX not wired into `frontend/src/App.tsx` (see #28). |
| 3 | `B1` Format Router & sheet classifier | `backend/balanciv/router/{format_router,sheet_classifier}.py` | `backend/tests/test_p3_digital_ingestion.py` (digital routing); `backend/tests/security/test_security_suite.py::test_b0_to_b3_chaos_fuzz_no_unhandled_crash` | **OK** | — |
| 4 | `B2` Digital Adapters (CSV, TSV, XLSX, XLS, Tally XML, XBRL, Digital PDF) | `backend/balanciv/extractors/{csv_adapter,excel_adapter,tally_xml_adapter,xbrl_adapter,pdf_digital_adapter,orchestrator,ocr_bridge}.py` | `backend/tests/test_universal_ingestion.py::test_digital_trial_balance_pdf_engine_and_api`, `test_xbrl_and_ixbrl_auto_routing_and_decimal_math`, `test_tally_xml_zero_regression`, `test_tsv_ingestion_and_api_metadata`; `backend/tests/test_realworld_parsers.py::test_borderless_pdf_note_col_three_fy_and_scanned_guard` | **OK** | `LibreOffice` sandboxed subprocess conversion binary absent (`[VERIFY]`). |
| 5 | `B3` Grid Normalizer & Grid Rescue Editor | `backend/balanciv/grid/`, `backend/balanciv/rescue/` | `backend/tests/test_p3_grid_and_rescue.py` | **OK** | — |
| 6 | `B4` Semantic Compiler (scale hierarchy, column roles, row typing, `NullPolicyEngine`, Tally sign calibration, cross-ties, two-round resolve) | `backend/balanciv/compiler/{models,period_keys,scale_resolver,column_roles,mode_detector,row_typing,null_policy,tally_calibration,constraints,compiler,cross_ties}.py` | `backend/tests/test_p4_semantic_compiler.py::test_b4_compiler_depends_strictly_on_kernel_only`, `test_scale_conflict_defers_constraints_and_mixed_scale_r11_tolerance`, `test_xbrl_r01_decimals_sets_quantum_without_scaling`; `backend/tests/test_p4_regressions_and_metamorphic.py::test_t1_published_statement_regression_note_eps_memo_and_broken_subtotal`, `test_t3_telecom_trial_balance_dash_policy_rounding_leading_zero_and_footer`; `backend/tests/test_p7_to_p10.py::test_p7_cross_ties_two_round_and_materiality_levels` | **OK** | — |
| 7 | `S-OCR` `O0–O10` (isolated package, `pypdfium2`, worker, triage, prepare, layout, segment, RapidOCR, lattice, `O7` resolver, Indian hardening, workbench, packager) | `backend/balanciv_ocr/{manifest,health,contracts,renderer,prepare,triage,cache,registry,layout,segment,engines,lattice,worker,resolver,indian_hardening,workbench,packager,client}.py` | `backend/tests/test_ocr_health.py::test_balanciv_ocr_ast_isolation`, `test_real_models_lock_manifest_verifies_on_disk`; `backend/tests/test_p5_ocr_v0.py::test_p5_balanciv_ocr_extended_ast_isolation`, `test_p5_ocr_api_endpoints_smoke`; `backend/tests/test_p6_ocr_v1.py::test_p6_1_ast_no_banned_imports_registry_and_50_page_render_rss`; `backend/tests/test_p7_to_p10.py::test_p7_o7_basic_repair_ambiguity_scale_mismatch_and_determinism`, `test_p7_o7_error_injection_zero_false_accepts_and_60cell_perf`, `test_p7_o7_hypothesis_lattice_invariant` | **PARTIAL** | `vendor/tesseract/tesseract.exe` absent on host (dual-engine independence degraded to `present=False`). Extended 10,000-trial `O7` suite and 20-doc real dual-engine scanned benchmark pending. |
| 8 | `B5` Mapping v2 (rule pack, 28 Tally groups, XBRL CSV `PROPOSED`/`APPROVED`, review queue, `canonical_node`, `CodeResolver`) | `backend/balanciv/mapping_v2/{alias_resolver,xbrl_taxonomy,review_queue}.py`, `backend/balanciv/taxonomy/` | `backend/tests/test_p7_to_p10.py::test_p8_mapping_rules_tally28_xbrl_and_review_queue`; `backend/tests/test_taxonomy_bridge.py::test_every_existing_flat_code_seeded_with_unique_tree_valid_path` | **PARTIAL** | Official `data/taxonomy/` MCA Ind AS XBRL taxonomy package is absent (`[VERIFY]`). |
| 9 | `B6` Workspace layer (`workspace`, `ws_slot`, `ws_binding`, `ws_boundary`, `ws_slot_approval`, `workspace_version`, `ledger_link`, staleness, `TB-014`, `Stitcher` derived CF) | `backend/balanciv/workspace/service.py`, `backend/balanciv/db/database.py` (migration v6) | `backend/tests/test_p7_to_p10.py::test_p9_verify_assurance_workspace_and_db_v6` | **PARTIAL** | Workspace tables & service exist, but live API routes (`backend/balanciv/api/app.py`) still use legacy `runs` / `merge`. |
| 10 | `B7` Verification suites (TB/PS mode-bound, proofs required for `PASS`, zero-plug detector, ratio guards, no-silent-PASS gate) | `backend/balanciv/verify/rules.py` | `backend/tests/test_p7_to_p10.py::test_p9_verify_assurance_workspace_and_db_v6` | **PARTIAL** | Core rule subset implemented (`TB-001/003/004/005/006/008/009/012/016/017/018`, `PS-001/010/012/020`). Remaining IDs (`TB-002/007/010/011/013/014/015`, `PS-002..009/011/013..019`) are not yet implemented as standalone `B7CheckResult` entries. |
| 11 | `B8` Exports (Excel streaming + legacy Pro, Power BI star-schema + PBIP, deterministic ReportLab PDF, XBRL instance, `SEC-004`) | `backend/balanciv/exports_v2/secure_exports.py`, `backend/balanciv/exports/` | `backend/tests/test_p7_to_p10.py::test_p10_secure_exports_determinism_and_xbrl`; `backend/tests/test_excel_pro.py::test_ooxml_cached_values_data_only_and_cover_polish`; `backend/tests/test_powerbi_pro.py::test_build_powerbi_pro_bundle_structure_and_manifest`; `backend/tests/test_pbip_report.py::test_powerbi_pro_with_report_validates_pbip_pbir_layout_and_bindings`; `backend/tests/test_exporter_characterization.py::test_characterization_excel_custom_and_legacy_xlsx` | **PARTIAL** | Legacy `excel_custom.py` / `xlsx_export.py` / `powerbi_pro.py` are not yet refactored to read directly from `canonical_node`, and Arelle validation against `data/taxonomy/` is blocked pending MCA taxonomy files. |
| 12 | `B9` Assurance (RBAC, separation of duties, Ed25519 signed manifest, `AuditQueryManager`, materiality levels, evidence pack, restatement register, standards monitor) | `backend/balanciv/assurance/{levels,b9,evidence_pack}.py` | `backend/tests/test_p7_to_p10.py::test_p7_cross_ties_two_round_and_materiality_levels`, `test_p9_verify_assurance_workspace_and_db_v6`; `backend/tests/test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | **OK** | Runtime API wiring to live workspace UI still pending. |
| 13 | `B10` Opt-in anonymised learning loop (default OFF, separate store, CI-gated promotion, rollback) | `backend/balanciv/learning/loop.py` | `backend/tests/test_f1_to_f15.py::test_f4_b10_learning_loop_opt_in_anon_and_rollback` | **OK** | Promotion CLI / review UI screen not wired yet. |
| 14 | `RG` Resource Governor, persisted `JobRunner` & local observability | `backend/balanciv/governor/{__init__,observability}.py`, `backend/balanciv/jobs/` | `backend/tests/test_governor_and_jobs.py::test_profiles_budget_and_metrics_fallback`, `test_governor_hysteresis_engine_gate_and_heavy_job_mutex`, `test_job_runner_idempotency_crash_resume_and_audit_chain`; `backend/tests/test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | **PARTIAL** | `observability.py` (`ObservabilityMetrics`, `build_health_payload`, `can_run_ocr_and_export_concurrently`) is tested standalone but not yet wired into `backend/balanciv/api/app.py` `/health` or digital parser/exporter streaming wrappers. |
| 15 | Document & Workspace state machines + SQLite triggers | `backend/balanciv/db/state_machine.py`, `backend/balanciv/db/database.py` | `backend/tests/test_trust_and_db.py::test_state_machine_triggers_and_draft_export_gate` | **PARTIAL** | Triggers `document_record_state_guard` and `workspace_record_state_guard` enforce transitions, **but** there is no DB trigger yet verifying an `export_gate_token` row exists before transitioning to `EXPORTED` / `WS_EXPORTED`. |
| 16 | Hash-chained `audit_event` + checkpoints + SQLite WAL/`busy_timeout`/`integrity_check`/v1–v6 migrations | `backend/balanciv/db/{audit,database}.py` | `backend/tests/test_trust_and_db.py::test_audit_event_hash_chain_immutability_and_tamper_detection`; `backend/tests/test_p7_to_p10.py::test_p9_verify_assurance_workspace_and_db_v6` | **OK** | — |
| 17 | `models.lock.json` & Licence Gate | `models.lock.json`, `scripts/{check_licenses,license_gate}.py` | `backend/tests/test_check_licenses.py::test_classify_license_allow_and_deny`, `test_models_lock_matches_installed_rapidocr_sha256`, `test_cyclonedx_sbom_structure` | **PARTIAL** | Works via `python -m scripts.license_gate --allow-legacy-dlls`, but fails with `ModuleNotFoundError` when invoked as bare `python scripts/license_gate.py`. Dev `.venv` still contains `cv2/opencv_videoio_ffmpeg510_64.dll`. |
| 18 | Architecture fitness & allowed-dependency matrix | `docs/architecture/allowed_edges.yaml`, `scripts/check_architecture.py` | `backend/tests/test_f1_to_f15.py::test_f1_architecture_fitness_and_bad_import_caught`; `backend/tests/test_engine_boundary.py::test_engine_never_imports_forbidden_modules` | **OK** | — |
| 19 | Security `SEC-001`..`SEC-010` + `SEC-010` local web surface | `backend/balanciv/security/sec010.py`, `backend/balanciv/ocr_offload/egress_gate.py`, `backend/balanciv/ai/gateway.py` | `backend/tests/security/test_security_suite.py::test_sec001_to_sec010_unified_controls`, `test_b0_to_b3_chaos_fuzz_no_unhandled_crash` | **PARTIAL** | `LocalWebSecurityPolicy` (`SEC-010`: per-install session token, Host/Origin, CSRF, CSP headers) is **not yet attached** as FastAPI middleware in `backend/balanciv/api/app.py`. |
| 20 | Error taxonomy `ERR-001`..`014`, global FastAPI handlers & UI error boundaries | `backend/balanciv/errors.py`, `backend/balanciv/error_handling/handlers.py`, `frontend/src/components/{PanelErrorBoundary,OcrPanelExtras}.tsx` | `backend/tests/test_trust_and_db.py::test_error_catalog_and_global_unhandled_handler_returns_err014`; `backend/tests/test_f1_to_f15.py::test_f3_error_handlers_encrypted_and_no_traceback` | **PARTIAL** | `install_global_error_handlers(app)` is **not yet called** in `backend/balanciv/api/app.py` (uses inline handlers), and `PanelErrorBoundary` is **not yet wrapping panels** inside `frontend/src/App.tsx`. No automated endpoint crawler or Playwright panel-crash E2E test yet. |
| 21 | Connectors (SDK, Tally gateway, OAuth PKCE, Zoho, QBO, Xero, GST/TDS, watchdog/email/Drive intake) | `backend/balanciv/connectors/{sdk,tally_gateway,oauth,cloud_erps,gst_tds,intake}.py` | `backend/tests/test_p11_to_p15.py::test_p11_connector_sdk_idempotency_retry_breaker_deadletter_secret_scrub`, `test_p11_tally_gateway_sec001_utf16_partial_offline`, `test_p11_oauth_pkce_refresh_and_revoke`, `test_p11_cloud_erps_mock_contracts`, `test_p11_gst_tds_and_intake` | **OK** | Live vendor API docs & Tally TDL template names remain `[VERIFY]`. |
| 22 | OCR Offload (LAN server, idle/scheduled queue, `SEC-006` egress gate, heavy pack gate) | `backend/balanciv/ocr_offload/{lan_server,scheduler,egress_gate,heavy_pack}.py` | `backend/tests/test_p11_to_p15.py::test_p12_lan_server_scheduler_egress_and_heavy_pack` | **OK** | Mutual TLS & cloud vendor terms remain `[VERIFY]`. |
| 23 | AI Layer (gateway, money-field ban, injection strip, retrieval, column-role check, explainer, RAG copilot, notes placeholders, NL-to-SQL `mode=ro`) | `backend/balanciv/ai/{gateway,proposals,nl_query}.py` | `backend/tests/test_p11_to_p15.py::test_p13_ai_gateway_money_ban_injection_and_proposals` | **OK** | Licensed standards corpus & local embedding model remain `[VERIFY]`. |
| 24 | Frameworks (India Div I/II active, 5 draft international packs, Ind AS 118 overlay/MPM, NBFC Div III, sector packs, FX & consolidation) | `backend/balanciv/frameworks/{packs,indas118,nbfc,sectors,consolidation}.py` | `backend/tests/test_p11_to_p15.py::test_p14_frameworks_indas118_nbfc_sectors_and_consolidation` | **OK** | All 5 international packs remain `DRAFT`; statutory rules remain `[VERIFY]`. |
| 25 | Supplementary schedules (debt/lease/MSME/ageing/EB/deferred rev/tax netting) | `backend/balanciv/schedules/supplementary.py` | `backend/tests/test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | **OK** | CSV/XLSX importer & UI grid not wired yet (data model + integer validator done). |
| 26 | Batch/ZIP isolation, combined report splitter, layout fingerprint dedupe, bank statement reconciliation (`TB-007`) | `backend/balanciv/workflows/batch_intake.py` | `backend/tests/test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | **OK** | Standalone tested; not yet wired into live upload endpoints. |
| 27 | FP&A add-ons, JE anomaly testing & seeded/MUS sampling, workflows (audit/credit/QoE/notes), DPDP tombstones, signed plugins, startup self-checks | `backend/balanciv/fpa/suite.py`, `backend/balanciv/audit_analytics/je_testing.py`, `backend/balanciv/workflows/{modules,release_checks}.py`, `backend/balanciv/privacy/dpdp.py`, `backend/balanciv/plugins/registry.py` | `backend/tests/test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs`; `backend/tests/test_p11_to_p15.py::test_p15_workflows_dpdp_plugins_and_self_checks` | **OK** | — |
| 28 | Frontend integrations (`PanelErrorBoundary`, `OcrReviewWorkbench`, `i18n/messages.ts`, quarantine/password prompt UX) | `frontend/src/components/{PanelErrorBoundary,OcrReviewWorkbench,OcrPanelExtras}.tsx`, `frontend/src/i18n/messages.ts` | None in `frontend/` (`vitest`/`playwright` absent from `frontend/package.json`) | **PARTIAL** | Components exist and pass `tsc --noEmit` + `vite build`, but are **not imported/mounted** in `frontend/src/App.tsx`. No automated frontend unit/E2E test runner installed. |
| 29 | Public API (`/api/v1`) hashed scoped keys & HMAC webhooks | `backend/balanciv/public_api/v1.py` | `backend/tests/test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | **PARTIAL** | Implemented and tested standalone, **not mounted** (disabled by default) in `backend/balanciv/api/app.py`. |
| 30 | Hindi / Devanagari PDF font bundling | `backend/balanciv/i18n/hindi.py`, `frontend/src/i18n/messages.ts` | `backend/tests/test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | **PARTIAL** | Aliases & lakh formatting done; no permissive-licensed Noto Devanagari `.ttf` font bundled for ReportLab PDF output. |
| 31 | Generated architecture docs, ERD, state machines, dependency graph & runbooks | `docs/architecture/*.md`, `scripts/generate_arch_docs.py` | `python -m scripts.generate_arch_docs --check` | **OK** | — |
| 32 | Design docs directory (`docs/design/INDEX.md`, Master Design v2 Vol 1+2, v2.1 Addendum) | *(missing)* | *(none)* | **MISSING** | External PDFs/Markdown not placed in repo (`[VERIFY]`). |
| 33 | Official MCA Ind AS / AOC-4 XBRL taxonomy package (`data/taxonomy/`) | *(missing)* | *(none)* | **MISSING** | External MCA taxonomy files not placed in repo (`[VERIFY]`). |
| 34 | Bundled `vendor/tesseract/tesseract.exe` binary | *(missing)* | `backend/tests/test_ocr_health.py::test_tesseract_degrades_gracefully_and_rapidocr_failure_sets_unavailable` | **MISSING** | Absent on host (`[VERIFY]`). |
| 35 | Hardware soak/load tests (8 GB PC, 1M-row TB, 500-page OCR soak, 50 concurrent reviewers) & Windows installer / code signing / CycloneDX release pipeline | `backend/balanciv/workflows/test_infra.py` (CI tier spec only) | *(none executed)* | **MISSING** | Weekly load/soak harness and Windows installer pipeline not yet executed (`[VERIFY]`). |

---

## 3. Ready-to-Paste Fix Prompts (for Every `PARTIAL` or `MISSING` Item)

### Fix Prompt 1 — Wire `SEC-010`, Global `ERR-001..014` Handlers, Health/Observability & Disabled `/api/v1` into `backend/balanciv/api/app.py` (Items #14, #19, #20, #29)
```text
Read AGENTS.md first. Do NOT edit existing tests. Wire the existing standalone modules into
backend/balanciv/api/app.py while preserving 100% backward compatibility with all 307 passing
tests:
1. Call install_global_error_handlers(app) from balanciv.error_handling (zero tracebacks, always
   returns canonical ERR-001..014 JSON with incident_id).
2. Add opt-in LocalWebSecurityPolicy middleware (SEC-010: CSP, X-Content-Type-Options,
   X-Frame-Options, Referrer-Policy headers on every response; strict Host/Origin/CSRF/session
   token enforced when BALANCIV_ENFORCE_SEC010=1).
3. Mount create_public_api_router(..., enabled=False) from balanciv.public_api unless
   BALANCIV_ENABLE_PUBLIC_API=1.
4. Expose GET /api/system/health backed by build_health_payload() from
   balanciv.governor.observability (engines, DB integrity, audit chain, disk space).
Add integration tests in backend/tests/test_runtime_wiring.py verifying security headers,
zero-traceback 500s, disabled /api/v1 returning 403, and /api/system/health status.
Run ruff, mypy, pytest, tsc --noEmit, and vite build.
```

### Fix Prompt 2 — Add DB Trigger Enforcing `export_gate_token` on `EXPORTED` / `WS_EXPORTED` (Item #15)
```text
Read AGENTS.md first. Do NOT edit existing tests. In backend/balanciv/db/database.py (add
schema_migrations v7), add a SQLite trigger ensuring no row can transition to EXPORTED or
WS_EXPORTED without referencing a valid, unrevoked row in export_gate_token. Add tests in
backend/tests/test_export_gate_trigger.py confirming direct SQL updates without a token abort
and updates with a valid token succeed. Run ruff, mypy, pytest, tsc --noEmit, and vite build.
```

### Fix Prompt 3 — Complete Remaining `B7` Rule IDs (`TB-002/007/010/011/013/014/015`, `PS-002..009/011/013..019`) (Item #10)
```text
Read AGENTS.md first. Do NOT edit existing tests. Extend backend/balanciv/verify/rules.py so
run_tb_suite covers TB-001..TB-018 and run_ps_suite covers PS-001..PS-020 with explicit CheckProof
objects (no rule may emit PASS without proof; missing data emits UNVERIFIED or NOT_APPLICABLE).
Add unit and mutation tests in backend/tests/test_b7_full_rules.py proving every rule catches an
injected defect and remains strictly mode-bound. Run ruff, mypy, pytest, tsc --noEmit, vite build.
```

### Fix Prompt 4 — Wire Frontend `PanelErrorBoundary`, `OcrReviewWorkbench`, `i18n/messages.ts` & Quarantine/Password UX (Items #20, #28)
```text
Read AGENTS.md first. Keep pure pitch-black Obsidian Liquid-Glass styling (zero blue tint),
strict TypeScript (zero any), zero native title= tooltips, and do NOT alter the two status dot
animations. In frontend/src/App.tsx:
1. Wrap major workspace panels with PanelErrorBoundary from components/PanelErrorBoundary.tsx.
2. Add a clean English/Hindi locale switcher using UI_MESSAGES from i18n/messages.ts.
3. Add quarantine & password-protected file recovery modal views displaying the structured
   ERR-003/ERR-004 actions (never storing passwords).
4. Keep existing layouts, API calls, and financial logic untouched.
Run npx.cmd tsc --noEmit and npx.cmd vite build.
```

### Fix Prompt 5 — Make `scripts/license_gate.py` & `scripts/generate_arch_docs.py` Directly Runnable & Strip FFmpeg DLL in Packaging (Items #17, Licence Audit)
```text
Read AGENTS.md first. Update scripts/license_gate.py and scripts/generate_arch_docs.py to
bootstrap REPO_ROOT on sys.path if invoked directly (while keeping `python -m scripts.<name>`
working). Add a packaging verification script scripts/verify_no_ffmpeg_dll.py that fails if any
opencv_videoio_ffmpeg* DLL exists in a built distribution directory. Add tests in
backend/tests/test_check_licenses.py (new test file only — do not edit existing tests). Run ruff,
mypy, python -m scripts.license_gate --allow-legacy-dlls, pytest, tsc, and vite build.
```

### Fix Prompt 6 — Refactor Legacy Exporters to Read Hierarchy from `canonical_node` Behind Golden Snapshots (Item #11)
```text
Read AGENTS.md first. Do NOT edit existing tests or golden snapshots. Refactor ONE exporter at a
time (excel_custom.py, then xlsx_export.py, then powerbi_pro.py) to read subtotal hierarchy from
canonical_node via CodeResolver instead of hard-coded lists. Verify byte-identical golden output
before and after each step. Run ruff, mypy, pytest, tsc --noEmit, and vite build.
```

### Fix Prompt 7 — Bundle Permissive Noto Devanagari Font & Wire Hindi PDF Rendering (Item #30)
```text
Read AGENTS.md first. Download/vendor a verified SIL-OFL/Apache-2.0 Noto Sans Devanagari font
(only after confirming licence in models.lock.json or THIRD_PARTY_NOTICES.md), register it in
backend/balanciv/exports_v2/secure_exports.py for Hindi ReportLab PDF packs, and add a test in
backend/tests/test_hindi_pdf.py confirming Devanagari headings render cleanly and stay
byte-identical on replay. Run ruff, mypy, license_gate, pytest, tsc --noEmit, and vite build.
```

### Fix Prompt 8 — External Assets & Release Validation (`[VERIFY]` Items #7, #8, #32, #33, #34, #35)
```text
Once the user provides the external assets below, execute these steps:
1. Place Master Design v2 Vol 1+2, v2.1 Addendum, and INDEX.md in docs/design/, then re-run F0
   and F16 to map every official section ID.
2. Place the official MCA Ind AS / AOC-4 XBRL taxonomy package in data/taxonomy/, generate
   xbrl_to_node.csv (PROPOSED), complete CA approval, and enable Arelle validation tests.
3. Place vendor/tesseract/tesseract.exe (hash recorded in models.lock.json) and re-run the
   20-document dual-engine scanned OCR benchmark plus a 10,000-trial O7 error-injection run.
4. On an 8 GB Windows PC (Excel + Chrome open), run and record peak RSS/timing for:
   - 500-page OCR soak, 100k/1M-row TB streaming import (< 1 GB RSS), 50 concurrent reviewers,
     and worker crash-injection resume.
5. Build the per-user Windows installer without docling/opencv_videoio_ffmpeg*, sign binaries,
   generate CycloneDX SBOM, and verify clean install/uninstall.
6. Confirm scipy 1.18.1 GCC Runtime Library Exception notice with legal counsel.
```
