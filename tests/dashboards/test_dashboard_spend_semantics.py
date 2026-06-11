from __future__ import annotations

from pathlib import Path

import pytest

from dashboards._lib.render import CLIENT_COLORS, PROVIDER_COLORS, STATUS_COLORS
from dashboards._data import DashboardDateRange
from dashboards.build_dashboard import (
    build_html,
    enrich_request_row,
)


def _row_weight(row: dict) -> float:
    return float(row.get("_count") or row.get("requests") or 1)


def _rollup_count(row: dict, key: str, fallback_status: str) -> float:
    if row.get(key) is not None:
        return float(row.get(key) or 0)
    return _row_weight(row) if row.get("cost_status") == fallback_status else 0


def _priced_count(row: dict) -> float:
    if row.get("kpi_priced_requests") is not None:
        return float(row.get("kpi_priced_requests") or 0)
    if row.get("priced_requests") is not None:
        return float(row.get("priced_requests") or 0)
    if row.get("cost_status") is not None:
        return (
            _row_weight(row)
            if row.get("cost_status") in {"priced", "partial_priced"}
            else 0
        )
    return _row_weight(row)


def _priced_metric(row: dict, kpi_key: str, fallback_key: str) -> float:
    if row.get(kpi_key) is not None:
        return float(row.get(kpi_key) or 0)
    if row.get("cost_status") is not None and row.get("cost_status") not in {
        "priced",
        "partial_priced",
    }:
        return 0
    return float(row.get(fallback_key) or 0)


def _displayed_kpis(rows: list[dict]) -> dict[str, float]:
    latency_count = sum(float(row.get("latency_ms_count") or 0) for row in rows)
    utility = 0.0
    for row in rows:
        if row.get("utility_requests") is not None:
            utility += float(row.get("utility_requests") or 0)
        else:
            utility += float(row.get("usage_not_applicable_requests") or 0)
            utility += _rollup_count(row, "utility_requests", "utility_endpoint")
    return {
        "spend": sum(
            _priced_metric(row, "kpi_total_cost_usd", "total_cost_usd") for row in rows
        ),
        "input_tokens": sum(
            _priced_metric(row, "kpi_total_input_tokens", "total_input_tokens")
            for row in rows
        ),
        "output_tokens": sum(
            _priced_metric(row, "kpi_total_output_tokens", "total_output_tokens")
            for row in rows
        ),
        "requests": sum(_row_weight(row) for row in rows),
        "priced_requests": sum(_priced_count(row) for row in rows),
        "usage_missing_requests": sum(
            _rollup_count(row, "usage_missing_requests", "usage_missing")
            for row in rows
        ),
        "utility_requests": utility,
        "unsupported_requests": sum(
            _rollup_count(row, "unsupported_requests", "unsupported_api_path")
            for row in rows
        ),
        "pricing_unavailable_requests": sum(
            _rollup_count(row, "pricing_unavailable_requests", "pricing_unavailable")
            for row in rows
        ),
        "error_requests": sum(
            float(row.get("error_requests") or 0)
            if row.get("error_requests") is not None
            else (_row_weight(row) if row.get("had_error") else 0)
            for row in rows
        ),
        "latency_ms_sum": sum(float(row.get("latency_ms_sum") or 0) for row in rows),
        "latency_ms_count": latency_count,
        "avg_latency_ms": (
            sum(float(row.get("latency_ms_sum") or 0) for row in rows) / latency_count
            if latency_count
            else 0
        ),
    }


