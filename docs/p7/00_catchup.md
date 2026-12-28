# P7.0 Catch-up Audit (`docs/p7/00_catchup.md`)

Date: 2026-12-28 (IST). Note: `docs/design/*.md` (Master Design v2 Vol 1+2 and v2.1 Addendum PDFs) are not yet present in the repo (`[VERIFY]` Prompt 7.A awaiting user PDF copy).

| v2.1 Item | Status | File Path(s) |
| --- | --- | --- |
| `ScaleInfo` & `value_kind` (`MONEY`, `PER_SHARE`, `COUNT`, `RATIO`, `PERCENT`, `UNKNOWN`) in `B4` | exists | `backend/balanciv/kernel/schemas.py`, `backend/balanciv/compiler/scale_resolver.py` |
| `K.to_base_minor` & `quantum_minor` (exact integers, no float) | exists | `backend/balanciv/kernel/money.py` |
| `memo_fact` table separate from posting | exists | `backend/balanciv/db/database.py` (v4 migration) |
| `NullPolicyEngine` with `TB_PAIRED_DASH_AS_ZERO` & `TB-018` | exists | `backend/balanciv/compiler/null_policy.py` |
| `canonical_node` table & `CodeResolver` | exists | `backend/balanciv/taxonomy/canonical_seed.py`, `backend/balanciv/taxonomy/resolver.py` |
| `ws_*` tables | added in P9 | `backend/balanciv/db/database.py` (v6 migration) |
| `models.lock.json` & licence gate | exists | `models.lock.json`, `scripts/license_gate.py`, `THIRD_PARTY_NOTICES.md` |
| `Constraint` contract (`terms`, `quanta`, `tolerance_minor`, `hypothesis`, `deferred`) | exists | `backend/balanciv/kernel/schemas.py`, `backend/balanciv/compiler/constraints.py` |
