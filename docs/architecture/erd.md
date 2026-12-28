# Balanciv Database ERD (Generated from Schema)

```mermaid
erDiagram
    audit_checkpoint {
        INTEGER id PK
        INTEGER event_seq
        TEXT event_hash
        TEXT created_at
    }
    audit_event {
        INTEGER seq PK
        TEXT ts_utc
        TEXT actor
        TEXT event_type
        TEXT entity_type
        TEXT entity_id
        TEXT payload_json
        TEXT payload_sha256
        TEXT prev_hash
        TEXT this_hash
    }
    audit_query {
        TEXT id PK
        TEXT entity_id
        TEXT cell_ref
        TEXT question
        TEXT state
        TEXT assignee
        TEXT response
        TEXT created_at
    }
    blob {
        TEXT sha256 PK
        TEXT filename
        INTEGER size_bytes
        TEXT storage_rel_path
        TEXT status
        TEXT findings_json
        TEXT created_at
    }
    canonical_code {
        TEXT code PK
        TEXT label
        TEXT version
        TEXT status
        TEXT statement
        TEXT section
        TEXT family
        TEXT parent
        INTEGER level
        TEXT normal_balance
        INTEGER selectable
        INTEGER derived
        TEXT report_line_id
        INTEGER report_order
        TEXT schedule_iii_json
        TEXT tally_groups_json
        TEXT xbrl_concept
        TEXT xbrl_fallback
        TEXT taxonomy_version
        TEXT period_type
        INTEGER sign_multiplier
        TEXT cashflow_bucket
        TEXT cashflow_direction
        INTEGER financial
        TEXT industry_json
        TEXT aliases_json
        TEXT keywords_json
        TEXT description
        TEXT calculation
        INTEGER popular
    }
    canonical_node {
        TEXT node_key PK
        TEXT taxonomy_path
        TEXT taxonomy_version
        TEXT label
        TEXT statement
        TEXT section
        TEXT node_type
        TEXT normal_balance
        TEXT divisions
        TEXT indas118_category
        TEXT cf_category
        TEXT ratio_roles
        TEXT xbrl_candidates
        TEXT tally_groups
        TEXT status
        TEXT superseded_by
    }
    document_record {
        TEXT id PK
        TEXT blob_sha256
        TEXT state
        TEXT created_at
        TEXT updated_at
    }
    export_gate_token {
        TEXT token PK
        TEXT document_id
        TEXT overall_status
        TEXT issued_at
    }
    job {
        TEXT id PK
        TEXT kind
        TEXT state
        TEXT profile
        TEXT priority
        TEXT progress_json
        TEXT payload_json
        TEXT checkpoint_json
        TEXT error_json
        INTEGER attempts
        TEXT created_at
        TEXT started_at
        TEXT updated_at
        TEXT finished_at
    }
    job_unit {
        TEXT job_id PK
        TEXT unit_key PK
        TEXT state
        INTEGER attempts
        TEXT result_json
        TEXT updated_at
    }
    ledger_link {
        TEXT id PK
        TEXT workspace_id
        TEXT prior_ledger
        TEXT curr_ledger
        TEXT status
        TEXT approved_by
        TEXT created_at
    }
    ledger_mapping_v2 {
        INTEGER id PK
        TEXT ledger_id
        TEXT period_id
        TEXT entity_id
        TEXT code
        TEXT confidence
        INTEGER confidence_bp
        TEXT reason
        TEXT updated_by
        TEXT updated_at
    }
    manual_entry {
        TEXT id PK
        TEXT flag_id
        TEXT table_id
        TEXT cell_id
        TEXT value_text
        TEXT original_text
        TEXT candidates_json
        TEXT user
        TEXT ts
        TEXT crop_sha256
        INTEGER materiality_exceeded
        TEXT second_confirm_by
        TEXT second_confirm_ts
    }
    mapping_allocations {
        TEXT run_id PK
        TEXT source_account_name PK
        TEXT allocations_json
        TEXT updated_at
    }
    mapping_audit_log_v2 {
        INTEGER id PK
        TEXT ledger_id
        TEXT period_id
        TEXT entity_id
        TEXT old_code
        TEXT new_code
        TEXT actor
        TEXT reason
        TEXT ts_utc
    }
    mapping_overrides {
        TEXT run_id PK
        TEXT source_account_name PK
        TEXT canonical_code
        TEXT updated_at
    }
    memo_fact {
        TEXT id PK
        TEXT statement_version_id
        TEXT sheet_or_page
        INTEGER row_num
        TEXT label
        TEXT value_kind
        TEXT raw_text
        TEXT period_label
        TEXT unit_hint
        TEXT reason
    }
    node_split {
        INTEGER id PK
        TEXT from_node_key
        TEXT to_node_key
        TEXT effective_version
        TEXT notes
    }
    normalized_cell {
        TEXT id PK
        TEXT table_block_id
        INTEGER row_num
        INTEGER col_num
        TEXT raw_text
        TEXT normalized_text
        TEXT source_rows_json
        INTEGER bold
        INTEGER indent
        INTEGER is_header
        TEXT metadata_json
    }
    ocr_cache {
        TEXT key PK
        TEXT payload_blob_ref
        TEXT checksum
        TEXT created_at
    }
    ocr_cell {
        TEXT table_id PK
        TEXT cell_id PK
        INTEGER row
        INTEGER col
        TEXT bbox_json
        TEXT text_top1
        REAL conf_top1
        TEXT candidates_json
        TEXT verification_level
        TEXT final_text
        TEXT final_source
    }
    ocr_constraint {
        TEXT id PK
        TEXT table_id
        TEXT kind
        TEXT lhs_json
        TEXT rhs_json
        INTEGER tolerance
        INTEGER hypothesis
        INTEGER round
    }
    ocr_flag {
        TEXT id PK
        TEXT job_id
        TEXT scope
        TEXT target_id
        TEXT code
        TEXT severity
        TEXT detail_json
        TEXT created_at
        TEXT state
        TEXT resolved_by
        TEXT resolution_json
    }
    ocr_job {
        TEXT id PK
        TEXT document_id
        TEXT state
        TEXT profile
        TEXT priority
        TEXT created_at
        TEXT started_at
        TEXT finished_at
        TEXT cache_key
        TEXT engine_set_json
    }
    ocr_page {
        TEXT job_id PK
        INTEGER page_no PK
        TEXT route
        TEXT page_type
        REAL quality_score
        TEXT state
        INTEGER attempts
        INTEGER peak_rss_mb
        REAL seconds
        TEXT image_sha256
        TEXT transform_json
    }
    ocr_table {
        TEXT id PK
        TEXT job_id
        INTEGER page_no
        TEXT bbox_json
        REAL structure_confidence
        INTEGER round
        INTEGER version
    }
    period_column {
        TEXT id PK
        TEXT statement_version_id
        TEXT sheet_or_page
        INTEGER col_num
        TEXT role
        TEXT header_text
        TEXT period_start
        TEXT period_end
        INTEGER duration_months
        INTEGER is_interim
        TEXT canonical_label
        INTEGER needs_confirmation
    }
    projects {
        TEXT id PK
        TEXT name
        TEXT entity_name
        TEXT default_framework
        TEXT created_at
    }
    runs {
        TEXT id PK
        TEXT project_id
        TEXT source_filename
        TEXT file_type
        TEXT framework
        BLOB raw_input_bytes
        TEXT result_json
        TEXT created_at
    }
    schema_migrations {
        INTEGER version PK
        TEXT name
        TEXT applied_at
    }
    signed_manifest {
        TEXT id PK
        TEXT document_id
        TEXT payload_sha256
        TEXT signature_b64
        TEXT public_key_b64
        TEXT signed_at
    }
    statement_version {
        TEXT id PK
        TEXT document_id
        INTEGER version_number
        TEXT parent_version_id
        TEXT source_kind
        TEXT header_rows_json
        TEXT column_hints_json
        TEXT warnings_json
        TEXT created_at
    }
    table_block {
        TEXT id PK
        TEXT statement_version_id
        TEXT sheet_or_page
        INTEGER table_index
        TEXT title
        TEXT scale_hint
        TEXT headers_json
        TEXT metadata_json
    }
    typed_row {
        TEXT id PK
        TEXT statement_version_id
        TEXT sheet_or_page
        INTEGER row_num
        TEXT source_rows_json
        TEXT label
        TEXT row_type
        TEXT value_kind
        TEXT account_code
        TEXT account_group
        TEXT note_ref
        TEXT section
        INTEGER subtotal_verified
        INTEGER is_aggregatable
        TEXT cells_json
    }
    workspace {
        TEXT id PK
        TEXT project_id
        TEXT name
        TEXT state
        TEXT ws_hash
        TEXT created_at
    }
    workspace_record {
        TEXT id PK
        TEXT project_id
        TEXT state
        TEXT created_at
        TEXT updated_at
    }
    workspace_version {
        TEXT id PK
        TEXT workspace_id
        INTEGER version_number
        TEXT ws_hash
        TEXT created_at
    }
    ws_binding {
        TEXT id PK
        TEXT workspace_id
        TEXT fy_label
        TEXT statement_version_id
        TEXT role
        TEXT basis
        TEXT version_hash
        TEXT created_at
    }
    ws_boundary {
        TEXT workspace_id PK
        TEXT fy_label PK
        TEXT closing_hash
        TEXT opening_hash
    }
    ws_slot {
        TEXT workspace_id PK
        TEXT fy_label PK
        TEXT state
    }
    ws_slot_approval {
        TEXT id PK
        TEXT workspace_id
        TEXT fy_label
        TEXT dep_hash
        TEXT approver
        TEXT approved_at
    }
```
