"""Anthropic Messages API request insight extraction."""

from __future__ import annotations

from meshagent.llm_proxy.usage import merge_cumulative_usage

from ..columns.completeness import base_row
from ..columns.context_window import extract_anthropic_context
from ..columns.cost import attach_pricing
from ..columns.tokens import has_usage_numbers
from ..columns.provider_specific import (
    empty_provider_config,
    extract_anthropic_thinking_config,
)
from ..columns.skills import extract_anthropic_skills
from ..columns.tools import extract_anthropic_tools
from ..helpers import (
    billing_model_for_request,
    decode_payload,
    event_data,
    row_model,
    split_rows,
    text_or_none,
)
from ..schema import JsonObject, Row


ANTHROPIC_TERMINAL_EVENTS = {"message_stop", "error"}


def extract(rows: list[Row]) -> Row:
    request_rows, event_rows, response_rows = split_rows(rows)

    request_payload: JsonObject | None = None
    request_payload_source = None
    if request_rows:
        request_payload = decode_payload(request_rows[0])
        request_payload_source = "request_envelope"
    elif response_rows:
        request_payload = decode_payload(response_rows[0])
        request_payload_source = "response_row"

    terminal_row: Row | None = None
    terminal_payload: JsonObject | None = None
    for row in event_rows:
        if row.get("provider_event_type") in ANTHROPIC_TERMINAL_EVENTS:
            terminal_row = row
            terminal_payload = event_data(decode_payload(row))
            break
    if terminal_row is None and response_rows:
        terminal_row = response_rows[0]
        terminal_payload = decode_payload(response_rows[0])

    start_payload = None
    delta_payloads: list[JsonObject] = []
    for row in event_rows:
        if row.get("provider_event_type") == "message_start" and start_payload is None:
            start_payload = event_data(decode_payload(row))
        elif row.get("provider_event_type") == "message_delta":
            delta_payloads.append(event_data(decode_payload(row)))

    start_usage = (
        (start_payload or {}).get("message", {}).get("usage", {})
        if isinstance(start_payload, dict)
        else {}
    )
    provider_usage: dict[str, float] = {}
    if isinstance(start_usage, dict):
        provider_usage = merge_cumulative_usage(provider_usage, start_usage)
    for delta_payload in delta_payloads:
        delta_usage = delta_payload.get("usage", {})
        if isinstance(delta_usage, dict):
            provider_usage = merge_cumulative_usage(provider_usage, delta_usage)

    terminal_usage = (
        terminal_payload.get("usage") if isinstance(terminal_payload, dict) else None
    )
    if isinstance(terminal_usage, dict) and not has_usage_numbers(provider_usage):
        provider_usage = merge_cumulative_usage(provider_usage, terminal_usage)

    service_tier = (
        start_usage.get("service_tier") if isinstance(start_usage, dict) else None
    )
    if not isinstance(service_tier, str) and isinstance(terminal_usage, dict):
        terminal_service_tier = terminal_usage.get("service_tier")
        if isinstance(terminal_service_tier, str):
            service_tier = terminal_service_tier
    if isinstance(service_tier, str):
        provider_usage["service_tier"] = service_tier

    first = rows[0]
    start_message = (
        (start_payload or {}).get("message") if isinstance(start_payload, dict) else {}
    )
    start_message = start_message if isinstance(start_message, dict) else {}
    request_model = text_or_none((request_payload or {}).get("model"))
    response_model = (
        text_or_none(start_message.get("model"))
        or text_or_none((terminal_payload or {}).get("model"))
        or row_model(
            event_rows,
            provider_event_types={"message_start", "message_stop", "error"},
        )
    )
    model = (
        request_model
        or response_model
        or text_or_none(first.get("model"))
        or row_model(rows)
    )
    billing_model = billing_model_for_request(
        provider="anthropic",
        request_model=request_model,
        response_model=response_model,
        fallback_model=model,
        service_tier=service_tier if isinstance(service_tier, str) else None,
    )
    row = base_row(
        rows=rows,
        provider="anthropic",
        api_path_supported=True,
        request_payload_source=request_payload_source,
        model=model,
        billing_model=billing_model,
        service_tier=service_tier if isinstance(service_tier, str) else None,
        terminal_row=terminal_row,
        terminal_payload=terminal_payload,
    )
    row.update(extract_anthropic_tools(event_rows, request_payload))
    row.update(extract_anthropic_skills(event_rows, request_payload))
    row.update(extract_anthropic_context(request_payload))
    row.update(
        empty_provider_config()
    )  # null defaults for both providers' config columns
    row.update(
        extract_anthropic_thinking_config(request_payload)
    )  # overwrites only anthropic_* keys
    return attach_pricing(row, provider_usage=provider_usage)
