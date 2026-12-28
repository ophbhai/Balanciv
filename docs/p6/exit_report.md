# Balanciv P6 (OCR v1) — Adversarial Exit Review (`docs/p6/exit_report.md`)

Date: 2026-12-28 (IST)
Reviewer role: Independent read-only review of Prompts 6.0–6.9 inside `C:\Users\hp\Downloads\Balanciv\balanciv`.

## Checklist Verdicts

### A. Licences — **PASS (with 1 pre-existing optional legacy DLL noted)**
- `scripts/license_gate.py --allow-legacy-dlls --notices THIRD_PARTY_NOTICES.md` -> **PASS** (`39` Python baseline components, `117` npm components, `6` PDFium licences found, `0` denied licences).
- Generated `THIRD_PARTY_NOTICES.md` from live scan.
- Banned library scan across `backend/balanciv`, `backend/balanciv_ocr`, and `scripts/`: zero imports of `fitz`, `pymupdf`, `pyxlsb`, `pdf2image`, or `ghostscript`. (Only a docstring reference in `backend/balanciv_ocr/renderer.py` and the deny-list constant in `scripts/check_licenses.py`.)
- `models.lock.json`: contains real verified SHA-256 hashes for all 3 Apache-2.0 RapidOCR ONNX models (`commercial_ok: true`).
- **Pre-existing environment DLL:** `cv2/opencv_videoio_ffmpeg510_64.dll` is present inside `.venv` (from `opencv-python-headless` / optional legacy `docling`). Must be stripped during desktop packaging (`AGENTS.md`).

### B. Isolation — **PASS**
- AST isolation checks in `backend/tests/test_ocr_health.py`, `backend/tests/test_p5_ocr_v0.py`, and `backend/tests/test_p6_ocr_v1.py` pass across all `backend/balanciv_ocr/*.py` files.
- `balanciv_ocr` imports only: stdlib, `pydantic`, `PIL`, `numpy`, `scipy.ndimage`, `psutil`, `pdfplumber`, `pypdfium2`, `balanciv.kernel`, `balanciv.governor`, and `balanciv.db.audit`.
- Zero imports from `balanciv.mapping`, `balanciv.taxonomy`, `balanciv.checks`, `balanciv.compiler`, `balanciv.engine`, `balanciv.api`, or `balanciv.db.database`.
- `B2` reaches `S-OCR` via `backend/balanciv/extractors/ocr_bridge.py` (`SocrClientBridge`).

### C. Contracts — **PASS (with minor documented deltas)**
- `OcrRequest`, `OcrCellCandidate`, `OcrCell`, `OcrTextLine`, `OcrFlag`, `OcrJobStatus`, `OcrReport`, `OcrResult`, and `OcrClient` exist in `backend/balanciv_ocr/contracts.py`.
- All 15 `V2.8` flag codes are defined (`OCR_FLAG_CODES`).
- Minor delta: `ModelManifestEntry` retains the P1 `models.lock.json` schema (`licence`, `size_bytes`, `rel_path`) rather than renaming keys, preserving full compatibility with P1/P2 tests.

### D. Safety — **PASS**
- No `float` arithmetic on money fields inside `S-OCR`. Live constraint evaluation in `backend/balanciv_ocr/workbench.py` uses integer paise via `K.numeric.parse_amount` and `K.money.to_base_minor`.
- Candidate validation in `backend/balanciv_ocr/lattice.py` delegates exclusively to `K.numeric.parse_amount` (zero duplicate number parser).
- Verification levels strictly enforce: `V2` only when two **independent** engines agree and min digit confidence >= `0.95`; `V1` only when single engine cell confidence >= `0.98`; otherwise `V0`. (`V3` does not exist in P6.)
- RapidOCR binarised second pass sets `second_opinion_independent=False` so `V2` is never granted from it (`backend/balanciv_ocr/engines.py`).
- `DASH` and `NIL` tokens are preserved verbatim inside `S-OCR` (zero conversion to zero).

