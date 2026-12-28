# P6 Recon Report (`docs/p6/00_recon.md`)

Date: 2026-12-28 (IST)
Scope: Read-only audit of `C:\Users\hp\Downloads\Balanciv\balanciv` against roadmap P5 and the P6 (OCR v1) plan.

## 1. Component Status Table

| Component | Status | File Path(s) | Notes |
| --- | --- | --- | --- |
| O0 Admission & Health | exists | `backend/balanciv_ocr/health.py`, `backend/balanciv_ocr/manifest.py`, `backend/balanciv_ocr/client.py` | RapidOCR ONNX SHA-256 verified in `models.lock.json`; Tesseract absent (graceful degradation). |
| O1 Triage & Page Quality | partial | `backend/balanciv_ocr/triage.py` | Has quality score + blank detection; needs text-layer probe, skew/orientation detection, page type guess (BS/PL/CF/SOCIE/NOTES/AUDITOR/COVER/OTHER), script detection (Latin vs Devanagari), configurable thresholds dataclass. |
| O2 Image Preparation | exists | `backend/balanciv_ocr/prepare.py` | Autocontrast, median denoise, deskew estimate, margin crop, watermark suppression, `TransformMap` round-trip. |
| O3 Rule-based Table Detection | missing | (to build: `backend/balanciv_ocr/layout.py`) | Needs ruled (morphology) + unruled (whitespace projection) detection + `TableRegion`. |
| O4 Cell Segmentation | missing | (to build: `backend/balanciv_ocr/segment.py`) | Needs row/col grid, merged cells, header detection, note-col hint, multi-page linking, `STRUCTURE_FAILED`. |
| O5 Recognition Engines | partial | `backend/balanciv_ocr/health.py` (golden crop only) | Needs lazy `RapidOCREngine` (60s idle unload, numeric+text pass) & bundled `TesseractEngine` (column-strip TSV, SHA-256 check, absent fallback non-independent). |
| O6 Candidate Lattice & Levels | missing | (to build: `backend/balanciv_ocr/lattice.py`) | Needs confusion substitutions, `K.numeric` validation, `V2`/`V1`/`V0` assignment, `V2.8` flags. |
| O8 Review Workbench | exists | `backend/balanciv_ocr/workbench.py`, `frontend/src/components/OcrReviewWorkbench.tsx` | Live delta gate, maker-checker, bulk-V2 guard, split-view UI; needs P6 progress/health/approve-gate extensions. |
| O9 Packaging | exists | `backend/balanciv_ocr/packager.py` | Packages `OcrResult` + `TableBlock` (`parser_name="balanciv_ocr"`). Needs non-table `TextLine[]` + RSS/seconds telemetry. |
| O10 Cache & Telemetry | exists | `backend/balanciv_ocr/cache.py` | Content-addressed cache with SHA-256 poisoning guard. |
| `ocr_*` DB Tables (v5) | exists | `backend/balanciv/db/database.py` | All 8 tables created: `ocr_job`, `ocr_page`, `ocr_table`, `ocr_cell`, `ocr_constraint`, `ocr_flag`, `manual_entry`, `ocr_cache`. |
| PageRenderer (`pypdfium2`) | exists | `backend/balanciv_ocr/renderer.py` | Single-page rendering, explicit close + `gc.collect()`, `max_dimension=4096` downscale. |
| Licence Gate & Notices | partial | `scripts/check_licenses.py`, `models.lock.json` | Gate exists and passes with `--allow-legacy-dlls`; add `scripts/license_gate.py` & generate `THIRD_PARTY_NOTICES.md`. |
| Spawned Worker Subprocess & RSS Watchdog | partial | `backend/balanciv/governor/watchdog.py`, `backend/balanciv/governor/governor.py`, `backend/balanciv_ocr/client.py` | `RssWatchdog` and `ResourceGovernor` exist; OCR currently runs in-process. Needs `multiprocessing` `spawn` worker, JSON pipe protocol, 1s heartbeat, 45s timeout, restart every 25 pages, retry-lite + `BUDGET_EXCEEDED`. |
| B2 -> S-OCR Image Wiring | partial | `backend/balanciv/extractors/pdf_digital_adapter.py`, `backend/balanciv/extractors/models.py` | Uses `NoopOcrClient` protocol stub; wire adapter bridge to `OcrClient.submit/status/result`. |
| Benchmark & Soak Harness | partial | `scripts/benchmark_ocr_8gb.py` | Basic RapidOCR timing script exists; add `scripts/ocr_bench.py` with soak, degradation, ground-truth false-accept reporting. |

