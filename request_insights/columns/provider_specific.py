"""Provider-specific configuration columns.

Each extractor returns ONLY its own provider's keys. The opposite provider's
columns stay null on the row (filled by `empty_provider_config()` when the
matching extractor doesn't run) — `null` means "doesn't apply to this
provider", which is more honest than `False` (which would imply "we checked
and it's disabled").
"""

from __future__ import annotations

from ..helpers import int_or_none
from ..schema import JsonObject, Row


def empty_provider_config() -> Row:
    """Default values for every provider-specific config column. The pipeline
    starts with this and then the matching extractor overwrites only its own
    provider's keys."""
    return {
        "openai_reasoning_effort": None,
        "openai_reasoning_summary_enabled": None,
        "anthropic_thinking_enabled": None,
        "anthropic_thinking_budget_tokens": None,
    }


def extract_openai_reasoning_config(request_payload: JsonObject | None) -> Row:
    reasoning = (request_payload or {}).get("reasoning") or {}
    if not isinstance(reasoning, dict):
        reasoning = {}
    return {
        "openai_reasoning_effort": reasoning.get("effort"),
        "openai_reasoning_summary_enabled": bool(reasoning.get("summary")),
    }


def extract_anthropic_thinking_config(request_payload: JsonObject | None) -> Row:
    thinking = (request_payload or {}).get("thinking") or {}
    if not isinstance(thinking, dict):
        thinking = {}
    return {
        "anthropic_thinking_enabled": thinking.get("type") in {"enabled", "adaptive"},
        "anthropic_thinking_budget_tokens": int_or_none(thinking.get("budget_tokens")),
    }
