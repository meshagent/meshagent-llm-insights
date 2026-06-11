from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import pytest
from aiohttp import web

from dashboards._lib.render import interactive_page
from dashboards import live_server
from dashboards._data import (
    DashboardDateRange,
    resolve_dashboard_date_range,
)
from dashboards.build_dashboard import (
    build_html,
    fetch_rollup_rows,
)
from dashboards.live_server import (
    _cache_set,
    _dashboard_date_range,
    _dashboard_rollup_table,
    _dashboard_table,
    _local_room_name,
    _pipeline_health_mode,
)


class FakeTable:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self._rows = rows or []

    def to_pylist(self) -> list[dict]:
        return self._rows


class FakeDatasets:
    def __init__(self, rows: list[list[dict]] | None = None) -> None:
        self.queries: list[str] = []
        self._rows = list(rows or [])

    async def sql(self, *, query: str, tables: list[str]) -> FakeTable:
        self.queries.append(query)
        if self._rows:
            return FakeTable(self._rows.pop(0))
        return FakeTable()


class FakeClient:
    def __init__(self, rows: list[list[dict]] | None = None) -> None:
        self.datasets = FakeDatasets(rows)


@dataclass
class FakeRequest:
    query: dict[str, str]


def test_rollup_reads_latest_snapshot_from_daily_table() -> None:
    client = FakeClient(
        rows=[
            [{"build_id": "build-2", "built_at": "2026-06-01T00:00:00"}],
            [
                {
                    "build_id": "build-2",
                    "request_at": "2026-05-01T00:00:00",
                    "period": "2026-05-01T00:00:00",
                    "day": "2026-05-01",
                    "provider": "openai",
                    "model": "gpt-5.5-2026-04-23",
                    "billing_model": "gpt-5.5-2026-04-23",
                    "requests": 3,
                    "complete_requests": 3,
                    "usage_present_requests": 3,
                    "kpi_total_cost_usd": 1.25,
                    "kpi_total_input_tokens": 1000,
                    "kpi_total_output_tokens": 200,
                }
            ],
            [
                {
                    "request_at": "2026-05-02T00:00:00",
                    "period": "2026-05-02T00:00:00",
                    "day": "2026-05-02",
                    "provider": "openai",
                    "model": "gpt-5.5-2026-04-23",
                    "billing_model": "gpt-5.5-2026-04-23",
                    "requests": 1,
                    "complete_requests": 1,
                    "usage_present_requests": 1,
                    "kpi_total_cost_usd": 0.25,
                    "kpi_total_input_tokens": 100,
                    "kpi_total_output_tokens": 50,
                }
            ],
            [
                {
                    "request_at": "2026-06-01T00:00:00",
                    "period": "2026-06-01T00:00:00",
                    "day": "2026-06-01",
                    "provider": "openai",
                    "model": "gpt-5.5-2026-04-23",
                    "billing_model": "gpt-5.5-2026-04-23",
                    "requests": 2,
                    "complete_requests": 2,
                    "usage_present_requests": 2,
                    "kpi_total_cost_usd": 0.5,
                    "kpi_total_input_tokens": 200,
                    "kpi_total_output_tokens": 75,
                }
            ],
        ]
    )

    rows = asyncio.run(
        fetch_rollup_rows(
            client,
            rollup_table="llm_dashboard_rollups_daily",
            source_table="llm_request_insights",
            date_range=resolve_dashboard_date_range(range_value="30d"),
        )
    )

    latest_query, rows_query, partial_query, current_day_query = client.datasets.queries
    assert "from llm_dashboard_rollups_daily" in latest_query
    assert "group by build_id" in latest_query
    assert "where build_id = 'build-2'" in rows_query
    assert (
        "date_trunc('day', now() - interval '30 days') + interval '1 day'" in rows_query
    )
    assert "request_at < date_trunc('day', now())" in rows_query
    assert "from llm_request_insights" in partial_query
    assert "request_at >= now() - interval '30 days'" in partial_query
    assert (
        "request_at < date_trunc('day', now() - interval '30 days') + interval '1 day'"
        in partial_query
    )
    assert "from llm_request_insights" in current_day_query
    assert "request_at >= now() - interval '30 days'" in current_day_query
    assert "request_at >= date_trunc('day', now())" in current_day_query
    assert rows[0]["coverage_state"] == "complete"
    assert rows[0]["kpi_total_tokens"] == 1200
    assert rows[1]["coverage_state"] == "complete"
    assert rows[1]["kpi_total_tokens"] == 150
    assert rows[2]["coverage_state"] == "complete"
    assert rows[2]["kpi_total_tokens"] == 275


