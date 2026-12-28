# Balanciv End-to-End Wiring & Process-Map Audit

> **Audit Mode:** Strictly read-only inspection (no application code, DB schemas, tests, or `Finlytics` files modified).
> **Repository:** `C:\Users\hp\Downloads\Balanciv\balanciv`
> **Generated:** 2026-12-28

---

## Executive Summary

Balanciv currently operates a **split legacy + v2 architecture**:

1. **Live scanned-PDF upload IS routed through `balanciv_ocr` (`LocalOcrClient`, `O0–O7`)** in `backend/balanciv/api/app.py`, with a bounded 2-round `B4 ↔ O7` resolver loop and a hard `ERR-012` / `UNRESOLVED_AT_APPROVAL` export gate — **but** three real gaps remain:
   - `ingest_pdf()` and `ingest_merged_files()` still fall back to legacy `engine/ingest/ocr_pdf.py` whenever called without `ocr_client` (e.g., `_process_run_record()` on mapping/framework recomputes and post-unlock exports, plus direct Python callers).
   - `upload_merged_run()` runs `balanciv_ocr` on scanned PDF members only to verify/flag them, then still delegates row ingestion to legacy `ingest_merged_files()`.
   - `vendor/tesseract/tesseract.exe` is absent on this host, so `O5` runs single-engine `RapidOCR` + `V0` conservative gating + `O7` arithmetic resolution (no independent `V2` second opinion yet).
2. **Canonical Mapping Catalog v2.0 (232 selectable + 20 derived) is wired in the UI and `ledger_mapping_v2`, NOT downstream:**
   - **212 of 232 selectable v2.0 codes (91.4%) are orphans** — absent from `engine/statements`, `engine/ratios`, `exports/excel_custom.py`, `exports/powerbi_pro.py`, `exports/powerbi_pack.py`, and legacy `CANONICAL_LINE_ITEMS` (61 items / 54 `_SUPPORTED_OVERRIDE_CODES`).
   - Zero downstream modules import `balanciv.catalog_v2` or read SQLite `ledger_mapping_v2`.
   - `Save & Recompute` (`PATCH /api/runs/{run_id}/mappings`) still validates against the legacy 54-code `_SUPPORTED_OVERRIDE_CODES`.
3. **Only 4 of 12 controls (`C1`, `C2`, `C10`, plus `V0`/open OCR flags & `INGESTION_FAILED`) block API operations**, while `C3`, `C4`, `C8` are never passed run totals in `POST /api/mappings/confirm`, and `balanciv.assurance.levels` / `balanciv.verify` / `balanciv.exports_v2` are not imported by `api/app.py`.
4. **22 of 42 backend API routes are unwired in `frontend/src/`**, and **21 of 36 `balanciv.*` packages are not imported by `api/app.py`**.

---

## 1. Ingestion & OCR Routing Map

### 1.1 Live Upload Paths (`backend/balanciv/api/app.py`)

```mermaid
flowchart TD
    U1["POST /api/projects/{project_id}/runs\napp.py:1634 upload_run()"] --> PR["_process_run()\napp.py:381"]
    U2["POST /api/projects/{project_id}/runs/merged\napp.py:1680 upload_merged_run()"] --> PR
    R1["PATCH /api/runs/{id}/mappings\nPATCH /api/runs/{id}/framework\nGET/POST /export/*"] --> PRR["_process_run_record()\napp.py:726 (NO ocr_client!)"]
    PRR --> PR

    PR -->|source_files != None| M_CHK{"PDF member &\n_is_scanned_pdf()?\napp.py:217,398"}
    M_CHK -->|Yes & ocr_client != None| O7M["run_ocr_with_two_round_o7()\nocr_bridge.py:135"]
    O7M --> MF["ingest_merged_files()\nmerge.py (STILL calls ingest_pdf!)"]
    M_CHK -->|No| MF

    PR -->|single file & PDF &\n_is_scanned_pdf() & ocr_client != None| O7S["run_ocr_with_two_round_o7()\nocr_bridge.py:135"]
    O7S --> LCL["LocalOcrClient(enable_o3_o7=True)\napp.py:893 -> client.py:61"]
    LCL --> O36["_run_o3_to_o6()\nclient.py:86"]
    O36 --> O7["LocalOcrClient.resolve()\nclient.py:635 (max 2 rounds)"]
    O7 --> CONV["ocr_result_to_ledger_rows()\nocr_bridge.py:210"]

    PR -->|all other single files OR\nocr_client is None| ID["ingest_document()\nengine/ingest/__init__.py:57"]
    ID -->|.csv / .tsv| CSV["ingest_csv_document()\ncsv_ingest.py:142"]
    ID -->|.xlsx / .xls| XLSX["ingest_spreadsheet_document()\nxlsx_ingest.py:386"]
    ID -->|.xml/.xbrl/.xhtml + is_xbrl_document()| XBRL["ingest_xbrl()\nxbrl_ingest.py:257"]
    ID -->|.xml (Tally)| TALLY["ingest_tally_xml()\ntally_xml.py:405"]
    ID -->|.pdf (digital)| PDF["ingest_pdf()\npdf_ingest.py:1096"]
    PDF -->|chars < 20 & no native table| LEG["LEGACY run_scanned_pdf_ocr()\nengine/ingest/ocr_pdf.py:215"]
```