def _priced_row() -> dict:
    row = {
        "request_id": "req_1234567890",
        "request_at": "2026-05-10T12:00:00+00:00",
        "day": "2026-05-10",
        "provider": "openai",
        "model": "gpt-5.5",
        "billing_model": "gpt-5.5-2026-04-23",
        "client_family": "codex",
        "participant_name": "user@example.com",
        "room_name": "llm-logger",
        "api_path": "/v1/responses",
        "service_tier": "default",
        "cost_status": "priced",
        "had_error": False,
        "error_type": None,
        "status_code": 200,
        "is_complete": True,
        "usage_present": True,
        "saw_initial_request": True,
        "saw_terminal_event": True,
        "total_cost_usd": 1.5,
        "input_cost_usd": 0.5,
        "output_cost_usd": 0.9,
        "surcharge_usd": 0.1,
        "other_cost_usd": 0,
        "total_input_tokens": 1000,
        "non_cached_input_tokens": 800,
        "cached_input_tokens": 100,
        "cache_creation_input_tokens": 100,
        "total_output_tokens": 500,
        "non_reasoning_output_tokens": 400,
        "reasoning_tokens": 100,
        "latency_ms": 1234,
        "tool_call_count": 2,
        "web_search_tool_call_count": 1,
        "web_fetch_tool_call_count": 0,
        "file_search_tool_call_count": 0,
        "file_edit_tool_call_count": 0,
        "shell_tool_call_count": 1,
        "code_execution_tool_call_count": 0,
        "computer_tool_call_count": 0,
        "mcp_tool_call_count": 0,
        "apply_patch_tool_call_count": 0,
        "image_generation_tool_call_count": 0,
        "structured_client_tool_call_count": 0,
        "freeform_client_tool_call_count": 0,
        "unknown_tool_call_count": 0,
        "available_mcp_server_count": 1,
        "available_mcp_tool_count": 5,
        "available_skill_count": 3,
        "skill_load_count": 1,
        "skill_loaded_outside_available_count": 0,
        "request_context_total_items": 10,
        "request_context_user_messages": 3,
        "request_context_assistant_messages": 4,
        "request_context_tool_call_count": 2,
        "request_context_tool_result_count": 1,
        "request_context_reasoning_count": 1,
        "instructions_length_chars": 500,
    }
    enrich_request_row(row)
    return row


def test_priced_incomplete_request_counts_toward_feed_spend() -> None:
    row = {
        "request_id": "abc123",
        "cost_status": "priced",
        "total_cost_usd": 1.25,
        "total_input_tokens": 100,
        "total_output_tokens": 20,
        "is_complete": False,
        "usage_present": True,
        "had_error": False,
        "saw_initial_request": False,
        "saw_terminal_event": False,
    }

    enrich_request_row(row)

    assert row["priced_requests"] == 1
    assert row["kpi_priced_requests"] == 1
    assert row["kpi_total_cost_usd"] == 1.25
    assert row["fully_observed_priced"] is False
    assert row["fully_observed_priced_requests"] == 0
    assert row["fully_observed_priced_cost_usd"] == 0
    assert row["coverage_state"] == "incomplete"


def test_partial_priced_request_counts_toward_known_feed_spend() -> None:
    row = {
        "request_id": "partial123",
        "cost_status": "partial_priced",
        "total_cost_usd": 0.42,
        "total_input_tokens": 100,
        "total_output_tokens": 20,
        "is_complete": True,
        "usage_present": True,
        "had_error": False,
        "saw_initial_request": True,
        "saw_terminal_event": True,
    }

    enrich_request_row(row)

    assert row["priced_requests"] == 1
    assert row["kpi_priced_requests"] == 1
    assert row["kpi_total_cost_usd"] == 0.42
    assert row["fully_observed_priced"] is False
    assert row["coverage_state"] == "complete"


def test_fully_observed_priced_request_is_quality_metric_not_feed_spend() -> None:
    row = {
        "request_id": "def456",
        "cost_status": "priced",
        "total_cost_usd": 0.75,
        "total_input_tokens": 50,
        "total_output_tokens": 10,
        "is_complete": True,
        "usage_present": True,
        "had_error": False,
        "saw_initial_request": True,
        "saw_terminal_event": True,
    }

    enrich_request_row(row)

    assert row["kpi_total_cost_usd"] == 0.75
    assert row["fully_observed_priced"] is True
    assert row["fully_observed_priced_requests"] == 1
    assert row["fully_observed_priced_cost_usd"] == 0.75
    assert row["coverage_state"] == "complete"


def test_unpriced_request_does_not_count_toward_feed_spend() -> None:
    row = {
        "request_id": "ghi789",
        "cost_status": "usage_missing",
        "total_cost_usd": None,
        "total_input_tokens": None,
        "total_output_tokens": None,
        "is_complete": True,
        "usage_present": False,
        "had_error": False,
    }

    enrich_request_row(row)

    assert row["priced_requests"] == 0
    assert row["kpi_total_cost_usd"] == 0
    assert row["fully_observed_priced"] is False
    assert row["coverage_state"] == "complete"


def test_unsupported_request_is_in_unpriced_outlier_bucket() -> None:
    row = {
        "request_id": "unsupported_path",
        "cost_status": "unsupported_api_path",
        "total_cost_usd": None,
        "total_input_tokens": None,
        "total_output_tokens": None,
        "is_complete": None,
        "usage_present": None,
        "had_error": False,
    }

    enrich_request_row(row)

    assert row["billable_usage_gap_request"] == 1
    assert row["unsupported_requests"] == 1
    assert row["kpi_total_cost_usd"] == 0


