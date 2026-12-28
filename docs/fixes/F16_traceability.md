# F16 — Final Traceability Audit

**Verdict:** `NOT READY` (for production release tag — code & automated gates are **100% PASS**, but external `[VERIFY]` blockers listed below remain open).

**Note:** `docs/design/INDEX.md` (Master Design v2 Vol 1+2, v2.1 Addendum) is **not present** in this repository. Traceability below maps every item from the Completeness Audit (`F0`–`F15`) plus `P1`–`P15` to live code, tests, and exit/matrix reports.

## 1. Automated Gate Summaries (Executed 2026-12-28)

| Gate | Command | Result |
| --- | --- | --- |
| Architecture Docs Freshness | `.\.venv\Scripts\python.exe -m scripts.generate_arch_docs --check` | **PASS** (`7 files verified`, exit `0`) |
| Architecture Fitness | `.\.venv\Scripts\python.exe -m scripts.check_architecture` | **PASS** (`37` packages, `0` violations, exit `0`) |
| Ruff Lint | `.\.venv\Scripts\python.exe -m ruff check backend\balanciv backend\balanciv_ocr backend\tests scripts --output-format=concise` | **PASS** (`All checks passed!`, exit `0`) |
| Mypy Backend + Tests | `.\.venv\Scripts\python.exe -m mypy backend\balanciv backend\balanciv_ocr backend\tests` | **PASS** (`0` issues in `202` source files, exit `0`) |
| Mypy Scripts | `$env:MYPYPATH="backend"; .\.venv\Scripts\python.exe -m mypy --config-file backend\pyproject.toml --follow-imports=silent scripts` | **PASS** (`0` issues in `9` source files, exit `0`) |
| Licence Gate | `.\.venv\Scripts\python.exe -m scripts.license_gate --allow-legacy-dlls --notices THIRD_PARTY_NOTICES.md` | **PASS** (`47` Python, `117` npm, `6` PDFium; flagged DLL: `cv2/opencv_videoio_ffmpeg510_64.dll`, exit `0`) |
| Pytest Full Suite | `.\.venv\Scripts\python.exe -m pytest backend\tests -q` | **PASS** (`307 passed`, exit `0`, 7 third-party deprecation warnings) |
| Frontend TypeScript | `npx.cmd tsc --noEmit` (in `frontend/`) | **PASS** (exit `0`) |
| Frontend Vite Build | `npx.cmd vite build` (in `frontend/`) | **PASS** (`dist/assets/index-BGrsL6Ri.js 451.00 kB`, `2.12s`, exit `0`) |

## 2. F0–F15 Traceability Matrix