### 1.2 Format-by-Format Trace Table

| Format | API Entry Point | Orchestrator | Parser Function | Legacy `ocr_pdf.py`? | `B4 ↔ O7` + `V0` Gate? |
|---|---|---|---|---|---|
| **CSV / TSV** | `app.py:1634` (`upload_run`) | `app.py:381` (`_process_run`) → `ingest/__init__.py:57` (`ingest_document`) | `csv_ingest.py:142` (`ingest_csv_document`) | No | No OCR (`INGESTION_FAILED` gate only) |
| **Excel (`.xlsx` / `.xls`)** | `app.py:1634` | `ingest_document` (`__init__.py:57`) | `xlsx_ingest.py:386` (`ingest_spreadsheet_document`) | No | No OCR (`INGESTION_FAILED` gate only) |
| **Tally XML (`.xml`)** | `app.py:1634` | `ingest_document` → `is_xbrl_document` (`False`) | `tally_xml.py:405` (`ingest_tally_xml`) | No | No OCR (`INGESTION_FAILED` gate only) |
| **XBRL / iXBRL (`.xml`, `.xbrl`, `.xhtml`)** | `app.py:1634` | `ingest_document` → `xbrl_ingest.py:160` (`is_xbrl_document` == `True`) | `xbrl_ingest.py:257` (`ingest_xbrl`) | No | No OCR (`INGESTION_FAILED` gate only) |
| **Digital PDF (≥20 non-ws chars or native table)** | `app.py:1634` | `_is_scanned_pdf()` (`app.py:217`) returns `False` → `ingest_document` | `pdf_ingest.py` (`ingest_pdf`, Tiers 1–3b) | No | No OCR (`INGESTION_FAILED` gate only) |
| **Scanned PDF — Live single upload** | `app.py:1634` | `_is_scanned_pdf()` (`app.py:217`) returns `True` (`app.py:422`) | `ocr_bridge.py:135` (`run_ocr_with_two_round_o7`) → `balanciv_ocr/client.py:343` (`submit`) → `client.py:86` (`_run_o3_to_o6`) → `client.py:635` (`resolve`) → `ocr_bridge.py:210` (`ocr_result_to_ledger_rows`) | **NO** (bypassed) | **YES** (2-round `O7`, `V0` forced for numeric conf < 0.98, `UNRESOLVED_AT_APPROVAL` blocks exports) |
| **Scanned PDF — Merged upload** | `app.py:1680` (`upload_merged_run`) | `_is_scanned_pdf()` (`app.py:398`) runs `run_ocr_with_two_round_o7`, **then falls through** to `ingest_merged_files()` (`app.py:413`) | `merge.py:66` (`_ingest_single_source`) → `ingest_pdf` → `pdf_ingest.py:1065` → **`ocr_pdf.py:215`** | **YES — double-runs legacy OCR!** | Partial (`ocr_verification` populated, but merged `rows` come from legacy `ocr_pdf.py`!) |
| **Scanned PDF — Recompute / post-unlock export** | `app.py:1771,1814,1933,2017,2052,2087,2163` | `_process_run_record()` (`app.py:726`) calls `_process_run(..., ocr_client=None)` | Falls through `app.py:420` into `ingest_document` → `pdf_ingest.py:1065` → **`ocr_pdf.py:215`** | **YES — hits legacy OCR!** | Gate blocks export while `V0`/open flags > 0, **but once resolved, recompute/export reads legacy OCR instead of resolved SQLite `ocr_cell`!** |

