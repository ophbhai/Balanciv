# Phase P10 Memory Results

- Streaming XLSX writer (`backend/balanciv/exports_v2/secure_exports.py`) uses `XlsxWriter` with `{"constant_memory": True, "in_memory": True}` and fixed metadata (`created: None`) so rows flush progressively without loading the entire XML DOM in memory.
- PDF pack uses `ReportLab` with `invariant=1` for byte-identical replay output.

## `[VERIFY]`
- Full 100,000-row TB streaming benchmark measuring peak RSS `< 1 GB` on an 8 GB Windows PC (with Excel + Chrome open) and concurrent OCR+export Resource Governor contention run has **not** yet been executed and remains `[VERIFY]`.