| Fix | Design Item | Code Location | Tests | Report / Doc | Status |
| --- | --- | --- | --- | --- | --- |
| `F0` | Full conformance audit of P1–P15 | Report-only | — | `docs/fixes/F0_conformance.md` | `PASS` (`docs/design/` `[VERIFY]`) |
| `F1` | Architecture fitness & dependency matrix | `docs/architecture/allowed_edges.yaml`, `scripts/check_architecture.py` | `test_f1_to_f15.py::test_f1_architecture_fitness_and_bad_import_caught` | `docs/architecture/dependency_matrix.md` | `PASS` |
| `F2` | Security `SEC-001`..`SEC-010` + chaos fuzz | `backend/balanciv/security/sec010.py` + P10–P15 security modules | `tests/security/test_security_suite.py` | `docs/fixes/F2_security_matrix.md` | `PASS` (`LibreOffice`/installer `[VERIFY]`) |
| `F3` | `ERR-001`..`014` global handlers & panel error boundary | `backend/balanciv/error_handling/handlers.py`, `frontend/src/components/PanelErrorBoundary.tsx` | `test_f1_to_f15.py::test_f3_error_handlers_encrypted_and_no_traceback` | `docs/fixes/F3_error_matrix.md` | `PASS` (Playwright UI crash test `[VERIFY]`) |
| `F4` | `B10` opt-in anonymised learning loop | `backend/balanciv/learning/loop.py` | `test_f1_to_f15.py::test_f4_b10_learning_loop_opt_in_anon_and_rollback` | — | `PASS` |
| `F5` | Supplementary schedules note-driven splits | `backend/balanciv/schedules/supplementary.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | — | `PASS` |
| `F6` | Corpus anonymiser, metamorphic, chaos, differential, replay, CI tiers | `backend/balanciv/workflows/test_infra.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | `docs/fixes/F6_test_matrix.md` | `PASS` (1M-row / 500-pg / 50-user load `[VERIFY]`) |
| `F7` | Indian-statement OCR hardening & `TextLines -> B4` scale conflict | `backend/balanciv_ocr/indian_hardening.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | — | `PASS` |
| `F8` | RG parser/exporter concurrency & local observability | `backend/balanciv/governor/observability.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | — | `PASS` |
| `F9` | Signed evidence pack, restatement register, standards-change monitor | `backend/balanciv/assurance/evidence_pack.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | — | `PASS` |
| `F10` | Batch/ZIP isolation, combined-report splitter, layout fingerprint, bank recon | `backend/balanciv/workflows/batch_intake.py` | `test_f1_to_f15.py::test_f5_f6_f7_f8_f9_f10` | — | `PASS` |
| `F11` | FP&A add-ons (scenarios, BvA, WC tree, DuPont 3/5, valuation, segments, board pack) | `backend/balanciv/fpa/suite.py` | `test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | — | `PASS` |
| `F12` | JE anomaly testing & seeded random/systematic/MUS sampling | `backend/balanciv/audit_analytics/je_testing.py` | `test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | — | `PASS` |
| `F13` | Read-only `/api/v1` scoped hashed keys & HMAC webhooks | `backend/balanciv/public_api/v1.py` | `test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | — | `PASS` |
| `F14` | Hindi/Devanagari alias pack, Indian lakh formatter, UI i18n | `backend/balanciv/i18n/hindi.py`, `frontend/src/i18n/messages.ts` | `test_f1_to_f15.py::test_f11_f12_f13_f14_and_f15_docs` | — | `PASS` (Noto Devanagari font bundling `[VERIFY]`) |
| `F15` | Code-generated architecture maps, ERD, state machines, block cards & runbooks | `scripts/generate_arch_docs.py`, `docs/architecture/*.md` | `--check` gate (`7 files verified`) | `docs/architecture/` | `PASS` |

## 3. Release Blockers (`[VERIFY]` — Must Close Before Tagging Production)
1. Supply `docs/design/` (`INDEX.md`, Master Design v2 Vol 1+2, v2.1 Addendum PDFs) for formal section-ID sign-off.
2. Supply `data/taxonomy/` (official MCA Ind AS / AOC-4 taxonomy) and validate XBRL output via Arelle.
3. Bundle `vendor/tesseract/tesseract.exe` (and Noto Devanagari font for Hindi PDF output) and strip `cv2/opencv_videoio_ffmpeg510_64.dll` in Windows installer builds.
4. Execute hardware load/soak tests on an 8 GB Windows PC (Excel + Chrome open): 1,000,000-row TB import, 50 concurrent reviewers, 500-page OCR soak, crash-injection, and full Windows installer/uninstall + code-signing + CycloneDX SBOM checks.
5. Complete external legal/CA/vendor verification for Ind AS 118, NBFC Div III/RBI, CARO 2020, Schedule III ageing, GST/TDS rounding, DPDP Act 2023, Tally TDL templates, Zoho/QBO/Xero API specs, and the 5 `DRAFT` international framework packs.
6. Install `vitest`/`playwright` if automated UI crash-boundary E2E tests are required in CI.
7. Wire `install_global_error_handlers`, `LocalWebSecurityPolicy`, and `create_public_api_router` (default OFF) into the live `balanciv/api/app.py` runtime entrypoint during the strangler cutover without altering legacy endpoint contracts.