### 1.3 Key OCR & Legacy Gaps
- **GAP-1A (`app.py:726-745`):** `_process_run_record()` omits `ocr_client` and does not hydrate from resolved `ocr_cell` rows in SQLite.
- **GAP-1B (`app.py:394-414` + `merge.py:103`):** Merged uploads containing scanned PDFs run `balanciv_ocr` first and then call `ingest_merged_files()`, which re-ingests the scanned PDF through legacy `pdf_ingest.py:1065` → `engine/ingest/ocr_pdf.py:215`.
- **GAP-1C (`ocr_bridge.py:176-187`):** `run_ocr_with_two_round_o7()` constructs `constraints=()` for `run_two_round_resolve` (passing `raw_constraints` only inside the closure `_round_fn`), so `B4` `ConstraintSet` cross-statement ties (e.g., BS Assets = L+E, CF tie-out) are not yet fed into `O7` — only vertical table sum constraints derived by `build_ocr_table_constraints()` (`ocr_bridge.py:73`).
- **GAP-1D (Host binary):** `vendor/tesseract/tesseract.exe` is absent on this host, so `O5` runs single-engine `RapidOCR` only (no independent `V2` engine agreement).

---

## 2. Catalog v2.0 Downstream Coverage (232 Selectable + 20 Derived)

### 2.1 Measured Code Coverage Matrix

Measured via exact token inspection across the codebase:

| Module / Layer | Selectable v2.0 (`/232`) | Derived v2.0 (`/20`) | Legacy 61 (`/61`) | Imports `balanciv.catalog_v2`? |
|---|---:|---:|---:|---|
| `backend/balanciv/catalog_v2/` | 232 / 232 | 20 / 20 | 18 / 61 (54 mapped in `LEGACY_54_MAP`) | Source of truth |
| `backend/balanciv/api/app.py` | 0 / 232 | 0 / 20 | 0 / 61 (`_SUPPORTED_OVERRIDE_CODES` = 54) | **Yes** (`GET /api/catalog/v2`, `/mappings/resolve`, `/mappings/confirm`) |
| `backend/balanciv/engine/mapping/` | **19 / 232** | 8 / 20 | **61 / 61** | **No** |
| `backend/balanciv/engine/statements/` | **18 / 232** | 7 / 20 | **53 / 61** | **No** |
| `backend/balanciv/engine/ratios/` | **5 / 232** | 5 / 20 | 19 / 61 | **No** |
| `backend/balanciv/engine/checks/` | **1 / 232** | 5 / 20 | 8 / 61 | **No** |
| `backend/balanciv/engine/export/xlsx_export.py` | **5 / 232** | 7 / 20 | 27 / 61 | **No** |
| `backend/balanciv/exports/excel_custom.py` | **11 / 232** | 8 / 20 | 33 / 61 | **No** |
| `backend/balanciv/exports/powerbi_pro.py` | **17 / 232** | 8 / 20 | 51 / 61 | **No** |
| `backend/balanciv/exports/powerbi_pack.py` | **3 / 232** | 5 / 20 | 16 / 61 | **No** |
| `backend/balanciv/engine/ingest/xbrl_ingest.py` | **8 / 232** | 0 / 20 | 16 / 61 | **No** |
| `backend/balanciv/engine/ingest/tally_xml.py` | **0 / 232** | 0 / 20 | 0 / 61 | **No** |
| `backend/balanciv/mapping_v2/` | **9 / 232** | 0 / 20 | 17 / 61 | **No** |
| `backend/balanciv/verify/` | **0 / 232** | 0 / 20 | 0 / 61 | **No** |
| `backend/balanciv/exports_v2/` | **0 / 232** | 0 / 20 | 0 / 61 | **No** |
| `backend/balanciv/assurance/` | **0 / 232** | 0 / 20 | 0 / 61 | **No** |