def test_rollup_without_rollup_build_falls_back_to_source_table() -> None:
    client = FakeClient(
        rows=[
            [],
            [
                {
                    "request_at": "2026-06-01T00:00:00",
                    "period": "2026-06-01T00:00:00",
                    "day": "2026-06-01",
                    "provider": "openai",
                    "model": "gpt-5.5-2026-04-23",
                    "billing_model": "gpt-5.5-2026-04-23",
                    "requests": 2,
                    "complete_requests": 2,
                    "usage_present_requests": 2,
                    "kpi_total_cost_usd": 0.5,
                    "kpi_total_input_tokens": 200,
                    "kpi_total_output_tokens": 75,
                }
            ],
        ]
    )

    rows = asyncio.run(
        fetch_rollup_rows(
            client,
            rollup_table="llm_dashboard_rollups_daily",
            source_table="llm_request_insights",
            date_range=resolve_dashboard_date_range(range_value="30d"),
        )
    )

    latest_query, fallback_query = client.datasets.queries
    assert "from llm_dashboard_rollups_daily" in latest_query
    assert "from llm_request_insights" in fallback_query
    assert "request_at >= now() - interval '30 days'" in fallback_query
    assert "from llm_dashboard_rollups_daily" not in fallback_query
    assert rows[0]["coverage_state"] == "complete"
    assert rows[0]["kpi_total_tokens"] == 275


def test_rollup_custom_range_does_not_scan_source_edge_day() -> None:
    client = FakeClient(
        rows=[
            [{"build_id": "build-2", "built_at": "2026-06-01T00:00:00"}],
            [],
        ]
    )

    asyncio.run(
        fetch_rollup_rows(
            client,
            rollup_table="llm_dashboard_rollups_daily",
            source_table="llm_request_insights",
            date_range=resolve_dashboard_date_range(
                range_value="custom",
                start="2026-05-01",
                end="2026-05-31",
            ),
        )
    )

    assert len(client.datasets.queries) == 2
    assert (
        "request_at >= cast('2026-05-01T00:00:00+00:00' as timestamp)"
        in client.datasets.queries[1]
    )
    assert "from llm_request_insights" not in client.datasets.queries[1]


def test_rollup_all_time_uses_rollups_plus_current_day_source_rows() -> None:
    client = FakeClient(
        rows=[
            [{"build_id": "build-2", "built_at": "2026-06-01T00:00:00"}],
            [],
            [],
        ]
    )

    asyncio.run(
        fetch_rollup_rows(
            client,
            rollup_table="llm_dashboard_rollups_daily",
            source_table="llm_request_insights",
            date_range=resolve_dashboard_date_range(range_value="all"),
        )
    )

    latest_query, rows_query, current_day_query = client.datasets.queries
    assert "from llm_dashboard_rollups_daily" in latest_query
    assert "where build_id = 'build-2'" in rows_query
    assert "request_at < date_trunc('day', now())" in rows_query
    assert "from llm_request_insights" in current_day_query
    assert "request_at >= date_trunc('day', now())" in current_day_query


def test_custom_range_uses_inclusive_utc_days_and_daily_grain() -> None:
    date_range = resolve_dashboard_date_range(
        range_value="custom",
        start="2026-05-01",
        end="2026-05-15",
    )

    assert date_range.cache_key == "custom:2026-05-01:2026-05-15"
    assert date_range.chart_grain == "day"
    assert "2026-05-01T00:00:00+00:00" in date_range.sql_predicate()
    assert "2026-05-16T00:00:00+00:00" in date_range.sql_predicate()


def test_long_custom_range_switches_to_monthly_grain() -> None:
    date_range = resolve_dashboard_date_range(
        range_value="custom",
        start="2026-01-01",
        end="2026-05-15",
    )

    assert date_range.chart_grain == "month"
    assert date_range.chart_title == "Monthly feed spend"


