"""Shared pipeline-run health helpers for the LLM proxy processing example."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import Any

from meshagent.api.room_server_client import DatasetJson


DEFAULT_PIPELINE_RUNS_TABLE = "llm_pipeline_runs"
DEFAULT_FILE_STATUS_TABLE = "llm_feed_file_ingest_status"

PIPELINE_RUN_COLUMNS: list[tuple[str, str]] = [
    ("run_id", "text"),
    ("stage", "text"),
    ("status", "text"),
    ("started_at", "timestamp"),
    ("completed_at", "timestamp"),
    ("duration_ms", "int"),
    ("source_table", "text"),
    ("target_table", "text"),
    ("source_path", "text"),
    ("matched_files", "int"),
    ("processed_files", "int"),
    ("retained_files", "int"),
    ("deleted_files", "int"),
    ("already_missing_files", "int"),
    ("merged_rows", "int"),
    ("skipped_lines", "int"),
    ("matched_request_ids", "int"),
    ("processed_request_ids", "int"),
    ("merged_request_ids", "int"),
    ("failed_request_ids", "int"),
    ("error_message", "text"),
    ("details_json", "json"),
]

JSON_COLUMNS = {"details_json"}

FILE_STATUS_COLUMNS: list[tuple[str, str]] = [
    ("source_path", "text"),
    ("room_name", "text"),
    ("status", "text"),
    ("raw_path", "text"),
    ("retained_path", "text"),
    ("first_seen_at", "timestamp"),
    ("updated_at", "timestamp"),
    ("ingest_run_id", "text"),
    ("attempt_count", "int"),
    ("row_count", "int"),
    ("skipped_lines", "int"),
    ("last_error", "text"),
    ("details_json", "json"),
]


def create_pipeline_runs_table_columns_sql() -> str:
    return ",\n".join(
        f"{name} {column_type}" for name, column_type in PIPELINE_RUN_COLUMNS
    )


def create_file_status_table_columns_sql() -> str:
    return ",\n".join(
        f"{name} {column_type}" for name, column_type in FILE_STATUS_COLUMNS
    )


def utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def duration_ms(started_at: datetime, completed_at: datetime) -> int:
    return int((completed_at - started_at).total_seconds() * 1000)


def pipeline_run_id(stage: str, supplied_id: str | None = None) -> str:
    if supplied_id:
        return f"{stage}:{supplied_id}"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{stage}:{stamp}"


def pipeline_run_record(
    *,
    run_id: str,
    stage: str,
    status: str,
    started_at: datetime,
    completed_at: datetime,
    source_table: str | None = None,
    target_table: str | None = None,
    source_path: str | None = None,
    error_message: str | None = None,
    details: dict[str, Any] | None = None,
    **metrics: int | None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "run_id": run_id,
        "stage": stage,
        "status": status,
        "started_at": started_at,
        "completed_at": completed_at,
        "duration_ms": duration_ms(started_at, completed_at),
        "source_table": source_table,
        "target_table": target_table,
        "source_path": source_path,
        "error_message": error_message,
        "details_json": details or {},
    }
    for name, _column_type in PIPELINE_RUN_COLUMNS:
        if name not in row:
            row[name] = metrics.get(name)
    return row


def pipeline_heartbeat_record(
    *,
    run_id: str,
    stage: str,
    phase: str,
    started_at: datetime,
    source_table: str | None = None,
    target_table: str | None = None,
    source_path: str | None = None,
    status: str = "running",
    error_message: str | None = None,
    details: dict[str, Any] | None = None,
    **metrics: int | None,
) -> dict[str, Any]:
    now = utc_now_naive()
    heartbeat_details = {
        "phase": phase,
        "last_heartbeat_at": now.isoformat(),
        **(details or {}),
    }
    return pipeline_run_record(
        run_id=run_id,
        stage=stage,
        status=status,
        started_at=started_at,
        completed_at=now,
        source_table=source_table,
        target_table=target_table,
        source_path=source_path,
        error_message=error_message,
        details=heartbeat_details,
        **metrics,
    )


def file_status_record(
    *,
    source_path: str,
    status: str,
    raw_path: str | None,
    retained_path: str | None = None,
    room_name: str | None = None,
    first_seen_at: datetime | None = None,
    updated_at: datetime | None = None,
    ingest_run_id: str | None = None,
    attempt_count: int | None = None,
    row_count: int | None = None,
    skipped_lines: int | None = None,
    last_error: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = updated_at or utc_now_naive()
    row: dict[str, Any] = {
        "source_path": source_path,
        "room_name": room_name,
        "status": status,
        "raw_path": raw_path,
        "retained_path": retained_path,
        "first_seen_at": first_seen_at or now,
        "updated_at": now,
        "ingest_run_id": ingest_run_id,
        "attempt_count": attempt_count,
        "row_count": row_count,
        "skipped_lines": skipped_lines,
        "last_error": last_error,
        "details_json": details or {},
    }
    return row


def dataset_record(row: dict[str, Any]) -> dict[str, Any]:
    converted = {}
    for key, value in row.items():
        if key in JSON_COLUMNS:
            converted[key] = DatasetJson(value)
        else:
            converted[key] = value
    return converted


async def record_pipeline_run(
    client: Any,
    *,
    table: str | None,
    row: dict[str, Any],
) -> None:
    if not table:
        return
    try:
        await client.datasets.merge(
            table=table,
            on="run_id",
            records=[dataset_record(row)],
        )
    except Exception as exc:  # pragma: no cover - best-effort operational metadata.
        compact_row = {k: v for k, v in row.items() if k != "details_json"}
        print(
            "warning: failed to record pipeline run "
            f"{json.dumps(compact_row, default=str)}: {type(exc).__name__}: {exc}",
            flush=True,
        )


async def record_file_status(
    client: Any,
    *,
    table: str | None,
    row: dict[str, Any],
) -> None:
    if not table:
        return
    try:
        await client.datasets.merge(
            table=table,
            on="source_path",
            records=[dataset_record(row)],
        )
    except Exception as exc:  # pragma: no cover - best-effort operational metadata.
        compact_row = {k: v for k, v in row.items() if k != "details_json"}
        print(
            "warning: failed to record file ingest status "
            f"{json.dumps(compact_row, default=str)}: {type(exc).__name__}: {exc}",
            flush=True,
        )


async def record_file_statuses(
    client: Any,
    *,
    table: str | None,
    rows: list[dict[str, Any]],
) -> None:
    if not table or not rows:
        return
    try:
        await client.datasets.merge(
            table=table,
            on="source_path",
            records=[dataset_record(row) for row in rows],
        )
    except Exception as exc:  # pragma: no cover - best-effort operational metadata.
        print(
            "warning: failed to record file ingest status batch "
            f"({len(rows)} rows): {type(exc).__name__}: {exc}",
            flush=True,
        )
