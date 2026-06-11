"""OpenAI Responses API request insight extraction."""

from __future__ import annotations

from dataclasses import dataclass

from meshagent.llm_proxy.usage import (
    ModelUsage,
    extract_openai_completion_usage,
)
from meshagent.openai.tools.usage import (
    add_usage_metrics,
    preprocess_openai_image_generation_usage,
)

from ..columns.completeness import base_row
from ..columns.context_window import extract_openai_context
from ..columns.cost import attach_model_usages
from ..columns.tokens import has_usage_numbers
from ..columns.provider_specific import (
    empty_provider_config,
    extract_openai_reasoning_config,
)
from ..columns.skills import extract_openai_skills
from ..columns.tools import extract_openai_tools
from ..helpers import (
    billing_model_for_request,
    decode_payload,
    event_data,
    is_openai_request_payload_informative,
    row_model,
    split_rows,
    text_or_none,
)
from ..schema import JsonObject, Row


OPENAI_TERMINAL_EVENTS = {
    "response.completed",
    "response.done",
    "response.failed",
    "response.incomplete",
}


@dataclass(frozen=True)
class ResponseUsage:
    key: tuple[str, str]
    sequence: int
    row: Row
    payload: JsonObject
    response_obj: JsonObject
    provider_usage: JsonObject
    model_usage: ModelUsage | None
    image_generation_usage_present: bool
    rank: int


def provider_usage_with_image_generation(
    *,
    provider_usage: JsonObject,
    response_obj: JsonObject,
    model: str | None,
) -> tuple[JsonObject, bool]:
    output = response_obj.get("output")
    if not isinstance(output, list):
        return provider_usage, False

    combined_usage = dict(provider_usage)
    image_generation_usage_present = False
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "image_generation_call":
            continue
        usage = item.get("usage")
        if not isinstance(usage, dict):
            continue
        image_generation_usage_present = True
        image_usage = preprocess_openai_image_generation_usage(
            model=model or "",
            usage=usage,
        )
        if image_usage:
            add_usage_metrics(totals=combined_usage, usage=image_usage)

    return combined_usage, image_generation_usage_present


def _response_payload(row: Row) -> JsonObject:
    payload = decode_payload(row)
    if row.get("metadata_type") == "event":
        data = event_data(payload)
        return data if data else payload or {}
    return payload or {}


def _response_obj_from_payload(payload: JsonObject) -> JsonObject:
    response = payload.get("response")
    if isinstance(response, dict):
        return response
    return payload


def _response_event_type(row: Row, payload: JsonObject) -> str | None:
    return (
        text_or_none(row.get("provider_event_type"))
        or text_or_none(payload.get("type"))
        or text_or_none(payload.get("event"))
    )


def _terminal_rank(row: Row, event_type: str | None) -> int:
    if row.get("metadata_type") == "response":
        return 4
    if event_type in {"response.completed", "response.done"}:
        return 4
    if event_type in {"response.incomplete", "response.failed"}:
        return 3
    return 0


def _usage_key(
    row: Row, event_type: str | None, response_obj: JsonObject
) -> tuple[str, str]:
    response_id = text_or_none(response_obj.get("id"))
    if response_id is not None:
        return "response_id", response_id

    event_id = text_or_none(row.get("event_id"))
    if event_id is not None:
        return "event_id", event_id

    source_line_number = row.get("source_line_number")
    if source_line_number is not None:
        return "source_line_number", str(source_line_number)

    event_timestamp = text_or_none(row.get("event_timestamp")) or ""
    return "row", f"{event_type or ''}:{event_timestamp}:{id(row)}"


