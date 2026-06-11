# Dataset Tables

This example creates five room dataset tables:

- `llm_feed_events`: raw normalized feed envelopes, one row per JSONL event line.
- `llm_request_insights`: derived request analytics, one row per `request_id`.
- `llm_dashboard_rollups_daily`: daily dashboard rollup snapshots derived from `llm_request_insights`.
- `llm_pipeline_runs`: run-level health records for raw ingest and insights jobs.
- `llm_feed_file_ingest_status`: file-level ingest status for each source JSONL file.

`scripts/create_tables.sh` creates all five tables from the machine-readable
schemas in code. The schema printers are the source of truth:

```bash
python raw_ingest/prepare_llm_feed_events.py --print-create-table-columns
python -m request_insights.build_llm_request_insights --print-create-table-columns
python -m request_insights.build_dashboard_rollups --print-create-table-columns
python -m request_insights.build_llm_request_insights --print-pipeline-runs-table-columns
python -m raw_ingest.ingest_llm_feed_events --print-file-status-table-columns
```

`scripts/create_indexes.sh` creates the recommended Lance scalar indexes after
the tables exist. `scripts/optimize_tables.sh` runs dataset maintenance after
large writes or backfills. Optimization compacts fragments, refreshes existing
indexes with new rows, and cleans up old versions while retaining recent table
history.

The index set is intentionally focused on columns used by the dashboard,
incremental builders, and operational diagnostics:

| Table | Indexed columns | Why |
|---|---|---|
| `llm_feed_events` | `event_id`, `request_id`, `source_feed_path`, `ingested_at`, `event_timestamp`, `provider`, `metadata_type` | Supports idempotent ingest, request grouping, source-file repair, and event-window scans. |
| `llm_request_insights` | `request_id`, `request_at`, `day`, `source_fingerprint`, `model`, `billing_model`, `room_name`, `provider`, `cost_status`, `client_family`, `had_error`, `api_path`, `error_type` | Supports pending-only rebuilds, dashboard filters, model/cost/error rollups, and source-change detection. |
| `llm_dashboard_rollups_daily` | `rollup_key`, `build_id`, `day`, `request_at`, `model`, `room_name`, `provider`, `client_family`, `cost_status`, `error_type` | Keeps dashboard reads bounded to the latest rollup snapshot and common chart dimensions. |
| `llm_pipeline_runs` | `run_id`, `stage`, `status`, `started_at` | Supports pipeline health summaries and recent failure checks. |
| `llm_feed_file_ingest_status` | `source_path`, `status`, `updated_at` | Supports file-level retry, failure, and freshness diagnostics. |

Indexes are not a substitute for the daily rollup table. The rollup table keeps
normal dashboard page loads from scanning all request rows; indexes keep
targeted filters, diagnostics, and incremental rebuilds responsive.

## `llm_feed_events`

Source of truth: `raw_ingest/prepare_llm_feed_events.py`.

| Column group | Columns | Purpose |
|---|---|---|
| Event identity | `event_id`, `raw_event_hash`, `payload_hash` | Deterministic identifiers for idempotent merges and payload-change audits. |
| Source provenance | `source_feed_path`, `source_file_name`, `source_line_number`, `ingest_run_id`, `ingested_at` | Shows exactly which room-storage file and line produced the row. |
| Request identity | `request_id`, `project_id`, `room_name`, `participant_name`, `user_agent` | Dimensions copied from the feed envelope for grouping and attribution. |
| Request metadata | `event_timestamp`, `api_host`, `api_path`, `provider`, `model`, `metadata_type`, `method`, `latency_ms`, `status_code` | Queryable request, response, and streaming-event fields. |
| Feed metadata | `annotations_json`, `metadata_extra_json`, `provider_event_type`, `payload_top_level_keys` | Provider/event metadata used for debugging and parser dispatch. |
| Payload | `payload_json_text`, `payload_json` | Raw provider payload as text and parsed JSON. Both are kept intentionally: text preserves exact payload availability and supports repair/fingerprint checks, while JSON supports structured queries. |

`raw_event_hash` identifies the full normalized feed row, while `payload_hash`
identifies only the provider payload portion. This lets the ingest job preserve
row-level idempotency and still detect whether provider payload content changed.

`payload_json_text` stores the provider payload as received by the feed parser.
`payload_json` stores the same payload as structured JSON when the dataset
engine supports JSON columns. The text column is useful for exact payload
availability checks and repair fingerprints; the JSON column is useful for
structured queries and debugging.

## `llm_request_insights`

Source of truth: `request_insights/schema.py`. The full column-by-column guide
lives in `request_insights/SCHEMA.md`.

The table is intentionally wide because it is the dashboard and analysis
surface. Column groups:

| Column group | Examples | Purpose |
|---|---|---|
| Identity and timing | `request_id`, `provider`, `api_path`, `model`, `billing_model`, `service_tier`, `project_id`, `room_name`, `participant_name`, `client_family`, `request_at`, `response_at`, `day` | Main filters and comparison dimensions. Use `model` for user-facing model labels and `billing_model` for pricing traceability. |
| Completeness | `saw_initial_request`, `saw_terminal_event`, `is_complete`, `event_count`, `stream_event_count`, `request_row_count`, `response_row_count`, `source_fingerprint`, `status_code` | Explains whether the raw feed had enough rows to build a complete request and lets pending-only rebuild detect late or repaired rows. |
| Usage and tokens | `usage_present`, token component columns, `provider_usage_json`, `preprocessed_usage_json` | Stores provider usage and pricing-preprocessed usage without estimating tokens locally. |
| Cost | `pricing_available`, `cost_status`, `total_cost_usd`, `input_cost_usd`, `output_cost_usd`, `surcharge_usd`, `other_cost_usd`, `pricing_line_items_json` | Uses MeshAgent billing pricing code, not an analytics-only rate table. |
| Tools, MCP, and skills | Tool count columns, `tool_names_json`, `mcp_calls_json`, `available_mcp_*`, `available_skill_*`, `skill_load_*` | Supports capability and tool-usage analysis. |
| Errors and context | `had_error`, `error_type`, `error_message`, `error_event_index`, request-context counts, `instructions_length_chars` | Supports diagnostics, error grouping, and context-shape analysis. |
| Provider-specific flags | `anthropic_cache_control_ttl`, `openai_reasoning_effort`, `openai_reasoning_summary_enabled`, `anthropic_thinking_enabled`, `anthropic_thinking_budget_tokens` | Keeps provider-specific settings queryable without requiring raw-payload scans. |

Aggregate columns such as `total_input_tokens` duplicate component sums by
design so common queries stay simple. JSON trace columns are also intentional:
they make pricing and capability extraction auditable.

## `llm_dashboard_rollups_daily`

Source of truth: `request_insights/dashboard_rollups.py`.

This table is an optional acceleration layer for the dashboard. It is not a
replacement for `llm_request_insights`; it stores daily aggregates that can be
read cheaply when the dashboard needs all-time charts and KPIs.

| Column group | Examples | Purpose |
|---|---|---|
| Snapshot identity | `rollup_key`, `build_id`, `built_at`, `source_table` | Identifies one materialized rollup snapshot. The dashboard reads the newest `build_id` so old snapshots do not mix with fresh ones. |
| Time grain | `request_at`, `period`, `day` | Daily bucket used by server-side date ranges and browser charts. |
| Dimensions | `provider`, `model`, `billing_model`, `client_family`, `participant_name`, `room_name`, `api_path`, `service_tier`, `cost_status`, `had_error`, `error_type`, `status_code` | Same grouping dimensions used by the dashboard SQL rollup, preserving model labels and pricing traceability. |
| Request, cost, and token metrics | `requests`, `complete_requests`, `usage_present_requests`, `kpi_total_cost_usd`, `kpi_total_input_tokens`, `kpi_total_output_tokens` | Precomputed counts and spend/token sums used by dashboard KPIs and charts. |
| Capability and coverage metrics | Tool count sums, MCP/skill inventory counts, `usage_missing_requests`, `missing_terminal_event_requests`, `error_requests` | Supports the Capabilities, Completeness, Pipeline, and Errors views without scanning request rows. |

Each scheduled rollup build writes a new `build_id`. This append-style snapshot
design works in rooms where the table is retained and avoids stale groups from
older corrected request-insight rows. If storage growth matters, retain only the
latest few `build_id` snapshots with a separate maintenance step.

## `llm_pipeline_runs`

Source of truth: `llm_insights/pipeline_health.py`.

| Column group | Columns | Purpose |
|---|---|---|
| Run identity | `run_id`, `stage`, `status`, `started_at`, `completed_at`, `duration_ms` | One run or heartbeat record for a processing stage. |
| Scope | `source_table`, `target_table`, `source_path` | Identifies the table/path processed by the run. |
| Raw-ingest counters | `matched_files`, `processed_files`, `retained_files`, `deleted_files`, `already_missing_files`, `merged_rows`, `skipped_lines` | Populated by raw feed ingest. |
| Insights counters | `matched_request_ids`, `processed_request_ids`, `merged_request_ids`, `failed_request_ids` | Populated by request-insights builds. |
| Rollup counters | `merged_rows`, `details_json.build_id` | Populated by the daily dashboard rollup builder. |
| Diagnostics | `error_message`, `details_json` | Error and heartbeat details. |

This table intentionally combines raw-ingest, request-insights, and rollup
health. Some
columns will be null for a given `stage`; splitting it would add table sprawl
without improving the dashboard.

## `llm_feed_file_ingest_status`

Source of truth: `llm_insights/pipeline_health.py`.

With the default setup, active feed files are read from
`room://feeds/llm-logger/YYYY/MM/DD/` and retained source files are tracked under
`room://llm-logger-files/YYYY/MM/DD/`.

| Column group | Columns | Purpose |
|---|---|---|
| File identity | `source_path`, `room_name`, `raw_path`, `retained_path` | Tracks the active inbox path and retained archive path for one file. |
| State | `status`, `first_seen_at`, `updated_at`, `ingest_run_id`, `attempt_count` | Shows whether a file is active, complete, failed, or retryable. |
| Counts and diagnostics | `row_count`, `skipped_lines`, `last_error`, `details_json` | Explains partial ingest, malformed lines, and failures. |

Expected statuses include `downloading`, `prepared`, `merging`, `merged`,
`retaining`, `deleting`, `complete`, and `failed`. The dashboard treats
non-`complete` rows and rows with skipped lines as operational diagnostics, not
as spend rows.

## Adding Columns

Add columns only when the value is useful for filtering, grouping, dashboarding,
or auditing the extraction path:

1. Add the column to the machine-readable schema.
2. Populate it in the raw ingest or request-insights pipeline.
3. Document it here or in `request_insights/SCHEMA.md`.
4. Add a fixture or focused unit test.
5. Recreate or migrate the room table before deploying code that writes the new
   column.
6. If the dashboard needs the new value in aggregate charts, add it to
   `request_insights/dashboard_rollups.py`, recreate or migrate
   `llm_dashboard_rollups_daily`, and rebuild the latest rollup snapshot before
   relying on the dashboard.
