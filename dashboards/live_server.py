"""Serve the LLM dashboard with fresh room table data on each page load."""

from __future__ import annotations

import os
import time
import traceback
from collections import OrderedDict
from asyncio import Lock, Task, create_task, to_thread, wait_for
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import AsyncIterator

from aiohttp import web
from meshagent.api import RoomClient, WebSocketClientProtocol, websocket_room_url

from dashboards._data import (
    DEFAULT_TABLE,
    DashboardDateRange,
    connect_room,
    fetch_project_display_name,
    resolve_dashboard_date_range,
)
from dashboards.build_dashboard import (
    RAW_FEED_TABLE,
    build_html,
    fetch_dashboard_data,
    fetch_pipeline_health,
    fetch_pipeline_summary,
)
from request_insights.dashboard_rollups import DEFAULT_DASHBOARD_ROLLUP_TABLE
from llm_insights.pipeline_health import (
    DEFAULT_FILE_STATUS_TABLE,
    DEFAULT_PIPELINE_RUNS_TABLE,
)
from dashboards._lib.sql import validate_table_name


DEFAULT_DAYS = 30
DEFAULT_DETAIL_LIMIT = 500
DEFAULT_MAX_DETAIL_LIMIT = 1000
DEFAULT_CACHE_TTL_SECONDS = 120
DEFAULT_CACHE_MAX_ENTRIES = 24
DEFAULT_DASHBOARD_FETCH_TIMEOUT_SECONDS = 120
DEFAULT_PIPELINE_FETCH_TIMEOUT_SECONDS = 45
DEFAULT_PIPELINE_HEALTH_MODE = "summary"
GENERATED_FALLBACK = Path(__file__).resolve().parent / "generated" / "dashboard.html"

CacheKey = tuple[str, str, str, int]

_cached_pages: OrderedDict[CacheKey, tuple[float, str]] = OrderedDict()
_refresh_lock = Lock()
_refresh_tasks: dict[CacheKey, Task[None]] = {}


def _int_setting(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _request_int(request: web.Request, name: str, default: int) -> int:
    raw = request.query.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=f"{name} must be an integer\n") from exc


def _bounded_request_int(
    request: web.Request,
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    value = _request_int(request, name, default)
    if value < minimum or value > maximum:
        raise web.HTTPBadRequest(
            text=f"{name} must be between {minimum} and {maximum}\n"
        )
    return value


def _optional_request_int(request: web.Request, name: str) -> int | None:
    raw = request.query.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=f"{name} must be an integer\n") from exc


def _dashboard_date_range(request: web.Request) -> DashboardDateRange:
    range_value = request.query.get("range") or os.environ.get("DASHBOARD_RANGE")
    start = request.query.get("start") or os.environ.get("DASHBOARD_START")
    end = request.query.get("end") or os.environ.get("DASHBOARD_END")
    days = _optional_request_int(request, "days")
    if days is None and not range_value and not (start or end):
        days = _int_setting("DASHBOARD_DAYS", DEFAULT_DAYS)
    try:
        return resolve_dashboard_date_range(
            range_value=range_value,
            days=days,
            start=start,
            end=end,
        )
    except ValueError as exc:
        raise web.HTTPBadRequest(text=f"{exc}\n") from exc


def _bool_setting(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _pipeline_health_mode() -> str:
    raw_mode = os.environ.get("DASHBOARD_PIPELINE_HEALTH_MODE")
    if raw_mode is None or raw_mode.strip() == "":
        legacy_fetch = os.environ.get("DASHBOARD_FETCH_PIPELINE_HEALTH")
        if legacy_fetch is not None and legacy_fetch.strip() != "":
            return "deep" if _bool_setting("DASHBOARD_FETCH_PIPELINE_HEALTH") else "off"
        return DEFAULT_PIPELINE_HEALTH_MODE
    mode = raw_mode.strip().lower()
    if mode in {"off", "summary", "deep"}:
        return mode
    raise RuntimeError("DASHBOARD_PIPELINE_HEALTH_MODE must be off, summary, or deep")


def _dashboard_table(request: web.Request) -> str:
    query_table = request.query.get("table")
    if query_table and not _bool_setting("DASHBOARD_ALLOW_TABLE_QUERY"):
        raise web.HTTPBadRequest(
            text="table query parameter is disabled for this dashboard\n"
        )
    table = query_table or os.environ.get("DASHBOARD_TABLE") or DEFAULT_TABLE
    try:
        return validate_table_name(table)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=f"{exc}\n") from exc


