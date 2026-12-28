# Balanciv P15 Final Release Review Report

**Overall Release Gate Status:** `READY_FOR_INTERNAL_QA` — **DO NOT TAG PRODUCTION RELEASE** until every `[VERIFY]` item below is closed.

## 1. Automated Gate Evidence (Executed 2026-12-28)

| Gate | Command | Result |
| --- | --- | --- |
| Ruff lint | `.\.venv\Scripts\python.exe -m ruff check backend\balanciv backend\balanciv_ocr backend\tests scripts --output-format=concise` | **PASS** (`All checks passed!`, exit `0`) |
| Mypy backend + tests | `.\.venv\Scripts\python.exe -m mypy backend\balanciv backend\balanciv_ocr backend\tests` | **PASS** (`0` issues in `179` source files, exit `0`) |
| Mypy scripts | `$env:MYPYPATH="backend"; .\.venv\Scripts\python.exe -m mypy --config-file backend\pyproject.toml --follow-imports=silent scripts` | **PASS** (`0` issues in `7` source files, exit `0`) |
| Licence Gate | `.\.venv\Scripts\python.exe -m scripts.license_gate --allow-legacy-dlls --notices THIRD_PARTY_NOTICES.md` | **PASS** (`47` Python, `117` npm, `6` PDFium; flagged legacy DLL: `cv2/opencv_videoio_ffmpeg510_64.dll`, exit `0`) |
| Banned-dep import scan | PowerShell `Select-String` across `backend\balanciv` & `backend\balanciv_ocr` | **PASS** (`0` hits for `fitz`/`pymupdf`/`pyxlsb`/`pdf2image`/`camelot`/`ghostscript`, exit `0`) |
| Pytest full suite | `.\.venv\Scripts\python.exe -m pytest backend\tests -q` | **PASS** (`300 passed`, exit `0`, 7 third-party deprecation warnings from `docling`/`pydantic`) |
| Frontend TypeScript | `npx.cmd tsc --noEmit` (in `frontend/`) | **PASS** (exit `0`) |
| Frontend Vite build | `npx.cmd vite build` (in `frontend/`) | **PASS** (`dist/assets/index-BGrsL6Ri.js 451.00 kB`, built in `2.28s`, exit `0`) |

## 2. Security Checklist (`SEC-001`..`SEC-010`)

| ID | Control | Status | Evidence |
| --- | --- | --- | --- |
| SEC-001 | Tally XML XXE/DTD/entity-expansion hardening | `PASS` | `test_p11_tally_gateway_sec001_utf16_partial_offline` (`SEC-001_XML_BLOCKED`) |
| SEC-002 | Secret scrubbing in logs/audit + Fernet token/field encryption | `PASS` | `scrub_secrets`, `EncryptedTokenStore`, `FieldEncryptor` tested in `test_p11_to_p15.py` |
| SEC-003 | Read-only SQLite `mode=ro` + `sqlparse` single-`SELECT` NL-to-SQL | `PASS` | `test_p13_ai_gateway_money_ban_injection_and_proposals` |
| SEC-004 | Spreadsheet formula-injection escaping (`=`, `+`, `-`, `@`, `\t`, `\r`) | `PASS` | `test_p10_secure_exports_determinism_and_xbrl` |
| SEC-005 | Ed25519 signed manifests & plugins + sandbox path/permission bounds | `PASS` | `verify_manifest_signature` (`P9`), `verify_plugin_manifest` & `validate_plugin_sandbox` (`P15`) |
| SEC-006 | Default local-only cloud egress gate (consent, redaction, allow-list, kill switch) | `PASS` | `CloudEgressGate` tested in `test_p12_lan_server_scheduler_egress_and_heavy_pack` |
| SEC-007 | AI money-field ban, float ban, prompt-injection delimiter strip, zero write path | `PASS` | `AiGateway` tested in `test_p13_ai_gateway_money_ban_injection_and_proposals` |
| SEC-008 | Audit hash-chain immutability + DPDP tombstone preserving `verify_chain()` | `PASS` | `delete_entity_with_tombstone` + `run_startup_self_checks` tested in `test_p15_workflows_dpdp_plugins_and_self_checks` |
| SEC-009 | LAN OCR token auth (`hmac.compare_digest`), temp image deletion, untrusted return | `PASS` | `test_p12_lan_server_scheduler_egress_and_heavy_pack` |
| SEC-010 | Windows installer signing, auto-update signature check, CycloneDX SBOM | `[VERIFY]` | Not yet executed on release build pipeline |

## 3. Open `[VERIFY]` Items Blocking Production Release Tag
1. **Master Design PDFs:** `docs/design/*.md` absent from repo (`Prompt 7.A`).
2. **MCA Taxonomy Package:** `data/taxonomy/` absent; official MCA Ind AS/AOC-4 element names & Arelle validation pending.
3. **Bundled Tesseract Binary:** `vendor/tesseract/tesseract.exe` absent on host; dual-engine independence currently degrades cleanly (`present=False`).
4. **Legacy DLL Stripping:** Remove `cv2/opencv_videoio_ffmpeg510_64.dll` from packaged Windows builds (`--allow-legacy-dlls` was required in dev `.venv`).
5. **Windows Installer & Packaging:** Per-user installer smoke test, clean uninstall verification, code signing, CycloneDX SBOM, and auto-update signature verification.
6. **Hardware Soak Tests (8 GB PC, Excel + Chrome open):** 500-page OCR soak, 100,000-row TB import (`peak RSS < 1 GB`), 50 concurrent reviewers, crash-injection across spawned worker kills.
7. **External Standards / Legal / Vendor Sign-Off:** Ind AS 118 text, Division III / RBI directions, CARO 2020 clauses, Schedule III ageing rules, GST/TDS statutory rounding, DPDP Act 2023 counsel review, Tally TDL templates, Zoho/QBO/Xero live API docs, 5 `DRAFT` international framework packs, and cloud OCR vendor residency terms.
8. **Extended Test Depth:** 10,000-trial `O7` error-injection run (currently 1,000 trials passing with `0` false accepts) and full golden-file migration of legacy `excel_custom.py`/`xlsx_export.py`/`powerbi_pro.py`.
9. **Frontend Tooling:** `zod`, `openapi-typescript`, `vitest`, and `playwright` are not installed in `frontend/package.json` (kept untouched).
10. **Git Tags:** No phase or release tags (`p7-complete`..`p15`) created.