def _completion_usage(
    *,
    request_payload: JsonObject | None,
    request_model: str | None,
    response_obj: JsonObject,
    provider_usage: JsonObject,
    model: str | None,
    service_tier: str | None,
) -> ModelUsage | None:
    request_for_usage = dict(request_payload or {})
    if request_model is not None:
        request_for_usage["model"] = request_model
    if service_tier is not None:
        request_for_usage["service_tier"] = service_tier

    response_for_usage = dict(response_obj)
    response_for_usage["usage"] = provider_usage

    usage_model = model or request_model or text_or_none(response_obj.get("model"))
    if usage_model is None:
        return None

    return extract_openai_completion_usage(
        model=usage_model,
        request=request_for_usage,
        response=response_for_usage,
    )


def _collect_response_usages(
    *,
    rows: list[Row],
    request_payload: JsonObject | None,
    request_model: str | None,
    model: str | None,
    service_tier: str | None,
) -> tuple[list[ResponseUsage], Row | None, JsonObject | None]:
    usage_by_key: dict[tuple[str, str], ResponseUsage] = {}
    fallback_terminal_row: Row | None = None
    fallback_terminal_payload: JsonObject | None = None

    for sequence, row in enumerate(rows):
        metadata_type = row.get("metadata_type")
        if metadata_type not in {"event", "response"}:
            continue

        payload = _response_payload(row)
        if not isinstance(payload, dict):
            continue

        event_type = _response_event_type(row, payload)
        is_terminal = event_type in OPENAI_TERMINAL_EVENTS
        is_response_row = metadata_type == "response"
        if not is_terminal and not is_response_row:
            continue

        response_obj = _response_obj_from_payload(payload)
        if not isinstance(response_obj, dict):
            continue

        if fallback_terminal_row is None:
            fallback_terminal_row = row
            fallback_terminal_payload = payload

        provider_usage = response_obj.get("usage")
        if not isinstance(provider_usage, dict) or not has_usage_numbers(
            provider_usage
        ):
            continue

        response_model = text_or_none(response_obj.get("model")) or model
        response_service_tier = service_tier or text_or_none(
            response_obj.get("service_tier")
        )
        provider_usage, image_generation_usage_present = (
            provider_usage_with_image_generation(
                provider_usage=provider_usage,
                response_obj=response_obj,
                model=response_model,
            )
        )
        usage = _completion_usage(
            request_payload=request_payload,
            request_model=request_model,
            response_obj=response_obj,
            provider_usage=provider_usage,
            model=response_model,
            service_tier=response_service_tier,
        )
        key = _usage_key(row, event_type, response_obj)
        rank = _terminal_rank(row, event_type)
        response_usage = ResponseUsage(
            key=key,
            sequence=sequence,
            row=row,
            payload=payload,
            response_obj=response_obj,
            provider_usage=provider_usage,
            model_usage=usage,
            image_generation_usage_present=image_generation_usage_present,
            rank=rank,
        )
        existing = usage_by_key.get(key)
        if existing is None or rank >= existing.rank:
            usage_by_key[key] = response_usage

    response_usages = list(usage_by_key.values())
    response_usages.sort(key=lambda usage: usage.sequence)
    terminal_usage = next(
        (usage for usage in reversed(response_usages) if usage.model_usage is not None),
        None,
    )
    if terminal_usage is not None:
        return response_usages, terminal_usage.row, terminal_usage.payload

    return response_usages, fallback_terminal_row, fallback_terminal_payload


def _raw_reasoning_tokens(provider_usage: JsonObject) -> int | None:
    for details_key in (
        "output_token_details",
        "output_tokens_details",
        "completion_tokens_details",
    ):
        details = provider_usage.get(details_key)
        if isinstance(details, dict):
            reasoning_tokens = details.get("reasoning_tokens")
            if isinstance(reasoning_tokens, int | float) and not isinstance(
                reasoning_tokens, bool
            ):
                return int(reasoning_tokens)

    reasoning_tokens = provider_usage.get("reasoning_tokens")
    if isinstance(reasoning_tokens, int | float) and not isinstance(
        reasoning_tokens, bool
    ):
        return int(reasoning_tokens)

    return None


