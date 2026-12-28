# Phase P9 Export Gate Matrix

| Overall Check Status | `v0_count` | `unresolved_blockers` | `draft` | `allowed` | `state` | `watermarked` | `gate_token` |
| --- | ---: | ---: | --- | --- | --- | --- | --- |
| `PASS` | `0` | `0` | `False` | `True` | `EXPORTED` | `False` | `gate_<sha256[:24]>` |
| `PASS_WITH_WARNING` | `0` | `0` | `False` | `True` | `EXPORTED` | `False` | `gate_<sha256[:24]>` |
| `UNVERIFIED` | any | any | `False` | `False` | `BLOCKED` | `False` | `None` |
| `FAIL` | any | any | `False` | `False` | `BLOCKED` | `False` | `None` |
| any | `> 0` | any | `False` | `False` | `BLOCKED` | `False` | `None` |
| any | any | `> 0` | `False` | `False` | `BLOCKED` | `False` | `None` |
| any | any | any | `True` | `True` | `DRAFT_WATERMARKED` | `True` | `None` |

Enforced in `backend/balanciv/verify/rules.py` (`compute_overall_status`, `request_export_gate`). `B7CheckResult.__post_init__` raises `ValueError` if `status == "PASS"` without a `CheckProof`.