def test_missing_usage_keeps_total_tokens_unknown_in_request_detail() -> None:
    row = {
        "request_id": "missing_usage",
        "cost_status": "usage_missing",
        "total_cost_usd": None,
        "total_input_tokens": None,
        "total_output_tokens": None,
        "total_tokens": None,
        "is_complete": True,
        "usage_present": False,
        "had_error": False,
    }

    enrich_request_row(row)

    assert row["total_tokens"] is None
    assert row["kpi_total_tokens"] == 0


def test_dashboard_shared_kpis_match_baseline_for_same_request_mix() -> None:
    baseline_rows = [
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "priced",
            "had_error": False,
            "total_cost_usd": 3.0,
            "total_input_tokens": 100,
            "total_output_tokens": 40,
            "priced_requests": 1,
            "latency_ms_sum": 1200,
            "latency_ms_count": 1,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "partial_priced",
            "had_error": False,
            "total_cost_usd": 0.75,
            "total_input_tokens": 60,
            "total_output_tokens": 25,
            "priced_requests": 1,
            "latency_ms_sum": 800,
            "latency_ms_count": 1,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "usage_missing",
            "had_error": True,
            "total_cost_usd": 99.0,
            "total_input_tokens": 999,
            "total_output_tokens": 999,
            "priced_requests": 0,
            "usage_missing_requests": 1,
            "latency_ms_sum": 0,
            "latency_ms_count": 0,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "utility_endpoint",
            "had_error": False,
            "total_cost_usd": 50.0,
            "total_input_tokens": 500,
            "total_output_tokens": 500,
            "priced_requests": 0,
            "utility_requests": 1,
            "latency_ms_sum": 0,
            "latency_ms_count": 0,
        },
    ]
    dashboard_rows = [
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "priced",
            "error_requests": 0,
            "kpi_total_cost_usd": 3.0,
            "kpi_total_input_tokens": 100,
            "kpi_total_output_tokens": 40,
            "kpi_priced_requests": 1,
            "latency_ms_sum": 1200,
            "latency_ms_count": 1,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "partial_priced",
            "error_requests": 0,
            "kpi_total_cost_usd": 0.75,
            "kpi_total_input_tokens": 60,
            "kpi_total_output_tokens": 25,
            "kpi_priced_requests": 1,
            "latency_ms_sum": 800,
            "latency_ms_count": 1,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "usage_missing",
            "error_requests": 1,
            "kpi_total_cost_usd": 0,
            "kpi_total_input_tokens": 0,
            "kpi_total_output_tokens": 0,
            "kpi_priced_requests": 0,
            "usage_missing_requests": 1,
            "latency_ms_sum": 0,
            "latency_ms_count": 0,
        },
        {
            "_count": 1,
            "requests": 1,
            "cost_status": "utility_endpoint",
            "error_requests": 0,
            "kpi_total_cost_usd": 0,
            "kpi_total_input_tokens": 0,
            "kpi_total_output_tokens": 0,
            "kpi_priced_requests": 0,
            "usage_not_applicable_requests": 0,
            "utility_requests": 1,
            "latency_ms_sum": 0,
            "latency_ms_count": 0,
        },
    ]

    assert _displayed_kpis(dashboard_rows) == pytest.approx(
        _displayed_kpis(baseline_rows)
    )


def test_renderer_does_not_use_fully_observed_rows_as_feed_spend_fallback() -> None:
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")

    assert "hasCleanFields" not in source
    assert "clean_total_cost_usd" not in source
    assert "clean_billable_total_cost_usd" not in source
    assert "spendValue" in source


def test_status_colors_do_not_collide_with_provider_or_client_colors() -> None:
    provider_client_colors = set(PROVIDER_COLORS.values()) | set(CLIENT_COLORS.values())

    assert STATUS_COLORS["priced"] not in provider_client_colors
    assert STATUS_COLORS["no_billable_usage"] not in provider_client_colors
    assert STATUS_COLORS["priced"] != STATUS_COLORS["no_billable_usage"]


def test_dashboard_global_filters_keep_primary_business_dimensions() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    for dim in [
        "provider",
        "billing_model",
        "client_family",
        "participant_name",
        "room_name",
        "api_path",
        "service_tier",
        "cost_status",
    ]:
        assert f'data-dim="{dim}"' in html

    for dim in [
        "model",
        "coverage_state",
        "is_complete",
        "usage_present",
        "had_error",
    ]:
        assert f'data-dim="{dim}"' not in html


