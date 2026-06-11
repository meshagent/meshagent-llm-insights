"""Error extraction for request-level insights."""

from __future__ import annotations

from typing import Any

from ..helpers import decode_payload, event_data
from ..schema import JsonObject, Row


def extract_error(
    *,
    event_rows: list[Row],
    status_code: Any,
    terminal_payload: JsonObject | None,
) -> tuple[bool, str | None, str | None, int | None]:
    for index, row in enumerate(event_rows):
        event_type = row.get("provider_event_type")
        if event_type == "error":
            err = event_data(decode_payload(row)).get("error") or {}
            if isinstance(err, dict):
                return (
                    True,
                    err.get("code") or err.get("type"),
                    str(err.get("message") or "")[:500] or None,
                    index,
                )
        if event_type == "response.failed":
            data = event_data(decode_payload(row))
            err = (data.get("response") or {}).get("error") or {}
            if isinstance(err, dict):
                return (
                    True,
                    err.get("code") or err.get("type"),
                    str(err.get("message") or "")[:500] or None,
                    index,
                )

    if isinstance(terminal_payload, dict):
        err = terminal_payload.get("error")
        if isinstance(err, dict):
            return (
                True,
                err.get("code") or err.get("type"),
                str(err.get("message") or "")[:500] or None,
                None,
            )

    if isinstance(status_code, int) and status_code >= 400:
        return True, f"http_{status_code}", None, None
    return False, None, None, None
