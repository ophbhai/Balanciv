# Phase P9 Workspace State Diagram

```mermaid
stateDiagram-v2
    [*] --> WS_DRAFT
    WS_DRAFT --> WS_STITCHED
    WS_STITCHED --> WS_VALIDATED
    WS_VALIDATED --> WS_REVIEW
    WS_REVIEW --> WS_APPROVED
    WS_APPROVED --> WS_EXPORTED
    WS_EXPORTED --> WS_SUPERSEDED
    WS_VALIDATED --> WS_DRAFT : boundary_changed_stale
    WS_REVIEW --> WS_STITCHED : reupload_alternate_or_replace
```

## Staleness Rules (`backend/balanciv/workspace/service.py`)
- Identical `version_hash` on `PRIMARY` slot -> `NOOP`.
- Second upload for same `fy_label` without `replace_primary=True` -> `ALTERNATE` (`WS-RESTATE-001` if closing boundary hash differs; never auto-merged).
- Replace `PRIMARY` with unchanged closing boundary hash -> neighbor FYs remain `VALID`.
- Replace `PRIMARY` with changed closing boundary hash -> old binding becomes `SUPERSEDED`, FY `n` and FY `n+1` marked `STALE`.
- `Stitcher.stitch()` emits `UNCLASSIFIED_MOVEMENT` when derived indirect CF closing cash != actual closing cash, blocking approval.
