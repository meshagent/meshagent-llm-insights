"""Identity, timing, and completeness columns."""

from __future__ import annotations

from hashlib import md5

from ..helpers import (
    compute_day,
    compute_latency_ms,
    derive_client_family,
    processed_at,
    split_rows,
)
from ..schema import JsonObject, Row
from .errors import extract_error


def _source_line_number_sort_key(row: Row) -> tuple[bool, int]:
    value = row.get("source_line_number")
    if isinstance(value, int):
        return False, value
    return True, 0


def source_fingerprint(rows: list[Row]) -> str:
    parts: list[str] = []
    for row in sorted(
        rows,
        key=lambda item: (
            str(item.get("event_timestamp") or ""),
            _source_line_number_sort_key(item),
            str(item.get("event_id") or ""),
        ),
    ):
        parts.append(
            ":".join(
                [
                    str(row.get("event_id") or ""),
                    str(row.get("raw_event_hash") or ""),
                    str(row.get("payload_hash") or ""),
                    "1" if row.get("payload_json_text") is not None else "0",
                ]
            )
        )
    return md5("|".join(parts).encode("utf-8")).hexdigest()


def base_row(
    *,
    rows: list[Row],
    provider: str | None,
    api_path_supported: bool,
    request_payload_source: str | None,
    model: str | None,
    billing_model: str | None,
    service_tier: str | None,
    terminal_row: Row | None,
    terminal_payload: JsonObject | None,
) -> Row:
    first = rows[0]
    identity = next(
        (
            row
            for row in rows
            if row.get("provider") == provider and row.get("api_path")
        ),
        first,
    )
    request_rows, event_rows, response_rows = split_rows(rows)
    request_at = first.get("event_timestamp")
    response_at = (terminal_row or {}).get("event_timestamp")
    saw_initial_request = request_payload_source is not None
    saw_terminal_event = terminal_row is not None
    status_code = (terminal_row or {}).get("status_code") or first.get("status_code")

    had_error, error_type, error_message, error_event_index = extract_error(
        event_rows=event_rows,
        status_code=status_code,
        terminal_payload=terminal_payload,
    )

    return {
        "request_id": first.get("request_id"),
        "provider": provider,
        "api_host": identity.get("api_host") or first.get("api_host"),
        "api_path": identity.get("api_path") or first.get("api_path"),
        "api_path_supported": api_path_supported,
        "model": model,
        "billing_model": billing_model,
        "service_tier": service_tier,
        "project_id": identity.get("project_id") or first.get("project_id"),
        "room_name": identity.get("room_name") or first.get("room_name"),
        "participant_name": identity.get("participant_name")
        or first.get("participant_name"),
        "user_agent": identity.get("user_agent") or first.get("user_agent"),
        "client_family": derive_client_family(
            identity.get("user_agent") or first.get("user_agent")
        ),
        "request_at": request_at,
        "response_at": response_at,
        "latency_ms": compute_latency_ms(request_at, response_at),
        "day": compute_day(request_at),
        "processed_at": processed_at(),
        "saw_initial_request": saw_initial_request,
        "saw_terminal_event": saw_terminal_event,
        "is_complete": saw_initial_request and saw_terminal_event,
        "event_count": len(rows),
        "stream_event_count": len(event_rows),
        "request_row_count": len(request_rows),
        "response_row_count": len(response_rows),
        "source_fingerprint": source_fingerprint(rows),
        "status_code": status_code,
        "had_error": had_error,
        "error_type": error_type,
        "error_message": error_message,
        "error_event_index": error_event_index,
    }
