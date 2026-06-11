"""Request context window columns."""

from __future__ import annotations

from ..schema import JsonObject, Row
from .tools import OPENAI_CONTEXT_TOOL_OUTPUT_TYPES, OPENAI_TOOL_ITEM_TYPES


def extract_openai_context(request_payload: JsonObject | None) -> Row:
    input_items = (request_payload or {}).get("input") or []
    if not isinstance(input_items, list):
        input_items = []
    instructions = (request_payload or {}).get("instructions") or ""
    item_types = [item.get("type") for item in input_items if isinstance(item, dict)]
    user_messages = sum(
        1
        for item in input_items
        if isinstance(item, dict)
        and item.get("type") == "message"
        and item.get("role") == "user"
    )
    assistant_messages = sum(
        1
        for item in input_items
        if isinstance(item, dict)
        and item.get("type") == "message"
        and item.get("role") == "assistant"
    )
    request_context_tool_call_count = sum(
        1 for item_type in item_types if item_type in OPENAI_TOOL_ITEM_TYPES
    )
    request_context_tool_result_count = sum(
        1 for item_type in item_types if item_type in OPENAI_CONTEXT_TOOL_OUTPUT_TYPES
    )
    return {
        "request_context_total_items": len(input_items),
        "request_context_user_messages": user_messages,
        "request_context_assistant_messages": assistant_messages,
        "request_context_tool_call_count": request_context_tool_call_count,
        "request_context_tool_result_count": request_context_tool_result_count,
        "request_context_reasoning_count": item_types.count("reasoning"),
        "instructions_length_chars": len(instructions)
        if isinstance(instructions, str)
        else 0,
        "anthropic_cache_control_ttl": None,
    }


def extract_anthropic_context(request_payload: JsonObject | None) -> Row:
    messages = (request_payload or {}).get("messages") or []
    if not isinstance(messages, list):
        messages = []
    system = (request_payload or {}).get("system") or []

    instructions_text = ""
    cache_ttl = None
    if isinstance(system, list):
        parts = []
        for block in system:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
            cache_control = block.get("cache_control")
            if cache_ttl is None and isinstance(cache_control, dict):
                ttl = cache_control.get("ttl")
                if isinstance(ttl, str):
                    cache_ttl = ttl
        instructions_text = "".join(parts)
    elif isinstance(system, str):
        instructions_text = system

    request_context_tool_call_count = sum(
        1
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict)
        and block.get("type") in {"tool_use", "server_tool_use"}
    )
    request_context_tool_result_count = sum(
        1
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    )
    request_context_reasoning_count = sum(
        1
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "thinking"
    )
    return {
        "request_context_total_items": len(messages),
        "request_context_user_messages": sum(
            1
            for message in messages
            if isinstance(message, dict) and message.get("role") == "user"
        ),
        "request_context_assistant_messages": sum(
            1
            for message in messages
            if isinstance(message, dict) and message.get("role") == "assistant"
        ),
        "request_context_tool_call_count": request_context_tool_call_count,
        "request_context_tool_result_count": request_context_tool_result_count,
        "request_context_reasoning_count": request_context_reasoning_count,
        "instructions_length_chars": len(instructions_text),
        "anthropic_cache_control_ttl": cache_ttl,
    }
