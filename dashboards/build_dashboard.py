"""Build the LLM proxy insights dashboard.

Run from the repository root as a module:
    python -m dashboards.build_dashboard --room llm-logger --range 30d
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dashboards._lib.render import (
    CLIENT_COLORS,
    STATUS_COLORS,
    detail_table_html,
    dynamic_chart_html,
    dynamic_table_html,
    interactive_page,
    kpi_row_html,
)
from dashboards._data import (
    DEFAULT_DASHBOARD_DAYS,
    DEFAULT_TABLE,
    DashboardDateRange,
    connect_room,
    fetch_project_display_name,
    resolve_dashboard_date_range,
    run_sql,
)
from dashboards._lib.sql import sql_literal, validate_table_name
from llm_insights.pipeline_health import (
    DEFAULT_FILE_STATUS_TABLE,
    DEFAULT_PIPELINE_RUNS_TABLE,
)
from request_insights.dashboard_rollups import (
    DEFAULT_DASHBOARD_ROLLUP_TABLE,
    dashboard_rollup_select_sql,
)


_HERE = Path(__file__).resolve().parent
GENERATED = _HERE / "generated"
RAW_FEED_TABLE = "llm_feed_events"
PIPELINE_TASK_NAMES = {"llm-feed-events-ingest", "llm-request-insights-build"}
EXPECTED_INSIGHT_LAG = timedelta(hours=8)
STALE_FILE_STATUS_AFTER = timedelta(minutes=30)
TERMINAL_FILE_STATUSES = {"complete"}


async def fetch_detail_rows(
    client: Any, *, table: str, date_range: DashboardDateRange, limit: int
) -> list[dict[str, Any]]:
    validate_table_name(table)
    where_clause = date_range.sql_predicate()
    rows = await run_sql(
        client,
        f"""
        select
            cast(request_id as text) as request_id,
            cast(request_at as text) as request_at,
            cast(day as text) as day,
            provider,
            model,
            billing_model,
            client_family,
            participant_name,
            room_name,
            api_path,
            service_tier,
            cost_status,
            had_error,
            error_type,
            error_message,
            status_code,
            is_complete,
            usage_present,
            saw_initial_request,
            saw_terminal_event,
            total_cost_usd,
            input_cost_usd,
            output_cost_usd,
            surcharge_usd,
            other_cost_usd,
            total_input_tokens,
            non_cached_input_tokens,
            cached_input_tokens,
            cache_creation_input_tokens,
            total_output_tokens,
            non_reasoning_output_tokens,
            reasoning_tokens,
            total_tokens,
            latency_ms,
            event_count,
            stream_event_count,
            request_row_count,
            response_row_count,
            tool_call_count,
            web_search_tool_call_count,
            web_fetch_tool_call_count,
            file_search_tool_call_count,
            file_edit_tool_call_count,
            shell_tool_call_count,
            code_execution_tool_call_count,
            computer_tool_call_count,
            mcp_tool_call_count,
            apply_patch_tool_call_count,
            image_generation_tool_call_count,
            structured_client_tool_call_count,
            freeform_client_tool_call_count,
            unknown_tool_call_count,
            available_mcp_server_count,
            available_mcp_tool_count,
            available_skill_count,
            skill_load_count
        from {table}
        where {where_clause}
        order by request_at desc
        limit {limit}
        """,
        table,
    )
    for row in rows:
        enrich_request_row(row)
    return rows


async def fetch_latest_rollup_build_id(client: Any, *, rollup_table: str) -> str | None:
    validate_table_name(rollup_table)
    rows = await run_sql(
        client,
        f"""
        select build_id, max(built_at) as built_at
        from {rollup_table}
        group by build_id
        order by built_at desc
        limit 1
        """,
        rollup_table,
    )
    if not rows:
        return None
    build_id = rows[0].get("build_id")
    return str(build_id) if build_id else None


async def fetch_rollup_rows(
    client: Any,
    *,
    rollup_table: str = DEFAULT_DASHBOARD_ROLLUP_TABLE,
    source_table: str | None = None,
    date_range: DashboardDateRange,
) -> list[dict[str, Any]]:
    validate_table_name(rollup_table)
    if source_table is not None:
        validate_table_name(source_table)
    build_id = await fetch_latest_rollup_build_id(client, rollup_table=rollup_table)
    if build_id is None:
        if source_table is None:
            return []
        rows = await run_sql(
            client,
            dashboard_rollup_select_sql(
                source_table,
                where_clause=date_range.sql_predicate(),
            ),
            source_table,
        )
        for row in rows:
            normalize_rollup_row(row)
        return rows
    where_clause = date_range.complete_day_rollup_sql_predicate()
    rows = await run_sql(
        client,
        f"""
        select *
        from {rollup_table}
        where build_id = {sql_literal(build_id)}
          and {where_clause}
        order by request_at desc
        """,
        rollup_table,
    )
    partial_where_clause = date_range.partial_start_day_sql_predicate()
    if source_table is not None and partial_where_clause:
        partial_rows = await run_sql(
            client,
            dashboard_rollup_select_sql(
                source_table,
                where_clause=partial_where_clause,
            ),
            source_table,
        )
        rows.extend(partial_rows)
    current_day_where_clause = date_range.partial_current_day_sql_predicate()
    if source_table is not None and current_day_where_clause:
        current_day_rows = await run_sql(
            client,
            dashboard_rollup_select_sql(
                source_table,
                where_clause=current_day_where_clause,
            ),
            source_table,
        )
        rows.extend(current_day_rows)
    for row in rows:
        normalize_rollup_row(row)
    return rows


async def fetch_dashboard_data(
    client: Any,
    *,
    rollup_table: str,
    detail_table: str,
    date_range: DashboardDateRange | None = None,
    days: int | None = None,
    detail_limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    date_range = date_range or resolve_dashboard_date_range(days=days)
    rollup_rows, detail_rows = await asyncio.gather(
        fetch_rollup_rows(
            client,
            rollup_table=rollup_table,
            source_table=detail_table,
            date_range=date_range,
        ),
        fetch_detail_rows(
            client, table=detail_table, date_range=date_range, limit=detail_limit
        ),
    )
    return rollup_rows, detail_rows


def parse_dashboard_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_json"):
        converted = value.to_json()
        return converted if isinstance(converted, dict) else {}
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def classify_missing_raw_request(
    row: dict[str, Any],
    *,
    latest_insight_processed_at: datetime | None,
    now: datetime | None = None,
) -> str:
    """Classify raw request IDs that are not yet present in insights.

    A missing insight row is expected when raw data arrived after the latest
    insight build, or when it is inside the normal insight schedule lag. Older
    gaps are actionable because a later insight run should have picked them up.
    """
    last_ingested_at = parse_dashboard_datetime(row.get("last_ingested_at"))
    last_event_at = parse_dashboard_datetime(row.get("last_event_at"))
    observed_at = last_ingested_at or last_event_at
    if latest_insight_processed_at is None:
        return "unknown_no_insight_run"
    if observed_at is None:
        return "problem_stale"
    if observed_at > latest_insight_processed_at:
        return "expected_pending"
    current_time = now or datetime.now(UTC)
    if current_time - observed_at <= EXPECTED_INSIGHT_LAG:
        return "expected_pending"
    return "problem_stale"


async def run_multi_table_sql(
    client: Any, *, query: str, tables: list[str]
) -> list[dict[str, Any]]:
    result = await client.datasets.sql(query=query, tables=tables)
    return result.to_pylist()


async def fetch_raw_missing_insight_rows(
    client: Any,
    *,
    source_table: str,
    target_table: str,
    latest_insight_processed_at: datetime | None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    validate_table_name(source_table)
    validate_table_name(target_table)
    rows = await run_multi_table_sql(
        client,
        tables=[source_table, target_table],
        query=f"""
        select
            cast(f.request_id as text) as request_id,
            cast(min(f.event_timestamp) as text) as first_event_at,
            cast(max(f.event_timestamp) as text) as last_event_at,
            cast(max(f.ingested_at) as text) as last_ingested_at,
            count(*) as raw_event_rows
        from {source_table} f
        left join {target_table} i on f.request_id = i.request_id
        where f.request_id is not null and i.request_id is null
        group by f.request_id
        order by max(f.ingested_at) desc
        limit {limit}
        """,
    )
    for row in rows:
        row["gap_status"] = classify_missing_raw_request(
            row, latest_insight_processed_at=latest_insight_processed_at
        )
    return rows


async def fetch_pipeline_run_rows(
    client: Any, *, runs_table: str, limit: int = 20
) -> list[dict[str, Any]]:
    validate_table_name(runs_table)
    rows = await run_sql(
        client,
        f"""
        select
            stage,
            status,
            cast(started_at as text) as started_at,
            cast(completed_at as text) as completed_at,
            duration_ms,
            source_table,
            target_table,
            source_path,
            matched_files,
            processed_files,
            retained_files,
            deleted_files,
            already_missing_files,
            merged_rows,
            skipped_lines,
            matched_request_ids,
            processed_request_ids,
            merged_request_ids,
            failed_request_ids,
            details_json,
            error_message
        from {runs_table}
        order by started_at desc
        limit {limit}
        """,
        runs_table,
    )
    for row in rows:
        details = parse_json_object(row.get("details_json"))
        row["heartbeat_phase"] = details.get("phase")
        row["last_heartbeat_at"] = details.get("last_heartbeat_at")
    return rows


async def fetch_file_status_health(
    client: Any, *, file_status_table: str, now: datetime | None = None
) -> dict[str, Any]:
    validate_table_name(file_status_table)
    summary_rows = await run_sql(
        client,
        f"""
        select
            status,
            count(*) as file_count,
            cast(min(first_seen_at) as text) as first_seen_at,
            cast(max(updated_at) as text) as latest_updated_at
        from {file_status_table}
        group by status
        order by status
        """,
        file_status_table,
    )
    active_rows = await run_sql(
        client,
        f"""
        select
            source_path,
            status,
            raw_path,
            retained_path,
            cast(first_seen_at as text) as first_seen_at,
            cast(updated_at as text) as updated_at,
            ingest_run_id,
            attempt_count,
            row_count,
            skipped_lines,
            last_error
        from {file_status_table}
        where status != 'complete'
        order by updated_at asc
        limit 100
        """,
        file_status_table,
    )
    failed_rows = await run_sql(
        client,
        f"""
        select
            source_path,
            status,
            raw_path,
            retained_path,
            cast(first_seen_at as text) as first_seen_at,
            cast(updated_at as text) as updated_at,
            ingest_run_id,
            attempt_count,
            row_count,
            skipped_lines,
            last_error
        from {file_status_table}
        where status = 'failed'
        order by updated_at desc
        limit 50
        """,
        file_status_table,
    )
    current_time = now or datetime.now(UTC)
    stale_cutoff = current_time - STALE_FILE_STATUS_AFTER
    stale_count = 0
    oldest_active_at: str | None = None
    for row in active_rows:
        updated_at = parse_dashboard_datetime(row.get("updated_at"))
        row["stale"] = updated_at is None or updated_at < stale_cutoff
        if row["stale"]:
            stale_count += 1
        if updated_at is not None:
            age_minutes = int((current_time - updated_at).total_seconds() // 60)
            row["age_minutes"] = max(0, age_minutes)
        if oldest_active_at is None:
            oldest_active_at = row.get("updated_at")
    status_counts = {
        str(row.get("status")): int(row.get("file_count") or 0) for row in summary_rows
    }
    active_count = sum(
        count
        for status, count in status_counts.items()
        if status not in TERMINAL_FILE_STATUSES
    )
    return {
        "summary_rows": summary_rows,
        "active_rows": active_rows,
        "failed_rows": failed_rows,
        "status_counts": status_counts,
        "active_count": active_count,
        "failed_count": status_counts.get("failed", 0),
        "stale_count": stale_count,
        "oldest_active_updated_at": oldest_active_at,
        "stale_after_minutes": int(STALE_FILE_STATUS_AFTER.total_seconds() // 60),
    }


async def fetch_scheduled_task_health(
    account_client: Any,
    *,
    project_id: str,
    room_name: str,
) -> list[dict[str, Any]]:
    task_rows: list[dict[str, Any]] = []
    tasks = await account_client.list_scheduled_tasks(
        project_id=project_id,
        limit=100,
    )
    for task in tasks:
        task_name = task.spec.metadata.name or task.id
        if task.room_name != room_name or task_name not in PIPELINE_TASK_NAMES:
            continue
        runs = await account_client.list_scheduled_task_runs(
            project_id=project_id,
            task_id=task.id,
            limit=1,
        )
        latest_run = runs[0] if runs else None
        task_rows.append(
            {
                "task_name": task_name,
                "schedule": task.schedule,
                "active": task.active,
                "last_status": task.last_status,
                "last_start_time": task.last_start_time,
                "last_end_time": task.last_end_time,
                "last_return_message": task.last_return_message,
                "latest_run_status": latest_run.status if latest_run else None,
                "latest_run_started_at": latest_run.started_at if latest_run else None,
                "latest_run_completed_at": latest_run.completed_at
                if latest_run
                else None,
                "latest_run_error": latest_run.error if latest_run else None,
            }
        )
    return sorted(task_rows, key=lambda row: row["task_name"])


async def fetch_pipeline_health(
    client: Any,
    *,
    account_client: Any | None,
    project_id: str | None,
    room_name: str | None,
    source_table: str,
    target_table: str,
    runs_table: str,
    file_status_table: str | None = DEFAULT_FILE_STATUS_TABLE,
) -> dict[str, Any]:
    validate_table_name(source_table)
    validate_table_name(target_table)
    validate_table_name(runs_table)
    if file_status_table:
        validate_table_name(file_status_table)
    health: dict[str, Any] = {
        "diagnostics_level": "deep",
        "freshness": {},
        "missing_raw_request_rows": [],
        "missing_raw_request_summary": {},
        "pipeline_run_rows": [],
        "scheduled_task_rows": [],
        "file_status": {},
        "insights_available": False,
        "scheduled_tasks_available": False,
        "errors": [],
    }

    try:
        raw_rows = await run_sql(
            client,
            f"""
            select
                count(*) as raw_event_rows,
                count(distinct request_id) as raw_request_ids,
                cast(max(event_timestamp) as text) as latest_raw_event_at,
                cast(max(ingested_at) as text) as latest_raw_ingested_at
            from {source_table}
            where request_id is not null
            """,
            source_table,
        )
        if raw_rows:
            health["freshness"].update(raw_rows[0])
    except Exception as exc:
        health["errors"].append(
            f"Could not read raw feed table {source_table}: {type(exc).__name__}: {exc}"
        )

    latest_insight_processed_at: datetime | None = None
    try:
        insight_rows = await run_sql(
            client,
            f"""
            select
                count(*) as insight_request_ids,
                cast(max(request_at) as text) as latest_insight_request_at,
                cast(max(processed_at) as text) as latest_insight_processed_at
            from {target_table}
            """,
            target_table,
        )
        if insight_rows:
            health["freshness"].update(insight_rows[0])
            health["insights_available"] = True
            latest_insight_processed_at = parse_dashboard_datetime(
                insight_rows[0].get("latest_insight_processed_at")
            )
    except Exception as exc:
        health["errors"].append(
            f"Could not read insight table {target_table}: {type(exc).__name__}: {exc}"
        )

    if "latest_raw_ingested_at" in health["freshness"]:
        latest_raw_ingested_at = parse_dashboard_datetime(
            health["freshness"].get("latest_raw_ingested_at")
        )
        if latest_raw_ingested_at and latest_insight_processed_at:
            seconds = (
                latest_raw_ingested_at - latest_insight_processed_at
            ).total_seconds()
            health["freshness"]["raw_ingest_ahead_seconds"] = max(0, int(seconds))

    if health["insights_available"]:
        try:
            missing_rows = await fetch_raw_missing_insight_rows(
                client,
                source_table=source_table,
                target_table=target_table,
                latest_insight_processed_at=latest_insight_processed_at,
            )
            health["missing_raw_request_rows"] = missing_rows
            summary: dict[str, int] = {
                "expected_pending": 0,
                "problem_stale": 0,
                "unknown_no_insight_run": 0,
            }
            for row in missing_rows:
                summary[row["gap_status"]] = summary.get(row["gap_status"], 0) + 1
            health["missing_raw_request_summary"] = summary
        except Exception as exc:
            health["errors"].append(
                f"Could not compare raw feed to insights: {type(exc).__name__}: {exc}"
            )

    try:
        health["pipeline_run_rows"] = await fetch_pipeline_run_rows(
            client, runs_table=runs_table
        )
    except Exception as exc:
        health["errors"].append(
            f"Could not read pipeline run table {runs_table}: {type(exc).__name__}: {exc}"
        )

    if file_status_table:
        try:
            health["file_status"] = await fetch_file_status_health(
                client, file_status_table=file_status_table
            )
        except Exception as exc:
            health["errors"].append(
                "Could not read raw file status table "
                f"{file_status_table}: {type(exc).__name__}: {exc}"
            )

    if account_client and project_id and room_name:
        try:
            health["scheduled_task_rows"] = await fetch_scheduled_task_health(
                account_client,
                project_id=project_id,
                room_name=room_name,
            )
            health["scheduled_tasks_available"] = True
        except Exception as exc:
            health["scheduled_tasks_available"] = False
            health["errors"].append(
                f"Could not read scheduled task health: {type(exc).__name__}: {exc}"
            )
    return health


async def fetch_pipeline_summary(
    client: Any,
    *,
    target_table: str,
    runs_table: str,
    file_status_table: str | None = DEFAULT_FILE_STATUS_TABLE,
) -> dict[str, Any]:
    """Fetch cheap Pipeline tab health without scanning the raw feed table."""

    validate_table_name(target_table)
    validate_table_name(runs_table)
    if file_status_table:
        validate_table_name(file_status_table)
    health: dict[str, Any] = {
        "diagnostics_level": "summary",
        "freshness": {},
        "missing_raw_request_rows": [],
        "missing_raw_request_summary": {},
        "pipeline_run_rows": [],
        "scheduled_task_rows": [],
        "file_status": {},
        "insights_available": False,
        "scheduled_tasks_available": False,
        "errors": [],
    }

    try:
        insight_rows = await run_sql(
            client,
            f"""
            select
                count(*) as insight_request_ids,
                cast(max(request_at) as text) as latest_insight_request_at,
                cast(max(processed_at) as text) as latest_insight_processed_at
            from {target_table}
            """,
            target_table,
        )
        if insight_rows:
            health["freshness"].update(insight_rows[0])
            health["insights_available"] = True
    except Exception as exc:
        health["errors"].append(
            f"Could not read insight table {target_table}: {type(exc).__name__}: {exc}"
        )

    try:
        health["pipeline_run_rows"] = await fetch_pipeline_run_rows(
            client, runs_table=runs_table
        )
    except Exception as exc:
        health["errors"].append(
            f"Could not read pipeline run table {runs_table}: {type(exc).__name__}: {exc}"
        )

    if file_status_table:
        try:
            health["file_status"] = await fetch_file_status_health(
                client, file_status_table=file_status_table
            )
        except Exception as exc:
            health["errors"].append(
                "Could not read raw file status table "
                f"{file_status_table}: {type(exc).__name__}: {exc}"
            )

    return health


def number(value: Any) -> float:
    return float(value or 0)


def is_priced_cost_status(value: Any) -> bool:
    return value in {"priced", "partial_priced"}


def enrich_request_row(row: dict[str, Any]) -> None:
    request_id = str(row.get("request_id") or "")
    row["request_id_short"] = request_id[:12]
    if not row.get("model"):
        row["model"] = "unknown"
    if not row.get("billing_model"):
        row["billing_model"] = row.get("model") or "unknown"
    room_name = str(row.get("room_name") or "").strip()
    row["room_bucket"] = room_name if room_name else "(no room / direct)"
    row["no_room_direct_request"] = 1 if not room_name else 0
    row["_count"] = 1
    row["requests"] = 1
    row["latency_ms_sum"] = number(row.get("latency_ms"))
    row["latency_ms_count"] = 1 if row.get("latency_ms") is not None else 0
    row["complete_requests"] = 1 if row.get("is_complete") is True else 0
    row["usage_present_requests"] = 1 if row.get("usage_present") is True else 0
    row["priced_requests"] = 1 if is_priced_cost_status(row.get("cost_status")) else 0
    priced = row["priced_requests"] == 1
    row["kpi_priced_requests"] = row["priced_requests"]
    row["kpi_total_cost_usd"] = number(row.get("total_cost_usd")) if priced else 0
    row["kpi_input_cost_usd"] = number(row.get("input_cost_usd")) if priced else 0
    row["kpi_output_cost_usd"] = number(row.get("output_cost_usd")) if priced else 0
    row["kpi_surcharge_usd"] = number(row.get("surcharge_usd")) if priced else 0
    row["kpi_other_cost_usd"] = number(row.get("other_cost_usd")) if priced else 0
    row["kpi_total_input_tokens"] = (
        number(row.get("total_input_tokens")) if priced else 0
    )
    row["kpi_non_cached_input_tokens"] = (
        number(row.get("non_cached_input_tokens")) if priced else 0
    )
    row["kpi_cached_input_tokens"] = (
        number(row.get("cached_input_tokens")) if priced else 0
    )
    row["kpi_cache_creation_input_tokens"] = (
        number(row.get("cache_creation_input_tokens")) if priced else 0
    )
    row["kpi_total_output_tokens"] = (
        number(row.get("total_output_tokens")) if priced else 0
    )
    row["kpi_non_reasoning_output_tokens"] = (
        number(row.get("non_reasoning_output_tokens")) if priced else 0
    )
    row["kpi_reasoning_tokens"] = number(row.get("reasoning_tokens")) if priced else 0
    row["kpi_total_tokens"] = (
        row["kpi_total_input_tokens"] + row["kpi_total_output_tokens"]
    )
    row["kpi_total_tokens_million"] = row["kpi_total_tokens"] / 1_000_000
    row["usage_missing_requests"] = (
        1 if row.get("cost_status") == "usage_missing" else 0
    )
    row["pricing_unavailable_requests"] = (
        1 if row.get("cost_status") == "pricing_unavailable" else 0
    )
    row["unsupported_requests"] = (
        1 if row.get("cost_status") == "unsupported_api_path" else 0
    )
    row["no_billable_usage_requests"] = (
        1 if row.get("cost_status") == "no_billable_usage" else 0
    )
    row["billable_usage_gap_request"] = (
        1
        if row.get("cost_status")
        in {
            "usage_missing",
            "pricing_unavailable",
            "no_billable_usage",
            "unsupported_api_path",
        }
        else 0
    )
    row["mcp_inventory_requests"] = (
        1
        if number(row.get("available_mcp_server_count"))
        or number(row.get("available_mcp_tool_count"))
        else 0
    )
    row["mcp_used_requests"] = 1 if number(row.get("mcp_tool_call_count")) else 0
    row["skill_inventory_requests"] = (
        1 if number(row.get("available_skill_count")) else 0
    )
    row["skill_loaded_requests"] = 1 if number(row.get("skill_load_count")) else 0
    row["usage_not_applicable_requests"] = 1 if row.get("usage_present") is None else 0
    row["missing_initial_request_requests"] = (
        1 if row.get("saw_initial_request") is False else 0
    )
    row["missing_terminal_event_requests"] = (
        1 if row.get("saw_terminal_event") is False else 0
    )
    row["error_requests"] = 1 if row.get("had_error") is True else 0
    fully_observed_priced = (
        row.get("is_complete") is True
        and row.get("usage_present") is True
        and row.get("had_error") is False
        and row.get("cost_status") == "priced"
    )
    row["fully_observed_priced"] = fully_observed_priced
    row["fully_observed_priced_requests"] = 1 if fully_observed_priced else 0
    row["fully_observed_priced_cost_usd"] = (
        number(row.get("total_cost_usd")) if fully_observed_priced else 0
    )
    row["fully_observed_priced_input_tokens"] = (
        number(row.get("total_input_tokens")) if fully_observed_priced else 0
    )
    row["fully_observed_priced_output_tokens"] = (
        number(row.get("total_output_tokens")) if fully_observed_priced else 0
    )
    if row.get("total_tokens") is None and (
        row.get("total_input_tokens") is not None
        or row.get("total_output_tokens") is not None
    ):
        row["total_tokens"] = number(row.get("total_input_tokens")) + number(
            row.get("total_output_tokens")
        )
    row["coverage_state"] = coverage_state(row)


def normalize_rollup_row(row: dict[str, Any]) -> None:
    if not row.get("model"):
        row["model"] = "unknown"
    if not row.get("billing_model"):
        row["billing_model"] = row.get("model") or "unknown"
    room_name = str(row.get("room_name") or "").strip()
    row["room_bucket"] = row.get("room_bucket") or (
        room_name if room_name else "(no room / direct)"
    )
    requests = number(row.get("requests") or row.get("_count"))
    complete_requests = number(row.get("complete_requests"))
    usage_present_requests = number(row.get("usage_present_requests"))
    usage_not_applicable_requests = number(row.get("usage_not_applicable_requests"))
    if complete_requests == requests and requests:
        row["coverage_state"] = "complete"
    elif complete_requests == 0 and requests:
        row["coverage_state"] = "incomplete"
    elif requests:
        row["coverage_state"] = "mixed"
    else:
        row["coverage_state"] = "unknown"
    usage_known_requests = max(requests - usage_not_applicable_requests, 0)
    if usage_not_applicable_requests == requests and requests:
        row["usage_present"] = "unknown"
    elif usage_present_requests == usage_known_requests and usage_known_requests:
        row["usage_present"] = "true"
    elif usage_present_requests == 0 and usage_known_requests:
        row["usage_present"] = "false"
    elif usage_known_requests:
        row["usage_present"] = "mixed"
    else:
        row["usage_present"] = "unknown"
    row["kpi_total_tokens"] = number(row.get("kpi_total_tokens")) or (
        number(row.get("kpi_total_input_tokens"))
        + number(row.get("kpi_total_output_tokens"))
    )
    row["kpi_total_tokens_million"] = number(row.get("kpi_total_tokens")) / 1_000_000


def coverage_state(row: dict[str, Any]) -> str:
    if row.get("is_complete") is False:
        return "incomplete"
    if row.get("is_complete") is True:
        return "complete"
    return "unknown"


def rate_column(
    key: str,
    label: str,
    *,
    numerator: str,
    denominator: str = "requests",
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "agg": "computed",
        "numerator": numerator,
        "denominator": denominator,
        "format": "pct",
    }


def _esc(value: Any) -> str:
    return html.escape(str(value)) if value is not None and value != "" else "—"


def _static_table_html(
    *,
    title: str,
    hint: str,
    columns: list[tuple[str, str, str | None]],
    rows: list[dict[str, Any]],
) -> str:
    head = "".join(f"<th>{_esc(label)}</th>" for _key, label, _kind in columns)
    if rows:
        body = []
        for row in rows:
            cells = []
            for key, _label, kind in columns:
                value = row.get(key)
                if kind == "badge" and value is not None:
                    badge_class = (
                        str(value).lower() if isinstance(value, bool) else str(value)
                    )
                    cells.append(
                        f'<td><span class="badge {_esc(badge_class)}">{_esc(value)}</span></td>'
                    )
                else:
                    class_name = ' class="num"' if kind == "num" else ""
                    cells.append(f"<td{class_name}>{_esc(value)}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
        rows_html = "".join(body)
    else:
        rows_html = (
            f'<tr><td colspan="{len(columns)}">No rows found for this check.</td></tr>'
        )
    return f"""<div class="card full"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<div class="tablewrap"><table><thead><tr>{head}</tr></thead><tbody>{rows_html}</tbody></table></div>