def _dashboard_rollup_table() -> str:
    table = os.environ.get("DASHBOARD_ROLLUP_TABLE") or DEFAULT_DASHBOARD_ROLLUP_TABLE
    return validate_table_name(table)


def _local_room_name(room: str | None) -> str:
    room_name = room or os.environ.get("DASHBOARD_ROOM")
    if not room_name or room_name.strip() == "":
        raise RuntimeError(
            "Set DASHBOARD_ROOM or pass ?room= when running the dashboard locally"
        )
    return room_name.strip()


def _cache_max_entries() -> int:
    return max(
        1, _int_setting("DASHBOARD_CACHE_MAX_ENTRIES", DEFAULT_CACHE_MAX_ENTRIES)
    )


def _cache_get(cache_key: CacheKey) -> tuple[float, str] | None:
    cached = _cached_pages.get(cache_key)
    if cached is not None:
        _cached_pages.move_to_end(cache_key)
    return cached


def _cache_set(cache_key: CacheKey, value: tuple[float, str]) -> None:
    _cached_pages[cache_key] = value
    _cached_pages.move_to_end(cache_key)
    max_entries = _cache_max_entries()
    while len(_cached_pages) > max_entries:
        _cached_pages.popitem(last=False)


def _fallback_html() -> str | None:
    try:
        return GENERATED_FALLBACK.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _warming_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="5">