def _attach_response_pricing(row: Row, response_usages: list[ResponseUsage]) -> Row:
    priced_response_usages = [
        usage for usage in response_usages if usage.model_usage is not None
    ]
    model_usages = [usage.model_usage for usage in priced_response_usages]
    if not model_usages:
        return attach_model_usages(row, model_usages=[])

    row = attach_model_usages(row, model_usages=model_usages)
    if len(model_usages) != len(response_usages) and row.get("cost_status") == "priced":
        row["cost_status"] = "partial_priced"

    raw_reasoning_tokens = [
        reasoning_tokens
        for usage in priced_response_usages
        if (reasoning_tokens := _raw_reasoning_tokens(usage.provider_usage)) is not None
    ]
    if not raw_reasoning_tokens:
        return row

    reasoning_tokens = sum(raw_reasoning_tokens)
    total_output_tokens = row.get("total_output_tokens")
    if isinstance(total_output_tokens, int):
        reasoning_tokens = min(reasoning_tokens, total_output_tokens)
        row["non_reasoning_output_tokens"] = max(
            0, total_output_tokens - reasoning_tokens
        )
    row["reasoning_tokens"] = reasoning_tokens
    return row


def extract(rows: list[Row]) -> Row:
    request_rows, event_rows, response_rows = split_rows(rows)

    request_payload: JsonObject | None = None
    request_payload_source = None
    if request_rows:
        request_payload = decode_payload(request_rows[0])
        request_payload_source = "request_envelope"
    if not is_openai_request_payload_informative(request_payload):
        for row in event_rows:
            if row.get("provider_event_type") == "response.create":
                request_payload = event_data(decode_payload(row))
                request_payload_source = "response_create_event"
                break
    if not is_openai_request_payload_informative(request_payload) and response_rows:
        request_payload = decode_payload(response_rows[0])
        request_payload_source = "response_row"

    first = rows[0]
    request_model = text_or_none((request_payload or {}).get("model"))
    response_usages, terminal_row, terminal_payload = _collect_response_usages(
        rows=rows,
        request_payload=request_payload,
        request_model=request_model,
        model=text_or_none(first.get("model")) or row_model(rows),
        service_tier=text_or_none((request_payload or {}).get("service_tier")),
    )

    response_obj = {}
    if isinstance(terminal_payload, dict):
        response_obj = _response_obj_from_payload(terminal_payload)
    if not isinstance(response_obj, dict):
        response_obj = {}

    response_model = text_or_none(response_obj.get("model")) or row_model(
        event_rows,
        provider_event_types={
            "response.completed",
            "response.created",
            "response.done",
            "response.failed",
            "response.in_progress",
            "response.incomplete",
        },
    )
    model = (
        request_model
        or response_model
        or text_or_none(first.get("model"))
        or row_model(rows)
    )
    service_tier = text_or_none(
        (request_payload or {}).get("service_tier")
    ) or text_or_none(response_obj.get("service_tier"))
    model_usages = [
        usage.model_usage for usage in response_usages if usage.model_usage is not None
    ]
    usage_models = {usage.model for usage in model_usages}
    if len(usage_models) == 1:
        billing_model = model_usages[0].model
    else:
        billing_model = billing_model_for_request(
            provider="openai",
            request_model=request_model,
            response_model=response_model,
            fallback_model=model,
            service_tier=service_tier,
        )
    image_generation_usage_present = any(
        usage.image_generation_usage_present for usage in response_usages
    )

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
    row.update(extract_openai_tools(event_rows, request_payload))
    row["image_generation_usage_present"] = image_generation_usage_present
    row.update(extract_openai_skills(event_rows, request_payload))
    row.update(extract_openai_context(request_payload))
    row.update(
        empty_provider_config()
    )  # null defaults for both providers' config columns
    row.update(
        extract_openai_reasoning_config(request_payload)
    )  # overwrites only openai_* keys

    return _attach_response_pricing(row, response_usages)
