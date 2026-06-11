"""Billing-matched cost extraction."""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from meshagent.llm_proxy.pricing import (
    UsagePricingLineItem,
    build_usage_pricing_line_items,
    is_pricing_available,
    preprocess,
)
from meshagent.llm_proxy.usage import ModelUsage

from ..helpers import strip_suffixes
from ..schema import JsonObject, Row
from .tokens import (
    INPUT_LINE_ITEM_TYPES,
    OUTPUT_LINE_ITEM_TYPES,
    empty_token_payload,
    has_usage_numbers,
    token_payload_from_preprocessed_usage,
)


NO_BILLABLE_USAGE_HINT = "_no_billable_usage_expected"


def classify_line_item_type(item_type: str) -> Literal["input", "output", "other"]:
    base_type = strip_suffixes(item_type)
    if base_type in INPUT_LINE_ITEM_TYPES:
        return "input"
    if base_type in OUTPUT_LINE_ITEM_TYPES:
        return "output"
    return "other"


def _missing_usage_status(row: Row) -> str:
    if row.get("had_error") or row.pop(NO_BILLABLE_USAGE_HINT, False):
        return "no_billable_usage"
    return "usage_missing"


def _pricing_usage(tokens: dict[str, float]) -> dict[str, float]:
    """Return usage in the shape MeshAgent pricing should receive.

    OpenAI reasoning tokens are a breakdown of output tokens in Responses and
    Chat Completions usage. Keeping both output_tokens and reasoning_tokens in
    the pricing input double counts them, so insights preserve reasoning as a
    diagnostic column but exclude it from line-item pricing when output_tokens
    is present.
    """

    if "output_tokens" not in tokens:
        return dict(tokens)
    return {
        key: value
        for key, value in tokens.items()
        if key
        not in {
            "reasoning_tokens",
            "reasoning_tokens_flex",
            "reasoning_tokens_priority",
        }
    }


def attach_pricing(row: Row, *, provider_usage: JsonObject) -> Row:
    provider = row.get("provider")
    model = row.get("billing_model") or row.get("model")
    service_tier = row.get("service_tier")

    if not row.get("api_path_supported"):
        row.update(empty_token_payload(cost_status="unsupported_api_path"))
        return row

    if not isinstance(provider, str) or not isinstance(model, str):
        row.update(empty_token_payload(cost_status=_missing_usage_status(row)))
        return row

    pricing_available = is_pricing_available(
        provider=provider,
        model=model,
        service_tier=service_tier if isinstance(service_tier, str) else None,
    )
    if not has_usage_numbers(provider_usage):
        row.update(empty_token_payload(cost_status=_missing_usage_status(row)))
        row["pricing_available"] = pricing_available
        return row

    preprocessed_usage = preprocess(
        provider=provider,
        model=model,
        usage=provider_usage,
        service_tier=service_tier if isinstance(service_tier, str) else None,
    )
    row.update(
        token_payload_from_preprocessed_usage(
            provider_usage=provider_usage,
            provider=provider,
            preprocessed_usage=preprocessed_usage,
        )
    )

    if preprocessed_usage is None or not pricing_available:
        row.update(
            {
                "pricing_available": pricing_available,
                "cost_status": "pricing_unavailable",
                "total_cost_usd": None,
                "input_cost_usd": None,
                "output_cost_usd": None,
                "surcharge_usd": None,
                "other_cost_usd": None,
                "pricing_line_items_json": [],
            }
        )
        return row

    pricing_usage = _pricing_usage(preprocessed_usage)
    line_items = build_usage_pricing_line_items(
        provider=provider,
        model=model,
        usage=pricing_usage,
    )
    if pricing_usage != preprocessed_usage:
        row.update(
            token_payload_from_preprocessed_usage(
                provider_usage=provider_usage,
                provider=provider,
                preprocessed_usage=pricing_usage,
            )
        )
    row.update(
        cost_payload_from_line_items(
            line_items=line_items,
            pricing_available=pricing_available,
        )
    )
    return row


def cost_payload_from_line_items(
    *,
    line_items: list[UsagePricingLineItem],
    pricing_available: bool,
) -> Row:
    subtotal_items = [item for item in line_items if not item.is_surcharge]
    total_cost = sum(item.amount for item in line_items)
    input_cost = sum(
        item.amount
        for item in subtotal_items
        if classify_line_item_type(item.type) == "input"
    )
    output_cost = sum(
        item.amount
        for item in subtotal_items
        if classify_line_item_type(item.type) == "output"
    )
    other_cost = sum(
        item.amount
        for item in subtotal_items
        if classify_line_item_type(item.type) == "other"
    )
    surcharge = sum(item.amount for item in line_items if item.is_surcharge)
    return {
        "pricing_available": pricing_available,
        "cost_status": "priced" if line_items else "pricing_unavailable",
        "total_cost_usd": total_cost if line_items else None,
        "input_cost_usd": input_cost if line_items else None,
        "output_cost_usd": output_cost if line_items else None,
        "surcharge_usd": surcharge if line_items else None,
        "other_cost_usd": other_cost if line_items else None,
        "pricing_line_items_json": [asdict(item) for item in line_items],
    }


def pricing_unavailable_payload(*, pricing_available: bool) -> Row:
    return {
        "pricing_available": pricing_available,
        "cost_status": "pricing_unavailable",
        "total_cost_usd": None,
        "input_cost_usd": None,
        "output_cost_usd": None,
        "surcharge_usd": None,
        "other_cost_usd": None,
        "pricing_line_items_json": [],
    }


def attach_model_usages(row: Row, *, model_usages: list[ModelUsage]) -> Row:
    if not row.get("api_path_supported"):
        row.update(empty_token_payload(cost_status="unsupported_api_path"))
        return row

    if not model_usages:
        row.update(empty_token_payload(cost_status=_missing_usage_status(row)))
        return row

    merged_usage: dict[str, float] = {}
    model_usage_entries = []
    line_items: list[UsagePricingLineItem] = []
    pricing_available = True
    for usage in model_usages:
        model_usage_entries.append(
            {
                "provider": usage.provider,
                "model": usage.model,
                "usage": dict(usage.tokens),
            }
        )
        pricing_available = pricing_available and is_pricing_available(
            provider=usage.provider,
            model=usage.model,
            service_tier=None,
        )
        pricing_tokens = _pricing_usage(dict(usage.tokens))
        line_items.extend(
            build_usage_pricing_line_items(
                provider=usage.provider,
                model=usage.model,
                usage=pricing_tokens,
            )
        )
        for key, value in pricing_tokens.items():
            merged_usage[key] = merged_usage.get(key, 0.0) + float(value)

    provider_usage = {"model_usages": model_usage_entries}
    row.update(
        token_payload_from_preprocessed_usage(
            provider=str(row.get("provider") or model_usages[0].provider),
            provider_usage=provider_usage,
            preprocessed_usage=merged_usage,
        )
    )
    if not pricing_available:
        row.update(pricing_unavailable_payload(pricing_available=pricing_available))
        return row

    row.update(
        cost_payload_from_line_items(
            line_items=line_items,
            pricing_available=pricing_available,
        )
    )
    return row
