# F2 Security Matrix (`SEC-001`..`SEC-010`)

| ID | Control | Code Location | Test |
| --- | --- | --- | --- |
| `SEC-001` | XML/XBRL/Tally XXE, DTD, entity-expansion hardening | `backend/balanciv/extractors/tally_xml_adapter.py`, `connectors/tally_gateway.py` | `tests/security/test_security_suite.py`, `test_p11_to_p15.py` |
| `SEC-002` | ZIP/XLSX archive limits (ratio, size, count, path traversal) | `backend/balanciv/security/sec010.py` (`validate_archive_safety`) | `tests/security/test_security_suite.py` |
| `SEC-003` | Macros & external links detection (never executed) | `backend/balanciv/security/sec010.py` (`detect_xlsx_macros_and_links`) | `tests/security/test_security_suite.py` |
| `SEC-004` | Export formula-injection escaping (`=`, `+`, `-`, `@`, `\t`, `\r`) | `backend/balanciv/exports_v2/secure_exports.py` | `tests/security/test_security_suite.py`, `test_p7_to_p10.py` |
| `SEC-005` | Sandboxed conversion env (no network/proxy, limits) | `backend/balanciv/security/sec010.py` (`build_sandbox_env`, `SubprocessSandboxPolicy`) | `tests/security/test_security_suite.py` (`LibreOffice` binary `[VERIFY]`) |
| `SEC-006` | Default-OFF cloud egress gate (consent, redaction, allow-list, kill switch) | `backend/balanciv/ocr_offload/egress_gate.py` | `tests/security/test_security_suite.py`, `test_p11_to_p15.py` |
| `SEC-007` | AI money-field/float ban & prompt-injection stripping | `backend/balanciv/ai/gateway.py` | `tests/security/test_security_suite.py`, `test_p11_to_p15.py` |
| `SEC-008` | Secrets scrubbing + Fernet encrypted store | `connectors/sdk.py`, `connectors/oauth.py`, `privacy/dpdp.py` | `tests/security/test_security_suite.py` |
| `SEC-009` | Audit hash-chain tamper detection | `backend/balanciv/db/audit.py` (`verify_chain`) | `tests/security/test_security_suite.py`, `test_trust_and_db.py` |
| `SEC-010` | Local web surface (`127.0.0.1`, session token, Host/Origin, CSRF, CSP headers) | `backend/balanciv/security/sec010.py` (`LocalWebSecurityPolicy`) | `tests/security/test_security_suite.py` |