@pytest.mark.parametrize("range_value", ["7d", "30d", "90d"])
def test_preset_ranges_through_90_days_use_daily_grain(range_value: str) -> None:
    date_range = resolve_dashboard_date_range(range_value=range_value)

    assert date_range.chart_grain == "day"


def test_live_request_range_params_override_days() -> None:
    request = FakeRequest(
        query={
            "range": "custom",
            "start": "2026-05-01",
            "end": "2026-05-15",
            "days": "7",
        }
    )

    date_range = _dashboard_date_range(request)  # type: ignore[arg-type]

    assert date_range == DashboardDateRange(
        mode="custom",
        start_day=resolve_dashboard_date_range(
            range_value="custom",
            start="2026-05-01",
            end="2026-05-15",
        ).start_day,
        end_day=resolve_dashboard_date_range(
            range_value="custom",
            start="2026-05-01",
            end="2026-05-15",
        ).end_day,
    )


def test_live_server_requires_explicit_local_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_ROOM", raising=False)

    with pytest.raises(RuntimeError, match="Set DASHBOARD_ROOM"):
        _local_room_name(None)


def test_live_server_uses_local_room_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_ROOM", "llm-logger")

    assert _local_room_name(None) == "llm-logger"


def test_live_table_query_is_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_ALLOW_TABLE_QUERY", raising=False)

    with pytest.raises(web.HTTPBadRequest) as exc_info:
        _dashboard_table(FakeRequest(query={"table": "other_table"}))  # type: ignore[arg-type]

    assert (
        exc_info.value.text == "table query parameter is disabled for this dashboard\n"
    )


def test_live_table_query_can_be_explicitly_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DASHBOARD_ALLOW_TABLE_QUERY", "true")

    assert (
        _dashboard_table(FakeRequest(query={"table": "llm_request_insights"}))  # type: ignore[arg-type]
        == "llm_request_insights"
    )


def test_live_dashboard_rollup_table_defaults_and_validates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_ROLLUP_TABLE", raising=False)

    assert _dashboard_rollup_table() == "llm_dashboard_rollups_daily"

    monkeypatch.setenv("DASHBOARD_ROLLUP_TABLE", "custom_rollups")
    assert _dashboard_rollup_table() == "custom_rollups"

    monkeypatch.setenv("DASHBOARD_ROLLUP_TABLE", "bad-name")
    with pytest.raises(ValueError):
        _dashboard_rollup_table()


def test_live_table_query_rejects_invalid_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DASHBOARD_ALLOW_TABLE_QUERY", "true")

    with pytest.raises(web.HTTPBadRequest) as exc_info:
        _dashboard_table(FakeRequest(query={"table": "llm_request_insights;drop"}))  # type: ignore[arg-type]

    assert "invalid dataset table name" in (exc_info.value.text or "")


def test_live_index_rejects_unbounded_detail_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_server._cached_pages.clear()
    monkeypatch.setenv("DASHBOARD_MAX_DETAIL_LIMIT", "1000")

    with pytest.raises(web.HTTPBadRequest) as exc_info:
        asyncio.run(
            live_server.index(FakeRequest(query={"detail_limit": "50000"}))  # type: ignore[arg-type]
        )

    assert exc_info.value.text == "detail_limit must be between 1 and 1000\n"


def test_live_cache_evicts_old_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    live_server._cached_pages.clear()
    monkeypatch.setenv("DASHBOARD_CACHE_MAX_ENTRIES", "2")

    _cache_set(("", "llm_request_insights", "7d", 10), (1.0, "first"))
    _cache_set(("", "llm_request_insights", "30d", 10), (2.0, "second"))
    _cache_set(("", "llm_request_insights", "90d", 10), (3.0, "third"))

    assert list(live_server._cached_pages.values()) == [(2.0, "second"), (3.0, "third")]


def test_live_index_returns_warming_page_on_cold_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_server._cached_pages.clear()
    live_server._refresh_tasks.clear()
    calls: list[dict] = []

    def fake_ensure_refresh_task(**kwargs: object) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(live_server, "_ensure_refresh_task", fake_ensure_refresh_task)
    monkeypatch.setattr(live_server, "_fallback_html", lambda: None)

    response = asyncio.run(live_server.index(FakeRequest(query={})))  # type: ignore[arg-type]

    assert response.status == 200
    assert response.content_type == "text/html"
    assert response.headers["X-Dashboard-Cache"] == "warming"
    assert response.headers["Retry-After"] == "5"
    assert response.text is not None
    assert "Dashboard is warming up" in response.text
    assert calls


