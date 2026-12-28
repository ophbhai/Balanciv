# P6 Frontend UI Walkthrough (`docs/p6/ui.md`)

- **Review Workbench (`frontend/src/components/OcrReviewWorkbench.tsx`)**:
  - Split-view Obsidian Liquid-Glass layout (left: zoomable scan preview with cell bbox overlay; right: flag queue, candidate suggestion chips, paste-from-Excel manual grid editor, live arithmetic delta panel, maker-checker confirmation).
  - Keyboard workflow: `Enter` accept & next, `Tab` next field, `Alt+N` mark `NIL`, `Alt+F` flag as source error, `Ctrl+Z` undo.
- **Progress, Engine Health & Approve Gate (`frontend/src/components/OcrPanelExtras.tsx`)**:
  - `OcrJobProgressPanel`: displays per-page status chips (`PAGE_PENDING` ... `PAGE_NEEDS_HUMAN` / `PAGE_RESOLVED`), plain-English `PAUSED_LOW_MEMORY` banner (*"Your computer is low on memory. Close some apps or continue later. Nothing was lost."*), Pause/Resume/Cancel controls, engine health banner (*"Second-opinion engine unavailable: N more cells need review"*), `V2`/`V1`/`V0`/`M` counts, and V0-blocked `Approve` button with explanation.
  - `OcrErrorBoundary`: isolates unexpected React render errors per panel.
- **API Type Generation & Zod (`[VERIFY]`)**:
  - `frontend/package.json` does not currently include `zod`, `openapi-typescript`, `vitest`, or `playwright`. Per P6 strict scope hygiene, we avoided adding unrequested npm dependencies; strict TypeScript interfaces cover all OCR payloads cleanly with zero `any`.
