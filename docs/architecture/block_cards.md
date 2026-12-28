# Per-Block Cards (I/O, Invariants, Failure Modes, Tests)

| Block | Inputs | Outputs | Key Invariant | Primary Tests |
| --- | --- | --- | --- | --- |
| `K` (`kernel`) | Strings/Decimals/bytes | Minor units, hashes, schemas | Zero float, zero I/O | `test_kernel.py`, `test_money.py` |
| `B0` (`trust`) | Raw upload bytes | Immutable blob / quarantine | SHA-256 preserved | `test_trust_and_db.py` |
| `B1` (`router`) | File bytes/ext | `ParserPlan` | Routes only | `test_p3_digital_ingestion.py` |
| `B2` (`extractors`) | `ParserPlan` | `TableBlock[]` | No OCR models | `test_p3_digital_ingestion.py` |
| `B3` (`grid`/`rescue`) | `TableBlock[]` | Normalized grid | `K` only | `test_p3_grid_and_rescue.py` |
| `B4` (`compiler`) | Grids + `TextLines` | Typed rows + constraints | `OcrClient` only | `test_p4_semantic_compiler.py` |
| `S-OCR` (`balanciv_ocr`) | Page images | `OcrResult` + `Resolution` | Strict isolation | `test_p5_ocr_v0.py`, `test_p6_ocr_v1.py`, `test_p7_to_p10.py` |
| `B5` (`mapping_v2`) | Ledgers/Tally/XBRL | `MappingProposal` | Conflict -> REVIEW | `test_p7_to_p10.py` |
| `B6` (`workspace`) | `PRIMARY` FY slots | `WorkspaceSnapshot` | Boundary hash staleness | `test_p7_to_p10.py` |
| `B7` (`verify`) | Postings | `B7CheckResult[]` | Zero AI, proof required | `test_p7_to_p10.py` |
| `B8` (`exports_v2`) | Gated snapshot | XLSX/PDF/XBRL | Gate token + SEC-004 | `test_p7_to_p10.py` |
| `B9` (`assurance`) | Versions/queries | Signed manifest | SoD + Ed25519 | `test_p7_to_p10.py` |
| `B10` (`learning`) | Opt-in corrections | Anon rule proposals | Default OFF, CI-gated | `test_f1_to_f15.py` |