def test_dashboard_models_render_cost_and_token_series() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "cost_split_by_model" in html
    assert "token_mix_by_model" in html
    assert "Cost split by request model" in html
    assert "Token mix by request model" in html
    assert "Top Models" in html
    assert "Top Billing Models" not in html
    assert "const m = r.model || r.billing_model || 'unknown';" in html
    assert "const m = r.billing_model || r.model || 'unknown';" not in html
    assert '"groupBy": "model"' in html
    assert '"axisLabelMode": "model"' in html
    assert '"valueKeys": [{"key": "kpi_input_cost_usd"' in html
    assert '"valueKeys": [{"key": "kpi_non_cached_input_tokens"' in html
    cost_spec = html[html.index('"id": "cost_split_by_model"') :]
    cost_spec = cost_spec[: cost_spec.index("</script>")]
    assert '"indexAxis": "x"' in cost_spec
    token_spec = html[html.index('"id": "token_mix_by_model"') :]
    token_spec = token_spec[: token_spec.index("</script>")]
    assert '"indexAxis": "x"' in token_spec
    assert "$/1M tok" in html
    assert "request model" in html
    assert "billing model" in html
    assert "model_status_breakdown" in html
    assert "Model pricing and usage status" in html
    assert '"valueLabel": "Tool calls"' not in html
    assert '"valueLabel": "Tokens"' in html


def test_dashboard_uses_all_time_label_and_server_range_state() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
        server_side_ranges=True,
    )

    assert "LLM Proxy Insights Dashboard - Powerboards" in html
    assert "all time" in html
    assert 'data-server-range="all"' in html
    assert "const SERVER_SIDE_RANGES = true;" in html


def test_dashboard_overview_uses_stable_business_titles_for_time_charts() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "Cost by client over time" in html
    assert "bucketed by month" in html
    assert "Monthly feed spend" not in html
    assert "Daily feed spend" not in html
    assert "Hourly feed spend" not in html


def test_dashboard_overview_shows_request_cost_status_mix() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "daily_cost_status_mix" in html
    assert "Request cost-status over time" in html
    assert '"colorBy": "cost_status"' in html
    assert "daily_coverage_mix" not in html
    assert "Request coverage over time" not in html


