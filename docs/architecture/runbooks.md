# Operational Runbooks

1. **Support-bundle analysis:** Use `generate_redacted_support_bundle` (`balanciv/privacy/dpdp.py`); inspect `error_codes` & `engine_status` (contains zero financial values).
2. **Restoring from backup:** Stop app, copy latest `.backup.db` over DB path, run `run_startup_self_checks` (`PRAGMA integrity_check` + `verify_chain`).
3. **Verifying the audit chain:** Call `balanciv.db.audit.verify_chain(con)`; non-`None` return identifies first tampered `seq`.
4. **Rotating keys:** Generate new Ed25519 / Fernet keypair, re-encrypt sensitive fields with `FieldEncryptor`, update trusted plugin public keys, keep old public key for historical manifest verification.
5. **Adding a connector:** Implement `Connector` + `Adapter` (`can_write_postings=False`), add VCR valid + malformed contract fixtures, pass `Runner.run_contract_tests`, register in `docs/architecture/allowed_edges.yaml`.
6. **Adding a framework pack:** Add `ReportingFramework` in `balanciv/frameworks/packs.py` with `status="DRAFT"` until official standard verification completes.
7. **Adding a rule pack:** Append `MappingRule` with positive & negative examples in `mapping_v2/alias_resolver.py` and confirm `verify_rule_pack()` returns `[]`.
8. **Adding an OCR engine:** Add entry to `models.lock.json` (`commercial_ok=true`), run `.\.venv\Scripts\python.exe -m scripts.license_gate --allow-legacy-dlls --notices THIRD_PARTY_NOTICES.md` (note: invoke via `-m scripts.license_gate`, not bare script path).
