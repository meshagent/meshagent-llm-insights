from __future__ import annotations

from datetime import datetime

from request_insights.dashboard_rollups import (
    create_dashboard_rollup_table_columns_sql,
    dashboard_rollup_record,
    dashboard_rollup_select_sql,
)


def test_dashboard_rollup_table_schema_includes_snapshot_and_metrics() -> None:
    columns = create_dashboard_rollup_table_columns_sql()

    assert "rollup_key text" in columns
    assert "build_id text" in columns
    assert "built_at timestamp" in columns
    assert "source_table text" in columns
    assert "day date" in columns
    assert "model text" in columns
    assert "billing_model text" in columns
    assert "kpi_total_cost_usd float" in columns
    assert "kpi_total_input_tokens int" in columns
    assert "error_requests int" in columns


def test_dashboard_rollup_sql_uses_daily_groups_not_request_detail() -> None:
    query = dashboard_rollup_select_sql(
        "llm_request_insights",
        where_clause="request_at >= now() - interval '30 days'",
    )

    assert "date_trunc('day', request_at)" in query
    assert "from llm_request_insights" in query
    assert "group by" in query
    assert "request_id" not in query
    assert "request_at >= now() - interval '30 days'" in query


def test_dashboard_rollup_record_keys_include_build_id() -> None:
    row = {
        "day": "2026-05-01",
        "provider": "openai",
        "model": "gpt-5.5-2026-04-23",
        "billing_model": "gpt-5.5-2026-04-23",
        "client_family": "codex",
        "cost_status": "priced",
        "requests": 10,
    }
    built_at = datetime(2026, 6, 1)

    first = dashboard_rollup_record(
        row=row,
        build_id="build-a",
        built_at=built_at,
        source_table="llm_request_insights",
    )
    second = dashboard_rollup_record(
        row=row,
        build_id="build-b",
        built_at=built_at,
        source_table="llm_request_insights",
    )

    assert first["rollup_key"] != second["rollup_key"]
    assert first["build_id"] == "build-a"
    assert first["built_at"] == built_at
    assert first["source_table"] == "llm_request_insights"
    assert first["requests"] == 10