### 2.2 Remaining Legacy 54 / 61 Hardcoded References
- `CANONICAL_LINE_ITEMS` (`backend/balanciv/engine/mapping/`): **61** hardcoded legacy codes.
- `_CANONICAL_ALIASES` / `_SUPPORTED_OVERRIDE_CODES` (`backend/balanciv/api/app.py:251`): **54** codes derived dynamically from `ACCOUNT_ALIASES` (omits 7 computed totals: `EQUITY_TOTAL`, `GROSS_PROFIT`, `MINORITY_INTEREST`, `NET_PROFIT`, `OPERATING_EXPENSES`, `PROFIT_AFTER_TAX`, `PROFIT_BEFORE_TAX`).
- `_validate_allocations()` (`app.py:872`): rejects any code not in `CANONICAL_LINE_ITEMS` AND `_SUPPORTED_OVERRIDE_CODES` → **214 of 232 Catalog v2.0 codes fail `PATCH /api/runs/{run_id}/mappings` with HTTP 422!**
- `GET /api/taxonomy/canonical-codes` (`app.py:1360`): still serves the 54 legacy codes (kept for backward compatibility; no longer called by `frontend/src/App.tsx`).
- `LEGACY_54_MAP` (`backend/balanciv/catalog_v2/data.py`): maps the 54 legacy keys as:
  - `KEEP`: 30
  - `SPLIT`: 13 (`BORROWINGS`, `CF_GAIN_LOSS_ON_ASSET_SALE`, `CF_INVESTMENTS_NET`, `CF_SHARE_CAPITAL_CHANGE`, `CURRENT_INVESTMENTS`, `DEPRECIATION_AMORTIZATION`, `FIXED_ASSETS_PPE`, `INTANGIBLE_ASSETS`, `NON_CURRENT_INVESTMENTS`, `OTHER_INCOME`, `SHARE_CAPITAL`, `TAX_EXPENSE`, `TRADE_PAYABLES`)
  - `RENAME`: 6 (`CF_CHANGE_OTHER_OPERATING`, `CF_SALE_OF_REAL_ESTATE`, `CURRENT_BORROWINGS`, `CURRENT_UNEARNED_REVENUE`, `EMPLOYEE_BENEFIT_OBLIGATIONS`, `NON_CURRENT_UNEARNED_REVENUE`)
  - `RETIRE`: 5 (`CURRENT_ASSETS`, `CURRENT_LIABILITIES`, `LONG_TERM_LIABILITIES`, `TOTAL_ASSETS`, `TOTAL_LIABILITIES`)

### 2.3 Orphan v2.0 Selectable Codes (212 of 232)
**212 selectable codes** can be chosen and saved via `CatalogV2Selector` → `POST /api/mappings/confirm` → SQLite `ledger_mapping_v2`, yet are **completely absent** from `engine/statements`, `engine/ratios`, `exports/excel_custom.py`, `exports/powerbi_pro.py`, `exports/powerbi_pack.py`, and `CANONICAL_LINE_ITEMS`:

| Family | Orphan Codes | Sample Unwired Codes |
|---|---:|---|
| `cash_flow` | 63 | `CF_PROFIT_BEFORE_TAX`, `CF_DEPRECIATION_AMORTISATION`, `CF_IMPAIRMENT`, `CF_FINANCE_COSTS`, `CF_INTEREST_INCOME` |
| `expenses` | 44 | `COST_OF_MATERIALS_CONSUMED`, `PURCHASES_STOCK_IN_TRADE`, `CHANGES_IN_INVENTORIES`, `DIRECT_COSTS`, `EMPLOYEE_BENEFITS_SALARIES` |
| `revenue_and_income` | 23 | `REVENUE_FROM_OPERATIONS`, `REVENUE_SALE_OF_PRODUCTS`, `REVENUE_SALE_OF_SERVICES`, `REVENUE_TELECOM_SERVICES`, `REVENUE_ACTIVATION` |
| `equity` | 18 | `EQUITY_SHARE_CAPITAL`, `PREFERENCE_SHARE_CAPITAL`, `SHARE_APPLICATION_MONEY_PENDING_ALLOTMENT`, `MONEY_RECEIVED_AGAINST_SHARE_WARRANTS`, `EQUITY_COMPONENT_COMPOUND_INSTRUMENTS` |
| `current_liabilities` | 17 | `SHORT_TERM_BORROWINGS`, `CURRENT_DEBT_SECURITIES`, `CURRENT_DEPOSITS`, `CURRENT_SUBORDINATED_LIABILITIES`, `TRADE_PAYABLES_MSME` |
| `non_current_assets` | 17 | `ROU_ASSETS`, `CAPITAL_WORK_IN_PROGRESS`, `INVESTMENT_PROPERTY`, `GOODWILL`, `OTHER_INTANGIBLE_ASSETS` |
| `current_assets` | 16 | `INVENTORIES_RAW_MATERIALS`, `INVENTORIES_WIP`, `INVENTORIES_FINISHED_GOODS`, `INVENTORIES_STOCK_IN_TRADE`, `CURRENT_INVESTMENTS_FVTPL` |
| `non_current_liabilities` | 14 | `LONG_TERM_BORROWINGS`, `NONCURRENT_DEBT_SECURITIES`, `NONCURRENT_DEPOSITS`, `SUBORDINATED_LIABILITIES`, `NONCURRENT_LEASE_LIABILITIES` |
| **Total** | **212 / 232** | Only **18** codes match legacy `CANONICAL_LINE_ITEMS` directly (2 more appear in downstream text only) |

