"""Shared helpers for request insight extraction and batching."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from meshagent.llm_proxy.usage import resolve_usage_model

from .schema import JsonObject, Row


TIER_SUFFIXES = ("_long", "_flex", "_priority")

# `day` is bucketed in UTC so it matches the Studio / Accounts usage API,
# which groups by `toStartOfInterval(time, INTERVAL 1 DAY)` against the
# UTC `time` column in ClickHouse. Override via `LLM_INSIGHTS_DAY_TZ` only
# when you specifically want a local-time bucket and accept that it will
# no longer line up with Studio's daily totals.
DEFAULT_DAY_TZ = "UTC"

OPENAI_BILLING_MODEL_ALIASES = {
    "gpt-5.5": "gpt-5.5-2026-04-23",
    "gpt-5.4": "gpt-5.4-2026-03-05",
    "gpt-5.4-mini": "gpt-5.4-mini-2026-03-17",
    "gpt-5.4-nano": "gpt-5.4-nano-2026-03-17",
}


@cache
def day_tz() -> ZoneInfo:
    name = os.environ.get("LLM_INSIGHTS_DAY_TZ", DEFAULT_DAY_TZ)
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_DAY_TZ)


def validate_table_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"invalid dataset table name: {name!r}")
    return name


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def sql_in(values: Iterable[str]) -> str:
    return ", ".join(sql_literal(value) for value in values)


def decode_payload(row: Mapping[str, Any] | None) -> JsonObject | None:
    if row is None:
        return None
    text = row.get("payload_json_text")
    if isinstance(text, str) and text:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None

    payload = row.get("payload_json")
    return payload if isinstance(payload, dict) else None


def event_data(payload: JsonObject | None) -> JsonObject:
    if isinstance(payload, dict) and "data" in payload and "event" in payload:
        data = payload.get("data")
        return data if isinstance(data, dict) else {}
    return payload or {}


def is_openai_request_payload_informative(payload: JsonObject | None) -> bool:
    if not isinstance(payload, dict):
        return False
    useful_keys = {
        "model",
        "input",
        "instructions",
        "tools",
        "reasoning",
        "service_tier",
        "max_output_tokens",
        "previous_response_id",
        "prompt_cache_key",
        "client_metadata",
        "metadata",
    }
    return any(key in payload for key in useful_keys)


def int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    return None


def sum_ints(*values: int | None) -> int | None:
    present = [value for value in values if isinstance(value, int)]
    if not present:
        return None
    return sum(present)


def to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None
    return None


def compute_latency_ms(request_at: Any, response_at: Any) -> int | None:
    start = to_datetime(request_at)
    end = to_datetime(response_at)
    if start is None or end is None:
        return None
    delta = (end - start).total_seconds() * 1000.0
    return int(delta) if delta >= 0 else None


def compute_day(request_at: Any) -> datetime.date | None:
    """UTC-day bucket that matches Studio / Accounts daily aggregates.

    `request_at` is UTC; `day` is the UTC calendar date so totals can be
    compared one-to-one against the Studio LLM proxy usage API (which groups
    by `toStartOfInterval(time, INTERVAL 1 DAY)` in UTC). Override via the
    ``LLM_INSIGHTS_DAY_TZ`` env var if you want local-day buckets instead.
    """
    parsed = to_datetime(request_at)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(day_tz()).date()


def processed_at() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def strip_suffixes(token_type: str) -> str:
    changed = True
    while changed:
        changed = False
        for suffix in TIER_SUFFIXES:
            if token_type.endswith(suffix):
                token_type = token_type[: -len(suffix)]
                changed = True
    return token_type


def derive_client_family(user_agent: str | None) -> str:
    if not user_agent:
        return "unknown"
    ua = user_agent.lower()
    if "codex" in ua:
        return "codex"
    if "claude-cli" in ua or "claude-code" in ua:
        return "claude_code"
    if "cursor" in ua:
        return "cursor"
    if ua.startswith("meshagent/"):
        return "meshagent_sdk"
    if "openai/python" in ua or "anthropic-sdk" in ua:
        return "external_sdk"
    return "unknown"


def split_rows(rows: list[Row]) -> tuple[list[Row], list[Row], list[Row]]:
    request_rows = [row for row in rows if row.get("metadata_type") == "request"]
    event_rows = [row for row in rows if row.get("metadata_type") == "event"]
    response_rows = [row for row in rows if row.get("metadata_type") == "response"]
    return request_rows, event_rows, response_rows


def text_or_none(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def row_model(
    rows: Iterable[Row],
    *,
    provider_event_types: set[str] | None = None,
) -> str | None:
    for row in rows:
        if provider_event_types is not None:
            event_type = row.get("provider_event_type")
            if (
                not isinstance(event_type, str)
                or event_type not in provider_event_types
            ):
                continue
        model = text_or_none(row.get("model"))
        if model is not None:
            return model
    return None


def billing_model_for_request(
    *,
    provider: str,
    request_model: str | None,
    response_model: str | None,
    fallback_model: str | None,
    service_tier: str | None = None,
) -> str | None:
    """Resolve the model key using the same preference order as billing."""
    resolved = resolve_usage_model(
        provider=provider,
        response_model=response_model or fallback_model,
        request_model=request_model,
        service_tier=service_tier,
    )
    if provider == "openai" and isinstance(resolved, str):
        return OPENAI_BILLING_MODEL_ALIASES.get(resolved, resolved)
    return resolved


def chunked[T](items: list[T], size: int) -> Iterable[list[T]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]
