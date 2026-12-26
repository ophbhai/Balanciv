# CLAUDE.md — Balanciv

Guidance for Claude Code (and any contributor) working in this repository.

## Product

Balanciv is an AI-native, auditable financial intelligence workspace. It turns raw,
fragmented financial data (Excel, CSV, PDFs, 10-Ks, trial balances, bank statements,
TallyPrime exports, IB deal memos) into board-ready, auditable financial reports,
linked 3-statement projections, and executive insights in under 60 seconds.

Target users: global CFOs, FP&A teams, investment bankers, and Indian CAs/SMEs.

## Non-negotiable principles (never trade these for speed)

1. **Trust & auditability first.** Zero LLM arithmetic. Every number is computed by
   `balanciv.engine` using `decimal.Decimal`. Every derived figure carries a trace:
   inputs, formula, and a `SourceRef` (file, sheet + cell range, or PDF page).
   No balancing plugs — an imbalance is reported as an exception, never hidden.
2. **Proactive intelligence.** Auto-surface Management-by-Exception (MBE) red flags,
   driver-level Budget-vs-Actual variance, and KRA → financial KPI links.
   Commentary must cite the exact figures it explains.
3. **Instant analytical freedom.** On-demand ratio search over uploaded data
   (15 core ratios in Phase 1, pure Python, no LLM). Plain-language formulas compile
   to a validated Formula IR and then to Excel / Power BI DAX / SQL (Phase 2).
   The LLM may propose; only the engine may parse, validate, and evaluate.
4. **Native, editable outputs.** Live-formula `.xlsx`, Power BI DAX/CSV, TallyPrime
   XML, `.pptx` — never screenshots or hardcoded derived values. The accounting
   framework (`IND_AS_SCH_III`, `US_GAAP`, `IFRS`) is an explicit toggle, never
   implicit. Currency and scale (Actuals / Thousands / Millions / Lakhs / Crores)
   are explicit on every figure.

## Approved stack (8 GB Windows laptop — stay light)

- Backend: Python 3.12, FastAPI, Pydantic v2, SQLite (`sqlite3`), pandas/openpyxl at
  the file I/O boundary only.
- Engine: pure Python + `decimal.Decimal`. Never float math for money.
- Frontend: React + TypeScript + Vite. Dark-mode-first UI (dark is the default theme;
  light theme optional).
- LLM: official `anthropic` Python SDK, backend only, lazily imported.
- Tests: pytest, hypothesis, ruff, mypy.
- No Docker, Postgres, Redis, Celery, or Electron.

## Architecture boundaries (enforced by `backend/tests/test_engine_boundary.py`)

- `backend/balanciv/engine/**` is pure and deterministic: no `anthropic`, `fastapi`,
  `sqlite3`, network, randomness, env vars, or wall-clock in calculations.
  Same input → same output.
- `backend/balanciv/ai/**` is the ONLY package that imports `anthropic`. It receives
  structured data with provenance and returns schema-validated proposals (mapping
  candidates, commentary, formula drafts). Its output is untrusted until the engine
  validates it.
- `backend/balanciv/api/**` orchestrates only — no financial math in routes.
- `backend/balanciv/store/**` persists runs, artifacts, and audit trails.
- `backend/balanciv/exports/**` renders engine outputs to native formats.
- `frontend/**` displays; it never computes financial figures.

## LLM provider & routing (`backend/balanciv/ai/client.py` only)

- Phase 1 default: `LLM_PROVIDER=mock` — 100% local and deterministic. The rule-based
  mapper fallback runs with zero external API calls. Tests, demos, and CI must pass
  with `LLM_PROVIDER=mock`.
- `LLM_PROVIDER=anthropic` requires a server-side `ANTHROPIC_API_KEY` in `.env`.
  Never expose keys to the frontend. Files leave the machine only when a task
  explicitly sends content to the API.
- Model routing:
  - `claude-haiku-5-5`: bulk extraction, classification, mapping candidates.
  - `claude-sonnet-5-6`: chat, commentary, formula drafting.
  - deep reconciliation / 3-statement reasoning:
    - `ZDR_MODE=false`: `claude-opus-5-6`.
    - `ZDR_MODE=true` (default): `claude-opus-5-5`.
- ZDR note: `claude-opus-5-6` requires 30-day data retention. Under zero-data-retention
  commitments route the deep tier to `claude-opus-5-5`, unless the organization holds
  an Anthropic-approved exception / eligible legacy-ZDR entitlement for `claude-opus-5-6`.
  `claude-haiku-5-5` and `claude-sonnet-5-6` are unaffected by `ZDR_MODE`.
- No model IDs anywhere outside `ai/client.py`. No arithmetic prompts. Every LLM
  response is parsed into a Pydantic schema; on validation failure retry once, then
  fail visibly. Log model, prompt version, tokens, and run_id for every call.

## Money and numbers

- Money is `decimal.Decimal` with explicit currency and scale. Never float.
  pandas is allowed only at the parse/IO boundary.
- Rounding lives in `engine/money.py`. Never round mid-calculation; round only at
  presentation. Units and FX are explicit on every figure.
- Signs follow the canonical model (debit/credit normal balance), not source-file quirks.
- Missing data is `None` + an exception, never silently coerced to 0.

## Platform & tooling rules

- Target environment: Windows 11 laptop with 8 GB RAM, single-user local web app.
- Use standard `python -m venv` + `pip` (not `uv`, no Conda).
- All setup/run instructions in docs and replies must be Windows PowerShell only
  (no bash-only syntax). Quote paths containing brackets, e.g. `pip install -e ".[dev]"`.
- Launch is a local PowerShell command; no Docker, no auth, no deployment in Phase 1.
- Frontend is dark-mode-first.

## Coding rules

- Full type hints; `ruff` and `mypy` clean.
- Every calculation ships with: unit test, golden fixture, sanity check (BS tally,
  CF tie-out), and a trace assertion.
- Engine features are pure functions with typed input/output. No hidden global state.
- Errors are explicit and typed. No bare `except`, no `fillna(0)` on financials.
- Every LLM prompt is a versioned file in `ai/prompts/`.
- No secrets in code.

## Repository hygiene

- Never commit `data/`, `uploads/`, `.env*` (except `.env.example`), `.venv/`,
  `node_modules/`, build artifacts, or private fixtures
  (`backend/tests/fixtures/private/`, `backend/tests/golden/private/`).
- Synthetic fixtures are clearly labeled dummy data.

## Phase 1 scope (current)

Foundation first. Phase 1 features: ingest (Trial Balance `.xlsx`/`.csv`, Financial
Statements `.xlsx`, TallyPrime XML/CSV trial balance) → rule-based + AI-suggested
ledger mapper → P&L / Balance Sheet / indirect Cash Flow with sanity checks and
click-to-source audit trail → live-formula `.xlsx` export → deterministic Ratio
Search (15 core ratios) → minimal dark React UI → golden + property tests.
Fixtures: an Indian SME (`IND_AS_SCH_III`, INR, Lakhs/Crores) and a global
public-company case (`US_GAAP`, USD, Millions). PDFs, bank statements, projections,
BvA, MBE radar, KRA command centre, Formula Studio, DAX/SQL/PPTX/Tally exports are
Phase 2+.

## Commands (PowerShell, from repo root)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".\backend[dev]"
Copy-Item .env.example .env
pytest backend\tests -q
```
