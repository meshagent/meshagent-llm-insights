# MeshAgent LLM Insights

MeshAgent provides an LLM proxy for routing OpenAI and Anthropic traffic through
your MeshAgent project. Agents you build on MeshAgent, built-in agents such as
Assistant, and local tools such as Codex or Claude Code can all use that proxy.
When you run `meshagent setup`, the CLI can configure supported local tools to
use MeshAgent-managed OpenAI and Anthropic access for the active project.

This repository turns that project-wide LLM proxy activity into usable analytics:
raw feed event tables, request-level usage and cost rows, pipeline health, daily
dashboard rollups, and a dashboard for understanding spend, models, clients,
tools, errors, and completeness across the project.

This repository is intended to be copied, customized, and deployed into your own
MeshAgent project.

## What This Deploys

This example creates room datasets, scheduled tasks, and a dashboard service.

Room datasets are MeshAgent tables stored in the room:

- `llm_feed_events`: normalized raw feed event rows from the LLM logger feed.
- `llm_request_insights`: one request-level row per LLM proxy request, including
  usage, cost, model, client, completeness, error, tool, and context fields.
- `llm_dashboard_rollups_daily`: daily aggregate snapshots used by the dashboard
  so normal page loads do not need to scan the full request table.
- `llm_pipeline_runs`: one row per ingest, insight, or rollup job run, including
  counts, timing, and failure status.
- `llm_feed_file_ingest_status`: one row per feed JSONL file seen by the raw
  ingest job, including whether it completed, failed, was retained, or was
  deleted.

Scheduled tasks keep those datasets current:

- Raw-feed ingest task: reads subscribed feed JSONL files from room storage,
  writes `llm_feed_events`, updates file status and pipeline run rows, and
  retains processed source files under `room://llm-logger-files/YYYY/MM/DD/`.
- Request-insights task: groups raw feed events into request-level rows and
  writes `llm_request_insights`.
- Dashboard-rollups task: summarizes `llm_request_insights` into
  `llm_dashboard_rollups_daily`.

The dashboard service reads `llm_dashboard_rollups_daily`, bounded request
details from `llm_request_insights`, and pipeline health rows from
`llm_pipeline_runs` / `llm_feed_file_ingest_status`.

## Prerequisites

- MeshAgent CLI installed and authenticated.
- A MeshAgent project with LLM proxy access.
- Permission to create project feeds, LLM loggers, feed subscriptions, room
  datasets, scheduled tasks, and deployments.
- A MeshAgent room where feed files and datasets will live.
- `uv` for local development, tests, and one-off hydration commands.

## Getting Started

### 1. Install and Set Up MeshAgent

Install the MeshAgent CLI for macOS:

```bash
brew tap meshagent/homebrew-meshagent
brew install meshagent
```

Install the MeshAgent CLI for Windows:

```bash
choco install meshagent
```

