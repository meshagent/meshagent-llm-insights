"""Ingest raw LLM feed JSONL rows into a room dataset.

This path supports both mounted room storage and direct MeshAgent storage API
access. It reads LLM feed JSONL files, maps each JSONL line to one
`llm_feed_events` row, and merges batches into the room dataset on `event_id`.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
import sys
from typing import Any, TypeVar

from meshagent.api import RoomClient, RoomException, WebSocketClientProtocol
from meshagent.api.room_server_client import DatasetJson

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llm_insights.pipeline_health import (  # noqa: E402
    DEFAULT_FILE_STATUS_TABLE,
    DEFAULT_PIPELINE_RUNS_TABLE,
    create_file_status_table_columns_sql,
    create_pipeline_runs_table_columns_sql,
    file_status_record,
    pipeline_heartbeat_record,
    pipeline_run_id,
    pipeline_run_record,
    record_file_statuses,
    record_file_status,
    record_pipeline_run,
    utc_now_naive,
)

try:
    from .prepare_llm_feed_events import (
        JSON_COLUMNS,
        parse_jsonl_line,
        row_from_envelope,
    )
except ImportError:  # pragma: no cover - allows direct script execution in rooms.
    from prepare_llm_feed_events import (
        JSON_COLUMNS,
        parse_jsonl_line,
        row_from_envelope,
    )


T = TypeVar("T")
FILE_RETENTION_CHOICES = ("none", "delete", "retain")
STORAGE_ACCESS_CHOICES = ("filesystem", "direct")
FRESH_FILE_WRITE_MODE_CHOICES = ("merge", "insert")
DIRECT_STORAGE_OPERATION_CONCURRENCY = 8
DIRECT_STORAGE_OPERATION_TIMEOUT_SECONDS = 45
DIRECT_STORAGE_TRANSIENT_ATTEMPTS = 4
DIRECT_STORAGE_TRANSIENT_BACKOFF_SECONDS = 1.0
STALE_FILE_STATUS_RETRY_AFTER_SECONDS = 20 * 60
RETRY_FILE_STATUSES = {
    "seen",
    "downloading",
    "prepared",
    "merging",
    "merged",
    "retaining",
    "deleting",
    "failed",
}
JSONL_NAME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})T"
    r"(?P<hour>\d{2})_(?P<minute>\d{2})_\d{2}Z_[A-Za-z0-9]+\.jsonl$"
)


@dataclass
class PreparedFeedFile:
    path: Path
    source_feed_path: str
    rows: list[dict]
    skipped_lines: int
    hit_line_limit: bool = False


@dataclass
class RetainedFeedFile:
    retained_path: Path


@dataclass(frozen=True)
class StorageFeedFile:
    raw_path: str
    source_feed_path: str
    name: str
    retained_path: str | None = None
    attempt_count: int = 0
    first_seen_at: datetime | None = None


@dataclass
class PreparedStorageFeedFile:
    item: StorageFeedFile
    data: bytes
    rows: list[dict]
    skipped_lines: int


@dataclass(frozen=True)
class DownloadedStorageFeedFile:
    item: StorageFeedFile
    data: bytes | None


@dataclass(frozen=True)
class FinalizedStorageFeedFile:
    prepared_file: PreparedStorageFeedFile
    retained: int
    already_missing: int


def normalize_source_prefix(path: str) -> str:
    if not path.startswith("room://"):
        path = f"room://{path.strip('/')}"
    return path.rstrip("/")


def storage_path_join(*parts: str) -> str:
    return "/".join(part.strip("/") for part in parts if part.strip("/"))


def storage_prefix_from_room_uri(uri: str) -> str:
    prefix = "room://"
    if not uri.startswith(prefix):
        raise ValueError(f"expected room:// storage prefix, got {uri!r}")
    return uri.removeprefix(prefix).strip("/")


def direct_storage_source_feed_path(
    *,
    raw_path: str,
    raw_prefix: str,
    source_prefix: str,
) -> str:
    relative_path = raw_path.removeprefix(raw_prefix.strip("/")).strip("/")
    return f"{source_prefix}/{relative_path}" if relative_path else source_prefix


def direct_retained_source_feed_path(
    *, retained_path: str, retained_source_prefix: str
) -> str:
    retained_storage_prefix = storage_prefix_from_room_uri(retained_source_prefix)
    relative_path = retained_path.removeprefix(retained_storage_prefix).strip("/")
    return (
        f"{retained_source_prefix}/{relative_path}"
        if relative_path
        else retained_source_prefix
    )


def source_feed_path(file_path: Path, *, feed_dir: Path, source_prefix: str) -> str:
    relative_path = file_path.relative_to(feed_dir).as_posix()
    return f"{source_prefix}/{relative_path}"


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def filename_time_parts(name: str) -> tuple[str | None, str | None, str | None]:
    match = JSONL_NAME_RE.match(name)
    if match is None:
        return None, None, None
    day = match.group("date")
    hour = f"{day}T{match.group('hour')}"
    minute = f"{hour}:{match.group('minute')}"
    return day, hour, minute


def dated_folder_parts(path: str) -> tuple[str, str, str] | None:
    parts = Path(path).parts
    for index in range(len(parts) - 2):
        year, month, day = parts[index : index + 3]
        if (
            re.fullmatch(r"\d{4}", year)
            and re.fullmatch(r"\d{2}", month)
            and re.fullmatch(r"\d{2}", day)
        ):
            return year, month, day
    return None


def dated_folder_day(path: str) -> str | None:
    parts = dated_folder_parts(path)
    if parts is None:
        return None
    year, month, day = parts
    return f"{year}-{month}-{day}"


def date_parts_from_day(day: str) -> tuple[str, str, str]:
    year, month, day_of_month = day.split("-", 2)
    return year, month, day_of_month


def feed_path_date_parts(path: str) -> tuple[str, str, str] | None:
    day, _, _ = filename_time_parts(Path(path).name)
    if day is not None:
        return date_parts_from_day(day)
    folder_parts = dated_folder_parts(path)
    if folder_parts is not None:
        return folder_parts
    return None


def feed_path_day(path: str) -> str | None:
    parts = feed_path_date_parts(path)
    if parts is None:
        return None
    year, month, day = parts
    return f"{year}-{month}-{day}"


def retained_file_path(*, file_path: Path, retained_files_dir: Path) -> Path:
    day, _, _ = filename_time_parts(file_path.name)
    if day is None:
        raise ValueError(
            "retain file mode requires feed file names to start with "
            f"YYYY-MM-DDT..., got {file_path.name!r}"
        )
    year, month, day_of_month = date_parts_from_day(day)
    return retained_files_dir / year / month / day_of_month / file_path.name


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def sql_in(values: Iterable[str]) -> str:
    return ", ".join(sql_literal(value) for value in values)


def is_not_found_error(exc: Exception) -> bool:
    return "not found:" in str(exc).lower()


def is_transient_storage_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    message = str(exc).lower()
    if re.search(r"status=(429|5\d\d)", message):
        return True
    return any(
        phrase in message
        for phrase in [
            "temporarily unavailable",
            "deadline exceeded",
            "timed out",
            "timeout",
            "connection reset",
        ]
    )


async def run_direct_storage_operation(
    *,
    operation_name: str,
    path: str,
    operation: Callable[[], Awaitable[T]],
) -> T:
    for attempt in range(1, DIRECT_STORAGE_TRANSIENT_ATTEMPTS + 1):
        try:
            return await asyncio.wait_for(
                operation(),
                timeout=DIRECT_STORAGE_OPERATION_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            should_retry = (
                attempt < DIRECT_STORAGE_TRANSIENT_ATTEMPTS
                and is_transient_storage_error(exc)
            )
            if not should_retry:
                raise
            delay = DIRECT_STORAGE_TRANSIENT_BACKOFF_SECONDS * 2 ** (attempt - 1)
            print(
                "warning: transient storage "
                f"{operation_name} failed for {path} "
                f"(attempt {attempt}/{DIRECT_STORAGE_TRANSIENT_ATTEMPTS}): "
                f"{type(exc).__name__}: {exc}; retrying in {delay:g}s",
                flush=True,
            )
            if delay > 0:
                await asyncio.sleep(delay)
    raise RuntimeError(f"unreachable storage retry state for {operation_name} {path}")


def iter_feed_files(
    *,
    feed_dir: Path,
    date_prefix: str | None,
    recursive: bool,
) -> Iterable[Path]:
    pattern = "*.jsonl" if date_prefix is None else f"{date_prefix}*.jsonl"
    paths = feed_dir.rglob(pattern) if recursive else feed_dir.glob(pattern)
    for path in sorted(paths):
        if path.is_file():
            yield path


def chunked(items: list[T], size: int) -> Iterable[list[T]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


def list_feed_files(
    *,
    feed_dir: Path,
    date_prefix: str | None,
    limit_files: int | None,
    recursive: bool,
) -> list[Path]:
    files = []
    for path in iter_feed_files(
        feed_dir=feed_dir,
        date_prefix=date_prefix,
        recursive=recursive,
    ):
        if not path.name.endswith(".jsonl"):
            continue
        if date_prefix and not (
            path.name.startswith(date_prefix)
            or feed_path_day(path.as_posix()) == date_prefix
        ):
            continue
        files.append(path)
        if limit_files is not None and len(files) >= limit_files:
            break
    return files


def retained_files_for_dates(
    *, retained_files_dir: Path, dates: Iterable[str]
) -> list[Path]:
    files: list[Path] = []
    for day in sorted(set(dates)):
        year, month, day_of_month = date_parts_from_day(day)
        day_dir = retained_files_dir / year / month / day_of_month
        if not day_dir.is_dir():
            continue
        files.extend(sorted(path for path in day_dir.glob("*.jsonl") if path.is_file()))
    return files


def retained_rescan_dates(
    *, date_prefix: str | None, rescan_days: int, now: datetime | None = None
) -> list[str]:
    if date_prefix and re.match(r"^\d{4}-\d{2}-\d{2}$", date_prefix):
        return [date_prefix]
    if rescan_days <= 0:
        return []
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current_day = current.astimezone(UTC).date()
    return [
        (current_day - timedelta(days=offset)).isoformat()
        for offset in range(rescan_days)
    ]


def dataset_record(row: dict) -> dict:
    return {
        key: DatasetJson(value) if key in JSON_COLUMNS else value
        for key, value in row.items()
    }


def count_parseable_rows(file_path: Path) -> int:
    count = 0
    with file_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            if parse_jsonl_line(line) is not None:
                count += 1
    return count


def prepare_feed_file(
    *,
    file_path: Path,
    feed_dir: Path,
    source_prefix: str,
    source_feed_path_override: str | None = None,
    ingest_run_id: str,
    ingested_at: datetime,
    row_limit: int | None,
) -> PreparedFeedFile:
    rows: list[dict] = []
    skipped_lines = 0
    feed_path = source_feed_path_override or source_feed_path(
        file_path,
        feed_dir=feed_dir,
        source_prefix=source_prefix,
    )
    with file_path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            if row_limit is not None and len(rows) >= row_limit:
                return PreparedFeedFile(
                    path=file_path,
                    source_feed_path=feed_path,
                    rows=rows,
                    skipped_lines=skipped_lines,
                    hit_line_limit=True,
                )
            envelope = parse_jsonl_line(line)
            if envelope is None:
                skipped_lines += 1
                continue
            rows.append(
                dataset_record(
                    row_from_envelope(
                        envelope=envelope,
                        feed_path=feed_path,
                        file_name=file_path.name,
                        line_number=line_number,
                        ingest_run_id=ingest_run_id,
                        ingested_at=ingested_at,
                    )
                )
            )
    return PreparedFeedFile(
        path=file_path,
        source_feed_path=feed_path,
        rows=rows,
        skipped_lines=skipped_lines,
    )


def prepare_storage_feed_file(
    *,
    item: StorageFeedFile,
    data: bytes,
    ingest_run_id: str,
    ingested_at: datetime,
) -> PreparedStorageFeedFile:
    rows: list[dict] = []
    skipped_lines = 0
    text = data.decode("utf-8")
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        envelope = parse_jsonl_line(line)
        if envelope is None:
            skipped_lines += 1
            continue
        rows.append(
            dataset_record(
                row_from_envelope(
                    envelope=envelope,
                    feed_path=item.source_feed_path,
                    file_name=item.name,
                    line_number=line_number,
                    ingest_run_id=ingest_run_id,
                    ingested_at=ingested_at,
                )
            )
        )
    return PreparedStorageFeedFile(
        item=item,
        data=data,
        rows=rows,
        skipped_lines=skipped_lines,
    )


async def merge_batch(*, client: RoomClient, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    await client.datasets.merge(table=table, on="event_id", records=rows)


async def merge_rows_in_chunks(
    *,
    client: RoomClient,
    table: str,
    rows: list[dict],
    batch_size: int,
) -> None:
    for row_batch in chunked(rows, batch_size):
        await merge_batch(client=client, table=table, rows=row_batch)


async def insert_batch(*, client: RoomClient, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    await client.datasets.insert(table=table, records=rows)


async def insert_rows_in_chunks(
    *,
    client: RoomClient,
    table: str,
    rows: list[dict],
    batch_size: int,
) -> None:
    for row_batch in chunked(rows, batch_size):
        await insert_batch(client=client, table=table, rows=row_batch)


async def fetch_ingested_row_counts(
    *,
    client: RoomClient,
    source_table: str,
    source_paths: list[str],
) -> dict[str, int]:
    if not source_paths:
        return {}
    ingested_row_counts: dict[str, int] = {}
    for source_path_batch in chunked(source_paths, 500):
        table = await client.datasets.sql(
            query=f"""
                select source_feed_path, count(*) as row_count
                from {source_table}
                where source_feed_path in ({sql_in(source_path_batch)})
                group by source_feed_path
            """,
            tables=[source_table],
        )
        for row in table.to_pylist():
            source_path = row.get("source_feed_path")
            if not isinstance(source_path, str):
                continue
            ingested_row_counts[source_path] = int(row.get("row_count") or 0)
    return ingested_row_counts


async def delete_ingested_rows_for_source_paths(
    *,
    client: RoomClient,
    table: str,
    source_paths: list[str],
) -> None:
    for source_path_batch in chunked(source_paths, 500):
        await client.datasets.delete(
            table=table,
            where=f"source_feed_path in ({sql_in(source_path_batch)})",
        )


async def filter_incomplete_feed_files(
    *,
    client: RoomClient,
    source_table: str,
    files: list[Path],
    feed_dir: Path,
    source_prefix: str,
    skip_existing_source_paths: bool,
) -> tuple[list[Path], int, int]:
    if not files:
        return files, 0, 0
    source_paths_by_file = {
        file_path: source_feed_path(
            file_path,
            feed_dir=feed_dir,
            source_prefix=source_prefix,
        )
        for file_path in files
    }
    ingested_row_counts = await fetch_ingested_row_counts(
        client=client,
        source_table=source_table,
        source_paths=list(source_paths_by_file.values()),
    )
    incomplete_files: list[Path] = []
    skipped_complete_file_count = 0
    partial_file_count = 0
    for file_path, source_path in source_paths_by_file.items():
        ingested_row_count = ingested_row_counts.get(source_path, 0)
        if ingested_row_count <= 0:
            incomplete_files.append(file_path)
            continue
        if skip_existing_source_paths:
            skipped_complete_file_count += 1
            continue
        expected_row_count = count_parseable_rows(file_path)
        if ingested_row_count >= expected_row_count:
            skipped_complete_file_count += 1
            continue
        partial_file_count += 1
        incomplete_files.append(file_path)
    return incomplete_files, skipped_complete_file_count, partial_file_count


async def verify_source_table(*, client: RoomClient, source_table: str) -> None:
    await client.datasets.sql(
        query=f"select source_feed_path from {source_table} limit 0",
        tables=[source_table],
    )


def storage_path_from_source_feed_path(source_path: str, *, action: str) -> str:
    prefix = "room://"
    if not source_path.startswith(prefix):
        raise ValueError(f"{action} requires room:// source paths, got {source_path!r}")
    return source_path.removeprefix(prefix).strip("/")


async def delete_processed_files(
    *,
    client: RoomClient,
    prepared_files: list[PreparedFeedFile],
) -> tuple[int, int]:
    deleted_count = 0
    already_missing_count = 0
    for prepared_file in prepared_files:
        if prepared_file.skipped_lines:
            print(
                "not deleting "
                f"{prepared_file.source_feed_path}: "
                f"{prepared_file.skipped_lines} skipped lines"
            )
            continue
        storage_path = storage_path_from_source_feed_path(
            prepared_file.source_feed_path,
            action="delete file retention",
        )
        try:
            await client.storage.delete(path=storage_path)
        except RoomException as exc:
            if not is_not_found_error(exc):
                raise
            already_missing_count += 1
            print(
                "source file already missing after merge: "
                f"{prepared_file.source_feed_path}"
            )
            continue
        deleted_count += 1
    return deleted_count, already_missing_count


def move_files_to_retained_dir(
    *,
    files: list[Path],
    retained_files_dir: Path,
    dry_run: bool,
) -> list[RetainedFeedFile]:
    retained_files: list[RetainedFeedFile] = []
    for file_path in files:
        destination = retained_file_path(
            file_path=file_path,
            retained_files_dir=retained_files_dir,
        )
        if destination.exists() and destination != file_path:
            raise SystemExit(
                "retained destination already exists; refusing to overwrite: "
                f"{destination}"
            )
        retained_files.append(
            RetainedFeedFile(
                retained_path=destination,
            )
        )
        if dry_run:
            print(f"would retain {file_path} -> {destination}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        file_path.rename(destination)
    return retained_files


def retained_source_feed_path(
    *,
    file_path: Path,
    retained_files_dir: Path,
    retained_source_prefix: str,
) -> str:
    destination = retained_file_path(
        file_path=file_path,
        retained_files_dir=retained_files_dir,
    )
    return source_feed_path(
        destination,
        feed_dir=retained_files_dir,
        source_prefix=retained_source_prefix,
    )


def storage_retained_path(*, raw_path: str, retained_prefix: str) -> str:
    date_parts = feed_path_date_parts(raw_path)
    if date_parts is None:
        raise ValueError(
            "retain file mode requires feed file names to start with "
            f"YYYY-MM-DDT... or to live under YYYY/MM/DD folders, got {raw_path!r}"
        )
    year, month, day = date_parts
    return storage_path_join(retained_prefix, year, month, day, Path(raw_path).name)


async def list_storage_feed_files(
    *,
    client: RoomClient,
    raw_prefix: str,
    retained_prefix: str | None,
    source_prefix: str,
    retained_source_prefix: str,
    date_prefix: str | None,
    recursive: bool,
    limit_files: int | None,
) -> list[StorageFeedFile]:
    files: list[StorageFeedFile] = []
    pending_dirs = [raw_prefix.strip("/")]
    while pending_dirs:
        current_prefix = pending_dirs.pop(0)
        entries = await run_direct_storage_operation(
            operation_name="list",
            path=current_prefix,
            operation=lambda current_prefix=current_prefix: client.storage.list(
                path=current_prefix
            ),
        )
        entries = sorted(
            entries,
            key=lambda value: value.name,
            reverse=date_prefix is None and limit_files is not None,
        )
        for entry in entries:
            entry_path = storage_path_join(current_prefix, entry.name)
            if entry.is_folder:
                if recursive:
                    pending_dirs.append(entry_path)
                continue
            if not entry.name.endswith(".jsonl"):
                continue
            if date_prefix and not (
                entry.name.startswith(date_prefix)
                or feed_path_day(entry_path) == date_prefix
            ):
                continue
            retained_path = (
                storage_retained_path(
                    raw_path=entry_path,
                    retained_prefix=retained_prefix,
                )
                if retained_prefix is not None
                else None
            )
            source_path = (
                direct_retained_source_feed_path(
                    retained_path=retained_path,
                    retained_source_prefix=retained_source_prefix,
                )
                if retained_path is not None
                else direct_storage_source_feed_path(
                    raw_path=entry_path,
                    raw_prefix=raw_prefix,
                    source_prefix=source_prefix,
                )
            )
            files.append(
                StorageFeedFile(
                    raw_path=entry_path,
                    source_feed_path=source_path,
                    name=entry.name,
                    retained_path=retained_path,
                )
            )
            if limit_files is not None and len(files) >= limit_files:
                return files
    return files


async def fetch_retry_file_statuses(
    *,
    client: RoomClient,
    table: str | None,
    file_retention: str,
    date_prefix: str | None,
    stale_retry_after_seconds: int,
    limit_files: int | None,
) -> tuple[list[dict[str, Any]], set[str]]:
    if not table:
        return [], set()
    status_filter = sql_in(sorted(RETRY_FILE_STATUSES))
    row_limit = max((limit_files or 500) * 4, 500)
    limit_sql = f"limit {row_limit}"
    try:
        rows = await client.datasets.sql(
            query=f"""
                select
                    source_path,
                    raw_path,
                    retained_path,
                    status,
                    first_seen_at,
                    updated_at,
                    attempt_count
                from {table}
                where status in ({status_filter})
                  and (
                    raw_path is not null
                    or retained_path is not null
                  )
                order by updated_at asc
                {limit_sql}
            """,
            tables=[table],
        )
    except Exception as exc:
        print(
            "warning: failed to fetch retryable file ingest statuses "
            f"from {table}: {type(exc).__name__}: {exc}",
            flush=True,
        )
        return [], set()
    retry_rows = []
    active_source_paths: set[str] = set()
    now = datetime.now(UTC)
    for row in rows.to_pylist():
        source_path = row.get("source_path")
        raw_path = row.get("raw_path")
        retained_path = row.get("retained_path")
        status = row.get("status")
        if not isinstance(source_path, str):
            continue
        if date_prefix and not retry_status_matches_date(
            row=row,
            date_prefix=date_prefix,
        ):
            continue
        if file_retention == "retain" and not isinstance(retained_path, str):
            continue
        if not isinstance(raw_path, str) and not isinstance(retained_path, str):
            continue
        if status == "failed" or is_stale_file_status(
            row.get("updated_at"),
            now=now,
            retry_after_seconds=stale_retry_after_seconds,
        ):
            retry_rows.append(row)
        else:
            active_source_paths.add(source_path)
    if limit_files is not None:
        retry_rows = retry_rows[:limit_files]
    return retry_rows, active_source_paths


def retry_status_matches_date(*, row: dict[str, Any], date_prefix: str) -> bool:
    for value in (
        row.get("source_path"),
        row.get("raw_path"),
        row.get("retained_path"),
    ):
        if not isinstance(value, str):
            continue
        if (
            Path(value).name.startswith(date_prefix)
            or feed_path_day(value) == date_prefix
        ):
            return True
    return False


def coerce_datetime_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def is_stale_file_status(
    value: Any,
    *,
    now: datetime,
    retry_after_seconds: int = STALE_FILE_STATUS_RETRY_AFTER_SECONDS,
) -> bool:
    updated_at = coerce_datetime_utc(value)
    if updated_at is None:
        return True
    return (now - updated_at).total_seconds() >= retry_after_seconds


def retry_status_file(
    *,
    row: dict[str, Any],
    file_retention: str,
) -> StorageFeedFile | None:
    source_path = row.get("source_path")
    raw_path = row.get("raw_path")
    retained_path = row.get("retained_path")
    if not isinstance(source_path, str):
        return None
    if not isinstance(raw_path, str):
        raw_path = retained_path if isinstance(retained_path, str) else None
    if not isinstance(raw_path, str):
        return None
    if file_retention != "retain":
        retained_path = None
    elif not isinstance(retained_path, str):
        return None
    return StorageFeedFile(
        raw_path=raw_path,
        source_feed_path=source_path,
        name=Path(raw_path).name,
        retained_path=retained_path,
        attempt_count=int(row.get("attempt_count") or 0),
        first_seen_at=row.get("first_seen_at")
        if isinstance(row.get("first_seen_at"), datetime)
        else None,
    )


def dedupe_storage_files(files: Iterable[StorageFeedFile]) -> list[StorageFeedFile]:
    by_source_path: dict[str, StorageFeedFile] = {}
    for item in files:
        existing = by_source_path.get(item.source_feed_path)
        if existing is None or item.attempt_count > existing.attempt_count:
            by_source_path[item.source_feed_path] = item
    return sorted(by_source_path.values(), key=lambda item: item.raw_path)


def dedupe_storage_files_in_order(
    files: Iterable[StorageFeedFile],
) -> list[StorageFeedFile]:
    by_source_path: dict[str, StorageFeedFile] = {}
    source_path_order: list[str] = []
    for item in files:
        existing = by_source_path.get(item.source_feed_path)
        if existing is None:
            source_path_order.append(item.source_feed_path)
        if existing is None or item.attempt_count > existing.attempt_count:
            by_source_path[item.source_feed_path] = item
    return [by_source_path[source_path] for source_path in source_path_order]


def select_direct_storage_files(
    *,
    retry_files: list[StorageFeedFile],
    listed_files: list[StorageFeedFile],
    active_source_paths: set[str],
    limit_files: int | None,
) -> list[StorageFeedFile]:
    listed_candidates = dedupe_storage_files_in_order(
        item
        for item in listed_files
        if item.source_feed_path not in active_source_paths
    )
    retry_candidates = dedupe_storage_files(retry_files)
    if limit_files is None:
        return dedupe_storage_files([*retry_candidates, *listed_candidates])
    if not listed_candidates:
        return retry_candidates[:limit_files]

    listed_slots = max(1, limit_files // 2)
    selected_listed = listed_candidates[:listed_slots]
    retry_slots = max(0, limit_files - len(selected_listed))
    selected_retries = retry_candidates[:retry_slots]

    remaining_slots = limit_files - len(selected_retries) - len(selected_listed)
    if remaining_slots > 0:
        selected_listed.extend(
            listed_candidates[
                len(selected_listed) : len(selected_listed) + remaining_slots
            ]
        )

    return dedupe_storage_files_in_order([*selected_retries, *selected_listed])[
        :limit_files
    ]


async def record_storage_file_status(
    client: RoomClient,
    *,
    table: str | None,
    item: StorageFeedFile,
    status: str,
    room_name: str | None,
    ingest_run_id: str,
    row_count: int | None = None,
    skipped_lines: int | None = None,
    last_error: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    await record_file_status(
        client,
        table=table,
        row=file_status_record(
            source_path=item.source_feed_path,
            room_name=room_name,
            status=status,
            raw_path=item.raw_path,
            retained_path=item.retained_path,
            first_seen_at=item.first_seen_at,
            ingest_run_id=ingest_run_id,
            attempt_count=item.attempt_count + 1,
            row_count=row_count,
            skipped_lines=skipped_lines,
            last_error=last_error,
            details=details,
        ),
    )


async def record_storage_file_statuses(
    client: RoomClient,
    *,
    table: str | None,
    items: Iterable[tuple[StorageFeedFile, int | None, int | None]],
    status: str,
    room_name: str | None,
    ingest_run_id: str,
) -> None:
    await record_file_statuses(
        client,
        table=table,
        rows=[
            file_status_record(
                source_path=item.source_feed_path,
                room_name=room_name,
                status=status,
                raw_path=item.raw_path,
                retained_path=item.retained_path,
                first_seen_at=item.first_seen_at,
                ingest_run_id=ingest_run_id,
                attempt_count=item.attempt_count + 1,
                row_count=row_count,
                skipped_lines=skipped_lines,
            )
            for item, row_count, skipped_lines in items
        ],
    )


async def record_raw_ingest_heartbeat(
    client: RoomClient,
    *,
    args: argparse.Namespace,
    run_id: str,
    run_started_at: datetime,
    phase: str,
    status: str = "running",
    error_message: str | None = None,
    details: dict[str, Any] | None = None,
    **metrics: int | None,
) -> None:
    heartbeat_details = {
        "file_retention": args.file_retention,
        "storage_access": args.storage_access,
    }
    if args.storage_access == "direct":
        heartbeat_details["fresh_file_write_mode"] = args.fresh_file_write_mode
    if details:
        heartbeat_details.update(details)
    await record_pipeline_run(
        client,
        table=args.pipeline_runs_table,
        row=pipeline_heartbeat_record(
            run_id=run_id,
            stage="raw_ingest",
            phase=phase,
            status=status,
            started_at=run_started_at,
            source_table=args.table,
            source_path=normalize_source_prefix(args.source_prefix),
            error_message=error_message,
            details=heartbeat_details,
            **metrics,
        ),
    )


async def verify_storage_file_rows(
    *,
    client: RoomClient,
    table: str,
    prepared_file: PreparedStorageFeedFile,
) -> bool:
    counts = await fetch_ingested_row_counts(
        client=client,
        source_table=table,
        source_paths=[prepared_file.item.source_feed_path],
    )
    return counts.get(prepared_file.item.source_feed_path, 0) >= len(prepared_file.rows)


async def finish_storage_file_retention(
    *,
    client: RoomClient,
    prepared_file: PreparedStorageFeedFile,
    file_retention: str,
) -> tuple[int, int]:
    item = prepared_file.item
    if file_retention == "retain":
        if item.retained_path is None:
            raise RuntimeError(f"retain mode missing retained_path for {item.raw_path}")
        try:
            await run_direct_storage_operation(
                operation_name="move",
                path=f"{item.raw_path} -> {item.retained_path}",
                operation=lambda: client.storage.move(
                    source_path=item.raw_path,
                    destination_path=item.retained_path,
                    overwrite=True,
                ),
            )
        except RoomException as exc:
            if not is_not_found_error(exc):
                raise
        stat = await run_direct_storage_operation(
            operation_name="stat",
            path=item.retained_path,
            operation=lambda: client.storage.stat(path=item.retained_path),
        )
        if stat is None or stat.is_folder or stat.size != len(prepared_file.data):
            raise RuntimeError(
                f"retained file verification failed for {item.retained_path}: {stat}"
            )
        return 1, 0
    if file_retention == "delete":
        if prepared_file.skipped_lines:
            raise RuntimeError(
                f"not deleting {item.raw_path}: "
                f"{prepared_file.skipped_lines} skipped lines"
            )
        try:
            await run_direct_storage_operation(
                operation_name="delete",
                path=item.raw_path,
                operation=lambda: client.storage.delete(path=item.raw_path),
            )
        except RoomException as exc:
            if not is_not_found_error(exc):
                raise
            return 0, 1
        return 0, 0
    return 0, 0


async def download_storage_file(
    *, client: RoomClient, item: StorageFeedFile
) -> bytes | None:
    for path in [item.raw_path, item.retained_path]:
        if path is None:
            continue
        try:
            content = await run_direct_storage_operation(
                operation_name="download",
                path=path,
                operation=lambda path=path: client.storage.download(path=path),
            )
        except RoomException as exc:
            if is_not_found_error(exc):
                continue
            raise
        return content.data
    return None


async def download_storage_file_batch(
    *, client: RoomClient, items: list[StorageFeedFile]
) -> list[DownloadedStorageFeedFile | BaseException]:
    semaphore = asyncio.Semaphore(DIRECT_STORAGE_OPERATION_CONCURRENCY)

    async def download_one(item: StorageFeedFile) -> DownloadedStorageFeedFile:
        async with semaphore:
            return DownloadedStorageFeedFile(
                item=item,
                data=await download_storage_file(client=client, item=item),
            )

    return await asyncio.gather(
        *(download_one(item) for item in items),
        return_exceptions=True,
    )


async def finish_storage_file_retention_batch(
    *,
    client: RoomClient,
    table: str | None,
    prepared_files: list[PreparedStorageFeedFile],
    file_retention: str,
    room_name: str | None,
    ingest_run_id: str,
) -> tuple[int, int, int, int]:
    if not prepared_files:
        return 0, 0, 0, 0

    if file_retention == "retain":
        await record_storage_file_statuses(
            client,
            table=table,
            items=[
                (
                    prepared_file.item,
                    len(prepared_file.rows),
                    prepared_file.skipped_lines,
                )
                for prepared_file in prepared_files
            ],
            status="retaining",
            room_name=room_name,
            ingest_run_id=ingest_run_id,
        )
    elif file_retention == "delete":
        await record_storage_file_statuses(
            client,
            table=table,
            items=[
                (
                    prepared_file.item,
                    len(prepared_file.rows),
                    prepared_file.skipped_lines,
                )
                for prepared_file in prepared_files
            ],
            status="deleting",
            room_name=room_name,
            ingest_run_id=ingest_run_id,
        )

    semaphore = asyncio.Semaphore(DIRECT_STORAGE_OPERATION_CONCURRENCY)

    async def finish_one(
        prepared_file: PreparedStorageFeedFile,
    ) -> FinalizedStorageFeedFile:
        async with semaphore:
            retained, already_missing = await finish_storage_file_retention(
                client=client,
                prepared_file=prepared_file,
                file_retention=file_retention,
            )
            return FinalizedStorageFeedFile(
                prepared_file=prepared_file,
                retained=retained,
                already_missing=already_missing,
            )

    results = await asyncio.gather(
        *(finish_one(prepared_file) for prepared_file in prepared_files),
        return_exceptions=True,
    )

    finalized_files: list[FinalizedStorageFeedFile] = []
    errors: list[BaseException] = []
    for prepared_file, result in zip(prepared_files, results, strict=True):
        if isinstance(result, BaseException):
            errors.append(result)
            await record_storage_file_status(
                client,
                table=table,
                item=prepared_file.item,
                status="failed",
                room_name=room_name,
                ingest_run_id=ingest_run_id,
                row_count=len(prepared_file.rows),
                skipped_lines=prepared_file.skipped_lines,
                last_error=f"{type(result).__name__}: {result}",
            )
            continue
        finalized_files.append(result)

    await record_storage_file_statuses(
        client,
        table=table,
        items=[
            (
                finalized_file.prepared_file.item,
                len(finalized_file.prepared_file.rows),
                finalized_file.prepared_file.skipped_lines,
            )
            for finalized_file in finalized_files
        ],
        status="complete",
        room_name=room_name,
        ingest_run_id=ingest_run_id,
    )

    if errors:
        raise errors[0]

    retained_file_count = sum(item.retained for item in finalized_files)
    already_missing_file_count = sum(item.already_missing for item in finalized_files)
    deleted_file_count = sum(
        1
        for item in finalized_files
        if file_retention == "delete" and item.already_missing == 0
    )
    return (
        len(finalized_files),
        retained_file_count,
        deleted_file_count,
        already_missing_file_count,
    )


async def ingest_direct_storage(args: argparse.Namespace) -> None:
    if args.file_retention == "retain" and args.retained_source_prefix is None:
        raise SystemExit(
            "--retained-source-prefix is required with --file-retention retain"
        )
    if args.file_retention == "retain" and args.retained_files_dir is not None:
        print(
            "warning: --retained-files-dir is ignored with --storage-access direct; "
            "use --retained-source-prefix for the retained storage prefix",
            flush=True,
        )

    source_prefix = normalize_source_prefix(args.source_prefix)
    retained_source_prefix = normalize_source_prefix(
        args.retained_source_prefix or args.source_prefix
    )
    raw_prefix = storage_prefix_from_room_uri(source_prefix)
    retained_prefix = (
        storage_prefix_from_room_uri(retained_source_prefix)
        if args.file_retention == "retain"
        else None
    )
    run_started_at = utc_now_naive()
    run_id = pipeline_run_id("raw_ingest", args.ingest_run_id)

    async with connect_room(args) as client:
        await record_raw_ingest_heartbeat(
            client,
            args=args,
            run_id=run_id,
            run_started_at=run_started_at,
            phase="listing",
        )
        await verify_source_table(client=client, source_table=args.table)
        retry_rows, active_source_paths = await fetch_retry_file_statuses(
            client=client,
            table=args.file_status_table,
            file_retention=args.file_retention,
            date_prefix=args.date_prefix,
            stale_retry_after_seconds=args.stale_file_status_retry_after_seconds,
            limit_files=args.limit_files,
        )
        retry_files = [
            item
            for row in retry_rows
            if (item := retry_status_file(row=row, file_retention=args.file_retention))
            is not None
        ]
        retry_source_paths = {item.source_feed_path for item in retry_files}
        listed_files = await list_storage_feed_files(
            client=client,
            raw_prefix=raw_prefix,
            retained_prefix=retained_prefix,
            source_prefix=source_prefix,
            retained_source_prefix=retained_source_prefix,
            date_prefix=args.date_prefix,
            recursive=args.recursive,
            limit_files=args.limit_files,
        )
        files = select_direct_storage_files(
            retry_files=retry_files,
            listed_files=listed_files,
            active_source_paths=active_source_paths,
            limit_files=args.limit_files,
        )
        print(
            "matched "
            f"{len(files)} direct storage feed files under {raw_prefix} "
            f"({len(retry_files)} retry candidates)"
        )
        await record_raw_ingest_heartbeat(
            client,
            args=args,
            run_id=run_id,
            run_started_at=run_started_at,
            phase="listed",
            matched_files=len(files),
            details={
                "listed_files": len(listed_files),
                "retry_candidate_files": len(retry_files),
                "active_file_status_files": len(active_source_paths),
            },
        )

        if args.dry_run:
            for item in files[: args.preview_files]:
                print(item.raw_path)
            await record_raw_ingest_heartbeat(
                client,
                args=args,
                run_id=run_id,
                run_started_at=run_started_at,
                phase="dry_run",
                status="succeeded",
                matched_files=len(files),
                processed_files=0,
                retained_files=0,
                deleted_files=0,
                already_missing_files=0,
                merged_rows=0,
                skipped_lines=0,
            )
            return

        row_count = 0
        processed_file_count = 0
        retained_file_count = 0
        deleted_file_count = 0
        already_missing_file_count = 0
        skipped_line_count = 0
        skipped_line_file_count = 0
        retry_merged_file_count = 0
        download_failed_file_count = 0
        missing_source_existing_rows_file_count = 0
        missing_source_no_rows_file_count = 0
        row_verification_failed_file_count = 0
        repaired_partial_retry_file_count = 0
        merged_row_count = 0
        inserted_row_count = 0
        provider_counts: Counter[str] = Counter()
        metadata_type_counts: Counter[str] = Counter()
        ingested_at = datetime.now(UTC).replace(tzinfo=None)

        try:
            for file_batch_number, file_batch in enumerate(
                chunked(files, args.file_batch_size), start=1
            ):
                await record_raw_ingest_heartbeat(
                    client,
                    args=args,
                    run_id=run_id,
                    run_started_at=run_started_at,
                    phase="processing",
                    matched_files=len(files),
                    processed_files=processed_file_count,
                    retained_files=retained_file_count,
                    deleted_files=deleted_file_count,
                    merged_rows=row_count,
                )
                prepared_files: list[PreparedStorageFeedFile] = []
                rows: list[dict] = []
                batch_items = [
                    replace(
                        item,
                        first_seen_at=item.first_seen_at or run_started_at,
                    )
                    for item in file_batch
                ]
                await record_storage_file_statuses(
                    client,
                    table=args.file_status_table,
                    items=[(item, None, None) for item in batch_items],
                    status="downloading",
                    room_name=args.room,
                    ingest_run_id=args.ingest_run_id,
                )
                download_results = await download_storage_file_batch(
                    client=client,
                    items=batch_items,
                )
                for item, download_result in zip(
                    batch_items, download_results, strict=True
                ):
                    if isinstance(download_result, BaseException):
                        download_failed_file_count += 1
                        print(
                            "download failed, continuing with remaining files: "
                            f"{item.source_feed_path}: "
                            f"{type(download_result).__name__}: {download_result}",
                            flush=True,
                        )
                        await record_storage_file_status(
                            client,
                            table=args.file_status_table,
                            item=item,
                            status="failed",
                            room_name=args.room,
                            ingest_run_id=args.ingest_run_id,
                            last_error=(
                                f"{type(download_result).__name__}: {download_result}"
                            ),
                        )
                        continue
                    data = download_result.data
                    if data is None:
                        counts = await fetch_ingested_row_counts(
                            client=client,
                            source_table=args.table,
                            source_paths=[item.source_feed_path],
                        )
                        if counts.get(item.source_feed_path, 0) > 0:
                            missing_source_existing_rows_file_count += 1
                            await record_storage_file_status(
                                client,
                                table=args.file_status_table,
                                item=item,
                                status="complete",
                                room_name=args.room,
                                ingest_run_id=args.ingest_run_id,
                                row_count=counts[item.source_feed_path],
                                details={
                                    "completed_reason": "source_missing_rows_exist"
                                },
                            )
                            processed_file_count += 1
                            continue
                        missing_source_no_rows_file_count += 1
                        await record_storage_file_status(
                            client,
                            table=args.file_status_table,
                            item=item,
                            status="failed",
                            room_name=args.room,
                            ingest_run_id=args.ingest_run_id,
                            last_error="source file is missing and no rows exist",
                        )
                        continue
                    prepared_file = prepare_storage_feed_file(
                        item=item,
                        data=data,
                        ingest_run_id=args.ingest_run_id,
                        ingested_at=ingested_at,
                    )
                    prepared_files.append(prepared_file)
                    rows.extend(prepared_file.rows)
                    skipped_line_count += prepared_file.skipped_lines
                    if prepared_file.skipped_lines:
                        skipped_line_file_count += 1
                await record_storage_file_statuses(
                    client,
                    table=args.file_status_table,
                    items=[
                        (
                            prepared_file.item,
                            len(prepared_file.rows),
                            prepared_file.skipped_lines,
                        )
                        for prepared_file in prepared_files
                    ],
                    status="prepared",
                    room_name=args.room,
                    ingest_run_id=args.ingest_run_id,
                )

                existing_row_counts = await fetch_ingested_row_counts(
                    client=client,
                    source_table=args.table,
                    source_paths=[
                        prepared_file.item.source_feed_path
                        for prepared_file in prepared_files
                    ],
                )
                already_merged_files: list[PreparedStorageFeedFile] = []
                merge_prepared_files: list[PreparedStorageFeedFile] = []
                insert_prepared_files: list[PreparedStorageFeedFile] = []
                rows_to_merge: list[dict] = []
                rows_to_insert: list[dict] = []
                for prepared_file in prepared_files:
                    existing_count = existing_row_counts.get(
                        prepared_file.item.source_feed_path, 0
                    )
                    is_retry_file = (
                        prepared_file.item.source_feed_path in retry_source_paths
                    )
                    if is_retry_file and existing_count >= len(prepared_file.rows):
                        already_merged_files.append(prepared_file)
                        continue
                    if (
                        args.repair_partial_retry_source_paths
                        and is_retry_file
                        and 0 < existing_count < len(prepared_file.rows)
                    ):
                        await delete_ingested_rows_for_source_paths(
                            client=client,
                            table=args.table,
                            source_paths=[prepared_file.item.source_feed_path],
                        )
                        existing_row_counts[prepared_file.item.source_feed_path] = 0
                        repaired_partial_retry_file_count += 1
                        existing_count = 0
                    if (
                        args.fresh_file_write_mode == "insert"
                        and not is_retry_file
                        and existing_count == 0
                    ):
                        insert_prepared_files.append(prepared_file)
                        rows_to_insert.extend(prepared_file.rows)
                        continue
                    merge_prepared_files.append(prepared_file)
                    rows_to_merge.extend(prepared_file.rows)

                for row in rows:
                    provider_counts[row.get("provider") or "unknown"] += 1
                    metadata_type_counts[row.get("metadata_type") or "unknown"] += 1

                await record_storage_file_statuses(
                    client,
                    table=args.file_status_table,
                    items=[
                        (
                            prepared_file.item,
                            len(prepared_file.rows),
                            prepared_file.skipped_lines,
                        )
                        for prepared_file in [
                            *merge_prepared_files,
                            *insert_prepared_files,
                        ]
                    ],
                    status="merging",
                    room_name=args.room,
                    ingest_run_id=args.ingest_run_id,
                )
                await merge_rows_in_chunks(
                    client=client,
                    table=args.table,
                    rows=rows_to_merge,
                    batch_size=args.batch_size,
                )
                await insert_rows_in_chunks(
                    client=client,
                    table=args.table,
                    rows=rows_to_insert,
                    batch_size=args.batch_size,
                )
                merged_row_count += len(rows_to_merge)
                inserted_row_count += len(rows_to_insert)
                row_count += len(rows_to_merge) + len(rows_to_insert)
                print(
                    "wrote direct storage file batch "
                    f"{file_batch_number}: "
                    f"{len(rows_to_merge)} merged rows from "
                    f"{len(merge_prepared_files)} files, "
                    f"{len(rows_to_insert)} inserted rows from "
                    f"{len(insert_prepared_files)} files "
                    f"({row_count} rows total)"
                )

                ingested_row_counts = await fetch_ingested_row_counts(
                    client=client,
                    source_table=args.table,
                    source_paths=[
                        prepared_file.item.source_feed_path
                        for prepared_file in prepared_files
                    ],
                )
                verified_files: list[PreparedStorageFeedFile] = already_merged_files[:]
                for prepared_file in [*merge_prepared_files, *insert_prepared_files]:
                    item = prepared_file.item
                    row_verified = ingested_row_counts.get(
                        item.source_feed_path, 0
                    ) >= len(prepared_file.rows)
                    if not row_verified:
                        row_verification_failed_file_count += 1
                        await record_storage_file_status(
                            client,
                            table=args.file_status_table,
                            item=item,
                            status="failed",
                            room_name=args.room,
                            ingest_run_id=args.ingest_run_id,
                            row_count=len(prepared_file.rows),
                            skipped_lines=prepared_file.skipped_lines,
                            last_error="written row verification failed",
                        )
                        continue
                    verified_files.append(prepared_file)

                (
                    processed,
                    retained,
                    deleted,
                    already_missing,
                ) = await finish_storage_file_retention_batch(
                    client=client,
                    table=args.file_status_table,
                    prepared_files=verified_files,
                    file_retention=args.file_retention,
                    room_name=args.room,
                    ingest_run_id=args.ingest_run_id,
                )
                processed_file_count += processed
                retained_file_count += retained
                deleted_file_count += deleted
                already_missing_file_count += already_missing
                retry_merged_file_count += sum(
                    1
                    for prepared_file in verified_files
                    if prepared_file.item.source_feed_path in retry_source_paths
                )

                await record_raw_ingest_heartbeat(
                    client,
                    args=args,
                    run_id=run_id,
                    run_started_at=run_started_at,
                    phase="processing",
                    matched_files=len(files),
                    processed_files=processed_file_count,
                    retained_files=retained_file_count,
                    deleted_files=deleted_file_count,
                    already_missing_files=already_missing_file_count,
                    merged_rows=row_count,
                    skipped_lines=skipped_line_count,
                    details={
                        "listed_files": len(listed_files),
                        "retry_candidate_files": len(retry_files),
                        "retry_merged_files": retry_merged_file_count,
                        "active_file_status_files": len(active_source_paths),
                        "skipped_line_files": skipped_line_file_count,
                        "download_failed_files": download_failed_file_count,
                        "missing_source_existing_rows_files": (
                            missing_source_existing_rows_file_count
                        ),
                        "missing_source_no_rows_files": (
                            missing_source_no_rows_file_count
                        ),
                        "row_verification_failed_files": (
                            row_verification_failed_file_count
                        ),
                        "repaired_partial_retry_files": (
                            repaired_partial_retry_file_count
                        ),
                        "merged_write_rows": merged_row_count,
                        "inserted_rows": inserted_row_count,
                    },
                )

            print(f"written total rows: {row_count}")
            print(f"merged rows: {merged_row_count}")
            print(f"inserted rows: {inserted_row_count}")
            print(f"processed files: {processed_file_count}")
            if args.file_retention == "retain":
                print(f"retained source files: {retained_file_count}")
            if args.file_retention == "delete":
                print(f"deleted source files: {deleted_file_count}")
                print(f"already missing source files: {already_missing_file_count}")
            print(f"skipped lines: {skipped_line_count}")
            if download_failed_file_count:
                print(f"download failed files: {download_failed_file_count}")
            print(f"providers: {dict(sorted(provider_counts.items()))}")
            print(f"metadata_types: {dict(sorted(metadata_type_counts.items()))}")
            run_succeeded = download_failed_file_count == 0
            await record_raw_ingest_heartbeat(
                client,
                args=args,
                run_id=run_id,
                run_started_at=run_started_at,
                phase="succeeded" if run_succeeded else "failed",
                status="succeeded" if run_succeeded else "failed",
                error_message=(
                    None
                    if run_succeeded
                    else (
                        f"{download_failed_file_count} file downloads failed; "
                        "failed files were recorded for retry"
                    )
                ),
                matched_files=len(files),
                processed_files=processed_file_count,
                retained_files=retained_file_count,
                deleted_files=deleted_file_count,
                already_missing_files=already_missing_file_count,
                merged_rows=row_count,
                skipped_lines=skipped_line_count,
                details={
                    "listed_files": len(listed_files),
                    "retry_candidate_files": len(retry_files),
                    "retry_merged_files": retry_merged_file_count,
                    "active_file_status_files": len(active_source_paths),
                    "skipped_line_files": skipped_line_file_count,
                    "download_failed_files": download_failed_file_count,
                    "missing_source_existing_rows_files": (
                        missing_source_existing_rows_file_count
                    ),
                    "missing_source_no_rows_files": missing_source_no_rows_file_count,
                    "row_verification_failed_files": row_verification_failed_file_count,
                    "repaired_partial_retry_files": repaired_partial_retry_file_count,
                    "merged_write_rows": merged_row_count,
                    "inserted_rows": inserted_row_count,
                    "providers": dict(sorted(provider_counts.items())),
                    "metadata_types": dict(sorted(metadata_type_counts.items())),
                },
            )
            if not run_succeeded:
                raise SystemExit(
                    f"{download_failed_file_count} file downloads failed; "
                    "the failed files were recorded for retry on the next run"
                )
        except Exception as exc:
            await record_raw_ingest_heartbeat(
                client,
                args=args,
                run_id=run_id,
                run_started_at=run_started_at,
                phase="failed",
                status="failed",
                error_message=f"{type(exc).__name__}: {exc}",
                matched_files=len(files),
                processed_files=processed_file_count,
                retained_files=retained_file_count,
                deleted_files=deleted_file_count,
                already_missing_files=already_missing_file_count,
                merged_rows=row_count,
                skipped_lines=skipped_line_count,
                details={
                    "listed_files": len(listed_files),
                    "retry_candidate_files": len(retry_files),
                    "retry_merged_files": retry_merged_file_count,
                    "active_file_status_files": len(active_source_paths),
                    "skipped_line_files": skipped_line_file_count,
                    "download_failed_files": download_failed_file_count,
                    "missing_source_existing_rows_files": (
                        missing_source_existing_rows_file_count
                    ),
                    "missing_source_no_rows_files": missing_source_no_rows_file_count,
                    "row_verification_failed_files": row_verification_failed_file_count,
                    "repaired_partial_retry_files": repaired_partial_retry_file_count,
                    "merged_write_rows": merged_row_count,
                    "inserted_rows": inserted_row_count,
                },
            )
            raise


@asynccontextmanager
async def connect_room(args: argparse.Namespace) -> AsyncIterator[RoomClient]:
    if args.connection_mode == "ambient":
        async with RoomClient() as client:
            yield client
        return

    if args.room is None:
        raise SystemExit("--room is required when --connection-mode account")

    from meshagent.cli.helper import get_client, resolve_project_id, resolve_room

    account_client = await get_client()
    try:
        project_id = await resolve_project_id(project_id=args.project_id)
        room_name = resolve_room(args.room)
        connection = await account_client.connect_room(
            project_id=project_id,
            room=room_name,
        )
        async with RoomClient(
            protocol_factory=WebSocketClientProtocol(
                url=connection.room_url,
                token=connection.jwt,
            ).create_factory()
        ) as client:
            yield client
    finally:
        await account_client.close()


async def ingest(args: argparse.Namespace) -> None:
    if args.delete_after_merge:
        if args.file_retention != "none":
            raise SystemExit(
                "--delete-after-merge cannot be combined with --file-retention; "
                "use --file-retention delete"
            )
        args.file_retention = "delete"
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be greater than zero")
    if args.file_batch_size <= 0:
        raise SystemExit("--file-batch-size must be greater than zero")
    if args.limit_files is not None and args.limit_files <= 0:
        raise SystemExit("--limit-files must be greater than zero when provided")
    if args.stale_file_status_retry_after_seconds < 0:
        raise SystemExit("--stale-file-status-retry-after-seconds cannot be negative")
    if args.retained_rescan_days < 0:
        raise SystemExit("--retained-rescan-days must be zero or greater")
    if args.file_retention in {"delete", "retain"} and args.line_limit is not None:
        raise SystemExit(
            "--line-limit cannot be used when file retention is delete or retain "
            "because a file may be only partially processed"
        )
    if args.storage_access == "direct":
        await ingest_direct_storage(args)
        return

    if args.feed_dir is None:
        raise SystemExit("--feed-dir is required with --storage-access filesystem")
    feed_dir = args.feed_dir.expanduser().resolve()
    if not feed_dir.is_dir():
        raise SystemExit(f"feed directory does not exist: {feed_dir}")
    retained_files_dir = (
        args.retained_files_dir.expanduser().resolve()
        if args.retained_files_dir is not None
        else None
    )
    if args.file_retention == "retain":
        if retained_files_dir is None:
            raise SystemExit(
                "--retained-files-dir is required with --file-retention retain"
            )
        if args.retained_source_prefix is None:
            raise SystemExit(
                "--retained-source-prefix is required with --file-retention retain"
            )
        if retained_files_dir == feed_dir or is_relative_to(
            retained_files_dir, feed_dir
        ):
            raise SystemExit(
                "--retained-files-dir must be outside --feed-dir so retained "
                "files are not rediscovered as new inbox files"
            )

    source_prefix = normalize_source_prefix(args.source_prefix)
    retained_source_prefix = normalize_source_prefix(
        args.retained_source_prefix or args.source_prefix
    )
    inbox_files = list_feed_files(
        feed_dir=feed_dir,
        date_prefix=args.date_prefix,
        limit_files=args.limit_files,
        recursive=args.recursive,
    )
    print(f"matched {len(inbox_files)} feed files under {feed_dir}")

    if args.file_retention == "retain" and args.dry_run:
        assert retained_files_dir is not None
        retained_files = move_files_to_retained_dir(
            files=inbox_files,
            retained_files_dir=retained_files_dir,
            dry_run=args.dry_run,
        )
        files = [retained_file.retained_path for retained_file in retained_files]
    else:
        files = inbox_files

    if args.dry_run:
        for path in files[: args.preview_files]:
            print(path)
        return

    run_started_at = utc_now_naive()
    run_id = pipeline_run_id("raw_ingest", args.ingest_run_id)

    async with connect_room(args) as client:
        retained_source_paths_by_inbox_file: dict[Path, str] = {}
        skipped_complete_file_count = 0
        partial_file_count = 0
        no_existing_row_file_count = 0
        if args.file_retention == "retain":
            await verify_source_table(client=client, source_table=args.table)
            assert retained_files_dir is not None
            retained_source_paths_by_inbox_file = {
                file_path: retained_source_feed_path(
                    file_path=file_path,
                    retained_files_dir=retained_files_dir,
                    retained_source_prefix=retained_source_prefix,
                )
                for file_path in inbox_files
            }
            retained_dates = retained_rescan_dates(
                date_prefix=args.date_prefix,
                rescan_days=args.retained_rescan_days,
            )
            for inbox_file in inbox_files:
                day, _, _ = filename_time_parts(inbox_file.name)
                if day is not None:
                    retained_dates.append(day)
            retained_files = retained_files_for_dates(
                retained_files_dir=retained_files_dir,
                dates=retained_dates,
            )
            (
                retained_files,
                skipped_complete_file_count,
                partial_file_count,
            ) = await filter_incomplete_feed_files(
                client=client,
                source_table=args.table,
                files=retained_files,
                feed_dir=retained_files_dir,
                source_prefix=retained_source_prefix,
                skip_existing_source_paths=args.skip_existing_source_paths,
            )
            if skipped_complete_file_count:
                print(f"skipped {skipped_complete_file_count} complete retained files")
            if partial_file_count:
                print(f"reprocessing {partial_file_count} partial retained files")
            no_existing_row_file_count = len(retained_files) - partial_file_count
            if no_existing_row_file_count:
                print(
                    "processing "
                    f"{no_existing_row_file_count} retained files with no "
                    "existing rows"
                )
            files = retained_files + inbox_files
            processing_feed_dir = feed_dir
            processing_source_prefix = source_prefix
        elif args.file_retention == "none":
            (
                files,
                skipped_complete_file_count,
                partial_file_count,
            ) = await filter_incomplete_feed_files(
                client=client,
                source_table=args.table,
                files=inbox_files,
                feed_dir=feed_dir,
                source_prefix=source_prefix,
                skip_existing_source_paths=args.skip_existing_source_paths,
            )
            if skipped_complete_file_count:
                print(f"skipped {skipped_complete_file_count} complete source files")
            if partial_file_count:
                print(f"reprocessing {partial_file_count} partial source files")
            processing_feed_dir = feed_dir
            processing_source_prefix = source_prefix
        else:
            files = inbox_files
            processing_feed_dir = feed_dir
            processing_source_prefix = source_prefix

        row_count = 0
        processed_file_count = 0
        retained_file_count = 0
        deleted_file_count = 0
        already_missing_file_count = 0
        skipped_line_count = 0
        skipped_line_file_count = 0
        provider_counts: Counter[str] = Counter()
        metadata_type_counts: Counter[str] = Counter()
        ingested_at = datetime.now(UTC).replace(tzinfo=None)
        remaining_line_limit = args.line_limit
        stop_after_batch = False

        for file_batch_number, file_batch in enumerate(
            chunked(files, args.file_batch_size), start=1
        ):
            prepared_files: list[PreparedFeedFile] = []
            rows: list[dict] = []
            for file_path in file_batch:
                file_feed_dir = processing_feed_dir
                file_source_prefix = processing_source_prefix
                source_feed_path_override = retained_source_paths_by_inbox_file.get(
                    file_path
                )
                if (
                    args.file_retention == "retain"
                    and source_feed_path_override is None
                ):
                    assert retained_files_dir is not None
                    file_feed_dir = retained_files_dir
                    file_source_prefix = retained_source_prefix
                prepared_file = prepare_feed_file(
                    file_path=file_path,
                    feed_dir=file_feed_dir,
                    source_prefix=file_source_prefix,
                    source_feed_path_override=source_feed_path_override,
                    ingest_run_id=args.ingest_run_id,
                    ingested_at=ingested_at,
                    row_limit=remaining_line_limit,
                )
                prepared_files.append(prepared_file)
                rows.extend(prepared_file.rows)
                skipped_line_count += prepared_file.skipped_lines
                if prepared_file.skipped_lines:
                    skipped_line_file_count += 1
                if remaining_line_limit is not None:
                    remaining_line_limit -= len(prepared_file.rows)
                    if prepared_file.hit_line_limit or remaining_line_limit <= 0:
                        stop_after_batch = True
                        break

            for row in rows:
                provider_counts[row.get("provider") or "unknown"] += 1
                metadata_type_counts[row.get("metadata_type") or "unknown"] += 1

            await merge_rows_in_chunks(
                client=client,
                table=args.table,
                rows=rows,
                batch_size=args.batch_size,
            )
            row_count += len(rows)
            processed_file_count += len(prepared_files)
            print(
                "merged file batch "
                f"{file_batch_number}: {len(rows)} rows from "
                f"{len(prepared_files)} files ({row_count} rows total)"
            )

            if args.file_retention == "delete":
                deleted, already_missing = await delete_processed_files(
                    client=client, prepared_files=prepared_files
                )
                deleted_file_count += deleted
                already_missing_file_count += already_missing
                print(
                    "deleted "
                    f"{deleted} source files after batch {file_batch_number} "
                    f"({deleted_file_count} total, "
                    f"{already_missing_file_count} already missing)"
                )
            elif args.file_retention == "retain":
                assert retained_files_dir is not None
                inbox_files_to_retain = [
                    prepared_file.path
                    for prepared_file in prepared_files
                    if prepared_file.path in retained_source_paths_by_inbox_file
                ]
                moved_files = move_files_to_retained_dir(
                    files=inbox_files_to_retain,
                    retained_files_dir=retained_files_dir,
                    dry_run=False,
                )
                retained_file_count += len(moved_files)
                if inbox_files_to_retain:
                    print(
                        "retained "
                        f"{len(moved_files)} source files after batch "
                        f"{file_batch_number} ({retained_file_count} total)"
                    )

            if stop_after_batch:
                break

        print(f"merged total rows: {row_count}")
        print(f"processed files: {processed_file_count}")
        if args.file_retention == "retain":
            print(f"retained source files: {retained_file_count}")
        print(f"skipped lines: {skipped_line_count}")
        if args.file_retention == "delete":
            print(f"deleted source files: {deleted_file_count}")
            print(f"already missing source files: {already_missing_file_count}")
        print(f"providers: {dict(sorted(provider_counts.items()))}")
        print(f"metadata_types: {dict(sorted(metadata_type_counts.items()))}")
        await record_pipeline_run(
            client,
            table=args.pipeline_runs_table,
            row=pipeline_run_record(
                run_id=run_id,
                stage="raw_ingest",
                status="succeeded",
                started_at=run_started_at,
                completed_at=utc_now_naive(),
                source_table=args.table,
                source_path=source_prefix,
                matched_files=len(inbox_files),
                processed_files=processed_file_count,
                retained_files=retained_file_count,
                deleted_files=deleted_file_count,
                already_missing_files=already_missing_file_count,
                merged_rows=row_count,
                skipped_lines=skipped_line_count,
                details={
                    "file_retention": args.file_retention,
                    "storage_access": args.storage_access,
                    "skipped_complete_files": skipped_complete_file_count,
                    "partial_files": partial_file_count,
                    "no_existing_row_files": no_existing_row_file_count,
                    "skipped_line_files": skipped_line_file_count,
                    "providers": dict(sorted(provider_counts.items())),
                    "metadata_types": dict(sorted(metadata_type_counts.items())),
                },
            ),
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--print-pipeline-runs-table-columns",
        action="store_true",
        help="Print SQL column definitions for the llm_pipeline_runs table.",
    )
    parser.add_argument(
        "--print-file-status-table-columns",
        action="store_true",
        help="Print SQL column definitions for the llm_feed_file_ingest_status table.",
    )
    parser.add_argument("--project-id", help="Project id. Defaults to active project.")
    parser.add_argument("--room", help="Room name.")
    parser.add_argument(
        "--connection-mode",
        choices=("account", "ambient"),
        default="account",
        help=(
            "Use account auth to connect to --room, or ambient room connection "
            "from `meshagent room connect` / container environment."
        ),
    )
    parser.add_argument("--table", default="llm_feed_events", help="Dataset table.")
    parser.add_argument(
        "--pipeline-runs-table",
        default=DEFAULT_PIPELINE_RUNS_TABLE,
        help=(
            "Dataset table for best-effort pipeline run health records. "
            "Pass an empty string to disable."
        ),
    )
    parser.add_argument(
        "--file-status-table",
        default=DEFAULT_FILE_STATUS_TABLE,
        help=(
            "Dataset table for per-file ingest status records. "
            "Pass an empty string to disable."
        ),
    )
    parser.add_argument(
        "--storage-access",
        choices=STORAGE_ACCESS_CHOICES,
        default="filesystem",
        help=(
            "Read source JSONL files from a mounted filesystem path or directly "
            "through the MeshAgent room storage API."
        ),
    )
    parser.add_argument(
        "--feed-dir",
        type=Path,
        help="Mounted or local filesystem directory containing LLM feed JSONL files.",
    )
    parser.add_argument(
        "--source-prefix",
        default="room://feeds/llm-logger",
        help="Room storage prefix used to reconstruct source_feed_path.",
    )
    parser.add_argument(
        "--retained-source-prefix",
        help=(
            "Room storage prefix for retained files. Required with "
            "--file-retention retain."
        ),
    )
    parser.add_argument(
        "--retained-files-dir",
        type=Path,
        help=(
            "Mounted room storage directory where --file-retention retain moves "
            "files after ingesting them, for example /room/llm-logger-files."
        ),
    )
    parser.add_argument(
        "--retained-rescan-days",
        type=int,
        default=2,
        help=(
            "With --file-retention retain, also rescan retained date folders for "
            "the current UTC day and this many minus one previous UTC days. "
            "When --date-prefix is a full YYYY-MM-DD date, that date is rescanned."
        ),
    )
    parser.add_argument(
        "--date-prefix",
        help='Filter feed file names by date prefix, for example "2026-05-04".',
    )
    parser.add_argument(
        "--ingest-run-id",
        default=f"manual-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
        help="Identifier attached to every row written by this run.",
    )
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument(
        "--file-batch-size",
        type=int,
        default=100,
        help=(
            "Number of source JSONL files to process before merging and, "
            "optionally, deleting those files."
        ),
    )
    parser.add_argument(
        "--limit-files",
        type=int,
        help=(
            "Maximum number of files to process in one run. The scheduled task "
            "uses this as the per-run throttle; remaining files are picked up "
            "by the next run."
        ),
    )
    parser.add_argument(
        "--stale-file-status-retry-after-seconds",
        type=int,
        default=STALE_FILE_STATUS_RETRY_AFTER_SECONDS,
        help=(
            "Seconds before an in-progress file ingest status can be retried. "
            "Use 0 for manual recovery backfills that need to retry immediately."
        ),
    )
    parser.add_argument(
        "--repair-partial-retry-source-paths",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "When retrying a stale direct-storage file, delete existing rows for "
            "that source_feed_path before remerging if the row count is partial. "
            "This repairs interrupted merges without touching complete files."
        ),
    )
    parser.add_argument(
        "--fresh-file-write-mode",
        choices=FRESH_FILE_WRITE_MODE_CHOICES,
        default="merge",
        help=(
            "How direct storage writes brand-new source files. 'merge' is fully "
            "idempotent; 'insert' is faster and is only used for source paths "
            "with no existing rows, while retry files still use merge."
        ),
    )
    parser.add_argument("--line-limit", type=int, help="Debug limit for JSONL rows.")
    parser.add_argument(
        "--delete-after-merge",
        action="store_true",
        help=(
            "Compatibility alias for --file-retention delete. Files with "
            "skipped lines are not deleted."
        ),
    )
    parser.add_argument(
        "--file-retention",
        choices=FILE_RETENTION_CHOICES,
        default="none",
        help=(
            "What to do with source JSONL files. 'none' ingests in place, "
            "'delete' deletes each successfully merged file, and 'retain' "
            "moves files into --retained-files-dir/YYYY/MM/DD after ingesting."
        ),
    )
    parser.add_argument("--preview-files", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--recursive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Recursively scan feed-path.",
    )
    parser.add_argument(
        "--skip-existing-source-paths",
        action="store_true",
        help=(
            "Fast repair mode for retained archives: skip a file as soon as "
            "llm_feed_events has any rows for its source_feed_path. This avoids "
            "opening already-ingested files to count parseable rows, but it will "
            "not detect partially ingested files."
        ),
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.print_pipeline_runs_table_columns:
        print(create_pipeline_runs_table_columns_sql())
        return
    if args.print_file_status_table_columns:
        print(create_file_status_table_columns_sql())
        return
    asyncio.run(ingest(args))


if __name__ == "__main__":
    main()