<title>LLM Dashboard Warming Up</title>
<style>
:root { color-scheme: light dark; }
body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #f8fafc;
  color: #0f172a;
}
main {
  width: min(520px, calc(100vw - 40px));
  padding: 28px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  box-shadow: 0 16px 36px rgba(15, 23, 42, 0.08);
}
h1 {
  margin: 0 0 10px;
  font-size: 20px;
  line-height: 1.3;
}
p {
  margin: 0;
  color: #475569;
  line-height: 1.55;
}
@media (prefers-color-scheme: dark) {
  body { background: #020617; color: #e2e8f0; }
  main { background: #0f172a; border-color: #1e293b; box-shadow: none; }
  p { color: #94a3b8; }
}
</style>
</head>
<body>
<main>
<h1>Dashboard is warming up</h1>
<p>The first render is loading room data. This page will refresh automatically.</p>
</main>
</body>
</html>
"""


def _refresh_error_html(message: str) -> str:
    escaped = escape(message)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>LLM Dashboard Refresh Failed</title>
<style>
:root {{ color-scheme: light dark; }}
body {{
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #f8fafc;
  color: #0f172a;
}}
main {{
  width: min(680px, calc(100vw - 40px));
  padding: 28px;
  border: 1px solid #fecaca;
  border-radius: 8px;
  background: #ffffff;
  box-shadow: 0 16px 36px rgba(15, 23, 42, 0.08);
}}
h1 {{
  margin: 0 0 10px;
  font-size: 20px;
  line-height: 1.3;
}}
p {{
  margin: 0 0 14px;
  color: #475569;
  line-height: 1.55;
}}
pre {{
  margin: 0;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  color: #7f1d1d;
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 6px;
  padding: 12px;
}}
@media (prefers-color-scheme: dark) {{
  body {{ background: #020617; color: #e2e8f0; }}
  main {{ background: #0f172a; border-color: #7f1d1d; box-shadow: none; }}
  p {{ color: #94a3b8; }}
  pre {{ color: #fecaca; background: #450a0a; border-color: #7f1d1d; }}
}}
</style>
</head>
<body>
<main>
<h1>Dashboard refresh failed</h1>
<p>The page will retry automatically. The latest refresh error was:</p>
<pre>{escaped}</pre>
</main>
</body>
</html>
"""


@asynccontextmanager
async def _deployed_room_client() -> AsyncIterator[RoomClient]:
    room_name = os.environ.get("MESHAGENT_ROOM")
    token = os.environ.get("MESHAGENT_TOKEN")
    if not room_name or not token:
        raise RuntimeError("MESHAGENT_ROOM and MESHAGENT_TOKEN are required")

    protocol = WebSocketClientProtocol(
        url=websocket_room_url(room_name=room_name),
        token=token,
    )
    async with RoomClient(protocol_factory=protocol.create_factory()) as client:
        yield client


@asynccontextmanager
async def _room_client(room: str | None) -> AsyncIterator[tuple[RoomClient, str]]:
    """Connect with deployed room credentials, falling back to local CLI auth."""

    if os.environ.get("MESHAGENT_ROOM") and os.environ.get("MESHAGENT_TOKEN"):
        project_name = (
            os.environ.get("DASHBOARD_PROJECT_NAME")
            or os.environ.get("MESHAGENT_PROJECT_NAME")
            or os.environ["MESHAGENT_ROOM"]
        )
        async with _deployed_room_client() as client:
            yield client, project_name
        return

    room_name = _local_room_name(room)
    async with connect_room(
        project_id=os.environ.get("MESHAGENT_PROJECT_ID"), room=room_name
    ) as (
        account_client,
        client,
        project_id,
    ):
        project_name = await fetch_project_display_name(account_client, project_id)
        yield client, project_name


async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok\n", content_type="text/plain")


async def _render_current_dashboard(
    *,
    room: str | None,
    table: str,
    date_range: DashboardDateRange,
    detail_limit: int,
) -> str:
    started = time.monotonic()
    async with _room_client(room) as (client, project_name):
        dashboard_fetch_error: str | None = None
        fetch_timeout = _int_setting(
            "DASHBOARD_FETCH_TIMEOUT_SECONDS",
            DEFAULT_DASHBOARD_FETCH_TIMEOUT_SECONDS,
        )
        pipeline_timeout = _int_setting(
            "DASHBOARD_PIPELINE_FETCH_TIMEOUT_SECONDS",
            DEFAULT_PIPELINE_FETCH_TIMEOUT_SECONDS,
        )
        rollup_table = _dashboard_rollup_table()
        dashboard_table_label = f"{rollup_table} + {table}"
        try:
            rows, detail_rows = await wait_for(
                fetch_dashboard_data(
                    client,
                    rollup_table=rollup_table,
                    detail_table=table,
                    date_range=date_range,
                    detail_limit=detail_limit,
                ),
                timeout=fetch_timeout,
            )
        except Exception as exc:
            rows = []
            detail_rows = []
            dashboard_fetch_error = (
                f"Could not read dashboard tables {dashboard_table_label}: "
                f"{type(exc).__name__}: {exc}"
            )
        pipeline_health = None
        pipeline_mode = _pipeline_health_mode()
        if pipeline_mode != "off":
            try:
                if pipeline_mode == "deep":
                    pipeline_health = await wait_for(
                        fetch_pipeline_health(
                            client,
                            account_client=None,
                            project_id=None,
                            room_name=room or os.environ.get("MESHAGENT_ROOM"),
                            source_table=os.environ.get(
                                "DASHBOARD_SOURCE_TABLE",
                                RAW_FEED_TABLE,
                            ),
                            target_table=table,
                            runs_table=os.environ.get(
                                "DASHBOARD_PIPELINE_RUNS_TABLE",
                                DEFAULT_PIPELINE_RUNS_TABLE,
                            ),
                            file_status_table=os.environ.get(
                                "DASHBOARD_FILE_STATUS_TABLE",
                                DEFAULT_FILE_STATUS_TABLE,
                            ),
                        ),
                        timeout=pipeline_timeout,
                    )
                else:
                    pipeline_health = await wait_for(
                        fetch_pipeline_summary(
                            client,
                            target_table=table,
                            runs_table=os.environ.get(
                                "DASHBOARD_PIPELINE_RUNS_TABLE",
                                DEFAULT_PIPELINE_RUNS_TABLE,
                            ),
                            file_status_table=os.environ.get(
                                "DASHBOARD_FILE_STATUS_TABLE",
                                DEFAULT_FILE_STATUS_TABLE,
                            ),
                        ),
                        timeout=pipeline_timeout,
                    )
            except Exception as exc:
                pipeline_health = {
                    "diagnostics_level": pipeline_mode,
                    "freshness": {},
                    "errors": [
                        f"Could not read pipeline health: {type(exc).__name__}: {exc}"
                    ],
                    "insights_available": bool(rows),
                }
        if dashboard_fetch_error:
            pipeline_health = pipeline_health or {
                "freshness": {},
                "errors": [],
                "insights_available": False,
            }
            pipeline_health["errors"].insert(0, dashboard_fetch_error)
        rendered = await to_thread(
            build_html,
            rows,
            project_name=project_name,
            dashboard_version_label="Dashboard",
            date_range=date_range,
            detail_rows=detail_rows,
            detail_limit=detail_limit,
            pipeline_health=pipeline_health,
            server_side_ranges=True,
        )
    print(
        "dashboard refresh completed "
        f"table={table} rollup_table={rollup_table} range={date_range.cache_key} "
        f"detail_limit={detail_limit} "
        f"seconds={time.monotonic() - started:.2f}",
        flush=True,
    )
    return rendered


async def _refresh_cache(
    *,
    cache_key: CacheKey,
    room: str | None,
    table: str,
    date_range: DashboardDateRange,
    detail_limit: int,
) -> None:
    async with _refresh_lock:
        try:
            print(
                "dashboard refresh started "
                f"table={table} range={date_range.cache_key} "
                f"detail_limit={detail_limit}",
                flush=True,
            )
            html = await _render_current_dashboard(
                room=room,
                table=table,
                date_range=date_range,
                detail_limit=detail_limit,
            )
            _cache_set(cache_key, (time.time(), html))
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            _cache_set(cache_key, (time.time(), _refresh_error_html(message)))
            print(f"dashboard refresh failed {message}", flush=True)
            traceback.print_exc()


def _ensure_refresh_task(
    *,
    cache_key: CacheKey,
    room: str | None,
    table: str,
    date_range: DashboardDateRange,
    detail_limit: int,
) -> None:
    task = _refresh_tasks.get(cache_key)
    if task is not None and not task.done():
        return
    _refresh_tasks[cache_key] = create_task(
        _refresh_cache(
            cache_key=cache_key,
            room=room,
            table=table,
            date_range=date_range,
            detail_limit=detail_limit,
        )
    )


async def index(request: web.Request) -> web.Response:
    table = _dashboard_table(request)
    date_range = _dashboard_date_range(request)
    detail_limit = _bounded_request_int(
        request,
        "detail_limit",
        _int_setting("DASHBOARD_DETAIL_LIMIT", DEFAULT_DETAIL_LIMIT),
        minimum=1,
        maximum=_int_setting("DASHBOARD_MAX_DETAIL_LIMIT", DEFAULT_MAX_DETAIL_LIMIT),
    )
    ttl_seconds = _int_setting("DASHBOARD_CACHE_TTL_SECONDS", DEFAULT_CACHE_TTL_SECONDS)

    room = request.query.get("room")
    cache_key = (room or "", table, date_range.cache_key, detail_limit)
    cached = _cache_get(cache_key)
    stale = cached is None or time.time() - cached[0] > ttl_seconds
    if cached is None:
        _ensure_refresh_task(
            cache_key=cache_key,
            room=room,
            table=table,
            date_range=date_range,
            detail_limit=detail_limit,
        )
        html = _fallback_html()
        headers = {
            "Cache-Control": "no-store",
            "Retry-After": "5",
            "X-Dashboard-Cache": "warming-fallback" if html else "warming",
        }
        return web.Response(
            text=html or _warming_html(),
            content_type="text/html",
            headers=headers,
        )
    elif stale:
        _ensure_refresh_task(
            cache_key=cache_key,
            room=room,
            table=table,
            date_range=date_range,
            detail_limit=detail_limit,
        )

    html = cached[1] if cached else _fallback_html()
    if html is None:
        raise web.HTTPServiceUnavailable(text="Dashboard is warming up\n")

    return web.Response(
        text=html,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "X-Dashboard-Cache": "stale" if stale else "hit",
        },
    )


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", index)
    return app


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    web.run_app(create_app(), host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
