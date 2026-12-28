# F6 Test Infrastructure Matrix

| Tier | Suites | Code / Test Location | Status |
| --- | --- | --- | --- |
| Fast | Unit, kernel, architecture fitness, security `SEC-001..010`, error catalog | `test_kernel.py`, `test_money.py`, `tests/security/test_security_suite.py`, `test_f1_to_f15.py` | `PASS` |
| Nightly | Corpus anonymiser, metamorphic shuffle, chaos payloads, differential compare, replay digest | `backend/balanciv/workflows/test_infra.py`, `test_p4_regressions_and_metamorphic.py` | `PASS` (500 published / 100 Tally / 100 scanned real corpus pending data `[VERIFY]`) |
| Weekly | 1,000,000-row TB load, 50 concurrent reviewers, 500-page OCR soak on 8 GB PC | Planned harness `[VERIFY]` | `[VERIFY]` |
