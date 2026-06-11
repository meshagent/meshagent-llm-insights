# Extending LLM Insights

This guide explains how to add a new request-insight field and make it visible
in the dashboard without breaking the derived table contract.

## Data Model Contract

`llm_request_insights` is the request-level source of truth. Add columns there
when the value is useful for filtering, grouping, dashboarding, or auditing how
an extraction was produced.

`llm_dashboard_rollups_daily` is an acceleration layer for dashboard aggregates.
Add fields there only when the dashboard needs the value in a KPI, chart, or aggregate
table. Do not treat the rollup table as the canonical request or billing record.

`llm_pipeline_runs` and `llm_feed_file_ingest_status` are operational health
tables. Use them for pipeline status, run counters, file failures, skipped
lines, and staleness. Do not add spend or request-analysis fields to those
tables unless the field directly describes the processing job.

## Add A Request Insight

1. Add or update focused extraction logic under `request_insights/columns/`.
2. Wire the extractor into the relevant provider under
   `request_insights/providers/`.
3. Add the column to `REQUEST_INSIGHTS_COLUMNS` in
   `request_insights/schema.py`.
4. If the column stores JSON, add it to `JSON_COLUMNS`.
5. Document the column in `request_insights/SCHEMA.md` or `docs/tables.md`.
6. Add or update a synthetic regression case in
   `tests/request_insights/test_samples.py`.
7. Recreate or migrate `llm_request_insights` before deploying code that writes
   the new column.

Keep provider-specific parsing in provider files and shared semantic columns in
`columns/`. For example, a new OpenAI-only payload shape should be normalized in
the OpenAI provider first, then exposed through a shared column only if it is
useful across dashboard views or analysis.

## Add The Field To Dashboard Aggregates

If the dashboard needs the new field outside a bounded request-detail table:

1. Add the field to `request_insights/dashboard_rollups.py`.
2. Add the matching schema output for `llm_dashboard_rollups_daily`.
3. Add a focused test in `tests/request_insights/test_dashboard_rollups.py`.
4. Recreate or migrate `llm_dashboard_rollups_daily`.
5. Run the dashboard rollup builder to write a fresh `build_id`.
6. Update the dashboard chart or table to consume the rollup field.

The dashboard reads the latest rollup `build_id` for complete UTC days and reads
`llm_request_insights` for partial boundary days. If no rollup build exists yet,
the dashboard reads the whole selected range from `llm_request_insights` so a
first-run deployment is not blank before the daily-rollup task completes. A new
aggregate field must exist in both paths if it is used by a date range that can
include today, the partial first day of a rolling window, or this first-run
fallback.

## Add A Dashboard View

Before adding a new chart or table, decide which question it answers:

- Spend: where cost is going by room, client, participant, provider, model, or
  billing model.
- Coverage: whether rows are complete, priced, supported, and usage-bearing.
- Capability: which tools, MCP servers, and skills are available or used.
- Reliability: which providers, models, clients, and error types are failing.
- Pipeline: whether raw ingest, request insights, and dashboard rollups are
  current.

Prefer one strong chart plus one supporting table over several similar rollups.
Use request-detail tables only for bounded lookup and examples. If a table is
sample-limited, label it as a sample so readers do not confuse it with a total.

For dashboard-only changes:

1. Update the dashboard renderer under `dashboards/`.
2. Add or update a focused dashboard test under `tests/dashboards/`.
3. Run the dashboard tests.
4. Render the dashboard locally or run the live server to inspect the result.
5. Redeploy the dashboard service.
6. Verify the route target and dashboard health endpoint.

For dashboard changes that use a new aggregate field, update both
`llm_request_insights` and `llm_dashboard_rollups_daily` paths. The dashboard reads the
latest daily rollup snapshot for complete UTC days and reads
`llm_request_insights` for partial boundary days, so both paths must expose the
same metric.

## Redeploy Safely

Deploy the dashboard behind private cookie validation by default. The dashboard
can include project-wide usage, spend, participant, model, room, request, and
error data, so public routes should be treated as explicit opt-in
infrastructure.

The deploy script should:

1. Build and deploy the dashboard service with `--domain`, `--private`, and
   `--validation-mode=cookie` when the operator wants a browser URL.
2. Treat `--public` as an explicit opt-in only.
3. Verify the route exists with `meshagent route get <dashboard-domain>`.
4. Verify the room service port has `public: false` and cookie validation.
5. Smoke test unauthenticated HTTP and expect `401`; `200` means the dashboard
   is public, and `404` means the hostname route is missing.
6. If a route is created manually, use a service-qualified target such as
   `llm-dashboard-web:8000`; a bare port can be ambiguous when multiple
   services expose the same port.

## Fixture Policy

Public tests should use compact synthetic or scrubbed fixtures. Do not commit
captured room traffic, private prompts, local file paths, account identifiers,
room-specific text, or real conversations.

Good fixtures preserve the provider event sequence and the fields extractors
read: request payloads, provider event types, usage blocks, terminal events,
tool-call shapes, error payloads, and relevant metadata. They should replace
message text and identifiers with neutral synthetic values.