### 2.4 Derived v2.0 Lines Gap (13 of 20 Missing in `engine/statements`)
- **Present in `engine/statements` (7/20):** `CASH_FROM_FINANCING`, `CASH_FROM_OPERATIONS`, `GROSS_PROFIT`, `NET_CHANGE_IN_CASH`, `PROFIT_BEFORE_TAX`, `TOTAL_ASSETS`, `TOTAL_LIABILITIES`.
- **Missing in `engine/statements` (13/20):** `CASH_FROM_INVESTING`, `EBITDA`, `FREE_CASH_FLOW`, `NET_CURRENT_ASSETS`, `NET_DEBT`, `PROFIT_FOR_PERIOD`, `TOTAL_COMPREHENSIVE_INCOME`, `TOTAL_CURRENT_ASSETS`, `TOTAL_CURRENT_LIABILITIES`, `TOTAL_EQUITY`, `TOTAL_NONCURRENT_ASSETS`, `TOTAL_NONCURRENT_LIABILITIES`, `WORKING_CAPITAL`.
- **Present in `excel_custom.py` & `powerbi_pro.py` (8/20):** same 7 + `EBITDA`.
- **CRITICAL DISCONNECT:** `ledger_mapping_v2` is **never read** by `_process_run()` (`app.py:381`), `engine/mapping/`, `engine/statements/`, or any exporter — confirming a v2.0 code saves to SQLite `ledger_mapping_v2`, while `Save & Recompute` rejects 214/232 codes!

---

## 3. Verification & Accountability Gates (`C1–C12` + `V0`)

### 3.1 API-Level Gate Enforcement Matrix

| Control / Gate | Where Defined | Invoked in Live API? | Export / Publish Behavior |
|---|---|---|---|
| **Ingestion Failure (`INGESTION_FAILED`)** | `app.py:482-510`, `app.py:1873-1891` | **Yes** (`_ensure_run_exportable`) | **HARD BLOCK (HTTP 422)** on `/export/xlsx`, `/export/excel`, `/export/powerbi`, `/export/powerbi-pro`, `/export/bundle` |
| **OCR `V0` / Open `ocr_flag` (`UNRESOLVED_AT_APPROVAL`)** | `ocr_bridge.py:309`, `app.py:1893-1931` | **Yes** (`_ensure_run_exportable` + live SQLite query) | **HARD BLOCK (HTTP 422, `ERR-012`)** with `flag_code`, `ocr_job_id`, `open_flag_count`, `v0_count`, `workbench_url` |
| **`C1` Completeness (blank/null/unknown code)** | `catalog_v2/guards.py:185`, DB `CHECK` in `schema.py:15,52` | **Yes** (`app.py:1430` `/api/mappings/confirm` + DB trigger/check) | **Blocks mapping save (HTTP 422)**; NOT checked at export time |
| **`C2` No derived mapping** | `catalog_v2/guards.py:194`, DB triggers `schema.py:62-79` | **Yes** (`app.py:1430` + SQLite `BEFORE INSERT/UPDATE` trigger) | **Blocks mapping save (HTTP 422)** |
| **`C3` Balance Sheet tally** | `catalog_v2/guards.py:209` | **UNWIRED in `app.py:1503`** (`bs_assets`/`bs_liabilities_equity` not passed → `NOT_APPLICABLE`) | Never blocks confirm or export via v2 guard (legacy `BS_TALLY` check exists in UI/report only, does NOT block export) |
| **`C4` Cash reconciliation** | `catalog_v2/guards.py:227` | **UNWIRED in `app.py:1503`** (`cf_closing`/`bs_cash` not passed → `NOT_APPLICABLE`) | Never blocks confirm or export |
| **`C5` Current / non-current split** | `catalog_v2/guards.py:245` | **UNWIRED** (`NOT_APPLICABLE`) | Warning only when invoked directly |
| **`C6` MSME split** | `catalog_v2/guards.py:265` | **UNWIRED** (`NOT_APPLICABLE`) | Warning only when invoked directly |
| **`C7` DTA/DTL offset confirmation** | `catalog_v2/guards.py:280` | **Partial** (`dta_dtl_offset_confirmed` passed at `app.py:1507`) | **Warning only** (`blocking=False`) |
| **`C8` Cash-flow tie** | `catalog_v2/guards.py:297` | **UNWIRED in `app.py:1503`** (`cf_tie_diff` not passed → `NOT_APPLICABLE`) | Never blocks confirm or export |
| **`C9` Sign integrity** | `catalog_v2/guards.py:314` | **Partial** (`amount` optional in `/api/mappings/confirm`) | **Warning only** (`blocking=False`) |
| **`C10` Duplicate mapping `(ledger_id, period_id)`** | `catalog_v2/guards.py:331`, DB `UNIQUE` `schema.py:60` | **Yes** (`app.py:1530`, when `allow_remap=False`) | **Blocks save (HTTP 409)**; default `allow_remap=True` allows remap with audit log |
| **`C11` Industry pack gating** | `catalog_v2/guards.py:343` | **Yes** (`app.py:1506`) | **Warning only** (`blocking=False`); saves even when pack disabled |
| **`C12` XBRL readiness** | `catalog_v2/guards.py:356` | **Yes** (`app.py:1503`) | **Warning only** (`blocking=False`) |
| **Materiality / `V0`/`V1` posting gate (`assurance/levels.py`)** | `assurance/levels.py:44` (`evaluate_posting_levels`) | **UNWIRED** (`balanciv.assurance` NOT imported by `app.py`) | Never invoked by live API |
| **`exports_v2` `export_gate_token`** | `exports_v2/secure_exports.py:28,60` | **UNWIRED** (`balanciv.exports_v2` NOT imported by `app.py`) | Never invoked by live API (`exports/` is used instead) |
| **`verify/` P7–P15 rule engine** | `verify/rules.py` | **UNWIRED** (`balanciv.verify` NOT imported by `app.py`) | Never invoked by live API |

