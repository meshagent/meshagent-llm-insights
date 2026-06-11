"""Token normalization columns."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..helpers import int_or_none, strip_suffixes, sum_ints
from ..schema import JsonObject, Row


INPUT_LINE_ITEM_TYPES = {
    "input_tokens",
    "cached_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "image_input_tokens",
    "image_cached_tokens",
    "audio_input_tokens",
    "audio_cached_tokens",
}
OUTPUT_LINE_ITEM_TYPES = {
    "output_tokens",
    "reasoning_tokens",
    "image_output_tokens",
    "audio_output_tokens",
}
UNCACHED_INPUT_TOKEN_TYPES = {
    "input_tokens",
    "image_input_tokens",
    "audio_input_tokens",
}
CACHED_INPUT_TOKEN_TYPES = {
    "cached_tokens",
    "cache_read_input_tokens",
    "image_cached_tokens",
    "audio_cached_tokens",
}
CACHE_CREATION_TOKEN_TYPES = {"cache_creation_input_tokens"}
OUTPUT_TOKEN_TYPES = {"output_tokens", "image_output_tokens", "audio_output_tokens"}
REASONING_TOKEN_TYPES = {"reasoning_tokens"}


def sum_usage_types(tokens: Mapping[str, float], base_types: set[str]) -> int | None:
    total = 0.0
    found = False
    for token_type, quantity in tokens.items():
        if strip_suffixes(token_type) in base_types:
            total += float(quantity)
            found = True
    return int(total) if found else None


def extract_openai_reasoning_tokens(
    provider_usage: JsonObject,
    preprocessed_usage: Mapping[str, float],
) -> int | None:
    for details_key in (
        "output_token_details",
        "output_tokens_details",
        "completion_tokens_details",
    ):
        details = provider_usage.get(details_key)
        if isinstance(details, dict):
            reasoning_tokens = int_or_none(details.get("reasoning_tokens"))
            if reasoning_tokens is not None:
                return reasoning_tokens

    reasoning_tokens = int_or_none(provider_usage.get("reasoning_tokens"))
    if reasoning_tokens is not None:
        return reasoning_tokens

    return sum_usage_types(preprocessed_usage, REASONING_TOKEN_TYPES)


def has_usage_numbers(usage: Mapping[str, Any]) -> bool:
    for value in usage.values():
        if isinstance(value, int | float) and not isinstance(value, bool):
            return True
        if isinstance(value, dict) and has_usage_numbers(value):
            return True
        if isinstance(value, list | tuple):
            for item in value:
                if isinstance(item, dict) and has_usage_numbers(item):
                    return True
    return False


def empty_token_payload(*, cost_status: str, usage_present: bool | None = False) -> Row:
    return {
        "usage_present": usage_present,
        "total_input_tokens": None,
        "non_cached_input_tokens": None,
        "cached_input_tokens": None,
        "cache_creation_input_tokens": None,
        "total_output_tokens": None,
        "non_reasoning_output_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
        "cached_input_share": None,
        "provider_usage_json": {},
        "preprocessed_usage_json": {},
        "pricing_available": False,
        "cost_status": cost_status,
        "total_cost_usd": None,
        "input_cost_usd": None,
        "output_cost_usd": None,
        "surcharge_usd": None,
        "other_cost_usd": None,
        "pricing_line_items_json": [],
    }


def token_payload_from_preprocessed_usage(
    *,
    provider: str,
    provider_usage: JsonObject,
    preprocessed_usage: Mapping[str, float] | None,
) -> Row:
    usage_present = has_usage_numbers(provider_usage)
    if preprocessed_usage is None:
        preprocessed_usage = {}

    non_cached_input_tokens = sum_usage_types(
        preprocessed_usage, UNCACHED_INPUT_TOKEN_TYPES
    )
    cached_input_tokens = sum_usage_types(preprocessed_usage, CACHED_INPUT_TOKEN_TYPES)
    cache_creation_input_tokens = sum_usage_types(
        preprocessed_usage, CACHE_CREATION_TOKEN_TYPES
    )
    total_output_tokens = sum_usage_types(preprocessed_usage, OUTPUT_TOKEN_TYPES)
    reasoning_tokens = (
        extract_openai_reasoning_tokens(provider_usage, preprocessed_usage)
        if provider == "openai"
        else None
    )

    raw_output = int_or_none(provider_usage.get("output_tokens"))
    if total_output_tokens is None and raw_output is not None:
        total_output_tokens = raw_output
    if usage_present:
        non_cached_input_tokens = non_cached_input_tokens or 0
        cached_input_tokens = cached_input_tokens or 0
        cache_creation_input_tokens = cache_creation_input_tokens or 0
        total_output_tokens = total_output_tokens or 0
        reasoning_tokens = reasoning_tokens or 0

    total_input_tokens = sum_ints(
        non_cached_input_tokens, cached_input_tokens, cache_creation_input_tokens
    )
    if isinstance(total_output_tokens, int) and isinstance(reasoning_tokens, int):
        reasoning_tokens = min(reasoning_tokens, total_output_tokens)
    non_reasoning_output_tokens = (
        max(0, total_output_tokens - reasoning_tokens)
        if isinstance(total_output_tokens, int) and isinstance(reasoning_tokens, int)
        else None
    )
    total_tokens = (
        total_input_tokens + total_output_tokens
        if isinstance(total_input_tokens, int) and isinstance(total_output_tokens, int)
        else None
    )
    cached_input_share = (
        cached_input_tokens / total_input_tokens
        if isinstance(cached_input_tokens, int)
        and isinstance(total_input_tokens, int)
        and total_input_tokens > 0
        else None
    )

    return {
        "usage_present": usage_present,
        "total_input_tokens": total_input_tokens,
        "non_cached_input_tokens": non_cached_input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "total_output_tokens": total_output_tokens,
        "non_reasoning_output_tokens": non_reasoning_output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
        "cached_input_share": cached_input_share,
        "provider_usage_json": provider_usage,
        "preprocessed_usage_json": dict(preprocessed_usage),
    }