def test_dashboard_overview_shows_room_and_direct_cost() -> None:
    direct = _priced_row()
    direct["request_id"] = "direct_1234567890"
    direct["room_name"] = ""
    enrich_request_row(direct)
    html = build_html(
        [_priced_row(), direct],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "overview_cost_by_room" in html
    assert "Cost by room" in html
    assert "overview_no_room_direct_cost" in html
    assert "No room / direct proxy cost" in html
    assert "(no room / direct)" in html
    assert '"preFilterKey": "no_room_direct_request"' in html


def test_dashboard_coverage_surfaces_unpriced_request_outliers() -> None:
    html = build_html(
        [
            {
                "request_id": "req_usage_missing_high_event_count_001",
                "provider": "openai",
                "billing_model": "gpt-5.5-2026-04-23",
                "client_family": "codex",
                "cost_status": "usage_missing",
                "event_count": 9141,
                "stream_event_count": 9140,
                "saw_terminal_event": False,
                "is_complete": False,
                "usage_present": False,
                "had_error": False,
                "status_code": 200,
            }
        ],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "billable_usage_gap_requests" in html
    assert "Unpriced request outliers" in html
    assert "latest 25 request-detail rows without priced billable usage" in html
    assert '"preFilterKey": "billable_usage_gap_request"' in html
    assert "raw events" in html


def test_dashboard_kpi_hint_surfaces_no_billable_usage_bucket() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "No billable usage" in html
    assert "noBillableUsage" in html


def test_stacked_count_charts_count_rows_when_no_rollup_count_exists() -> None:
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")

    assert "const v = spec.valueKey === '_count'" in source
    assert "Number(r._count ?? r.requests ?? 1)" in source


def test_multi_series_charts_do_not_multiply_aggregated_values_by_row_weight() -> None:
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")
    value_key_block = source[source.index("if (spec.valueKeys") :]

    assert "v * weight" not in value_key_block
    assert "countBySeries[series.key][x]" in value_key_block


def test_dashboard_capabilities_do_not_present_summed_inventory_as_unique_counts() -> (
    None
):
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "MCP request coverage" in html
    assert "Skill request coverage" in html
    assert "Average MCP per request" in html
    assert "Average skills per request" in html
    for chart_id in [
        "mcp_inventory_usage",
        "mcp_average_per_request",
        "skill_inventory_usage",
        "skill_average_per_request",
    ]:
        chart_spec = html[html.index(f'"id": "{chart_id}"') :]
        chart_spec = chart_spec[: chart_spec.index("</script>")]
        assert '"indexAxis": "y"' in chart_spec
    assert "available MCP tools versus MCP tool calls" not in html
    assert "averages are per request with zero-use requests included" in html
    assert "avg MCP tools/req" in html
    assert "avg MCP calls/req" in html
    assert "avg skills/req" in html
    assert "avg skill loads/req" in html
    assert '"op": "avg"' in html
    assert '"agg": "computed"' in html
    assert '"numerator": "total_available_mcp_tool_count"' in html
    assert '"denominator": "requests"' in html
    assert "mcp_inventory_requests" in html
    assert "skill_inventory_requests" in html


def test_dashboard_capabilities_roll_up_tools_by_client_with_model_drilldown() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "tools_by_client" in html
    assert "Tools used by client" in html
    assert "tools_by_client_provider" not in html
    assert "Tools used by client and provider" not in html
    assert '"groupBy": ["client_family"]' in html
    assert "tools_by_client_model" in html
    assert "Tools by client and model" in html
    assert '"groupBy": ["client_family", "model"]' in html


def test_dashboard_removes_redundant_users_within_clients_table() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "Users within clients" not in html
    assert "client_user_breakdown" not in html


def test_dashboard_error_type_chart_shows_model_source() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "Errors by type and model" in html
    assert '"colorBy": "model"' in html
    error_type_spec = html[html.index('"id": "error_type_chart"') :]
    error_type_spec = error_type_spec[: error_type_spec.index("</script>")]
    assert '"indexAxis": "x"' in error_type_spec
    assert "daily_error_count" in html
    assert "daily error requests stacked by error type" in html
    daily_error_spec = html[html.index('"id": "daily_error_count"') :]
    daily_error_spec = daily_error_spec[: daily_error_spec.index("</script>")]
    assert '"colorBy": "error_type"' in daily_error_spec
    assert "error_type_source" in html
    assert "Top error messages by type and model" in html
    assert "groups the actual error messages" in html
    assert (
        '"groupBy": ["error_type", "status_code", "error_message", "client_family", "model"]'
        in html
    )
    assert "Error counts and rates by model and client" in html


def test_dashboard_coverage_uses_completeness_not_cost_status() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert "Completeness over time" in html
    assert "Completeness and cost-status summary" in html
    assert "coverage is complete, incomplete, or unknown" in html
    assert (
        "complete means the request has the expected initial and terminal feed records"
        in html
    )
    assert "partial_priced contribute known spend" in html
    assert '"complete": "#84cc16"' in html
    assert '"label": "completeness"' in html


def test_dashboard_requests_restore_summary_graphs_above_detail() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[_priced_row()],
        detail_limit=25,
    )

    assert "requests_by_day" in html
    assert "Requests by day" in html
    assert "request_completion_status" in html
    assert "Request completion and cost status" in html
    assert "provider_client_request_split" in html
    assert "Provider and client request split" in html
    assert "detail" in html


def test_dashboard_pipeline_panel_is_emitted_once() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
    )

    assert html.count('data-tab="pipeline"') == 1
    assert html.count('id="tab-pipeline"') == 1


def test_dynamic_table_computed_rates_use_underlying_row_fields() -> None:
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")

    assert "b['_num_' + col.key] = 0" in source
    assert "b['_den_' + col.key] = 0" in source
    assert "const n = Number(row[col.numerator] || 0)" in source
    assert "if (!d && col.denominator === 'requests') d = weight" in source


def test_dashboard_request_detail_labels_distinguish_available_from_called() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[_priced_row()],
        detail_limit=25,
    )

    assert "tool calls" in html
    assert "MCP calls" in html
    assert "MCP servers avail" in html
    assert "MCP tools avail" in html
    assert "skills avail" in html
    assert "skill loads" in html
    assert "completeness" in html
    assert "error message" in html


def test_dashboard_request_detail_sorts_latest_first_and_copies_request_ids() -> None:
    html = build_html(
        [_priced_row()],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[_priced_row()],
        detail_limit=25,
    )
    render_py = Path(__file__).parents[2] / "dashboards" / "_lib" / "render.py"
    source = render_py.read_text(encoding="utf-8")

    assert '"sortBy": "request_at"' in html
    assert "copyable-request" in source
    assert "navigator.clipboard.writeText" in source
    assert "spec.sortBy || 'total_cost_usd'" in source