---

## 4. Frontend ↔ Backend Parity

### 4.1 Route Coverage Summary (42 Backend Routes in `app.py`)

**Wired in `frontend/src/` (18 routes):**
- Projects: `POST/GET /api/projects`, `GET/PATCH/DELETE /api/projects/{id}` (`api.ts:235-266`)
- Runs: `POST /api/projects/{id}/runs`, `POST /api/projects/{id}/runs/merged`, `GET /api/runs/{id}`, `PATCH /api/runs/{id}/mappings`, `PATCH /api/runs/{id}/framework` (`api.ts:272-333`)
- Exports: `GET /export/xlsx`, `POST /export/excel`, `POST /export/powerbi`, `POST /export/powerbi-pro`, `POST /export/bundle` (`api.ts:340+` / `ExportStudioModal.tsx`)
- Catalog v2.0: `GET /api/catalog/v2`, `POST /api/mappings/confirm` (`api.ts:651,695`)
- OCR Workbench (`OcrReviewWorkbench.tsx`): `GET /api/ocr/jobs/{id}/workbench`, `GET /api/ocr/jobs/{id}/pages/{p}/image`, `POST /api/ocr/jobs/{id}/pages/{p}/manual-table`, `POST /api/ocr/flags/{id}/manual`, `POST /api/ocr/manual-entries/{id}/confirm`, `POST /api/ocr/tables/{id}/live-delta`

