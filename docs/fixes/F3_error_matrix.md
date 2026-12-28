# F3 Error Handling Matrix (`ERR-001`..`ERR-014`)

- Canonical catalog: `backend/balanciv/errors.py` (`ERROR_CATALOG`, `error_payload`, `BalancivError`).
- Zero-traceback exception formatter & FastAPI handler installer: `backend/balanciv/error_handling/handlers.py` (`format_exception_response`, `install_global_error_handlers`, `is_encrypted_payload`, `duplicate_upload_error`).
- Panel-level UI boundaries: `frontend/src/components/PanelErrorBoundary.tsx` and `frontend/src/components/OcrPanelExtras.tsx` (`OcrErrorBoundary`).
- Every `ERR-001..ERR-014` entry carries `code`, `message`, `retryable`, `preserved`, `next_actions`, and `http_status`; `all_err_codes_have_recovery_actions()` verified in `backend/tests/test_f1_to_f15.py`.
- Note: Full Playwright UI crash test awaits installing `playwright` / `vitest` (`[VERIFY]`).
