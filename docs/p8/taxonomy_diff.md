# Phase P8 Taxonomy Diff

- Source taxonomy directory `data/taxonomy/` (official MCA Ind AS XBRL taxonomy package) is **absent** on this host.
- Zero MCA XBRL concept names were invented or hard-coded as `APPROVED`.
- `backend/balanciv/mapping_v2/xbrl_taxonomy.py` provides:
  - `generate_xbrl_mapping_csv(...)` emitting `xbrl_to_node.csv` rows marked `PROPOSED` (never auto-approved).
  - `load_approved_xbrl_mappings(...)` loading strictly `status=APPROVED` rows and rejecting mixed taxonomy versions.
- Internal canonical `node_key` targets for the 28 Tally default groups (15 primary + 13 sub-groups) and 11 Schedule III / telecom regex rules are implemented in `backend/balanciv/mapping_v2/alias_resolver.py`.

## `[VERIFY]`
- Supply official MCA Ind AS / Schedule III taxonomy package under `data/taxonomy/`, generate `xbrl_to_node.csv`, and complete CA review before approving mappings.
