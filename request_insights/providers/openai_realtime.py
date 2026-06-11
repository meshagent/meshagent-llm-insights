"""OpenAI Realtime API request insight extraction."""

from __future__ import annotations

from meshagent.llm_proxy.usage import (
    ModelUsage,
    extract_openai_realtime_usage,
    extract_openai_transcription_model_from_session,
)

from ..columns.completeness import base_row
from ..columns.cost import NO_BILLABLE_USAGE_HINT, attach_model_usages
from ..columns.provider_specific import empty_provider_config
from ..columns.skills import empty_skill_payload
from ..columns.tools import tool_count_payload
from ..helpers import decode_payload, event_data, row_model, split_rows, text_or_none
from ..schema import JsonObject, Row


BILLABLE_REALTIME_EVENT_TYPES = {
    "response.done",
    "conversation.item.input_audio_transcription.completed",
}


def _realtime_event_payload(row: Row) -> JsonObject:
    payload = decode_payload(row)
    data = event_data(payload)
    return data if data else payload or {}


def _session_from_event(event: JsonObject) -> JsonObject | None:
    session = event.get("session")
    return session if isinstance(session, dict) else None


def _event_usage_key(row: Row, event: JsonObject) -> tuple[str, str]:
    event_type = (
        text_or_none(event.get("type"))
        or text_or_none(row.get("provider_event_type"))
        or ""
    )
    if event_type == "response.done":
        response = event.get("response")
        if isinstance(response, dict):
            response_id = text_or_none(response.get("id"))
            if response_id:
                return event_type, response_id
    item_id = text_or_none(event.get("item_id"))
    if item_id:
        return event_type, item_id
    event_id = text_or_none(row.get("event_id"))
    return event_type, event_id or str(id(row))


def _has_billable_event_type(rows: list[Row]) -> bool:
    for row in rows:
        event = _realtime_event_payload(row)
        event_type = (
            text_or_none(event.get("type"))
            or text_or_none(row.get("provider_event_type"))
            or ""
        )
        if event_type in BILLABLE_REALTIME_EVENT_TYPES:
            return True
    return False


def _collect_model_usages(
    *,
    rows: list[Row],
    default_model: str | None,
) -> tuple[list[ModelUsage], Row | None, JsonObject | None, str | None]:
    model_usages: list[ModelUsage] = []
    terminal_row: Row | None = None
    terminal_payload: JsonObject | None = None
    transcription_model: str | None = None
    seen_usage_keys: set[tuple[str, str]] = set()

    for row in rows:
        event = _realtime_event_payload(row)
        session = _session_from_event(event)
        session_transcription_model = extract_openai_transcription_model_from_session(
            session
        )
        if session_transcription_model is not None:
            transcription_model = session_transcription_model

        usage = extract_openai_realtime_usage(
            default_model=default_model,
            transcription_model=transcription_model,
            event=event,
        )
        if usage is None:
            continue

        usage_key = _event_usage_key(row, event)
        if usage_key in seen_usage_keys:
            continue
        seen_usage_keys.add(usage_key)
        model_usages.append(usage)
        terminal_row = row
        terminal_payload = event

    return model_usages, terminal_row, terminal_payload, transcription_model


def extract(rows: list[Row]) -> Row:
    request_rows, event_rows, response_rows = split_rows(rows)

    request_payload = decode_payload(request_rows[0]) if request_rows else None
    request_payload_source = "request_envelope" if request_payload else None
    request_model = text_or_none((request_payload or {}).get("model"))
    model = request_model or text_or_none(rows[0].get("model")) or row_model(rows)

    model_usages, terminal_row, terminal_payload, transcription_model = (
        _collect_model_usages(rows=event_rows, default_model=model)
    )
    if terminal_row is None and response_rows:
        terminal_row = response_rows[0]
        terminal_payload = decode_payload(terminal_row)

    no_billable_usage_expected = (
        bool(event_rows)
        and not model_usages
        and not _has_billable_event_type(event_rows)
    )
    billing_model = model_usages[0].model if len(model_usages) == 1 else model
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
    row.update(tool_count_payload([], None))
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
    if no_billable_usage_expected:
        row[NO_BILLABLE_USAGE_HINT] = True
    return attach_model_usages(row, model_usages=model_usages)