</div>"""


def _optional_static_table_html(
    *,
    title: str,
    hint: str,
    columns: list[tuple[str, str, str | None]],
    rows: list[dict[str, Any]],
) -> str:
    if not rows:
        return ""
    return _static_table_html(title=title, hint=hint, columns=columns, rows=rows)


def _metric_card(title: str, value: Any, hint: str = "") -> str:
    return f"""<div class="card"><h2>{_esc(title)}</h2>
<div class="kpi-value">{_esc(value)}</div>
<div class="hint">{_esc(hint)}</div></div>"""


def build_pipeline_health_html(pipeline_health: dict[str, Any] | None) -> str:
    if pipeline_health is None:
        return "\n".join(
            [
                '<div id="tab-pipeline" class="tab-content hidden">',
                '<h2 class="section-h">Pipeline Health</h2>',
                '<div class="notice">Pipeline health was not fetched for this dashboard build.</div>',
                "</div>",
            ]
        )

    freshness = pipeline_health.get("freshness", {})
    diagnostics_level = pipeline_health.get("diagnostics_level", "deep")
    summary_mode = diagnostics_level == "summary"
    missing_summary = pipeline_health.get("missing_raw_request_summary", {})
    file_status = pipeline_health.get("file_status", {})
    errors = pipeline_health.get("errors", [])
    insights_available = bool(
        pipeline_health.get(
            "insights_available",
            "insight_request_ids" in freshness,
        )
    )
    missing_problem = int(missing_summary.get("problem_stale", 0) or 0)
    missing_expected = int(missing_summary.get("expected_pending", 0) or 0)
    missing_unknown = int(missing_summary.get("unknown_no_insight_run", 0) or 0)
    lag_seconds = freshness.get("raw_ingest_ahead_seconds")
    lag_hint = (
        f"{int(lag_seconds) // 3600}h {(int(lag_seconds) % 3600) // 60}m raw ingest ahead"
        if lag_seconds is not None
        else "available when both timestamps exist"
    )
    error_notice = (
        '<div class="notice">' + "<br>".join(_esc(error) for error in errors) + "</div>"
        if errors
        else ""
    )

    missing_rows = pipeline_health.get("missing_raw_request_rows", [])
    missing_rows = missing_rows[:100]
    pipeline_rows = pipeline_health.get("pipeline_run_rows", [])
    scheduled_rows = pipeline_health.get("scheduled_task_rows", [])
    scheduled_tasks_available = bool(
        pipeline_health.get("scheduled_tasks_available", bool(scheduled_rows))
    )
    file_summary_rows = file_status.get("summary_rows", [])
    active_file_rows = file_status.get("active_rows", [])
    failed_file_rows = file_status.get("failed_rows", [])
    raw_ingest_runs = [row for row in pipeline_rows if row.get("stage") == "raw_ingest"]
    insight_runs = [
        row for row in pipeline_rows if row.get("stage") == "request_insights"
    ]
    latest_raw_ingest_run = raw_ingest_runs[0] if raw_ingest_runs else None
    latest_insight_run = insight_runs[0] if insight_runs else None
    scheduled_names = {row.get("task_name") for row in scheduled_rows}
    missing_task_names = sorted(PIPELINE_TASK_NAMES - scheduled_names)
    missing_task_notice = (
        '<div class="notice">Missing expected scheduled tasks: '
        + ", ".join(_esc(name) for name in missing_task_names)
        + "</div>"
        if scheduled_tasks_available and missing_task_names
        else ""
    )
    scheduled_unavailable_notice = (
        '<div class="notice">'
        "Scheduled-task status could not be fetched, so the missing-task check "
        "is skipped. Raw ingest and insight table freshness are still shown."
        "</div>"
        if not scheduled_tasks_available
        else ""
    )
    insights_notice = (
        ""
        if insights_available
        else (
            '<div class="notice">'
            "Request insights are unavailable for this room or table. Raw ingest "
            "status is still shown; raw-vs-insights gap checks are skipped."
            "</div>"
        )
    )
    summary_notice = (
        '<div class="notice">'
        "Showing fast Pipeline summary from run metadata and file ingest status. "
        "Deep raw-vs-insights diagnostics are not run during normal dashboard loads."
        "</div>"
        if summary_mode
        else ""
    )
    raw_feed_value = (
        "deep mode only" if summary_mode else freshness.get("raw_event_rows")
    )
    raw_request_hint = (
        "raw feed table not scanned"
        if summary_mode
        else f"{freshness.get('raw_request_ids', '—')} request IDs"
    )
    latest_raw_value = (
        "deep mode only" if summary_mode else freshness.get("latest_raw_event_at")
    )
    latest_raw_hint = (
        "raw feed table not scanned"
        if summary_mode
        else f"ingested {freshness.get('latest_raw_ingested_at', '—')}"
    )
    missing_value: Any = "deep mode only" if summary_mode else missing_problem
    missing_hint = (
        "raw-vs-insights comparison not run"
        if summary_mode
        else (
            f"{missing_expected} expected pending · {missing_unknown} unknown · {lag_hint}"
            if insights_available
            else "insights table unavailable"
        )
    )

    if summary_mode:
        latest_raw_status = (
            latest_raw_ingest_run.get("status")
            if latest_raw_ingest_run
            else "unavailable"
        )
        latest_raw_time = (
            latest_raw_ingest_run.get("completed_at") if latest_raw_ingest_run else "—"
        )
        latest_raw_phase = (
            latest_raw_ingest_run.get("heartbeat_phase")
            if latest_raw_ingest_run
            else None
        )
        raw_status_hint = (
            f"phase {latest_raw_phase} · updated {latest_raw_time}"
            if latest_raw_phase
            else f"updated {latest_raw_time}"
        )
        latest_insight_status = (
            latest_insight_run.get("status") if latest_insight_run else "unavailable"
        )
        latest_insight_time = (
            latest_insight_run.get("completed_at") if latest_insight_run else "—"
        )
        latest_insight_phase = (
            latest_insight_run.get("heartbeat_phase") if latest_insight_run else None
        )
        insight_status_hint = (
            f"phase {latest_insight_phase} · updated {latest_insight_time}"
            if latest_insight_phase
            else f"updated {latest_insight_time}"
        )
        latest_failed_files = failed_file_rows[:10]
        active_or_failed_rows = active_file_rows or latest_failed_files
        active_or_failed_title = (
            "Active or failed raw files"
            if active_file_rows
            else "Latest failed raw files"
        )
        active_or_failed_hint = (
            "Non-complete file status rows ordered by oldest update first."
            if active_file_rows
            else "Recent file-level failures, newest first."
        )
        active_or_failed_columns = (
            [
                ("status", "status", "badge"),
                ("stale", "stale", "badge"),
                ("age_minutes", "age m", "num"),
                ("source_path", "source", None),
                ("updated_at", "updated", None),
                ("attempt_count", "attempts", "num"),
                ("row_count", "rows", "num"),
                ("skipped_lines", "skipped", "num"),
                ("last_error", "error", None),
            ]
            if active_file_rows
            else [
                ("source_path", "source", None),
                ("updated_at", "updated", None),
                ("attempt_count", "attempts", "num"),
                ("row_count", "rows", "num"),
                ("skipped_lines", "skipped", "num"),
                ("last_error", "error", None),
            ]
        )
        return "\n".join(
            [
                '<div id="tab-pipeline" class="tab-content hidden">',
                '<h2 class="section-h">Pipeline Health</h2>',
                summary_notice,
                error_notice,
                missing_task_notice,
                scheduled_unavailable_notice,
                insights_notice,
                '<div class="grid kpi-grid">',
                _metric_card(
                    "Latest raw ingest",
                    latest_raw_status,
                    raw_status_hint,
                ),
                _metric_card(
                    "Rows ingested",
                    latest_raw_ingest_run.get("merged_rows")
                    if latest_raw_ingest_run
                    else "unavailable",
                    (
                        f"{latest_raw_ingest_run.get('processed_files', '—')} files · "
                        f"{latest_raw_ingest_run.get('skipped_lines', '—')} skipped lines"
                    )
                    if latest_raw_ingest_run
                    else "no raw ingest run recorded",
                ),
                _metric_card(
                    "File failures",
                    file_status.get("failed_count", "—"),
                    (
                        f"{file_status.get('active_count', '—')} active · "
                        f"{file_status.get('stale_count', 0)} stale"
                    ),
                ),
                _metric_card(
                    "Latest insights build",
                    latest_insight_status,
                    insight_status_hint,
                ),
                _metric_card(
                    "Requests summarized",
                    freshness.get("insight_request_ids")
                    if insights_available
                    else "unavailable",
                    f"processed {freshness.get('latest_insight_processed_at', '—')}",
                ),
                _metric_card(
                    "Requests merged",
                    latest_insight_run.get("merged_request_ids")
                    if latest_insight_run
                    else "unavailable",
                    (
                        f"{latest_insight_run.get('processed_request_ids', '—')} processed · "
                        f"{latest_insight_run.get('failed_request_ids', '—')} failed"
                    )
                    if latest_insight_run
                    else "no insights run recorded",
                ),
                "</div>",
                _optional_static_table_html(
                    title="Raw file ingest status",
                    hint="Per-source-file lifecycle counts written by the raw ingest worker.",
                    columns=[
                        ("status", "status", "badge"),
                        ("file_count", "files", "num"),
                        ("first_seen_at", "first seen", None),
                        ("latest_updated_at", "latest update", None),
                    ],
                    rows=file_summary_rows,
                ),
                _optional_static_table_html(
                    title=active_or_failed_title,
                    hint=active_or_failed_hint,
                    columns=active_or_failed_columns,
                    rows=active_or_failed_rows,
                ),
                _optional_static_table_html(
                    title="Scheduled tasks",
                    hint="MeshAgent scheduled-task status for the raw ingest and request insights jobs.",
                    columns=[
                        ("task_name", "task", None),
                        ("schedule", "schedule", None),
                        ("active", "active", "badge"),
                        ("last_status", "last status", "badge"),
                        ("last_end_time", "last ended", None),
                        ("latest_run_status", "latest run", "badge"),
                        ("latest_run_error", "latest run error", None),
                        ("last_return_message", "last message", None),
                    ],
                    rows=scheduled_rows,
                ),
                "</div>",
            ]
        )

    return "\n".join(
        [
            '<div id="tab-pipeline" class="tab-content hidden">',
            '<h2 class="section-h">Pipeline Health</h2>',
            (
                '<div class="notice">'
                "Expected gaps are raw request IDs that arrived after the latest "
                "insight build or are still inside the normal scheduled-build lag. "
                "Problem gaps are older raw request IDs that a later insight build "
                "should already have processed."
                "</div>"
            ),
            summary_notice,
            error_notice,
            missing_task_notice,
            scheduled_unavailable_notice,
            insights_notice,
            '<div class="grid kpi-grid">',
            _metric_card(
                "Raw feed events",
                raw_feed_value,
                raw_request_hint,
            ),
            _metric_card(
                "Latest raw event",
                latest_raw_value,
                latest_raw_hint,
            ),
            _metric_card(
                "Insight rows",
                freshness.get("insight_request_ids")
                if insights_available
                else "unavailable",
                f"processed {freshness.get('latest_insight_processed_at', '—')}",
            ),
            _metric_card(
                "Raw IDs missing insights",
                missing_value if insights_available or summary_mode else "skipped",
                missing_hint,
            ),
            _metric_card(
                "Active raw files",
                file_status.get("active_count", "—"),
                (
                    f"{file_status.get('stale_count', 0)} stale after "
                    f"{file_status.get('stale_after_minutes', '—')}m"
                ),
            ),
            _metric_card(
                "Failed raw files",
                file_status.get("failed_count", "—"),
                f"oldest active {file_status.get('oldest_active_updated_at', '—')}",
            ),
            "</div>",
            _static_table_html(
                title="Raw file ingest status",
                hint="Per-source-file lifecycle rows written by the raw ingest worker.",
                columns=[
                    ("status", "status", "badge"),
                    ("file_count", "files", "num"),
                    ("first_seen_at", "first seen", None),
                    ("latest_updated_at", "latest update", None),
                ],
                rows=file_summary_rows,
            ),
            _static_table_html(
                title="Active or stalled raw files",
                hint="Non-complete file status rows ordered by oldest update first.",
                columns=[
                    ("status", "status", "badge"),
                    ("stale", "stale", "badge"),
                    ("age_minutes", "age m", "num"),
                    ("source_path", "source", None),
                    ("updated_at", "updated", None),
                    ("attempt_count", "attempts", "num"),
                    ("row_count", "rows", "num"),
                    ("skipped_lines", "skipped", "num"),
                    ("last_error", "error", None),
                ],
                rows=active_file_rows,
            ),
            _static_table_html(
                title="Latest failed raw files",
                hint="Recent file-level failures, newest first.",
                columns=[
                    ("source_path", "source", None),
                    ("updated_at", "updated", None),
                    ("attempt_count", "attempts", "num"),
                    ("row_count", "rows", "num"),
                    ("skipped_lines", "skipped", "num"),
                    ("last_error", "error", None),
                ],
                rows=failed_file_rows,
            ),
            _static_table_html(
                title="Scheduled tasks",
                hint="MeshAgent scheduled-task status for the raw ingest and request insights jobs.",
                columns=[
                    ("task_name", "task", None),
                    ("schedule", "schedule", None),
                    ("active", "active", "badge"),
                    ("last_status", "last status", "badge"),
                    ("last_end_time", "last ended", None),
                    ("latest_run_status", "latest run", "badge"),
                    ("latest_run_error", "latest run error", None),
                    ("last_return_message", "last message", None),
                ],
                rows=scheduled_rows,
            ),
            _static_table_html(
                title="Raw request IDs missing from insights",
                hint="Limited to the most recently ingested raw request IDs that do not have an insight row.",
                columns=[
                    ("gap_status", "gap status", "badge"),
                    ("request_id", "request id", None),
                    ("raw_event_rows", "raw rows", "num"),
                    ("first_event_at", "first event", None),
                    ("last_event_at", "last event", None),
                    ("last_ingested_at", "last ingested", None),
                ],
                rows=missing_rows,
            ),
            _static_table_html(
                title="Pipeline run history",
                hint="Best-effort run records written by the example scripts when they complete.",
                columns=[
                    ("stage", "stage", None),
                    ("status", "status", "badge"),
                    ("started_at", "started", None),
                    ("completed_at", "completed", None),
                    ("duration_ms", "ms", "num"),
                    ("matched_files", "files", "num"),
                    ("processed_files", "processed files", "num"),
                    ("merged_rows", "merged rows", "num"),
                    ("heartbeat_phase", "phase", None),
                    ("last_heartbeat_at", "heartbeat", None),
                    ("matched_request_ids", "matched req ids", "num"),
                    ("processed_request_ids", "processed req ids", "num"),
                    ("failed_request_ids", "failed req ids", "num"),
                    ("error_message", "error", None),
                ],
                rows=pipeline_rows,
            ),
            "</div>",
        ]
    )


def build_html(
    rows: list[dict[str, Any]],
    *,
    project_name: str,
    dashboard_version_label: str = "Dashboard",
    date_range: DashboardDateRange | None = None,
    days: int | None = None,
    detail_rows: list[dict[str, Any]],
    detail_limit: int,
    pipeline_health: dict[str, Any] | None = None,
    server_side_ranges: bool = False,
) -> str:
    date_range = date_range or resolve_dashboard_date_range(days=days)
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")

    kpi_strip = kpi_row_html(
        [
            {"id": "kpi-spend", "title": "Feed Spend"},
            {"id": "kpi-reqs", "title": "All Requests"},
            {"id": "kpi-tokens", "title": "Priced Tokens"},
            {"id": "kpi-latency", "title": "Latency (avg)"},
            {"id": "kpi-errors", "title": "Errors"},
            {"id": "kpi-top-model-cost", "title": "Top Models"},
        ]
    )

    tab_nav = (
        '<nav class="tabs">'
        '<button class="tab active" data-tab="overview">Overview</button>'
        '<button class="tab" data-tab="clients">Clients</button>'
        '<button class="tab" data-tab="models">Models</button>'
        '<button class="tab" data-tab="errors">Errors</button>'
        '<button class="tab" data-tab="capabilities">Capabilities</button>'
        '<button class="tab" data-tab="requests">Requests</button>'
        '<button class="tab" data-tab="pipeline">Pipeline</button>'
        '<button class="tab" data-tab="coverage">Coverage</button>'
        "</nav>"
    )

    overview_tab = "\n".join(
        [
            '<div id="tab-overview" class="tab-content">',
            (
                '<div class="notice">'
                "Feed spend is feed-derived request cost from priced rows, not "
                "the billing ledger. Incomplete priced requests still count "
                "toward spend; Coverage shows rows that are missing usage, "
                "unsupported, unpriced, or incomplete."
                "</div>"
            ),
            '<h2 class="section-h">Cost And Volume</h2>',
            dynamic_chart_html(
                chart_id="daily_priced_cost",
                title="Cost by client over time",
                hint=(
                    "feed-derived cost from priced requests; stacked by client "
                    f"and bucketed by {date_range.chart_grain}"
                ),
                group_by="request_at",
                value_key="kpi_total_cost_usd",
                color_by="client_family",
                stacked=True,
                full_width=True,
                color_map=CLIENT_COLORS,
                time_axis=True,
                time_grain=date_range.chart_grain,
                tooltip_total=True,
                tooltip_format="money",
            ),
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="daily_cost_status_mix",
                title="Request cost-status over time",
                hint=(
                    "all requests split by pricing outcome: priced, utility, "
                    "missing usage, unsupported, or pricing unavailable"
                ),
                group_by="request_at",
                value_key="_count",
                color_by="cost_status",
                stacked=True,
                full_width=False,
                color_map=STATUS_COLORS,
                time_axis=True,
                time_grain=date_range.chart_grain,
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_table_html(
                table_id="overview_cost_by_client",
                title="Cost by client",
                hint="feed-derived cost from priced rows; denominator is priced requests",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                    rate_column(
                        "coverage_rate", "priced rate", numerator="priced_requests"
                    ),
                    rate_column("error_rate", "error rate", numerator="error_requests"),
                ],
                sort_by="kpi_total_cost_usd",
                badge_columns={"client_family"},
            ),
            dynamic_table_html(
                table_id="overview_cost_by_room",
                title="Cost by room",
                hint="feed-derived spend grouped by room; direct proxy traffic is bucketed separately",
                group_by=["room_bucket"],
                columns=[
                    {"key": "room_bucket", "label": "room", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                ],
                sort_by="kpi_total_cost_usd",
            ),
            dynamic_table_html(
                table_id="overview_no_room_direct_cost",
                title="No room / direct proxy cost",
                hint="spend for rows with no room_name, such as direct Codex or Claude proxy traffic",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                ],
                sort_by="kpi_total_cost_usd",
                badge_columns={"client_family"},
                pre_filter_key="no_room_direct_request",
            ),
            dynamic_table_html(
                table_id="overview_cost_by_model",
                title="Cost by billing model",
                hint="billing_model is the pricing key; request model stays in request detail",
                group_by=["provider", "billing_model"],
                columns=[
                    {"key": "provider", "label": "provider", "agg": "group"},
                    {"key": "billing_model", "label": "billing model", "agg": "group"},
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                ],
                sort_by="kpi_total_cost_usd",
                badge_columns={"provider"},
            ),
            dynamic_table_html(
                table_id="overview_cost_by_user",
                title="Cost by user",
                hint="direct proxy users and room participants from feed metadata",
                group_by=["participant_name"],
                columns=[
                    {"key": "participant_name", "label": "user", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                ],
                sort_by="kpi_total_cost_usd",
            ),
            "</div>",
            "</div>",
        ]
    )

    coverage_tab = "\n".join(
        [
            '<div id="tab-coverage" class="tab-content hidden">',
            '<h2 class="section-h">Coverage And Data Quality</h2>',
            (
                '<div class="notice">'
                "<strong>Completeness:</strong> complete means the request has the "
                "expected initial and terminal feed records; incomplete means one "
                "of those records is missing; unknown means the source did not "
                "provide enough evidence. <strong>Cost status:</strong> priced "
                "and partial_priced contribute known spend; usage_missing means "
                "no billable usage was observed; no_billable_usage means the "
                "request had no chargeable tokens; pricing_unavailable means "
                "usage exists but the pricing map cannot price it; "
                "unsupported_api_path means the endpoint is outside request "
                "insights pricing."
                "</div>"
            ),
            dynamic_chart_html(
                chart_id="coverage_by_day",
                title="Completeness over time",
                hint="all requests split by feed completeness; cost status is shown in the summary table",
                group_by="request_at",
                value_key="_count",
                color_by="coverage_state",
                stacked=True,
                full_width=True,
                color_map=STATUS_COLORS,
                time_axis=True,
                time_grain=date_range.chart_grain,
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_table_html(
                table_id="coverage_status_summary",
                title="Completeness and cost-status summary",
                hint="coverage is complete, incomplete, or unknown; cost status explains why a row did or did not price",
                group_by=["coverage_state", "cost_status"],
                columns=[
                    {
                        "key": "coverage_state",
                        "label": "completeness",
                        "agg": "group",
                    },
                    {"key": "cost_status", "label": "cost status", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "usage_missing_requests",
                        "label": "usage missing",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "no_billable_usage_requests",
                        "label": "no billable usage",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "unsupported_requests",
                        "label": "unsupported",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "pricing_unavailable_requests",
                        "label": "pricing unavailable",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "priced cost",
                        "agg": "sum",
                        "format": "money",
                    },
                ],
                sort_by="requests",
                badge_columns={"coverage_state", "cost_status"},
                full_width=True,
            ),
            detail_table_html(
                table_id="billable_usage_gap_requests",
                title="Unpriced request outliers",
                hint=f"latest {detail_limit} request-detail rows without priced billable usage, ordered by raw event volume",
                columns=[
                    {"key": "request_id_short", "label": "request"},
                    {"key": "request_at", "label": "when", "format": "datetime"},
                    {"key": "provider", "label": "provider", "badge": True},
                    {"key": "client_family", "label": "client", "badge": True},
                    {"key": "billing_model", "label": "billing model"},
                    {"key": "model", "label": "request model"},
                    {"key": "cost_status", "label": "cost status", "badge": True},
                    {"key": "event_count", "label": "raw events", "format": "int"},
                    {
                        "key": "stream_event_count",
                        "label": "stream events",
                        "format": "int",
                    },
                    {
                        "key": "missing_terminal_event_requests",
                        "label": "missing terminal",
                        "format": "int",
                    },
                    {
                        "key": "error_requests",
                        "label": "errors",
                        "format": "int",
                    },
                    {"key": "status_code", "label": "status"},
                ],
                sort_by="event_count",
                sort_desc=True,
                limit=min(detail_limit, 100),
                pre_filter_key="billable_usage_gap_request",
            ),
            dynamic_table_html(
                table_id="coverage_by_provider_client_model",
                title="Coverage by provider, client, and billing model",
                hint="complete/usage/priced rates identify feed or parser coverage issues before cost analysis",
                group_by=["provider", "client_family", "billing_model"],
                columns=[
                    {"key": "provider", "label": "provider", "agg": "group"},
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {"key": "billing_model", "label": "billing model", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    rate_column(
                        "complete_rate", "complete", numerator="complete_requests"
                    ),
                    rate_column(
                        "usage_rate", "usage", numerator="usage_present_requests"
                    ),
                    rate_column("priced_rate", "priced", numerator="priced_requests"),
                    rate_column("error_rate", "errors", numerator="error_requests"),
                    {
                        "key": "missing_initial_request_requests",
                        "label": "missing initial",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "missing_terminal_event_requests",
                        "label": "missing terminal",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="requests",
                badge_columns={"provider", "client_family"},
                full_width=True,
            ),
            "</div>",
        ]
    )

    models_tab = "\n".join(
        [
            '<div id="tab-models" class="tab-content hidden">',
            '<h2 class="section-h">Model Cost And Efficiency</h2>',
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="cost_split_by_model",
                title="Cost split by request model",
                hint="input, output, surcharge, and other cost from priced rows; billing model remains visible in tables",
                group_by="model",
                value_keys=[
                    {
                        "key": "kpi_input_cost_usd",
                        "label": "input cost",
                        "color": "#2563eb",
                    },
                    {
                        "key": "kpi_output_cost_usd",
                        "label": "output cost",
                        "color": "#059669",
                    },
                    {
                        "key": "kpi_surcharge_usd",
                        "label": "surcharge",
                        "color": "#d97706",
                    },
                    {
                        "key": "kpi_other_cost_usd",
                        "label": "other cost",
                        "color": "#7c3aed",
                    },
                ],
                chart_type="bar",
                stacked=True,
                horizontal=True,
                axis_label_mode="model",
                tooltip_total=True,
                tooltip_format="money",
            ),
            dynamic_chart_html(
                chart_id="token_mix_by_model",
                title="Token mix by request model",
                hint="priced token volume split by input, cache, output, and reasoning",
                group_by="model",
                value_keys=[
                    {
                        "key": "kpi_non_cached_input_tokens",
                        "label": "input",
                        "color": "#2563eb",
                    },
                    {
                        "key": "kpi_cached_input_tokens",
                        "label": "cached input",
                        "color": "#0891b2",
                    },
                    {
                        "key": "kpi_cache_creation_input_tokens",
                        "label": "cache creation",
                        "color": "#d97706",
                    },
                    {
                        "key": "kpi_non_reasoning_output_tokens",
                        "label": "output",
                        "color": "#059669",
                    },
                    {
                        "key": "kpi_reasoning_tokens",
                        "label": "reasoning",
                        "color": "#7c3aed",
                    },
                ],
                chart_type="bar",
                stacked=True,
                value_label="Tokens",
                axis_label_mode="model",
                tooltip_total=True,
                tooltip_format="int",
            ),
            "</div>",
            dynamic_table_html(
                table_id="model_efficiency",
                title="Model cost and efficiency",
                hint="one row per provider, request model, and billing model; cost and token metrics use priced rows",
                group_by=["provider", "model", "billing_model"],
                columns=[
                    {"key": "provider", "label": "provider", "agg": "group"},
                    {"key": "model", "label": "request model", "agg": "group"},
                    {"key": "billing_model", "label": "billing model", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "kpi_input_cost_usd",
                        "label": "input $",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "kpi_output_cost_usd",
                        "label": "output $",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_million_tokens",
                        "label": "$/1M tok",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "kpi_total_tokens_million",
                        "format": "money",
                    },
                    {
                        "key": "kpi_total_input_tokens",
                        "label": "input tok",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_output_tokens",
                        "label": "output tok",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_cached_input_tokens",
                        "label": "cached input",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_reasoning_tokens",
                        "label": "reasoning",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "cached_share",
                        "label": "cache share",
                        "agg": "computed",
                        "numerator": "kpi_cached_input_tokens",
                        "denominator": "kpi_total_input_tokens",
                        "format": "pct",
                    },
                    {
                        "key": "avg_latency_ms",
                        "label": "avg latency",
                        "agg": "computed",
                        "numerator": "latency_ms_sum",
                        "denominator": "latency_ms_count",
                        "format": "int",
                    },
                    rate_column("error_rate", "errors", numerator="error_requests"),
                ],
                sort_by="kpi_total_cost_usd",
                badge_columns={"provider"},
                full_width=True,
            ),
            dynamic_table_html(
                table_id="model_status_breakdown",
                title="Model pricing and usage status",
                hint="all request volume by request model, billing model, status, usage, tier, and completeness",
                group_by=[
                    "model",
                    "billing_model",
                    "cost_status",
                    "usage_present",
                    "service_tier",
                    "coverage_state",
                ],
                columns=[
                    {"key": "model", "label": "request model", "agg": "group"},
                    {"key": "billing_model", "label": "billing model", "agg": "group"},
                    {"key": "cost_status", "label": "cost status", "agg": "group"},
                    {"key": "usage_present", "label": "usage", "agg": "group"},
                    {"key": "service_tier", "label": "tier", "agg": "group"},
                    {
                        "key": "coverage_state",
                        "label": "completeness",
                        "agg": "group",
                    },
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "usage_missing_requests",
                        "label": "usage missing",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "error_requests",
                        "label": "error count",
                        "agg": "sum",
                        "format": "int",
                    },
                    rate_column("error_rate", "error rate", numerator="error_requests"),
                ],
                sort_by="requests",
                badge_columns={"cost_status", "coverage_state"},
                full_width=True,
            ),
            "</div>",
        ]
    )

    clients_tab = "\n".join(
        [
            '<div id="tab-clients" class="tab-content hidden">',
            '<h2 class="section-h">Clients And Users</h2>',
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="cost_by_client_chart",
                title="Cost by client",
                hint="feed-derived cost from priced rows",
                group_by="client_family",
                value_key="kpi_total_cost_usd",
                chart_type="bar",
                color_map=CLIENT_COLORS,
                horizontal=True,
                value_label="Cost (USD)",
                tooltip_total=True,
                tooltip_format="money",
            ),
            dynamic_chart_html(
                chart_id="requests_by_client_chart",
                title="Requests by client",
                hint="all requests, including utility and unpriced rows",
                group_by="client_family",
                value_key="_count",
                chart_type="bar",
                color_map=CLIENT_COLORS,
                horizontal=True,
                value_label="Requests",
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_table_html(
                table_id="client_efficiency",
                title="Client cost and request mix",
                hint="click a client row to filter the rest of the dashboard",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                    rate_column(
                        "priced_rate", "priced rate", numerator="priced_requests"
                    ),
                    rate_column("error_rate", "errors", numerator="error_requests"),
                ],
                sort_by="kpi_total_cost_usd",
                badge_columns={"client_family"},
            ),
            dynamic_table_html(
                table_id="user_efficiency",
                title="User cost and request mix",
                hint="participants or direct proxy users from feed metadata",
                group_by=["participant_name"],
                columns=[
                    {"key": "participant_name", "label": "user", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "all req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "priced_requests",
                        "label": "priced req",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "kpi_total_cost_usd",
                        "label": "cost",
                        "agg": "sum",
                        "format": "money",
                    },
                    {
                        "key": "cost_per_priced_req",
                        "label": "$/priced req",
                        "agg": "computed",
                        "numerator": "kpi_total_cost_usd",
                        "denominator": "priced_requests",
                        "format": "money",
                    },
                    rate_column(
                        "priced_rate", "priced rate", numerator="priced_requests"
                    ),
                    rate_column("error_rate", "errors", numerator="error_requests"),
                ],
                sort_by="kpi_total_cost_usd",
            ),
            "</div>",
            "</div>",
        ]
    )

    errors_tab = "\n".join(
        [
            '<div id="tab-errors" class="tab-content hidden">',
            '<h2 class="section-h">Errors</h2>',
            dynamic_chart_html(
                chart_id="daily_error_count",
                title="Errors over time",
                hint="daily error requests stacked by error type",
                group_by="request_at",
                value_key="error_requests",
                color_by="error_type",
                stacked=True,
                full_width=True,
                time_axis=True,
                time_grain=date_range.chart_grain,
                tooltip_total=True,
                tooltip_format="int",
            ),
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="error_type_chart",
                title="Errors by type and model",
                hint="error requests stacked by request model so model attribution stays visible",
                group_by="error_type",
                value_key="error_requests",
                color_by="model",
                chart_type="bar",
                stacked=True,
                value_label="Errors",
                tooltip_total=True,
                tooltip_format="int",
                pre_filter_key="had_error",
            ),
            dynamic_table_html(
                table_id="error_rates",
                title="Error counts and rates by model and client",
                hint="sorted by error count first; rate uses all requests in the current filter",
                group_by=["model", "client_family"],
                columns=[
                    {"key": "model", "label": "request model", "agg": "group"},
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "error_requests",
                        "label": "errors",
                        "agg": "sum",
                        "format": "int",
                    },
                    rate_column("error_rate", "error rate", numerator="error_requests"),
                ],
                sort_by="error_requests",
                badge_columns={"client_family"},
                full_width=True,
            ),
            dynamic_table_html(
                table_id="error_model",
                title="Errors by model",
                hint="request denominator makes large-volume models comparable with smaller models",
                group_by=["provider", "model", "billing_model"],
                columns=[
                    {"key": "provider", "label": "provider", "agg": "group"},
                    {"key": "model", "label": "request model", "agg": "group"},
                    {"key": "billing_model", "label": "billing model", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "error_requests",
                        "label": "errors",
                        "agg": "sum",
                        "format": "int",
                    },
                    rate_column("error_rate", "error rate", numerator="error_requests"),
                ],
                sort_by="error_requests",
                badge_columns={"provider"},
            ),
            dynamic_table_html(
                table_id="error_type_source",
                title="Errors by type, status, client, and model",
                hint="groups error requests without high-cardinality message text; recent raw messages stay in the detail table below",
                group_by=[
                    "error_type",
                    "status_code",
                    "client_family",
                    "model",
                ],
                columns=[
                    {"key": "error_type", "label": "error type", "agg": "group"},
                    {"key": "status_code", "label": "status", "agg": "group"},
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {"key": "model", "label": "request model", "agg": "group"},
                    {
                        "key": "error_requests",
                        "label": "errors",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="error_requests",
                badge_columns={"client_family"},
                pre_filter_key="had_error",
                full_width=True,
            ),
            "</div>",
            detail_table_html(
                table_id="error_detail",
                title="Recent error requests",
                hint=f"latest {detail_limit} request-detail rows filtered to errors; click a row to copy request_id",
                columns=[
                    {"key": "request_id_short", "label": "request id"},
                    {"key": "request_at", "label": "when", "format": "datetime"},
                    {"key": "provider", "label": "provider", "badge": True},
                    {"key": "client_family", "label": "client", "badge": True},
                    {"key": "participant_name", "label": "user"},
                    {"key": "room_name", "label": "room"},
                    {"key": "billing_model", "label": "billing model"},
                    {"key": "status_code", "label": "status"},
                    {"key": "error_type", "label": "error type"},
                    {"key": "error_message", "label": "error message"},
                    {"key": "cost_status", "label": "cost status", "badge": True},
                ],
                limit=detail_limit,
                pre_filter_key="had_error",
                sort_by="request_at",
                sort_desc=True,
            ),
            "</div>",
        ]
    )

    capabilities_tab = "\n".join(
        [
            '<div id="tab-capabilities" class="tab-content hidden">',
            '<h2 class="section-h">Capabilities And Context</h2>',
            '<div class="notice">The feed exposes used tool calls for normalized categories. Available inventory is currently reliable for MCP servers/tools and skills, not every provider-native tool.</div>',
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="tool_category_mix",
                title="Tool calls by client",
                hint="normalized used tool calls split by category",
                group_by="client_family",
                value_keys=[
                    {
                        "key": "web_search_tool_call_count",
                        "label": "web search",
                        "color": "#2563eb",
                    },
                    {
                        "key": "web_fetch_tool_call_count",
                        "label": "web fetch",
                        "color": "#0891b2",
                    },
                    {
                        "key": "file_search_tool_call_count",
                        "label": "file search",
                        "color": "#059669",
                    },
                    {
                        "key": "file_edit_tool_call_count",
                        "label": "file edit",
                        "color": "#84cc16",
                    },
                    {
                        "key": "shell_tool_call_count",
                        "label": "shell",
                        "color": "#d97706",
                    },
                    {
                        "key": "code_execution_tool_call_count",
                        "label": "code exec",
                        "color": "#f97316",
                    },
                    {
                        "key": "computer_tool_call_count",
                        "label": "computer",
                        "color": "#7c3aed",
                    },
                    {
                        "key": "mcp_tool_call_count",
                        "label": "MCP",
                        "color": "#db2777",
                    },
                    {
                        "key": "apply_patch_tool_call_count",
                        "label": "apply patch",
                        "color": "#475569",
                    },
                    {
                        "key": "image_generation_tool_call_count",
                        "label": "image",
                        "color": "#0f766e",
                    },
                    {
                        "key": "structured_client_tool_call_count",
                        "label": "structured",
                        "color": "#64748b",
                    },
                    {
                        "key": "freeform_client_tool_call_count",
                        "label": "freeform",
                        "color": "#94a3b8",
                    },
                    {
                        "key": "unknown_tool_call_count",
                        "label": "unknown",
                        "color": "#ef4444",
                    },
                ],
                chart_type="bar",
                stacked=True,
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_chart_html(
                chart_id="mcp_inventory_usage",
                title="MCP request coverage",
                hint="requests that exposed MCP inventory versus requests that used MCP; this is not a unique tool count",
                group_by="client_family",
                value_keys=[
                    {
                        "key": "mcp_inventory_requests",
                        "label": "requests with MCP inventory",
                        "color": "#2563eb",
                    },
                    {
                        "key": "mcp_used_requests",
                        "label": "requests with MCP calls",
                        "color": "#db2777",
                    },
                ],
                chart_type="bar",
                color_map=CLIENT_COLORS,
                horizontal=True,
                value_label="Requests",
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_chart_html(
                chart_id="mcp_average_per_request",
                title="Average MCP per request",
                hint="average MCP tools available and MCP calls made per request; zero-use requests are included",
                group_by="client_family",
                value_keys=[
                    {
                        "key": "total_available_mcp_tool_count",
                        "label": "available tools/request",
                        "color": "#4f46e5",
                    },
                    {
                        "key": "mcp_tool_call_count",
                        "label": "calls/request",
                        "color": "#ec4899",
                    },
                ],
                op="avg",
                chart_type="bar",
                horizontal=True,
                value_label="Average per request",
            ),
            dynamic_chart_html(
                chart_id="skill_inventory_usage",
                title="Skill request coverage",
                hint="requests that declared skills versus requests that loaded skills; inventory size is summarized as an average in the table",
                group_by="client_family",
                value_keys=[
                    {
                        "key": "skill_inventory_requests",
                        "label": "requests with skills listed",
                        "color": "#2563eb",
                    },
                    {
                        "key": "skill_loaded_requests",
                        "label": "requests with skill loads",
                        "color": "#059669",
                    },
                ],
                chart_type="bar",
                color_map=CLIENT_COLORS,
                horizontal=True,
                value_label="Requests",
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_chart_html(
                chart_id="skill_average_per_request",
                title="Average skills per request",
                hint="average skills listed and skill loads per request; zero-use requests are included",
                group_by="client_family",
                value_keys=[
                    {
                        "key": "total_available_skill_count",
                        "label": "listed skills/request",
                        "color": "#4f46e5",
                    },
                    {
                        "key": "skill_load_count",
                        "label": "loads/request",
                        "color": "#059669",
                    },
                ],
                op="avg",
                chart_type="bar",
                horizontal=True,
                value_label="Average per request",
            ),
            "</div>",
            dynamic_table_html(
                table_id="tools_by_client",
                title="Tools used by client",
                hint="used tool-call categories extracted from request and response shapes",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "tool_call_count",
                        "label": "tool calls",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "web_search_tool_call_count",
                        "label": "web search",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "web_fetch_tool_call_count",
                        "label": "web fetch",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "file_search_tool_call_count",
                        "label": "file search",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "file_edit_tool_call_count",
                        "label": "file edit",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "shell_tool_call_count",
                        "label": "shell",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "code_execution_tool_call_count",
                        "label": "code exec",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "computer_tool_call_count",
                        "label": "computer",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "mcp_tool_call_count",
                        "label": "mcp",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "apply_patch_tool_call_count",
                        "label": "apply patch",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "image_generation_tool_call_count",
                        "label": "image",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "structured_client_tool_call_count",
                        "label": "structured",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "freeform_client_tool_call_count",
                        "label": "freeform",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "unknown_tool_call_count",
                        "label": "unknown",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="tool_call_count",
                badge_columns={"client_family"},
                full_width=True,
            ),
            dynamic_table_html(
                table_id="tools_by_client_model",
                title="Tools by client and model",
                hint="click a client in the table above to filter this model breakdown",
                group_by=["client_family", "model"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {"key": "model", "label": "request model", "agg": "group"},
                    {
                        "key": "tool_call_count",
                        "label": "tool calls",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "web_search_tool_call_count",
                        "label": "web search",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "shell_tool_call_count",
                        "label": "shell",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "mcp_tool_call_count",
                        "label": "mcp",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "apply_patch_tool_call_count",
                        "label": "apply patch",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "image_generation_tool_call_count",
                        "label": "image",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "unknown_tool_call_count",
                        "label": "unknown",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="tool_call_count",
                badge_columns={"client_family"},
                full_width=True,
            ),
            '<div class="grid">',
            dynamic_table_html(
                table_id="capability_inventory_by_client",
                title="MCP and skill inventory by client",
                hint="coverage shows how often inventory/use appears; averages are per request with zero-use requests included",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "mcp_inventory_requests",
                        "label": "req with MCP",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "mcp_used_requests",
                        "label": "req using MCP",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "mcp_inventory_rate",
                        "label": "MCP avail rate",
                        "agg": "computed",
                        "numerator": "mcp_inventory_requests",
                        "denominator": "requests",
                        "format": "pct",
                    },
                    {
                        "key": "mcp_usage_rate",
                        "label": "MCP call rate",
                        "agg": "computed",
                        "numerator": "mcp_used_requests",
                        "denominator": "requests",
                        "format": "pct",
                    },
                    {
                        "key": "avg_available_mcp_tool_count",
                        "label": "avg MCP tools/req",
                        "agg": "computed",
                        "numerator": "total_available_mcp_tool_count",
                        "denominator": "requests",
                        "format": "int",
                    },
                    {
                        "key": "avg_mcp_tool_call_count",
                        "label": "avg MCP calls/req",
                        "agg": "computed",
                        "numerator": "mcp_tool_call_count",
                        "denominator": "requests",
                        "format": "int",
                    },
                    {
                        "key": "skill_inventory_requests",
                        "label": "req with skills",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "skill_loaded_requests",
                        "label": "req loading skills",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "skill_inventory_rate",
                        "label": "skill avail rate",
                        "agg": "computed",
                        "numerator": "skill_inventory_requests",
                        "denominator": "requests",
                        "format": "pct",
                    },
                    {
                        "key": "skill_loaded_rate",
                        "label": "skill load rate",
                        "agg": "computed",
                        "numerator": "skill_loaded_requests",
                        "denominator": "requests",
                        "format": "pct",
                    },
                    {
                        "key": "avg_available_skill_count",
                        "label": "avg skills/req",
                        "agg": "computed",
                        "numerator": "total_available_skill_count",
                        "denominator": "requests",
                        "format": "int",
                    },
                    {
                        "key": "avg_skill_load_count",
                        "label": "avg skill loads/req",
                        "agg": "computed",
                        "numerator": "skill_load_count",
                        "denominator": "requests",
                        "format": "int",
                    },
                    {
                        "key": "skill_load_count",
                        "label": "total skill loads",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "skill_loaded_outside_available_count",
                        "label": "skill loads outside avail",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="requests",
                badge_columns={"client_family"},
            ),
            dynamic_table_html(
                table_id="context_shape_by_client",
                title="Context shape by client",
                hint="request context counters help distinguish prompt-heavy, tool-heavy, and reasoning-heavy traffic",
                group_by=["client_family"],
                columns=[
                    {"key": "client_family", "label": "client", "agg": "group"},
                    {
                        "key": "requests",
                        "label": "requests",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_total_items",
                        "label": "context items",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_user_messages",
                        "label": "user msgs",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_assistant_messages",
                        "label": "assistant msgs",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_tool_call_count",
                        "label": "ctx tool calls",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_tool_result_count",
                        "label": "ctx tool results",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "request_context_reasoning_count",
                        "label": "ctx reasoning",
                        "agg": "sum",
                        "format": "int",
                    },
                    {
                        "key": "instructions_length_chars",
                        "label": "instruction chars",
                        "agg": "sum",
                        "format": "int",
                    },
                ],
                sort_by="request_context_total_items",
                badge_columns={"client_family"},
            ),
            "</div>",
            "</div>",
        ]
    )

    requests_tab = "\n".join(
        [
            '<div id="tab-requests" class="tab-content hidden">',
            '<h2 class="section-h">Request Detail</h2>',
            '<div class="grid">',
            dynamic_chart_html(
                chart_id="requests_by_day",
                title="Requests by day",
                hint="all requests over time, including utility and unpriced rows",
                group_by="request_at",
                value_key="_count",
                color_by="client_family",
                stacked=True,
                full_width=False,
                color_map=CLIENT_COLORS,
                time_axis=True,
                time_grain=date_range.chart_grain,
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_chart_html(
                chart_id="request_completion_status",
                title="Request completion and cost status",
                hint="all requests split by completeness and pricing outcome",
                group_by="coverage_state",
                value_key="_count",
                color_by="cost_status",
                chart_type="bar",
                stacked=True,
                color_map=STATUS_COLORS,
                tooltip_total=True,
                tooltip_format="int",
            ),
            dynamic_chart_html(
                chart_id="provider_client_request_split",
                title="Provider and client request split",
                hint="request volume by provider, stacked by client",
                group_by="provider",
                value_key="_count",
                color_by="client_family",
                chart_type="bar",
                stacked=True,
                color_map=CLIENT_COLORS,
                tooltip_total=True,
                tooltip_format="int",
            ),
            "</div>",
            detail_table_html(
                table_id="detail",
                title="Request detail sample",
                hint=f"latest {detail_limit} requests from the fetched window; filters apply within this bounded sample",
                columns=[
                    {"key": "request_id_short", "label": "request id"},
                    {"key": "request_at", "label": "when", "format": "datetime"},
                    {"key": "provider", "label": "provider", "badge": True},
                    {"key": "client_family", "label": "client", "badge": True},
                    {"key": "participant_name", "label": "user"},
                    {"key": "room_name", "label": "room"},
                    {"key": "api_path", "label": "api path"},
                    {"key": "service_tier", "label": "tier"},
                    {"key": "billing_model", "label": "billing model"},
                    {"key": "model", "label": "request model"},
                    {"key": "coverage_state", "label": "completeness", "badge": True},
                    {"key": "is_complete", "label": "complete", "badge": True},
                    {"key": "usage_present", "label": "usage", "badge": True},
                    {"key": "had_error", "label": "error", "badge": True},
                    {"key": "status_code", "label": "status"},
                    {"key": "error_type", "label": "error type"},
                    {"key": "error_message", "label": "error message"},
                    {"key": "cost_status", "label": "cost status", "badge": True},
                    {"key": "total_cost_usd", "label": "$", "format": "money"},
                    {"key": "total_tokens", "label": "tokens", "format": "int"},
                    {
                        "key": "tool_call_count",
                        "label": "tool calls",
                        "format": "int",
                    },
                    {
                        "key": "mcp_tool_call_count",
                        "label": "MCP calls",
                        "format": "int",
                    },
                    {
                        "key": "available_mcp_server_count",
                        "label": "MCP servers avail",
                        "format": "int",
                    },
                    {
                        "key": "available_mcp_tool_count",
                        "label": "MCP tools avail",
                        "format": "int",
                    },
                    {
                        "key": "available_skill_count",
                        "label": "skills avail",
                        "format": "int",
                    },
                    {
                        "key": "skill_load_count",
                        "label": "skill loads",
                        "format": "int",
                    },
                    {"key": "latency_ms", "label": "latency", "format": "int"},
                ],
                limit=detail_limit,
                sort_by="request_at",
                sort_desc=True,
            ),
            "</div>",
        ]
    )
    pipeline_tab = build_pipeline_health_html(pipeline_health)

    return interactive_page(
        title=f"LLM Proxy Insights {dashboard_version_label} - {project_name}",
        subtitle=(
            f"{date_range.label} · spend includes all priced rows; coverage "
            "shows incomplete, missing-usage, unsupported, and unpriced rows · detail "
            f"limited to latest {detail_limit} rows"
        ),
        data_rows=rows,
        detail_rows=detail_rows,
        sections=[
            kpi_strip,
            tab_nav,
            overview_tab,
            clients_tab,
            models_tab,
            errors_tab,
            capabilities_tab,
            requests_tab,
            pipeline_tab,
            coverage_tab,
        ],
        filter_dimensions=[
            {"key": "provider", "label": "provider"},
            {"key": "billing_model", "label": "billing model"},
            {"key": "client_family", "label": "client"},
            {"key": "participant_name", "label": "user"},
            {"key": "room_name", "label": "room"},
            {"key": "api_path", "label": "api path"},
            {"key": "service_tier", "label": "service tier"},
            {"key": "cost_status", "label": "cost status"},
        ],
        generated_at_iso=generated_at,
        date_range=date_range.as_render_state(),
        server_side_ranges=server_side_ranges,
    )


async def run(args: argparse.Namespace) -> None:
    validate_table_name(args.table)
    validate_table_name(args.rollup_table)
    validate_table_name(args.source_table)
    validate_table_name(args.pipeline_runs_table)
    if args.file_status_table:
        validate_table_name(args.file_status_table)
    if args.detail_limit <= 0:
        raise ValueError("--detail-limit must be greater than 0")
    date_range = resolve_dashboard_date_range(
        range_value=args.range,
        days=args.days,
        start=args.start,
        end=args.end,
    )

    async with connect_room(project_id=args.project_id, room=args.room) as (
        account_client,
        client,
        project_id,
    ):
        project_name = await fetch_project_display_name(account_client, project_id)
        dashboard_fetch_error: str | None = None
        try:
            rows, detail_rows = await fetch_dashboard_data(
                client,
                rollup_table=args.rollup_table,
                detail_table=args.table,
                date_range=date_range,
                detail_limit=args.detail_limit,
            )
        except Exception as exc:
            rows = []
            detail_rows = []
            dashboard_fetch_error = (
                f"Could not read dashboard tables {args.rollup_table} and {args.table}: "
                f"{type(exc).__name__}: {exc}"
            )
        pipeline_health = await fetch_pipeline_health(
            client,
            account_client=account_client,
            project_id=project_id,
            room_name=args.room,
            source_table=args.source_table,
            target_table=args.table,
            runs_table=args.pipeline_runs_table,
            file_status_table=args.file_status_table,
        )
        if dashboard_fetch_error:
            pipeline_health["errors"].insert(0, dashboard_fetch_error)

    GENERATED.mkdir(parents=True, exist_ok=True)
    output = GENERATED / args.output
    output.write_text(
        build_html(
            rows,
            project_name=project_name,
            dashboard_version_label="Dashboard",
            date_range=date_range,
            detail_rows=detail_rows,
            detail_limit=args.detail_limit,
            pipeline_health=pipeline_health,
            server_side_ranges=False,
        ),
        encoding="utf-8",
    )
    print(
        f"wrote {output}  ({len(rows):,} rollup rows, {len(detail_rows):,} detail rows)"
    )
    print(f"open: file://{output.resolve()}")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--project-id")
    p.add_argument("--room", required=True, help="Room name, e.g. llm-logger")
    p.add_argument("--table", default=DEFAULT_TABLE)
    p.add_argument("--rollup-table", default=DEFAULT_DASHBOARD_ROLLUP_TABLE)
    p.add_argument("--source-table", default=RAW_FEED_TABLE)
    p.add_argument("--pipeline-runs-table", default=DEFAULT_PIPELINE_RUNS_TABLE)
    p.add_argument("--file-status-table", default=DEFAULT_FILE_STATUS_TABLE)
    p.add_argument(
        "--range",
        choices=["today", "7d", "30d", "90d", "all", "custom"],
        help="Server-side UTC range to query. Defaults to --days or 30d.",
    )
    p.add_argument(
        "--start",
        help="Inclusive UTC start date for --range custom, formatted YYYY-MM-DD.",
    )
    p.add_argument(
        "--end",
        help="Inclusive UTC end date for --range custom, formatted YYYY-MM-DD.",
    )
    p.add_argument("--days", type=int, default=DEFAULT_DASHBOARD_DAYS)
    p.add_argument(
        "--detail-limit",
        type=int,
        default=500,
        help="Maximum request-detail rows embedded in the dashboard.",
    )
    p.add_argument("--output", default="dashboard.html")
    return p.parse_args()


def main() -> None:
    sys.exit(asyncio.run(run(parse_args())))


if __name__ == "__main__":
    main()