For other install paths and update commands, see the
[MeshAgent CLI quickstart](https://docs.meshagent.com/introduction/cli_quickstart).

Authenticate and activate your project:

```bash
meshagent setup
```

During setup, choose or create the project you want to analyze. You can also
configure Codex or Claude Code to use MeshAgent during `meshagent setup`. If you
accept that option, those tools route OpenAI or Anthropic traffic through
MeshAgent for the active project. You can rerun `meshagent setup` later to
remove that configuration and point them back to OpenAI or Anthropic directly.

The datasets and dashboard in this repo reflect LLM usage across the MeshAgent
project. That includes room agents, built-in agents, and team members using
Codex or Claude Code through MeshAgent. If you are setting this up to test the
example with your own local Codex or Claude Code traffic, accept the setup
option for your local config.

`meshagent setup` stores the active project used by the commands below. Set the
target room for this deployment:

```bash
export ROOM=llm-logger
```

If you need to operate on a project other than the active one, pass
`--project-id PROJECT_ID` to the MeshAgent commands that support it.

Create the room if it does not already exist:

```bash
meshagent rooms create "$ROOM" --if-not-exists
```

If room creation fails with an `ApiScope` JSON serialization error, create the
room without the automatic owner grant and then add yourself to the room in
Studio:

```bash
meshagent rooms create "$ROOM" --if-not-exists --no-owner
```

### 2. Create the LLM Feed, Logger, and Room Subscription

Create a project feed to receive LLM proxy events:

```bash
meshagent feed create \
  --name llm-logger \
  --description "LLM proxy request and response events" \
  --visibility project
```

Copy the returned feed id into an environment variable:

```bash
export FEED_ID=your-feed-id
```

Create an LLM logger that sends all LLM proxy events into that feed:

```bash
meshagent llm logger create \
  --feed-id "$FEED_ID" \
  --filter-expression '`true`'
```

Create a room subscription so feed batches are written into room storage under
`room://feeds/llm-logger/YYYY/MM/DD/`:

```bash
meshagent subscription create \
  --feed-id "$FEED_ID" \
  --room "$ROOM" \
  --path feeds/llm-logger/ \
  --filename-datetime-format YYYY/MM/DD/hh_mm_ssZ
```

You can narrow the logger later by changing the JMESPath metadata filter with
`meshagent llm logger update`, but the default dashboard is designed for
project-wide LLM usage.

### 3. Create Tables and Scheduled Tasks

Create the room datasets. This creates the raw events table, file ingest status
table, pipeline run table, request insights table, and daily dashboard rollup
table listed above:

```bash
bash scripts/create_tables.sh --room "$ROOM"
```

Create the recommended Lance indexes for common dashboard filters, joins, and
pipeline diagnostics. This is safe to run after the tables already exist; pass
`--replace` if you intentionally want to rebuild existing indexes:

```bash
bash scripts/create_indexes.sh --room "$ROOM"
```

Run table maintenance once after index creation or a large backfill. This
compacts files, refreshes existing indexes with newly written rows, and keeps
recent table versions:

```bash
bash scripts/optimize_tables.sh --room "$ROOM"
```

Upload the processing code used by scheduled tasks. The scheduled task
containers read this code from room storage at runtime:

```bash
uv run python -m scripts.sync_processing_code \
  --room "$ROOM"
```

Render room-specific scheduled task manifests. The generated files are written
under `.generated/scheduled_tasks/` so you can inspect exactly what will be
deployed:

```bash
uv run python -m scripts.render_scheduled_tasks \
  --room "$ROOM"
```

The renderer defaults to `https://api.meshagent.com`. For a non-default
MeshAgent deployment, pass that deployment's API URL while rendering:

```bash
uv run python -m scripts.render_scheduled_tasks \
  --room "$ROOM" \
  --api-url https://api.your-meshagent-deployment.example
```

Deploy the scheduled tasks. The first task hydrates `llm_feed_events` from feed
files, the second task builds `llm_request_insights`, and the third task builds
`llm_dashboard_rollups_daily`:

```bash
meshagent scheduled-task add \
  --room "$ROOM" \
  -f .generated/scheduled_tasks/scheduled_task.llm_feed_ingest.yaml

meshagent scheduled-task add \
  --room "$ROOM" \
  -f .generated/scheduled_tasks/scheduled_task.llm_request_insights.yaml

meshagent scheduled-task add \
  --room "$ROOM" \
  -f .generated/scheduled_tasks/scheduled_task.llm_dashboard_rollups.yaml
```

The renderer defaults to `room://feeds/llm-logger` and retain mode, moving
merged source files to `room://llm-logger-files/YYYY/MM/DD/`. The ingest task
scans the source prefix recursively, so it will pick up files below the feed
subscription path.

The intended input and archive layout is:

- subscribed feed files: `room://feeds/llm-logger/YYYY/MM/DD/*.jsonl`
- retained processed files: `room://llm-logger-files/YYYY/MM/DD/*.jsonl`

If you use a different feed subscription path, API URL, or file-retention
policy, pass those values while rendering:

```bash
uv run python -m scripts.render_scheduled_tasks \
  --room "$ROOM" \
  --api-url https://api.meshagent.com \
  --source-prefix room://feeds/llm-logger \
  --file-retention retain \
  --retained-source-prefix room://llm-logger-files
```

## Hydrate Existing Data

The scheduled tasks keep the tables current. For a new deployment with existing
feed files, run the same workers once so the dashboard is useful immediately:

```bash
uv run python -m raw_ingest.ingest_llm_feed_events \
  --connection-mode account \
  --storage-access direct \
  --room "$ROOM" \
  --source-prefix room://feeds/llm-logger \
  --table llm_feed_events \
  --pipeline-runs-table llm_pipeline_runs \
  --file-status-table llm_feed_file_ingest_status \
  --file-retention retain \
  --retained-source-prefix room://llm-logger-files

uv run python -m request_insights.build_llm_request_insights \
  --connection-mode account \
  --room "$ROOM" \
  --source-table llm_feed_events \
  --target-table llm_request_insights \
  --pending-only

uv run python -m request_insights.build_dashboard_rollups \
  --connection-mode account \
  --room "$ROOM" \
  --source-table llm_request_insights \
  --target-table llm_dashboard_rollups_daily
```

If the rollup table has not been built yet, the dashboard falls back to reading
the selected range from `llm_request_insights`, so first-run deployments are not
blank while the rollup job catches up.

## Run The Dashboard Locally

```bash
export DASHBOARD_ROOM="$ROOM"
uv run python -m dashboards.live_server
```

Open `http://localhost:8000`. Useful query parameters:

- `?range=today`
- `?range=7d`
- `?range=30d`
- `?range=90d`
- `?range=all`
- `?range=custom&start=2026-05-01&end=2026-06-01`

## Deploy The Dashboard

Deploy the read-only dashboard assistant first. The dashboard UI opens a
websocket at `/messages`; that path must route to this assistant service for
chat to work.

```bash
meshagent service update \
  --room "$ROOM" \
  --create \
  --replace \
  -f dashboards/dashboard_assistant_service.yaml
```

Then build and deploy the dashboard service with a private, cookie-validated
URL. This is the default and recommended mode because the dashboard shows
project-wide LLM usage, spend, participants, rooms, models, request metadata,
and errors.

```bash
export DASHBOARD_DOMAIN="llm-dashboard.example.com"

meshagent deploy \
  . \
  --room "$ROOM" \
  --tag llm-dashboard-web:latest \
  --domain "$DASHBOARD_DOMAIN" \
  --dockerfile-path /context/Dockerfile.dashboard \
  --private \
  --validation-mode=cookie \
  --extra-port=llm-dashboard-assistant:/messages \
  --env DASHBOARD_ROOM="$ROOM" \
  --wait
```

Do not add `--public`. The `--domain` flag is still used for the normal
private deployment because it creates the hostname users open in the browser.
Without a route, the private container can be running while the dashboard URL
returns `404`.

If you intentionally want no browser URL, omit `--domain`; the private service
will still run inside the room, but `https://<dashboard-domain>/` will not
exist.

After deployment, verify that the route exists and points to the dashboard room:

```bash
meshagent route get "$DASHBOARD_DOMAIN"
```

Then verify the room service remains private:

```bash
meshagent room service list --room "$ROOM" --output json
```

The dashboard service should show:

- `ports[].public: false`
- `ports[].annotations.meshagent.request.validation.method: cookie`
- `container.private: true`

An unauthenticated request to the dashboard should return `401`, not `200`:

```bash
curl -I "https://$DASHBOARD_DOMAIN/"
```

The deploy command may label the hostname as `Public domain` in CLI output even
when `--private` is set. Treat the service port metadata and unauthenticated
HTTP response as the source of truth.

If you create or update a project route manually, use `paths`, not `routes`.
Route targets should include both service name and port, for example
`llm-dashboard-web:8000`. A bare port such as `8000` can be ambiguous when a
room has more than one service exposing the same port. Use this shape:

```yaml
version: v1
kind: Route
metadata:
  name: <dashboard-domain>
  annotations:
    meshagent.service.id: llm-dashboard-web
domain: <dashboard-domain>
backend:
  room:
    name: llm-logger
paths:
  - path: /messages
    pathType: prefix
    targetPort: llm-dashboard-assistant:3001
  - path: /
    pathType: prefix
    targetPort: llm-dashboard-web:8000
```

## Local Development

Install dependencies and run the focused test suite:

```bash
uv sync
uv run ruff format --check .
uv run ruff check .
bash -n scripts/create_tables.sh
bash -n scripts/create_indexes.sh
bash -n scripts/optimize_tables.sh
uv run pytest tests/ -q
```

Generate a static dashboard snapshot:

```bash
uv run python -m dashboards.build_dashboard \
  --room "$ROOM" \
  --range 30d
```

The static HTML is written to `dashboards/generated/dashboard.html`.

## Extend The Insights

Read:

- [Dataset tables](docs/tables.md)
- [Request insights schema](request_insights/SCHEMA.md)
- [Extending LLM Insights](docs/extending.md)

The short version:

1. Add extraction logic under `request_insights/columns/` or the relevant
   provider module under `request_insights/providers/`.
2. Add the column to `request_insights/schema.py`.
3. Add a synthetic fixture-style test under `tests/request_insights/`.
4. If the dashboard needs the value in aggregate views, add it to
   `request_insights/dashboard_rollups.py`.
5. Document the new field.
6. Recreate or migrate the affected room table before deploying code that writes
   the new column.
