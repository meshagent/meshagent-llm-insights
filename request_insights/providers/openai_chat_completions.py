"""OpenAI Chat Completions API request insight extraction."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from ..columns.completeness import base_row
from ..columns.cost import attach_pricing
from ..columns.provider_specific import empty_provider_config
from ..columns.skills import extract_openai_skills
from ..columns.tools import (
    _openai_capability,
    _provider_type,
    tool_count_payload,
)
from ..helpers import (
    billing_model_for_request,
    decode_payload,
    event_data,
    row_model,
    split_rows,
    text_or_none,
)
from ..schema import JsonObject, Row


def _is_chat_request_payload_informative(payload: JsonObject | None) -> bool:
    if not isinstance(payload, dict):
        return False
    useful_keys = {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "response_format",
        "stream",
        "stream_options",
        "service_tier",
        "metadata",
    }
    return any(key in payload for key in useful_keys)


def _event_or_response_usage(payload: JsonObject | None) -> JsonObject:
    usage = (payload or {}).get("usage")
    return usage if isinstance(usage, dict) else {}


def _chat_event_payload(row: Row) -> JsonObject | None:
    payload = decode_payload(row)
    data = event_data(payload)
    return data if data else payload


def _find_terminal_row(
    *,
    event_rows: list[Row],
    response_rows: list[Row],
) -> tuple[Row | None, JsonObject | None]:
    if response_rows:
        terminal_row = response_rows[0]
        return terminal_row, decode_payload(terminal_row)

    for row in reversed(event_rows):
        payload = _chat_event_payload(row)
        if _event_or_response_usage(payload):
            return row, payload

    if event_rows:
        terminal_row = event_rows[-1]
        return terminal_row, _chat_event_payload(terminal_row)

    return None, None


def _message_text_length(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    if not isinstance(content, list):
        return 0

    total = 0
    for part in content:
        if isinstance(part, str):
            total += len(part)
        elif isinstance(part, Mapping):
            text = part.get("text")
            if isinstance(text, str):
                total += len(text)
    return total


def _extract_chat_context(request_payload: JsonObject | None) -> Row:
    messages = (request_payload or {}).get("messages") or []
    if not isinstance(messages, list):
        messages = []

    instructions_length = 0
    user_messages = 0
    assistant_messages = 0
    tool_call_count = 0
    tool_result_count = 0

    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in {"system", "developer"}:
            instructions_length += _message_text_length(message.get("content"))
        if role == "user":
            user_messages += 1
        if role == "assistant":
            assistant_messages += 1
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                tool_call_count += len([item for item in tool_calls if item])
        if role == "tool":
            tool_result_count += 1

    return {
        "request_context_total_items": len(messages),
        "request_context_user_messages": user_messages,
        "request_context_assistant_messages": assistant_messages,
        "request_context_tool_call_count": tool_call_count,
        "request_context_tool_result_count": tool_result_count,
        "request_context_reasoning_count": 0,
        "instructions_length_chars": instructions_length,
        "anthropic_cache_control_ttl": None,
    }


def _iter_response_tool_calls(response_payload: JsonObject | None) -> list[JsonObject]:
    choices = (response_payload or {}).get("choices")
    if not isinstance(choices, list):
        return []

    tool_calls: list[JsonObject] = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") or {}
        if not isinstance(message, dict):
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        tool_calls.extend(call for call in calls if isinstance(call, dict))
    return tool_calls


def _extract_chat_tools(response_payload: JsonObject | None) -> Row:
    names: list[str] = []
    capability_counts: Counter[str] = Counter()
    provider_type_counts: Counter[str] = Counter()

    for tool_call in _iter_response_tool_calls(response_payload):
        function = tool_call.get("function") or {}
        if not isinstance(function, dict):
            function = {}
        name = text_or_none(function.get("name")) or "function"
        names.append(name)
        capability = _openai_capability("function_call", name)
        capability_counts[capability] += 1
        provider_type_counts[_provider_type("openai", "chat_completion_tool_call")] += 1

    return tool_count_payload(names, capability_counts, provider_type_counts)


def extract(rows: list[Row]) -> Row:
    request_rows, event_rows, response_rows = split_rows(rows)

    request_payload: JsonObject | None = None
    request_payload_source = None
    if request_rows:
        request_payload = decode_payload(request_rows[0])
        request_payload_source = "request_envelope"
    if not _is_chat_request_payload_informative(request_payload):
        request_payload = None
        request_payload_source = None

    terminal_row, terminal_payload = _find_terminal_row(
        event_rows=event_rows,
        response_rows=response_rows,
    )

    first = rows[0]
    request_model = text_or_none((request_payload or {}).get("model"))
    response_model = text_or_none((terminal_payload or {}).get("model")) or row_model(
        event_rows
    )
    model = (
        request_model
        or response_model
        or text_or_none(first.get("model"))
        or row_model(rows)
    )
    service_tier = text_or_none((request_payload or {}).get("service_tier"))
    billing_model = billing_model_for_request(
        provider="openai",
        request_model=request_model,
        response_model=response_model,
        fallback_model=model,
        service_tier=service_tier,
    )
    provider_usage = _event_or_response_usage(terminal_payload)

    row = base_row(
        rows=rows,
        provider="openai",
        api_path_supported=True,
        request_payload_source=request_payload_source,
        model=model,
        billing_model=billing_model,
        service_tier=service_tier,
        terminal_row=terminal_row,
        terminal_payload=terminal_payload,
    )
    row.update(_extract_chat_tools(terminal_payload))
    row.update(extract_openai_skills([], request_payload))
    row.update(_extract_chat_context(request_payload))
    row.update(empty_provider_config())
    return attach_pricing(row, provider_usage=provider_usage)
