"""Schema and shared type aliases for request-level LLM proxy insights."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


JsonObject = dict[str, Any]
Row = dict[str, Any]
Extractor = Callable[[list[Row]], Row]

DEFAULT_SOURCE_TABLE = "llm_feed_events"
DEFAULT_TARGET_TABLE = "llm_request_insights"

REQUEST_INSIGHTS_COLUMNS: list[tuple[str, str]] = [
    ("request_id", "text"),
    ("provider", "text"),
    ("api_host", "text"),
    ("api_path", "text"),
    ("api_path_supported", "bool"),
    ("model", "text"),
    ("billing_model", "text"),
    ("service_tier", "text"),
    ("project_id", "text"),
    ("room_name", "text"),
    ("participant_name", "text"),
    ("user_agent", "text"),
    ("client_family", "text"),
    ("request_at", "timestamp"),
    ("response_at", "timestamp"),
    ("latency_ms", "int"),
    ("day", "date"),
    ("processed_at", "timestamp"),
    ("saw_initial_request", "bool"),
    ("saw_terminal_event", "bool"),
    ("is_complete", "bool"),
    ("event_count", "int"),
    ("stream_event_count", "int"),
    ("request_row_count", "int"),
    ("response_row_count", "int"),
    ("source_fingerprint", "text"),
    ("status_code", "int"),
    ("usage_present", "bool"),
    ("total_input_tokens", "int"),
    ("non_cached_input_tokens", "int"),
    ("cached_input_tokens", "int"),
    ("cache_creation_input_tokens", "int"),
    ("total_output_tokens", "int"),
    ("non_reasoning_output_tokens", "int"),
    ("reasoning_tokens", "int"),
    ("total_tokens", "int"),
    ("cached_input_share", "float"),
    ("provider_usage_json", "json"),
    ("preprocessed_usage_json", "json"),
    ("pricing_available", "bool"),
    ("cost_status", "text"),
    ("total_cost_usd", "float"),
    ("input_cost_usd", "float"),
    ("output_cost_usd", "float"),
    ("surcharge_usd", "float"),
    ("other_cost_usd", "float"),
    ("pricing_line_items_json", "json"),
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
    ("image_generation_usage_present", "bool"),
    ("structured_client_tool_call_count", "int"),
    ("freeform_client_tool_call_count", "int"),
    ("unknown_tool_call_count", "int"),
    ("tool_names_json", "json"),
    ("tool_provider_type_counts_json", "json"),
    ("mcp_calls_json", "json"),
    ("available_mcp_server_count", "int"),
    ("available_mcp_tool_count", "int"),
    ("available_mcp_tools_json", "json"),
    ("available_skill_count", "int"),
    ("available_skill_names_json", "json"),
    ("available_skills_json", "json"),
    ("skill_load_count", "int"),
    ("loaded_skill_names_json", "json"),
    ("skill_loads_json", "json"),
    ("skill_loaded_outside_available_count", "int"),
    ("had_error", "bool"),
    ("error_type", "text"),
    ("error_message", "text"),
    ("error_event_index", "int"),
    ("request_context_total_items", "int"),
    ("request_context_user_messages", "int"),
    ("request_context_assistant_messages", "int"),
    ("request_context_tool_call_count", "int"),
    ("request_context_tool_result_count", "int"),
    ("request_context_reasoning_count", "int"),
    ("instructions_length_chars", "int"),
    ("anthropic_cache_control_ttl", "text"),
    ("openai_reasoning_effort", "text"),
    ("openai_reasoning_summary_enabled", "bool"),
    ("anthropic_thinking_enabled", "bool"),
    ("anthropic_thinking_budget_tokens", "int"),
]

JSON_COLUMNS = {
    "provider_usage_json",
    "preprocessed_usage_json",
    "pricing_line_items_json",
    "tool_names_json",
    "tool_provider_type_counts_json",
    "mcp_calls_json",
    "available_mcp_tools_json",
    "available_skill_names_json",
    "available_skills_json",
    "loaded_skill_names_json",
    "skill_loads_json",
}


def create_table_columns_sql() -> str:
    return ", ".join(
        f"{name} {type_name}" for name, type_name in REQUEST_INSIGHTS_COLUMNS
    )
