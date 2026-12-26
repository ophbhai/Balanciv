# Balanciv

AI-native, auditable financial intelligence workspace: raw financial files (Excel, CSV, PDFs, trial balances, TallyPrime exports) become board-ready, traceable financial statements — computed by a deterministic Python engine, never by an LLM.

> Status: Phase 1 foundation (scaffold, architecture rules, boundary tests). Feature code lands next.

## Requirements

- Windows 11 (PowerShell 7+ or Windows PowerShell 5.1)
- Python 3.12+
- Node.js 20+ (needed once the frontend is added)

## Setup (Windows PowerShell)

Run from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".\backend[dev]"
Copy-Item .env.example .env
```

If `Activate.ps1` is blocked by your execution policy, allow local scripts for your user once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

Or skip activation and call the venv interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".\backend[dev]"
```

## Run tests

```powershell
pytest backend\tests -q
```

This includes the engine boundary test, which proves `balanciv.engine` never imports `anthropic`, `fastapi`, or `sqlite3` (and that only `balanciv.ai` may import `anthropic`).

## Environment

`.env` is gitignored; copy it from `.env.example`. Phase 1 runs fully local with no API key:

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `mock` | `mock` = deterministic rule-based fallback, zero external calls. `anthropic` = official SDK (needs key). |
| `ZDR_MODE` | `true` | When true, deep reasoning routes to `claude-opus-5-5` (Opus 5.6 requires 30-day retention). |
| `ANTHROPIC_API_KEY` | _(blank)_ | Server-side only. Not needed for `mock`. |

## Repository layout

```
balanciv/
  CLAUDE.md            # Architecture rules and coding conventions
  .env.example
  backend/
    pyproject.toml
    balanciv/
      engine/          # Pure deterministic math (Decimal, audit traces) — no LLM/DB/web
      ai/              # Only package allowed to import anthropic (mock by default)
      api/             # FastAPI orchestration
      store/           # SQLite runs and audit trail
      exports/         # Live-formula .xlsx, DAX/CSV, TallyPrime XML, .pptx
    tests/
      fixtures/        # Synthetic + public fixtures (dummy data labeled)
      golden/          # Expected outputs for regression tests
  frontend/            # React + TypeScript + Vite (dark-mode-first)
  docs/                # Architecture notes and ADRs
  data/                # Local runtime data (gitignored)
```

## Rules of the road

See [CLAUDE.md](CLAUDE.md). The short version: zero LLM arithmetic; every number is computed by the engine with `decimal.Decimal` and traced back to its source cell; imbalances are reported, never plugged; exports carry live formulas.