## 2. Dependency & Banned-Library Scan

- **Banned packages installed:** None (`pymupdf`, `fitz`, `pyxlsb`, `pdf2image` all absent).
- **Banned imports in code (`backend/balanciv`, `backend/balanciv_ocr`, `scripts`):** Zero imports found. Only a docstring comment in `backend/balanciv_ocr/renderer.py` and the `BANNED_PYTHON_PACKAGES` constant in `scripts/check_licenses.py`.
- **Flagged native DLL in venv:** `cv2/opencv_videoio_ffmpeg510_64.dll` (from installed `opencv-python-headless 5.1.0.95` / optional legacy `docling`).
- **Key installed imaging/OCR packages:** `pypdfium2 5.16.1`, `pdfplumber 0.11.11`, `psutil 7.2.2`, `rapidocr-onnxruntime 1.4.4`, `opencv-python-headless 5.1.0.95`, `scipy 1.18.1`, `numpy 2.5.5`, `pillow 13.0.0`, `hypothesis 6.179.0`.
- **Missing optional tools:** `pip-licenses`, `reportlab`, `vendor/tesseract/tesseract.exe` (document `[VERIFY]` — no Tesseract binary installed on this host).

## 3. Contract Deviations vs v2

1. `ModelManifestEntry` in `backend/balanciv/kernel/schemas.py` uses `name/version/rel_path/sha256/size_bytes/licence/commercial_ok/source_url/notes` (missing P6 6.1 aliases `spdx_license`, `license_file_sha256`, `attribution`, `reviewed_by`, `reviewed_on` — add an extended `OcrModelManifestEntry` / loader support without breaking existing `models.lock.json` schema).
2. `OcrCell` / `OcrResult` / `OcrReport` / `OcrRequest` exist in `backend/balanciv_ocr/contracts.py`; `OcrReport` needs `engine_set`, `peak_rss_mb_by_page`, and `seconds_by_page`.
3. `B2`'s `OcrClient` protocol (`submit_page`) differs from `S-OCR`'s `OcrClient` (`submit/status/result/resolve/apply_manual/cancel`); add an explicit adapter bridge in `B2` / `orchestrator.py`.
4. `ocr_job` API routes currently live under `/api/ocr/jobs`; Prompt 6.7 also requests `/ocr/jobs` aliases (`idempotent` submit, `pause`/`resume`/`cancel`). Keep `/api/ocr/jobs` intact and add `/ocr/jobs` routes or alias cleanly.
5. `Tesseract` is absent on this machine (`[VERIFY]` bundling step in section 3 of P6 pack).

## 4. Recommended Order of Prompts

6.1 (Engine Registry, Manifest, Licence Gate, `THIRD_PARTY_NOTICES.md`) ->
6.2 (`O1` Page Triage completion) ->
6.3 (`O3` Rule-based TableDetector + synthetic fixtures) ->
6.4 (`O4` CellSegmenter + Hypothesis property tests) ->
6.5 (`O5` RapidOCREngine + TesseractEngine wrappers) ->
6.6 (`O6` Candidate lattice, V2/V1/V0 levels, flags, O9 packaging, B2 wiring) ->
6.7 (Spawned `multiprocessing` worker, RSS watchdog, retry-lite, pause/resume, `/ocr/jobs` API) ->
6.8 (Frontend progress panel, engine health banner, V2/V1/V0/M badges, Approve gate, Zod validation, ErrorBoundary, `docs/p6/ui.md`) ->
6.9 (Benchmark & soak harness `scripts/ocr_bench.py` + 20 synthetic ground-truth fixtures) ->
6.10 (Adversarial exit review `docs/p6/exit_report.md`).

## 5. Commands Run

- `git status -s`
- Package inventory check via `importlib.metadata`
- PowerShell `Select-String` banned-import scan across `backend/balanciv`, `backend/balanciv_ocr`, and `scripts`
