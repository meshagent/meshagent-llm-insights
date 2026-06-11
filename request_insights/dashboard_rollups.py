"""Daily dashboard rollups derived from `llm_request_insights`."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any


DEFAULT_DASHBOARD_ROLLUP_TABLE = "llm_dashboard_rollups_daily"

ROLLUP_DIMENSIONS = [
    "provider",
    "model",
    "billing_model",
    "client_family",
    "participant_name",
    "room_name",
    "api_path",
    "service_tier",
    "cost_status",
    "had_error",
    "error_type",
    "status_code",
]

ROLLUP_METRICS: list[tuple[str, str]] = [
    ("no_room_direct_request", "int"),
    ("_count", "int"),
    ("requests", "int"),
    ("latency_ms_sum", "float"),
    ("latency_ms_count", "int"),
    ("tool_call_count", "int"),
    ("web_search_tool_call_count", "int"),
    ("web_fetch_tool_call_count", "int"),
    ("file_search_tool_call_count", "int"),
    ("file_edit_tool_call_count", "int"),
    ("shell_tool_call_count", "int"),
    ("code_execution_tool_call_count", "int"),
    ("computer_tool_call_count", "int"),
    ("mcp_tool_call_count", "int"),
    ("apply_patch_tool_call_count", "int"),
    ("image_generation_tool_call_count", "int"),
    ("structured_client_tool_call_count", "int"),
    ("freeform_client_tool_call_count", "int"),
    ("unknown_tool_call_count", "int"),
    ("total_available_mcp_server_count", "int"),
    ("total_available_mcp_tool_count", "int"),
    ("total_available_skill_count", "int"),
    ("skill_load_count", "int"),
    ("skill_loaded_outside_available_count", "int"),
    ("request_context_total_items", "int"),
    ("request_context_user_messages", "int"),
    ("request_context_assistant_messages", "int"),
    ("request_context_tool_call_count", "int"),
    ("request_context_tool_result_count", "int"),
    ("request_context_reasoning_count", "int"),
    ("instructions_length_chars", "int"),
    ("complete_requests", "int"),
    ("usage_present_requests", "int"),
    ("priced_requests", "int"),
    ("kpi_priced_requests", "int"),
    ("kpi_total_cost_usd", "float"),
    ("kpi_input_cost_usd", "float"),
    ("kpi_output_cost_usd", "float"),
    ("kpi_surcharge_usd", "float"),
    ("kpi_other_cost_usd", "float"),
    ("kpi_total_input_tokens", "int"),
    ("kpi_non_cached_input_tokens", "int"),
    ("kpi_cached_input_tokens", "int"),
    ("kpi_cache_creation_input_tokens", "int"),
    ("kpi_total_output_tokens", "int"),
    ("kpi_non_reasoning_output_tokens", "int"),
    ("kpi_reasoning_tokens", "int"),
    ("usage_missing_requests", "int"),
    ("pricing_unavailable_requests", "int"),
    ("unsupported_requests", "int"),
    ("no_billable_usage_requests", "int"),
    ("utility_requests", "int"),
    ("billable_usage_gap_request", "int"),
    ("mcp_inventory_requests", "int"),
    ("mcp_used_requests", "int"),
    ("skill_inventory_requests", "int"),
    ("skill_loaded_requests", "int"),
    ("usage_not_applicable_requests", "int"),
    ("missing_initial_request_requests", "int"),
    ("missing_terminal_event_requests", "int"),
    ("error_requests", "int"),
]

ROLLUP_COLUMNS: list[tuple[str, str]] = [
    ("rollup_key", "text"),
    ("build_id", "text"),
    ("built_at", "timestamp"),
    ("source_table", "text"),
    ("request_at", "timestamp"),
    ("period", "timestamp"),
    ("day", "date"),
    ("provider", "text"),
    ("model", "text"),
    ("billing_model", "text"),
    ("client_family", "text"),
    ("participant_name", "text"),
    ("room_name", "text"),
    ("api_path", "text"),
    ("service_tier", "text"),
    ("cost_status", "text"),
    ("had_error", "bool"),
    ("error_type", "text"),
    ("status_code", "int"),
    *ROLLUP_METRICS,
]


def validate_table_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"invalid dataset table name: {name!r}")
    return name


def json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def create_dashboard_rollup_table_columns_sql() -> str:
    return ",\n".join(f"{name} {column_type}" for name, column_type in ROLLUP_COLUMNS)


def dashboard_rollup_select_sql(source_table: str, where_clause: str = "1 = 1") -> str:
    source_table = validate_table_name(source_table)
    return f"""
        select
            cast(date_trunc('day', request_at) as timestamp) as request_at,
            cast(date_trunc('day', request_at) as timestamp) as period,
            cast(date_trunc('day', request_at) as date) as day,
            provider,
            model,
            billing_model,
            client_family,
            participant_name,
            room_name,
            sum(case when room_name is null or room_name = '' then 1 else 0 end) as no_room_direct_request,
            api_path,
            service_tier,
            cost_status,
            had_error,
            error_type,
            status_code,
            count(*) as _count,
            count(*) as requests,
            sum(coalesce(latency_ms, 0)) as latency_ms_sum,
            count(latency_ms) as latency_ms_count,
            sum(coalesce(tool_call_count, 0)) as tool_call_count,
            sum(coalesce(web_search_tool_call_count, 0)) as web_search_tool_call_count,
            sum(coalesce(web_fetch_tool_call_count, 0)) as web_fetch_tool_call_count,
            sum(coalesce(file_search_tool_call_count, 0)) as file_search_tool_call_count,
            sum(coalesce(file_edit_tool_call_count, 0)) as file_edit_tool_call_count,
            sum(coalesce(shell_tool_call_count, 0)) as shell_tool_call_count,
            sum(coalesce(code_execution_tool_call_count, 0)) as code_execution_tool_call_count,
            sum(coalesce(computer_tool_call_count, 0)) as computer_tool_call_count,
            sum(coalesce(mcp_tool_call_count, 0)) as mcp_tool_call_count,
            sum(coalesce(apply_patch_tool_call_count, 0)) as apply_patch_tool_call_count,
            sum(coalesce(image_generation_tool_call_count, 0)) as image_generation_tool_call_count,
            sum(coalesce(structured_client_tool_call_count, 0)) as structured_client_tool_call_count,
            sum(coalesce(freeform_client_tool_call_count, 0)) as freeform_client_tool_call_count,
            sum(coalesce(unknown_tool_call_count, 0)) as unknown_tool_call_count,
            sum(coalesce(available_mcp_server_count, 0)) as total_available_mcp_server_count,
            sum(coalesce(available_mcp_tool_count, 0)) as total_available_mcp_tool_count,
            sum(coalesce(available_skill_count, 0)) as total_available_skill_count,
            sum(coalesce(skill_load_count, 0)) as skill_load_count,
            sum(coalesce(skill_loaded_outside_available_count, 0)) as skill_loaded_outside_available_count,
            sum(coalesce(request_context_total_items, 0)) as request_context_total_items,
            sum(coalesce(request_context_user_messages, 0)) as request_context_user_messages,
            sum(coalesce(request_context_assistant_messages, 0)) as request_context_assistant_messages,
            sum(coalesce(request_context_tool_call_count, 0)) as request_context_tool_call_count,
            sum(coalesce(request_context_tool_result_count, 0)) as request_context_tool_result_count,
            sum(coalesce(request_context_reasoning_count, 0)) as request_context_reasoning_count,
            sum(coalesce(instructions_length_chars, 0)) as instructions_length_chars,
            sum(case when is_complete is true then 1 else 0 end) as complete_requests,
            sum(case when usage_present is true then 1 else 0 end) as usage_present_requests,
            sum(case when cost_status in ('priced', 'partial_priced') then 1 else 0 end) as priced_requests,
            sum(case when cost_status in ('priced', 'partial_priced') then 1 else 0 end) as kpi_priced_requests,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(total_cost_usd, 0) else 0 end) as kpi_total_cost_usd,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(input_cost_usd, 0) else 0 end) as kpi_input_cost_usd,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(output_cost_usd, 0) else 0 end) as kpi_output_cost_usd,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(surcharge_usd, 0) else 0 end) as kpi_surcharge_usd,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(other_cost_usd, 0) else 0 end) as kpi_other_cost_usd,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(total_input_tokens, 0) else 0 end) as kpi_total_input_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(non_cached_input_tokens, 0) else 0 end) as kpi_non_cached_input_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(cached_input_tokens, 0) else 0 end) as kpi_cached_input_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(cache_creation_input_tokens, 0) else 0 end) as kpi_cache_creation_input_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(total_output_tokens, 0) else 0 end) as kpi_total_output_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(non_reasoning_output_tokens, 0) else 0 end) as kpi_non_reasoning_output_tokens,
            sum(case when cost_status in ('priced', 'partial_priced') then coalesce(reasoning_tokens, 0) else 0 end) as kpi_reasoning_tokens,
            sum(case when cost_status = 'usage_missing' then 1 else 0 end) as usage_missing_requests,
            sum(case when cost_status = 'pricing_unavailable' then 1 else 0 end) as pricing_unavailable_requests,
            sum(case when cost_status = 'unsupported_api_path' then 1 else 0 end) as unsupported_requests,
            sum(case when cost_status = 'no_billable_usage' then 1 else 0 end) as no_billable_usage_requests,
            sum(case when cost_status = 'utility_endpoint' or usage_present is null then 1 else 0 end) as utility_requests,
            sum(case when cost_status in ('usage_missing', 'pricing_unavailable', 'no_billable_usage', 'unsupported_api_path') then 1 else 0 end) as billable_usage_gap_request,
            sum(case when coalesce(available_mcp_server_count, 0) <> 0 or coalesce(available_mcp_tool_count, 0) <> 0 then 1 else 0 end) as mcp_inventory_requests,
            sum(case when coalesce(mcp_tool_call_count, 0) <> 0 then 1 else 0 end) as mcp_used_requests,
            sum(case when coalesce(available_skill_count, 0) <> 0 then 1 else 0 end) as skill_inventory_requests,
            sum(case when coalesce(skill_load_count, 0) <> 0 then 1 else 0 end) as skill_loaded_requests,
            sum(case when usage_present is null then 1 else 0 end) as usage_not_applicable_requests,
            sum(case when saw_initial_request is false then 1 else 0 end) as missing_initial_request_requests,
            sum(case when saw_terminal_event is false then 1 else 0 end) as missing_terminal_event_requests,
            sum(case when had_error is true then 1 else 0 end) as error_requests
        from {source_table}
        where {where_clause}
        group by
            date_trunc('day', request_at),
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
            status_code
        order by request_at desc
    """


def dashboard_rollup_build_id(supplied_id: str | None = None) -> str:
    if supplied_id:
        return supplied_id
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def dashboard_rollup_record(
    *,
    row: dict[str, Any],
    build_id: str,
    built_at: datetime,
    source_table: str,
) -> dict[str, Any]:
    key_payload = [
        build_id,
        str(row.get("day") or ""),
        *[row.get(name) for name in ROLLUP_DIMENSIONS],
    ]
    rollup_key = hashlib.sha256(
        json.dumps(key_payload, sort_keys=False, default=json_default).encode("utf-8")
    ).hexdigest()
    record = {name: row.get(name) for name, _column_type in ROLLUP_COLUMNS}
    record.update(
        {
            "rollup_key": rollup_key,
            "build_id": build_id,
            "built_at": built_at,
            "source_table": source_table,
        }
    )
    return record