### E. Resilience — **PASS**
- Spawned subprocess worker (`multiprocessing.get_context("spawn")`) implemented in `backend/balanciv_ocr/worker.py` with versioned JSON-over-pipe messages, 1s heartbeat, OS priority lowering, 250ms `RssWatchdog`, retry-lite, `BUDGET_EXCEEDED`, 45s per-page timeout, restart every 25 pages, and low-memory `PAUSED_LOW_MEMORY` (floor 1000 MB, hysteresis +300 MB).
- `/ocr/jobs` idempotent submit, status, `pause`, `resume`, and `cancel` endpoints return structured error payloads with zero raw tracebacks (`backend/balanciv/api/app.py`).
- Verified in `test_p6_7_spawned_worker_oom_timeout_crash_resume_and_api` (`fake_oom`, crash/resume, low-memory pause/resume, API idempotency).

### F. Gates — **PASS**
- **`pytest` (`backend\tests`, default `-m 'not bench'`):** `284 passed` (`PYTEST_EXIT=0`, 7 pre-existing `docling`/Pydantic deprecation warnings)
- **`ruff`:** `All checks passed!` (`RUFF_EXIT=0`)
- **`mypy`:** `0` errors across all `134` backend/test files + `7` script files (final 3-file re-check passed cleanly after fixing `PipeConnection`/`Any`, `_ExplodingEngine.manifest`, and unused ignores)
- **`scripts/license_gate.py --allow-legacy-dlls`:** `PASS` (`39` Python, `117` npm, `6` PDFium licences, `0` denied)
- **`frontend` (`npx.cmd tsc --noEmit` & `npx.cmd vite build`):** `TSC_EXIT=0`, `VITE_EXIT=0` (`2.62s`)
- **Benchmark (`scripts/ocr_bench.py` on 20 synthetic × clean/blur/jpeg = 60 pages on 7.5 GB Windows host):** `false_accept_count = 0`, `rss_slope_mb_per_100 = 1.67 MB`, `available_ram_mb_start = 743 MB` (`docs/p6/bench_synthetic.md`)

### G. Open Risks & `[VERIFY]` Items
1. **`[VERIFY]` Bundled Tesseract binary:** No `vendor/tesseract/tesseract.exe` is installed on this machine, so `TesseractEngine` gracefully reports `present=False` and real-binary TSV whitelist enforcement could not be executed live.
2. **`[VERIFY]` Real-PC 500-page soak benchmark:** Synthetic 60-page run passed (`1.67 MB / 100 pages`, `0` false accepts); run `python scripts/ocr_bench.py <50_real_pages> --soak 500 --report docs/p6/bench_8gb.md` on a real 8 GB PC with Excel + Chrome + Tally open (Prompt pack section 6).
3. **`[VERIFY]` Optional frontend packages (`zod`, `openapi-typescript`, `vitest`, `playwright`):** Not currently installed in `frontend/package.json`; add in a dedicated UI prompt if runtime Zod validation and automated component tests are desired.
4. **Native DLL cleanup during packaging:** Strip `cv2/opencv_videoio_ffmpeg510_64.dll` from release builds.
5. **Working tree git hygiene:** Changes across P1–P6 are uncommitted in the working tree; review and commit/tag `p6-complete` after running the real-PC soak test.
6. **Follow-up scope note:** Full end-to-end wiring of `O3 -> O4 -> O5 -> O6` inside `SpawnedOcrWorkerRunner`'s production worker mode (replacing `fake_ok` default when running against real scans) is ready to connect cleanly once `vendor/tesseract/` is bundled and P7 `O7` numeric resolver lands.

## Concrete Follow-Up Prompts (if desired)
1. *"Bundle `vendor/tesseract/tesseract.exe` + `tessdata/eng.traineddata` (fast) + Apache-2.0 licence texts, add real SHA-256 to `models.lock.json`, and run live Tesseract whitelist verification test."*
2. *"Add `zod` + `vitest` + `openapi-typescript` to `frontend/`, generate types from `/openapi.json`, and add component tests for `OcrJobProgressPanel` and `OcrReviewWorkbench`."*
3. *"Strip `cv2/opencv_videoio_ffmpeg510_64.dll` in the desktop packaging script and re-run `python scripts/license_gate.py` without `--allow-legacy-dlls`."*