**Defined in `api/app.py` but NOT wired in `frontend/src/` (24 routes / aliases):**
- System & Jobs: `GET /api/health`, `GET /api/system/resources`, `GET /api/system/ocr-health`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/{pause,resume,cancel}`
- Grid Rescue & Preflight: `GET /api/rescue/{doc_id}/grid`, `POST /api/rescue/{doc_id}/save`, `POST /api/compile/preflight`
- OCR Job Lifecycle: `POST /api/ocr/jobs`, `GET /api/ocr/jobs/{id}` (+ 5 `/ocr/jobs*` P6 alias routes)
- Mapping Suggest: `POST /api/mappings/resolve` (client helper exists at `api.ts:678`, never called by any UI component!)
- Legacy: `GET /api/taxonomy/canonical-codes` (helper remains unused at `api.ts:337`)

### 4.2 Partial Wiring Inside `frontend/src/`
1. **`OcrReviewWorkbench.tsx` split-view crop (`lines 331-355`):** Fetches full page image (`/api/ocr/jobs/{id}/pages/{pageNo}/image`) with CSS zoom and bounding-box highlight; **only mounts page `1` (`App.tsx:830`)** — no multi-page switcher for pages 2..N of scanned PDFs like `T7_VI_Statements_scanned.pdf` (3 pages)!
2. **Audit log viewer:** Hash-chained `audit_event` and `mapping_audit_log_v2` exist in SQLite, **zero GET endpoint in `api/app.py` and zero UI tab** to inspect mapping change history or audit chain integrity.
3. **Catalog v2.0 `POST /api/mappings/resolve`:** Auto-suggestion button/ranking is implemented in backend & `api.ts`, but `CatalogV2Selector.tsx` does not invoke it.
4. **Industry packs (`WorkspaceViews.tsx:644`):** Toggle state (`enabledIndustries`) lives only in local React state (resets on reload; not persisted per project/entity in SQLite).
5. **Derived-line guards:** Derived drawer renders the 20 read-only lines, and `POST /api/mappings/confirm` blocks C2; however, `C7` DTA/DTL offset confirmation checkbox is not exposed in the UI.
6. **21 unmounted backend packages:** `ai`, `assurance`, `audit_analytics`, `connectors`, `error_handling`, `exports_v2`, `fpa`, `frameworks`, `i18n`, `learning`, `mapping_v2`, `ocr_offload`, `plugins`, `privacy`, `public_api`, `router`, `schedules`, `security`, `store`, `taxonomy`, `verify`, `workflows`, `workspace` are not imported by `api/app.py` (reachable only via direct Python imports/tests).

---

## 5. Lineage & Custom Report Projection Readiness

### 5.1 Current End-to-End Cell Lineage Trace

| Hop | Available Today? | Where Stored / Code | Gap |
|---|---|---|---|
| **1. Source File** | Yes | `SourceRef.file_name` (`engine/model.py:169`), `run.source_filename` / `source_filenames` | Complete for single & merged runs |
| **2. Page / Row / Cell / BBox Crop** | Partial | `SourceRef(page, row, cell)` (`engine/model.py:170-173`); `ocr_cell.bbox_json` + `ocr_page.image_sha256` | `SourceRef` has **no `bbox` or `ocr_cell_id`**, so final statement cells cannot jump straight to the exact PDF crop |
| **3. OCR / Parser Verification Level (`V0–V3`/`M`)** | Partial | `ocr_cell.verification_level`, `ocr_cell.final_source`, `run.ocr_v0_count` / `ocr_v3_count` | **Run-level only** in statements JSON; individual `Figure` objects carry no `verification_level` |
| **4. Mapping / Split %** | Yes (legacy path) | `run.mappings[].allocations`, `run_mapping_allocations` SQLite table | Disconnected from `ledger_mapping_v2` (no split % column in `ledger_mapping_v2`) |
| **5. Canonical Code** | Split | Legacy 61 codes in `Figure` / `StatementLine`; v2.0 232 codes in `ledger_mapping_v2` | **Disconnected** (statements never consume `ledger_mapping_v2`) |
| **6. Audit Log** | Partial | `audit_event` (hash-chained) + `mapping_audit_log_v2` | Written on OCR `O7` & `confirm_mapping_v2`, **no API read route or `Figure`-level `audit_event_id` link** |

### 5.2 Cleanest Insertion Point for `custom_report_projections` (Non-Posting Layer)
Do **NOT** mutate statutory `Statement` / `Figure` posting logic (`engine/statements/`). Insert a strictly read-only, non-posting projection layer **after** statutory statement generation and **before** `exports/`:

```
Statutory Pipeline (locked, untouched totals):
  LedgerRow[] -> Mapping (single canonical v2 tree) -> Statement[] (official totals, C3/C4/C8 checked)
                                                          |
                                   (read-only snapshot)   v
Custom Projection Layer (non-posting, zero plug/mutation):
  backend/balanciv/exports/projections.py + table `custom_report_projections`
  Inputs: (run_id, projection_name, included_codes[], group_by, display_scale, filter_spec)
  Reads:  official mapped LedgerRow[] / canonical_code rollup + official derived totals
  Emits:  custom view JSON + Excel/Power BI sheets marked "Custom Projection — Statutory Totals Unchanged"
