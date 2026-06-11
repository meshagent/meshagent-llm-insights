"""Fallback extraction for unsupported provider/API path combinations."""

from __future__ import annotations

from collections import Counter

from ..columns.completeness import base_row
from ..columns.provider_specific import empty_provider_config
from ..columns.skills import empty_skill_payload
from ..columns.tokens import empty_token_payload
from ..columns.tools import tool_count_payload
from ..helpers import (
    billing_model_for_request,
    decode_payload,
    row_model,
    split_rows,
    text_or_none,
)
from ..schema import Row

# Paths that are free by design — metadata/utility calls with nothing to bill.
_UTILITY_API_PATHS: frozenset[str] = frozenset(
    {
        "/v1/models",
        "/v1/responses/input_tokens",
        "/v1/messages/count_tokens",
    }
)


def extract(rows: list[Row]) -> Row:
    first = rows[0]
    request_rows, _, response_rows = split_rows(rows)
    request_payload = decode_payload(request_rows[0]) if request_rows else None
    request_payload_source = "request_envelope" if request_rows else None
    if request_payload is None and response_rows:
        request_payload = decode_payload(response_rows[0])
        request_payload_source = "response_row"

    terminal_row = response_rows[0] if response_rows else None
    provider = text_or_none(first.get("provider"))
    model = text_or_none(first.get("model")) or row_model(rows)
    billing_model = billing_model_for_request(
        provider=provider or "",
        request_model=model,
        response_model=None,
        fallback_model=model,
    )
    row = base_row(
        rows=rows,
        provider=provider,
        api_path_supported=False,
        request_payload_source=request_payload_source,
        model=model,
        billing_model=billing_model,
        service_tier=None,
        terminal_row=terminal_row,
        terminal_payload=decode_payload(terminal_row) if terminal_row else None,
    )
    api_path = first.get("api_path") or ""
    is_utility_endpoint = api_path in _UTILITY_API_PATHS
    cost_status = "utility_endpoint" if is_utility_endpoint else "unsupported_api_path"
    row.update(
        empty_token_payload(
            cost_status=cost_status,
            usage_present=None if is_utility_endpoint else False,
        )
    )
    row.update(tool_count_payload([], Counter()))
    row.update(empty_skill_payload())
    row.update(
        {
            "request_context_total_items": None,
            "request_context_user_messages": None,
            "request_context_assistant_messages": None,
            "request_context_tool_call_count": None,
            "request_context_tool_result_count": None,
            "request_context_reasoning_count": None,
            "instructions_length_chars": None,
            "anthropic_cache_control_ttl": None,
        }
    )
    row.update(empty_provider_config())
    return row
