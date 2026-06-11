"""OpenAI Audio Transcriptions API request insight extraction.

Handles `/v1/audio/transcriptions` (whisper-1, gpt-4o-transcribe family,
gpt-4o-mini-transcribe). Representative usage shape:

    {
      "text": "...",
      "usage": {
        "input_token_details": {"audio_tokens": 22, "text_tokens": 1},
        "input_tokens": 23,
        "output_tokens": 9,
        "total_tokens": 32,
        "type": "tokens"
      }
    }

`meshagent.llm_proxy.pricing.preprocess` already maps
`input_token_details.audio_tokens` to `audio_input_tokens`, so cost flows
through the standard pricing path with no special handling here.
"""

from __future__ import annotations

from collections import Counter

from ..columns.completeness import base_row
from ..columns.cost import attach_pricing
from ..columns.provider_specific import empty_provider_config
from ..columns.skills import empty_skill_payload
from ..columns.tools import tool_count_payload
from ..helpers import (
    billing_model_for_request,
    decode_payload,
    row_model,
    split_rows,
    text_or_none,
)
from ..schema import JsonObject, Row


def extract(rows: list[Row]) -> Row:
    request_rows, _, response_rows = split_rows(rows)

    request_payload: JsonObject | None = None
    request_payload_source = None
    if request_rows:
        request_payload = decode_payload(request_rows[0])
        request_payload_source = "request_envelope"

    terminal_row: Row | None = None
    terminal_payload: JsonObject | None = None
    if response_rows:
        terminal_row = response_rows[0]
        terminal_payload = decode_payload(terminal_row)

    first = rows[0]
    request_model = text_or_none((request_payload or {}).get("model"))
    response_model = text_or_none((terminal_payload or {}).get("model"))
    model = (
        request_model
        or response_model
        or text_or_none(first.get("model"))
        or row_model(rows)
    )
    billing_model = billing_model_for_request(
        provider="openai",
        request_model=request_model,
        response_model=response_model,
        fallback_model=model,
    )
    provider_usage = (terminal_payload or {}).get("usage")
    provider_usage = provider_usage if isinstance(provider_usage, dict) else {}

    row = base_row(
        rows=rows,
        provider="openai",
        api_path_supported=True,
        request_payload_source=request_payload_source,
        model=model,
        billing_model=billing_model,
        service_tier=None,
        terminal_row=terminal_row,
        terminal_payload=terminal_payload,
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
    return attach_pricing(row, provider_usage=provider_usage)
