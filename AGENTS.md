# Balanciv engineering rules (P6)

- Money: Decimal only, never float. Amounts in JSON are strings. Rounding only via `K.money` (`ROUND_HALF_UP`) at declared points.
- Licences: permissive only (MIT, BSD, Apache-2.0, ISC, PSF, HPND, Zlib, Unlicense/public domain; MPL-2.0 only unmodified). NEVER add or import: `PyMuPDF`/`fitz`, `pyxlsb`, Ghostscript, `pdf2image`/poppler, any GPL/AGPL/LGPL package, or any model weight not listed in `models.lock.json` with `commercial_ok=true`. PDF rendering = `pypdfium2` behind a `PageRenderer` interface. Remove `opencv_videoio_ffmpeg*` from packaged builds.
- Isolation: the `S-OCR` package (`backend/balanciv_ocr/`) must not import mapping, taxonomy, validation, compiler, engine, exporter, or UI code. It may use only the shared kernel `K` (`balanciv.kernel`), the Resource Governor (`balanciv.governor`), blob/cache storage (`balanciv.trust`), and the audit logger (`balanciv.db.audit`). `B4` reaches `S-OCR` only through the `OcrClient` interface.
- Never auto-post unverified numbers. Verification levels: `V3` arithmetic-verified (P7 only), `V2` two independent engines agree, `V1` single engine high confidence (below materiality only), `V0` needs human, `M` manual. Never guess: abstain and flag.
- Crash-only design: OCR runs in a spawned worker process; persist each page result before the next page; resume after kill without redoing finished pages.
- Memory: OCR worker RSS cap 1500 MB (configurable), available-RAM floor 1000 MB (hysteresis +300 MB), per-page timeout 45 s, restart worker every 25 pages, unload models after 60 s idle. One page in flight on the standard profile.
- Do not modify or delete existing tests. Add tests for everything new. A task is done only when `pytest`, `ruff`, `mypy`, `tsc`, and `vite build` all pass.
- Stay inside the prompt's scope. Finish every task with a report: files changed, new tests, commands run with results, open risks, and anything marked `[VERIFY]`.

# Balanciv engineering rules (P7+)

- Design source of truth: `docs/design/*.md` (Master Design v2 Vol 1+2, v2.1 Addendum). If code and design disagree, STOP and report, do not silently choose.
- Scale: internal money = integer minor units (paise) via `K.to_base_minor`. Scale knowledge lives only in `B4`. EPS, share counts, ratios, percentages are never scaled and never summed (`memo_fact`, not posting).
- Constraint tolerance = `ceil(1/2 * sum(|coeff| * quantum))`; exact digital sources have quantum 0. A constraint verifies a cell (`V3`) only if every lattice alternative violates it by more than the tolerance.
- No silent PASS: check results are `PASS`, `PASS_WITH_WARNING`, `FAIL`, `NOT_APPLICABLE` or `UNVERIFIED`; `UNVERIFIED` and any `V0` material cell can never become `PASS` or final export.
- Canonical codes: flat `node_key` is the only stored key; dotted `taxonomy_path` is metadata; always go through `CodeResolver`; never hard-code a code string outside the node table and tests.
- AI/LLM code may only propose; its outputs may not contain money fields; no AI call in the decision path of `B7`.
- Every state change writes a hash-chained `audit_event`. Locked versions are immutable.
- Cloud calls require a consent record, redaction and host allow-list; default is local only.
- Gates after every task: `pytest`, `ruff`, `mypy`, `tsc`, `vite build`. Never edit existing tests; add new ones. Finish with a report: files changed, tests added, commands and results, open risks, `[VERIFY]` items.
