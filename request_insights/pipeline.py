"""Request insight extraction pipeline."""

from __future__ import annotations

from meshagent.api.room_server_client import DatasetJson

from .providers import (
    anthropic_messages,
    openai_audio_transcriptions,
    openai_chat_completions,
    openai_realtime,
    openai_responses,
    unsupported,
)
from .schema import (
    JSON_COLUMNS,
    REQUEST_INSIGHTS_COLUMNS,
    Extractor,
    Row,
    create_table_columns_sql,
)


EXTRACTORS: dict[tuple[str, str], Extractor] = {
    ("openai", "/v1/responses"): openai_responses.extract,
    ("openai", "/v1/chat/completions"): openai_chat_completions.extract,
    ("openai", "/v1/audio/transcriptions"): openai_audio_transcriptions.extract,
    ("openai", "/v1/realtime"): openai_realtime.extract,
    ("anthropic", "/v1/messages"): anthropic_messages.extract,
}


def choose_extractor(rows: list[Row]) -> Extractor | None:
    for row in rows:
        key = (row.get("provider"), row.get("api_path"))
        extractor = EXTRACTORS.get(key)
        if extractor:
            return extractor
    return None


def process_request(rows: list[Row]) -> Row:
    if not rows:
        raise ValueError("cannot process an empty request_id group")
    extractor = choose_extractor(rows)
    row = extractor(rows) if extractor else unsupported.extract(rows)
    return {name: row.get(name) for name, _ in REQUEST_INSIGHTS_COLUMNS}


def dataset_record(row: Row) -> Row:
    return {
        key: DatasetJson(value) if key in JSON_COLUMNS else value
        for key, value in row.items()
    }


__all__ = [
    "EXTRACTORS",
    "REQUEST_INSIGHTS_COLUMNS",
    "choose_extractor",
    "create_table_columns_sql",
    "dataset_record",
    "process_request",
]
