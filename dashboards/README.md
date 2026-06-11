# Dashboard

The dashboard reads:

- `llm_dashboard_rollups_daily` for complete UTC-day aggregates.
- `llm_request_insights` for request details and partial boundary days.
- `llm_pipeline_runs` and `llm_feed_file_ingest_status` for Pipeline health.

This keeps normal page loads cheap while preserving request-level drilldown.

## Run Locally

```bash
export ROOM=llm-logger
export DASHBOARD_ROOM="$ROOM"
uv run python -m dashboards.live_server
```

Open `http://localhost:8000`.

## Build A Static Snapshot

```bash
uv run python -m dashboards.build_dashboard \
  --room "$ROOM" \
  --range 30d
```

The snapshot is written to `dashboards/generated/dashboard.html`.

## Deploy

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

Then build and deploy `Dockerfile.dashboard`. The live server listens on
`PORT`, or `8000` by default. Deploy the dashboard service as private and
cookie-validated unless you have a specific reason to expose usage and spend
data outside the room.

```bash
export DASHBOARD_DOMAIN="llm-dashboard.example.com"

meshagent deploy \
  . \
  --room "$ROOM" \
  --tag llm-dashboard-web:latest \
  --dockerfile-path /context/Dockerfile.dashboard \
  --private \
  --validation-mode=cookie \
  --env DASHBOARD_ROOM="$ROOM" \
  --wait
```

Do not add `--public` for the default example deployment. Do not prefix `--tag`
with your project, instance, or room name; the tag controls the service name,
and changing it can create a second dashboard service instead of updating
`llm-dashboard-web`.

Render and apply a route with explicit `service:port` targets:

```bash
uv run python -m scripts.render_dashboard_route \
  --room "$ROOM" \
  --domain "$DASHBOARD_DOMAIN"

meshagent route create -f .generated/dashboard_route.yaml
```

If the route already exists, use `meshagent route update "$DASHBOARD_DOMAIN" -f
.generated/dashboard_route.yaml` instead of `route create`.

After deploying, verify the route and privacy settings:

```bash
meshagent route get "$DASHBOARD_DOMAIN"
meshagent room service list --room "$ROOM" --output json
curl -I "https://$DASHBOARD_DOMAIN/"
```

The service port should have `public: false`, cookie validation should be set,
and unauthenticated HTTP should return `401`.

The route must use `paths`, not `routes`, and must use service-qualified
targets:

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

Do not use a bare target such as `8000`; in rooms with more than one service
using the same port, MeshAgent may reject the route as ambiguous.

## Settings

| Environment variable | Default | Purpose |
|---|---:|---|
| `DASHBOARD_ROOM` | unset | Room to connect to when running outside a deployed room container. |
| `DASHBOARD_PROJECT_NAME` | room name | Display name override in deployed containers. |
| `DASHBOARD_TABLE` | `llm_request_insights` | Request-insights table. |
| `DASHBOARD_ROLLUP_TABLE` | `llm_dashboard_rollups_daily` | Daily dashboard rollup table. |
| `DASHBOARD_DAYS` | `30` | Default server-side date range. |
| `DASHBOARD_RANGE` | unset | Optional default range: `today`, `7d`, `30d`, `90d`, `all`, or `custom`. |
| `DASHBOARD_START` / `DASHBOARD_END` | unset | Inclusive UTC dates for custom range. |
| `DASHBOARD_DETAIL_LIMIT` | `500` | Request-detail rows embedded in the page. |
| `DASHBOARD_MAX_DETAIL_LIMIT` | `1000` | Upper bound for `detail_limit`. |
| `DASHBOARD_CACHE_TTL_SECONDS` | `120` | Page cache TTL. Stale pages render while a background refresh runs. |
| `DASHBOARD_CACHE_MAX_ENTRIES` | `24` | Maximum cached range/table/detail combinations. |
| `DASHBOARD_FETCH_TIMEOUT_SECONDS` | `120` | Timeout for dashboard data queries. |
| `DASHBOARD_PIPELINE_HEALTH_MODE` | `summary` | `summary`, `deep`, or `off`. |
| `DASHBOARD_PIPELINE_FETCH_TIMEOUT_SECONDS` | `45` | Timeout for Pipeline health queries. |

The first uncached request returns a small warming page and starts a background
refresh. Later requests return the cached page while stale data refreshes in the
background.