```

- **Why here:** `exports/config.py` (`ExportConfig.selected_line_items`, lines `168-195`) already implements the non-recalculating rule for filtering official statements without altering subtotals. Extending that into a persisted `custom_report_projections` table keyed by `(run_id, projection_id)` lets users slice/include **any of the 232 mapped v2.0 codes** in management views, Excel tabs, or Power BI visuals while keeping statutory statements 100% immutable.

---

## 6. Prioritized Fix Order (Dependency-Ordered Checklist)

### P0 — Correctness & Silent-Error Blockers (Do First)
- [ ] **P0.1 Eliminate legacy `ocr_pdf.py` fallback on scanned recomputes & merged uploads:**
  - Hydrate `_process_run_record()` (`app.py:726`) directly from persisted SQLite `ocr_cell` / `ocr_table` rows when `ocr_job_id` exists (instead of re-calling legacy `ocr_pdf.py`).
  - Route scanned PDF members inside `upload_merged_run()` (`app.py:394-414` / `merge.py:103`) through `ocr_result_to_ledger_rows()` directly instead of re-ingesting via legacy `ingest_pdf()`.
- [ ] **P0.2 Unify single source of truth for Catalog v2.0 (eliminate 212 orphan codes):**
  - Build a deterministic v2.0 → statutory rollup adapter (`catalog_v2/rollup.py` or node-table metadata) covering all **232 selectable codes** and **20 derived lines** so **every** mapped code rolls up into exact statutory statement lines, totals, ratios, checks, `excel_custom.py`, and `powerbi_pro.py` (zero silently dropped codes).
  - Wire `_process_run()` (`app.py:381`) to read `ledger_mapping_v2` (with legacy `LEGACY_54_MAP` alias compatibility) and extend `_validate_allocations()` (`app.py:861`) to accept all 232 selectable v2.0 codes while rejecting derived totals (C2).
- [ ] **P0.3 Feed live statement totals into `C3` / `C4` / `C8` & wire `assurance/levels.py`:**
  - Compute and pass `bs_assets`, `bs_liabilities_equity`, `cf_closing`, `bs_cash`, and `cf_tie_diff` into `evaluate_c1_to_c12()` before marking a run `PASS` or allowing final export.
  - Wire `evaluate_posting_levels()` (`assurance/levels.py:44`) into `_ensure_run_exportable()` so `V0` material postings block export consistently across both OCR and non-OCR flows.

### P1 — High-Value Audit & UX Gaps
- [ ] **P1.1 Multi-page `OcrReviewWorkbench` + `bbox` lineage on `Figure`:**
  - Add page selector (`1..N`) to `OcrReviewWorkbench.tsx` and persist `ocr_cell_id` + `verification_level` + `bbox` on `SourceRef` / `Figure` so statement cells link straight to the exact PDF crop.
- [ ] **P1.2 Audit log read endpoint & UI tab:**
  - Expose `GET /api/runs/{run_id}/audit-events` and `GET /api/mappings/v2/history` backed by `audit_event` + `mapping_audit_log_v2`, including live `verify_chain()` status.
- [ ] **P1.3 Wire `POST /api/mappings/resolve` into `CatalogV2Selector.tsx`:**
  - Show top deterministic ranked suggestions (`score`, `reason`, `sign_flag`) when opening the selector on an unmapped account.
- [ ] **P1.4 Persist entity `enabled_industries` & `C7` DTA/DTL offset confirmation:**
  - Store `enabled_industries` per project in SQLite instead of ephemeral React state in `WorkspaceViews.tsx:644`, and expose an explicit `C7` confirmation toggle for `DEFERRED_TAX_ASSETS` / `DEFERRED_TAX_LIABILITIES`.

### P2 — Extensibility & Custom Projections
- [ ] **P2.1 Build non-posting `custom_report_projections` layer:**
  - Add SQLite table `custom_report_projections`, CRUD routes, and `backend/balanciv/exports/projections.py` projecting any subset of the 232 mapped v2.0 codes without altering statutory totals.
- [ ] **P2.2 Bundle `vendor/tesseract/tesseract.exe`:**
  - Enable independent dual-engine `V2` verification on numeric OCR cells (reducing manual `V0` review load without weakening safety).

### P3 — Platform Wiring & Cleanup
- [ ] **P3.1 Wire `exports_v2` `export_gate_token` and `verify/rules.py` into live API routes** (or explicitly consolidate duplicate legacy vs v2 packages).
- [ ] **P3.2 Expose `GET /api/system/resources`, `GET /api/system/ocr-health`, and `Grid Rescue` UI panels** for operational observability.
- [ ] **P3.3 Upgrade legacy `docling` `force_full_page_ocr` / `generate_table_images` options** to clear the 5 deprecation warnings in `pytest` once legacy `ocr_pdf.py` is retired.