def test_live_refresh_cache_caches_visible_error_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_server._cached_pages.clear()
    cache_key = ("", "llm_request_insights", "30d", 500)

    async def fake_render(**_: object) -> str:
        raise RuntimeError("query timed out")

    monkeypatch.setattr(live_server, "_render_current_dashboard", fake_render)

    asyncio.run(
        live_server._refresh_cache(
            cache_key=cache_key,
            room=None,
            table="llm_request_insights",
            date_range=resolve_dashboard_date_range(range_value="30d"),
            detail_limit=500,
        )
    )

    cached = live_server._cached_pages[cache_key]
    assert "Dashboard refresh failed" in cached[1]
    assert "RuntimeError: query timed out" in cached[1]


def test_live_server_offloads_dashboard_html_build_from_event_loop() -> None:
    source = Path(live_server.__file__).read_text(encoding="utf-8")

    assert "fetch_dashboard_data(" in source
    assert "rows, detail_rows = await wait_for(" in source
    assert 'dashboard_version_label="Dashboard"' in source
    assert 'if pipeline_mode == "deep":' in source
    assert "fetch_pipeline_health(" in source
    assert "fetch_pipeline_summary(" in source
    assert "rendered = await to_thread(" in source
    assert "build_html," in source


def test_live_server_uses_summary_pipeline_health_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_PIPELINE_HEALTH_MODE", raising=False)
    monkeypatch.delenv("DASHBOARD_FETCH_PIPELINE_HEALTH", raising=False)

    assert _pipeline_health_mode() == "summary"


def test_live_server_can_enable_deep_pipeline_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DASHBOARD_PIPELINE_HEALTH_MODE", "deep")

    assert _pipeline_health_mode() == "deep"


def test_live_server_keeps_legacy_pipeline_health_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_PIPELINE_HEALTH_MODE", raising=False)
    monkeypatch.setenv("DASHBOARD_FETCH_PIPELINE_HEALTH", "true")

    assert _pipeline_health_mode() == "deep"


def test_live_server_can_disable_pipeline_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DASHBOARD_PIPELINE_HEALTH_MODE", "off")

    assert _pipeline_health_mode() == "off"


def test_server_side_range_controls_emit_reloadable_all_time() -> None:
    html = interactive_page(
        title="LLM Proxy Insights - Project",
        subtitle="all time",
        data_rows=[],
        detail_rows=[],
        sections=[],
        filter_dimensions=[],
        generated_at_iso="2026-05-27 00:00 UTC",
        date_range=DashboardDateRange(mode="all").as_render_state(),
        server_side_ranges=True,
    )

    assert 'data-server-range="all"' in html
    assert 'data-range="90d"' in html
    assert "all time" in html
    assert "const SERVER_SIDE_RANGES = true;" in html


def test_generated_dashboard_uses_client_side_range_controls() -> None:
    html = build_html(
        [],
        project_name="Project",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=10,
        pipeline_health={},
        server_side_ranges=False,
    )

    assert "LLM Proxy Insights Dashboard - Project" in html
    assert "const SERVER_SIDE_RANGES = false;" in html
    assert 'data-range="today"' in html
    assert 'data-range="7d"' in html
    assert 'data-range="30d"' in html
    assert 'data-range="90d"' in html
    assert "data-server-range=" not in html


def test_client_side_ranges_include_90_days_and_month_year_labels() -> None:
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")

    assert "const initialRange = INITIAL_DATE_RANGE.range || 'all';" in source
    assert "STATE.dateRange = initialRange;" in source
    assert "r === '90d'" in source
    assert "formatMonthYear" in source
    assert "month: 'short', year: 'numeric'" in source
    assert "function setRangeFromTimeLabel" in source
    assert "if (spec.timeAxis) setRangeFromTimeLabel(label, spec)" in source


def test_invalid_custom_range_requires_both_bounds() -> None:
    with pytest.raises(ValueError, match="start and end are required together"):
        resolve_dashboard_date_range(start="2026-05-01")
