from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

from raw_ingest import ingest_llm_feed_events, prepare_llm_feed_events


class FakeDatasets:
    def __init__(self) -> None:
        self.merges: list[tuple[str, str, list[dict]]] = []
        self.inserts: list[tuple[str, list[dict]]] = []
        self.deletes: list[tuple[str, str]] = []
        self.rows_by_table: dict[str, list[dict]] = {}
        self.ingested_source_paths: set[str] = set()
        self.ingested_source_counts: dict[str, int] = {}
        self.fail_merge = False

    async def merge(self, *, table: str, on: str, records: list[dict]) -> None:
        if self.fail_merge:
            raise RuntimeError("merge failed")
        self.merges.append((table, on, records))
        table_rows = self.rows_by_table.setdefault(table, [])
        for record in records:
            if on in record:
                table_rows[:] = [row for row in table_rows if row.get(on) != record[on]]
            table_rows.append(record)
        if table == "llm_feed_events":
            for record in records:
                source_path = record.get("source_feed_path")
                if isinstance(source_path, str):
                    self.ingested_source_paths.add(source_path)
                    self.ingested_source_counts[source_path] = (
                        self.ingested_source_counts.get(source_path, 0) + 1
                    )

    async def insert(self, *, table: str, records: list[dict]) -> None:
        self.inserts.append((table, records))
        table_rows = self.rows_by_table.setdefault(table, [])
        table_rows.extend(records)
        if table == "llm_feed_events":
            for record in records:
                source_path = record.get("source_feed_path")
                if isinstance(source_path, str):
                    self.ingested_source_paths.add(source_path)
                    self.ingested_source_counts[source_path] = (
                        self.ingested_source_counts.get(source_path, 0) + 1
                    )

    async def delete(self, *, table: str, where: str) -> None:
        self.deletes.append((table, where))
        source_paths = set()
        for match in ingest_llm_feed_events.re.finditer(r"'([^']*)'", where):
            source_paths.add(match.group(1).replace("''", "'"))
        if not source_paths:
            return
        table_rows = self.rows_by_table.setdefault(table, [])
        table_rows[:] = [
            row for row in table_rows if row.get("source_feed_path") not in source_paths
        ]
        for source_path in source_paths:
            self.ingested_source_paths.discard(source_path)
            self.ingested_source_counts.pop(source_path, None)

    async def sql(self, *, query: str, tables: list[str]):
        if "llm_feed_file_ingest_status" in tables:
            rows = list(self.rows_by_table.get("llm_feed_file_ingest_status", []))
            if "where status in" in query:
                rows = [row for row in rows if row.get("status") != "complete"]
            rows.sort(key=lambda row: str(row.get("updated_at") or ""))
        elif "count(*) as row_count" in query:
            rows = [
                {
                    "source_feed_path": source_path,
                    "row_count": self.ingested_source_counts.get(source_path, 1),
                }
                for source_path in sorted(self.ingested_source_paths)
            ]
        else:
            rows = [
                {"source_feed_path": source_path}
                for source_path in sorted(self.ingested_source_paths)
            ]

        class EmptyTable:
            def __init__(self, rows: list[dict]) -> None:
                self._rows = rows

            def to_pylist(self) -> list[dict]:
                return self._rows

        return EmptyTable(rows)


class FakeStorage:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.deleted_paths: list[str] = []
        self.moved_paths: list[tuple[str, str]] = []
        self.not_found_prefix = "Not found:"
        self.move_failures_by_source_path: dict[str, list[Exception]] = {}
        self.move_attempts_by_source_path: dict[str, int] = {}
        self.download_failures_by_path: dict[str, list[Exception]] = {}

    async def list(self, *, path: str):
        prefix = path.strip("/")
        parent = f"{prefix}/" if prefix else ""
        children: dict[str, object] = {}
        for file_path, data in self.files.items():
            if prefix and not file_path.startswith(parent):
                continue
            relative = file_path.removeprefix(parent)
            if "/" in relative:
                name = relative.split("/", 1)[0]
                children[name] = type(
                    "StorageEntry",
                    (),
                    {"name": name, "is_folder": True, "size": None},
                )()
                continue
            children[relative] = type(
                "StorageEntry",
                (),
                {"name": relative, "is_folder": False, "size": len(data)},
            )()
        return list(children.values())

    async def download(self, *, path: str):
        failures = self.download_failures_by_path.get(path)
        if failures:
            raise failures.pop(0)
        if path not in self.files:
            raise ingest_llm_feed_events.RoomException(
                f"{self.not_found_prefix} {path}"
            )
        return type("FileContent", (), {"data": self.files[path]})()

    async def move(
        self, *, source_path: str, destination_path: str, overwrite: bool = False
    ) -> None:
        self.move_attempts_by_source_path[source_path] = (
            self.move_attempts_by_source_path.get(source_path, 0) + 1
        )
        failures = self.move_failures_by_source_path.get(source_path)
        if failures:
            raise failures.pop(0)
        if source_path not in self.files:
            raise ingest_llm_feed_events.RoomException(
                f"{self.not_found_prefix} {source_path}"
            )
        if destination_path in self.files and not overwrite:
            raise ingest_llm_feed_events.RoomException(
                f"Already exists: {destination_path}"
            )
        self.files[destination_path] = self.files.pop(source_path)
        self.moved_paths.append((source_path, destination_path))

    async def stat(self, *, path: str):
        data = self.files.get(path)
        if data is None:
            return None
        return type(
            "StorageEntry",
            (),
            {"name": Path(path).name, "is_folder": False, "size": len(data)},
        )()

    async def delete(self, *, path: str) -> None:
        if path in self.files:
            del self.files[path]
        self.deleted_paths.append(path)


class FakeClient:
    def __init__(self) -> None:
        self.datasets = FakeDatasets()
        self.storage = FakeStorage()


def write_feed_file(path: Path, *, request_ids: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    request_ids = request_ids or ["req-1"]
    lines = []
    for request_id in request_ids:
        lines.append(
            json.dumps(
                {
                    "metadata": {
                        "request_id": request_id,
                        "project_id": "project-1",
                        "room_name": "room-1",
                        "participant_name": "agent-1",
                        "timestamp": "2026-05-19T01:02:03Z",
                        "provider": "openai",
                        "model": "gpt-5.5",
                        "type": "request",
                        "api_path": "/v1/responses",
                    },
                    "payload": {"model": "gpt-5.5", "input": "hello"},
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def feed_file_bytes(*, request_ids: list[str] | None = None) -> bytes:
    request_ids = request_ids or ["req-1"]
    lines = []
    for request_id in request_ids:
        lines.append(
            json.dumps(
                {
                    "metadata": {
                        "request_id": request_id,
                        "project_id": "project-1",
                        "room_name": "room-1",
                        "participant_name": "agent-1",
                        "timestamp": "2026-05-19T01:02:03Z",
                        "provider": "openai",
                        "model": "gpt-5.5",
                        "type": "request",
                        "api_path": "/v1/responses",
                    },
                    "payload": {"model": "gpt-5.5", "input": "hello"},
                }
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def ingest_args(**overrides: object) -> argparse.Namespace:
    defaults = {
        "project_id": None,
        "room": None,
        "connection_mode": "ambient",
        "table": "llm_feed_events",
        "pipeline_runs_table": "",
        "file_status_table": "",
        "storage_access": "filesystem",
        "feed_dir": None,
        "source_prefix": "room://feeds/llm-logger",
        "retained_source_prefix": None,
        "retained_files_dir": None,
        "date_prefix": None,
        "ingest_run_id": "test-run",
        "batch_size": 500,
        "file_batch_size": 100,
        "limit_files": None,
        "stale_file_status_retry_after_seconds": (
            ingest_llm_feed_events.STALE_FILE_STATUS_RETRY_AFTER_SECONDS
        ),
        "repair_partial_retry_source_paths": True,
        "fresh_file_write_mode": "merge",
        "line_limit": None,
        "delete_after_merge": False,
        "file_retention": "none",
        "retained_rescan_days": 2,
        "preview_files": 20,
        "dry_run": False,
        "recursive": True,
        "skip_existing_source_paths": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    client = FakeClient()

    @asynccontextmanager
    async def fake_connect_room(args: argparse.Namespace):
        yield client

    monkeypatch.setattr(ingest_llm_feed_events, "connect_room", fake_connect_room)
    return client


def rows_for_table(client: FakeClient, table: str) -> list[dict]:
    rows: list[dict] = []
    for merge_table, _on, records in client.datasets.merges:
        if merge_table == table:
            rows.extend(records)
    return rows


def test_retain_ingests_before_moving_to_retained_path(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    inbox_file = feed_dir / file_name
    write_feed_file(inbox_file)

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                file_retention="retain",
                retained_files_dir=retained_dir,
                retained_source_prefix="room://llm-logger-files",
            )
        )
    )

    retained_file = retained_dir / "2026" / "05" / "19" / file_name
    assert not inbox_file.exists()
    assert retained_file.exists()

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert len(event_rows) == 1
    assert (
        event_rows[0]["source_feed_path"]
        == f"room://llm-logger-files/2026/05/19/{file_name}"
    )


def test_ingest_records_pipeline_run_when_health_table_enabled(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    write_feed_file(feed_dir / "2026-05-19T01_02_03Z_abcdef.jsonl")

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                pipeline_runs_table="llm_pipeline_runs",
            )
        )
    )

    health_merges = [
        records
        for table, on, records in fake_client.datasets.merges
        if table == "llm_pipeline_runs" and on == "run_id"
    ]
    assert len(health_merges) == 1
    health_row = health_merges[0][0]
    assert health_row["stage"] == "raw_ingest"
    assert health_row["status"] == "succeeded"
    assert health_row["matched_files"] == 1
    assert health_row["processed_files"] == 1
    assert health_row["merged_rows"] == 1


def test_retain_keeps_inbox_file_when_merge_fails(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    inbox_file = feed_dir / file_name
    write_feed_file(inbox_file)
    fake_client.datasets.fail_merge = True

    with pytest.raises(RuntimeError, match="merge failed"):
        asyncio.run(
            ingest_llm_feed_events.ingest(
                ingest_args(
                    feed_dir=feed_dir,
                    file_retention="retain",
                    retained_files_dir=retained_dir,
                    retained_source_prefix="room://llm-logger-files",
                )
            )
        )

    assert inbox_file.exists()
    assert not (retained_dir / "2026" / "05" / "19" / file_name).exists()


def test_retain_moves_previously_merged_inbox_file(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    inbox_file = feed_dir / file_name
    write_feed_file(inbox_file)
    fake_client.datasets.ingested_source_paths.add(
        f"room://llm-logger-files/2026/05/19/{file_name}"
    )

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                file_retention="retain",
                retained_files_dir=retained_dir,
                retained_source_prefix="room://llm-logger-files",
            )
        )
    )

    assert not inbox_file.exists()
    assert (retained_dir / "2026" / "05" / "19" / file_name).exists()
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{file_name}"
    ]


def test_delete_retention_deletes_after_merge(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    write_feed_file(feed_dir / file_name)

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(feed_dir=feed_dir, file_retention="delete")
        )
    )

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert len(event_rows) == 1
    assert event_rows[0]["source_feed_path"] == f"room://feeds/llm-logger/{file_name}"
    assert fake_client.storage.deleted_paths == [f"feeds/llm-logger/{file_name}"]


def test_direct_storage_retain_merges_then_moves_with_status(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    fake_client.storage.files[f"llm/{file_name}"] = feed_file_bytes()

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                pipeline_runs_table="llm_pipeline_runs",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    assert f"llm/{file_name}" not in fake_client.storage.files
    assert retained_path in fake_client.storage.files
    assert fake_client.storage.moved_paths == [(f"llm/{file_name}", retained_path)]
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{file_name}"
    ]
    status_rows = rows_for_table(fake_client, "llm_feed_file_ingest_status")
    assert [row["status"] for row in status_rows] == [
        "downloading",
        "prepared",
        "merging",
        "retaining",
        "complete",
    ]
    assert status_rows[-1]["status"] == "complete"
    assert (
        status_rows[-1]["source_path"]
        == f"room://llm-logger-files/2026/05/19/{file_name}"
    )
    assert {row["attempt_count"] for row in status_rows} == {1}
    heartbeat_rows = rows_for_table(fake_client, "llm_pipeline_runs")
    assert heartbeat_rows[-1]["status"] == "succeeded"
    assert heartbeat_rows[-1]["details_json"].to_json()["phase"] == "succeeded"


def test_direct_storage_insert_mode_inserts_fresh_file_then_moves(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    fake_client.storage.files[f"llm/{file_name}"] = feed_file_bytes()

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                pipeline_runs_table="llm_pipeline_runs",
                file_status_table="llm_feed_file_ingest_status",
                fresh_file_write_mode="insert",
            )
        )
    )

    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    assert fake_client.storage.moved_paths == [(f"llm/{file_name}", retained_path)]
    assert [table for table, _records in fake_client.datasets.inserts] == [
        "llm_feed_events"
    ]
    assert not any(
        table == "llm_feed_events"
        for table, _on, _records in fake_client.datasets.merges
    )
    event_rows = fake_client.datasets.rows_by_table["llm_feed_events"]
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{file_name}"
    ]
    heartbeat_details = rows_for_table(fake_client, "llm_pipeline_runs")[-1][
        "details_json"
    ].to_json()
    assert heartbeat_details["fresh_file_write_mode"] == "insert"
    assert heartbeat_details["inserted_rows"] == 1
    assert heartbeat_details["merged_write_rows"] == 0


def test_direct_storage_retain_supports_dated_feed_folders(
    fake_client: FakeClient,
) -> None:
    file_name = "01_13_29Z_26d938.jsonl"
    raw_path = f"feeds/llm-logger/2026/06/06/{file_name}"
    fake_client.storage.files[raw_path] = feed_file_bytes()

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://feeds/llm-logger",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                pipeline_runs_table="llm_pipeline_runs",
                file_status_table="llm_feed_file_ingest_status",
                date_prefix="2026-06-06",
            )
        )
    )

    retained_path = f"llm-logger-files/2026/06/06/{file_name}"
    assert raw_path not in fake_client.storage.files
    assert retained_path in fake_client.storage.files
    assert fake_client.storage.moved_paths == [(raw_path, retained_path)]
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/06/06/{file_name}"
    ]
    status_rows = rows_for_table(fake_client, "llm_feed_file_ingest_status")
    assert status_rows[-1]["source_path"] == (
        f"room://llm-logger-files/2026/06/06/{file_name}"
    )
    assert status_rows[-1]["status"] == "complete"


def test_direct_storage_retain_retries_transient_move_error(
    fake_client: FakeClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ingest_llm_feed_events,
        "DIRECT_STORAGE_TRANSIENT_BACKOFF_SECONDS",
        0,
    )
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    raw_path = f"llm/{file_name}"
    fake_client.storage.files[raw_path] = feed_file_bytes()
    fake_client.storage.move_failures_by_source_path[raw_path] = [
        ingest_llm_feed_events.RoomException("GCS move failed (status=503).")
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                pipeline_runs_table="llm_pipeline_runs",
            )
        )
    )

    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    assert fake_client.storage.move_attempts_by_source_path[raw_path] == 2
    assert fake_client.storage.moved_paths == [(raw_path, retained_path)]
    assert (
        rows_for_table(fake_client, "llm_feed_file_ingest_status")[-1]["status"]
        == "complete"
    )


def test_direct_storage_dry_run_closes_pipeline_heartbeat(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    fake_client.storage.files[f"llm/{file_name}"] = feed_file_bytes()

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                pipeline_runs_table="llm_pipeline_runs",
                dry_run=True,
            )
        )
    )

    heartbeat_rows = rows_for_table(fake_client, "llm_pipeline_runs")
    assert [row["status"] for row in heartbeat_rows] == [
        "running",
        "running",
        "succeeded",
    ]
    assert heartbeat_rows[-1]["details_json"].to_json()["phase"] == "dry_run"
    assert heartbeat_rows[-1]["matched_files"] == 1
    assert heartbeat_rows[-1]["processed_files"] == 0
    assert fake_client.storage.files == {
        f"llm/{file_name}": feed_file_bytes(),
    }


def test_direct_storage_delete_merges_then_deletes(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    fake_client.storage.files[f"feeds/llm-logger/{file_name}"] = feed_file_bytes()

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://feeds/llm-logger",
                file_retention="delete",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    assert f"feeds/llm-logger/{file_name}" not in fake_client.storage.files
    assert fake_client.storage.deleted_paths == [f"feeds/llm-logger/{file_name}"]
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://feeds/llm-logger/{file_name}"
    ]
    status_rows = rows_for_table(fake_client, "llm_feed_file_ingest_status")
    assert [row["status"] for row in status_rows] == [
        "downloading",
        "prepared",
        "merging",
        "deleting",
        "complete",
    ]


def test_direct_storage_download_failure_continues_and_fails_run(
    fake_client: FakeClient,
) -> None:
    failed_name = "2026-05-19T01_02_03Z_aaaaaa.jsonl"
    ok_name = "2026-05-19T01_02_03Z_bbbbbb.jsonl"
    fake_client.storage.files[f"feeds/llm-logger/{failed_name}"] = feed_file_bytes(
        request_ids=["req-failed"]
    )
    fake_client.storage.files[f"feeds/llm-logger/{ok_name}"] = feed_file_bytes(
        request_ids=["req-ok"]
    )
    fake_client.storage.download_failures_by_path[f"feeds/llm-logger/{failed_name}"] = [
        RuntimeError("download exploded")
    ]

    with pytest.raises(SystemExit):
        asyncio.run(
            ingest_llm_feed_events.ingest(
                ingest_args(
                    storage_access="direct",
                    source_prefix="room://feeds/llm-logger",
                    file_retention="delete",
                    file_status_table="llm_feed_file_ingest_status",
                    pipeline_runs_table="llm_pipeline_runs",
                )
            )
        )

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://feeds/llm-logger/{ok_name}"
    ]
    assert fake_client.storage.deleted_paths == [f"feeds/llm-logger/{ok_name}"]
    assert f"feeds/llm-logger/{failed_name}" in fake_client.storage.files
    status_rows = rows_for_table(fake_client, "llm_feed_file_ingest_status")
    failed_statuses = [
        row["status"]
        for row in status_rows
        if row["source_path"] == f"room://feeds/llm-logger/{failed_name}"
    ]
    assert failed_statuses[-1] == "failed"
    ok_statuses = [
        row["status"]
        for row in status_rows
        if row["source_path"] == f"room://feeds/llm-logger/{ok_name}"
    ]
    assert ok_statuses[-1] == "complete"
    heartbeat_rows = rows_for_table(fake_client, "llm_pipeline_runs")
    assert heartbeat_rows[-1]["status"] == "failed"


def test_direct_storage_retries_merged_retain_status_and_moves_file(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.storage.files[f"llm/{file_name}"] = feed_file_bytes()
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "merged",
            "raw_path": f"llm/{file_name}",
            "retained_path": f"llm-logger-files/2026/05/19/{file_name}",
            "first_seen_at": datetime(2026, 5, 19, 1, 5, tzinfo=UTC),
            "updated_at": datetime(2026, 5, 19, 1, 6, tzinfo=UTC),
            "attempt_count": 2,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                pipeline_runs_table="llm_pipeline_runs",
            )
        )
    )

    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    assert fake_client.storage.moved_paths == [(f"llm/{file_name}", retained_path)]
    final_status = rows_for_table(fake_client, "llm_feed_file_ingest_status")[-1]
    assert final_status["status"] == "complete"
    assert final_status["attempt_count"] == 3
    heartbeat_details = rows_for_table(fake_client, "llm_pipeline_runs")[-1][
        "details_json"
    ].to_json()
    assert heartbeat_details["retry_candidate_files"] == 1
    assert heartbeat_details["retry_merged_files"] == 1


def test_direct_storage_insert_mode_still_merges_retry_file(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.storage.files[f"llm/{file_name}"] = feed_file_bytes()
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "merging",
            "raw_path": f"llm/{file_name}",
            "retained_path": f"llm-logger-files/2026/05/19/{file_name}",
            "first_seen_at": datetime(2026, 5, 19, 1, 5, tzinfo=UTC),
            "updated_at": datetime(2026, 5, 19, 1, 6, tzinfo=UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                pipeline_runs_table="llm_pipeline_runs",
                fresh_file_write_mode="insert",
            )
        )
    )

    assert fake_client.datasets.inserts == []
    assert any(
        table == "llm_feed_events"
        for table, _on, _records in fake_client.datasets.merges
    )
    heartbeat_details = rows_for_table(fake_client, "llm_pipeline_runs")[-1][
        "details_json"
    ].to_json()
    assert heartbeat_details["inserted_rows"] == 0
    assert heartbeat_details["merged_write_rows"] == 1
    assert heartbeat_details["retry_merged_files"] == 1


def test_direct_storage_retry_reads_retained_file_after_lowercase_raw_not_found(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    source_path = f"room://{retained_path}"
    fake_client.storage.not_found_prefix = "not found:"
    fake_client.storage.files[retained_path] = feed_file_bytes()
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "merging",
            "raw_path": f"llm/{file_name}",
            "retained_path": retained_path,
            "first_seen_at": datetime(2026, 5, 19, 1, 5, tzinfo=UTC),
            "updated_at": datetime(2026, 5, 19, 1, 6, tzinfo=UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    assert fake_client.storage.files[retained_path] == feed_file_bytes()
    assert fake_client.storage.moved_paths == []
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [source_path]
    final_status = rows_for_table(fake_client, "llm_feed_file_ingest_status")[-1]
    assert final_status["status"] == "complete"
    assert final_status["attempt_count"] == 2


def test_direct_storage_retry_finalizes_already_merged_file_without_remerging(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    raw_path = f"llm/{file_name}"
    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    source_path = f"room://{retained_path}"
    fake_client.storage.files[raw_path] = feed_file_bytes()
    fake_client.datasets.ingested_source_paths.add(source_path)
    fake_client.datasets.ingested_source_counts[source_path] = 1
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "merging",
            "raw_path": raw_path,
            "retained_path": retained_path,
            "first_seen_at": datetime(2026, 5, 19, 1, 5, tzinfo=UTC),
            "updated_at": datetime(2026, 5, 19, 1, 6, tzinfo=UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    assert not any(
        table == "llm_feed_events"
        for table, _on, _records in fake_client.datasets.merges
    )
    assert fake_client.storage.moved_paths == [(raw_path, retained_path)]
    final_status = rows_for_table(fake_client, "llm_feed_file_ingest_status")[-1]
    assert final_status["status"] == "complete"
    assert final_status["attempt_count"] == 2


def test_direct_storage_retry_repairs_partial_file_before_remerging(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    raw_path = f"llm/{file_name}"
    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    source_path = f"room://{retained_path}"
    fake_client.storage.files[retained_path] = feed_file_bytes(
        request_ids=["req-1", "req-2"]
    )
    fake_client.datasets.ingested_source_paths.add(source_path)
    fake_client.datasets.ingested_source_counts[source_path] = 1
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "merging",
            "raw_path": raw_path,
            "retained_path": retained_path,
            "first_seen_at": datetime(2026, 5, 19, 1, 5, tzinfo=UTC),
            "updated_at": datetime(2026, 5, 19, 1, 6, tzinfo=UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    assert fake_client.datasets.deletes == [
        ("llm_feed_events", f"source_feed_path in ('{source_path}')")
    ]
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["request_id"] for row in event_rows] == ["req-1", "req-2"]
    final_status = rows_for_table(fake_client, "llm_feed_file_ingest_status")[-1]
    assert final_status["status"] == "complete"
    assert final_status["attempt_count"] == 2


def test_direct_storage_skips_fresh_in_progress_status_during_listing(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    raw_path = f"llm/{file_name}"
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.storage.files[raw_path] = feed_file_bytes()
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "downloading",
            "raw_path": raw_path,
            "retained_path": f"llm-logger-files/2026/05/19/{file_name}",
            "first_seen_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
            )
        )
    )

    assert fake_client.storage.moved_paths == []
    assert rows_for_table(fake_client, "llm_feed_events") == []


def test_direct_storage_can_retry_fresh_status_with_zero_retry_window(
    fake_client: FakeClient,
) -> None:
    file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    raw_path = f"llm/{file_name}"
    retained_path = f"llm-logger-files/2026/05/19/{file_name}"
    source_path = f"room://{retained_path}"
    fake_client.storage.files[raw_path] = feed_file_bytes()
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = [
        {
            "source_path": source_path,
            "status": "downloading",
            "raw_path": raw_path,
            "retained_path": retained_path,
            "first_seen_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            "attempt_count": 1,
        }
    ]

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                stale_file_status_retry_after_seconds=0,
            )
        )
    )

    assert fake_client.storage.moved_paths == [(raw_path, retained_path)]
    assert rows_for_table(fake_client, "llm_feed_events")


def test_direct_storage_limit_reserves_capacity_for_listed_files_when_retries_hit_limit(
    fake_client: FakeClient,
) -> None:
    retry_rows = []
    for index in range(3):
        file_name = f"2026-06-17T12_00_0{index}Z_retry{index}.jsonl"
        raw_path = f"feeds/llm/2026/06/17/{file_name}"
        retained_path = f"llm-logger-files/2026/06/17/{file_name}"
        fake_client.storage.files[raw_path] = feed_file_bytes(
            request_ids=[f"retry-{index}"]
        )
        retry_rows.append(
            {
                "source_path": f"room://{retained_path}",
                "status": "merging",
                "raw_path": raw_path,
                "retained_path": retained_path,
                "first_seen_at": datetime(2026, 6, 17, 12, 0, tzinfo=UTC),
                "updated_at": datetime(2026, 6, 17, 12, 1, tzinfo=UTC),
                "attempt_count": 10 - index,
            }
        )
    listed_file_name = "2026-06-18T01_00_00Z_listed.jsonl"
    fake_client.storage.files[f"feeds/llm/2026/06/18/{listed_file_name}"] = (
        feed_file_bytes(request_ids=["listed"])
    )
    fake_client.datasets.rows_by_table["llm_feed_file_ingest_status"] = retry_rows

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://feeds/llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                limit_files=2,
            )
        )
    )

    source_paths = [
        row["source_feed_path"]
        for row in rows_for_table(fake_client, "llm_feed_events")
    ]
    assert f"room://llm-logger-files/2026/06/18/{listed_file_name}" in source_paths
    assert any("/2026/06/17/" in source_path for source_path in source_paths)


def test_direct_storage_listing_limit_prefers_later_dated_folders_without_date_prefix(
    fake_client: FakeClient,
) -> None:
    for index in range(3):
        file_name = f"2026-06-17T12_00_0{index}Z_old{index}.jsonl"
        fake_client.storage.files[f"feeds/llm/2026/06/17/{file_name}"] = (
            feed_file_bytes(request_ids=[f"old-{index}"])
        )
    latest_file_name = "2026-06-19T01_00_00Z_latest.jsonl"
    fake_client.storage.files[f"feeds/llm/2026/06/19/{latest_file_name}"] = (
        feed_file_bytes(request_ids=["latest"])
    )

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                storage_access="direct",
                source_prefix="room://feeds/llm",
                file_retention="retain",
                retained_source_prefix="room://llm-logger-files",
                file_status_table="llm_feed_file_ingest_status",
                limit_files=2,
            )
        )
    )

    source_paths = [
        row["source_feed_path"]
        for row in rows_for_table(fake_client, "llm_feed_events")
    ]
    assert f"room://llm-logger-files/2026/06/19/{latest_file_name}" in source_paths


def test_retain_skips_retained_files_already_in_event_table(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    old_file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    new_file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    write_feed_file(retained_dir / "2026" / "05" / "19" / old_file_name)
    write_feed_file(feed_dir / new_file_name)
    fake_client.datasets.ingested_source_paths.add(
        f"room://llm-logger-files/2026/05/19/{old_file_name}"
    )

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                file_retention="retain",
                retained_files_dir=retained_dir,
                retained_source_prefix="room://llm-logger-files",
            )
        )
    )

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{new_file_name}"
    ]


def test_retain_reprocesses_partially_ingested_retained_file(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    feed_dir.mkdir(parents=True)
    file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    retained_file = retained_dir / "2026" / "05" / "19" / file_name
    write_feed_file(retained_file, request_ids=["req-1", "req-2"])
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.datasets.ingested_source_paths.add(source_path)
    fake_client.datasets.ingested_source_counts[source_path] = 1

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                file_retention="retain",
                retained_files_dir=retained_dir,
                retained_source_prefix="room://llm-logger-files",
                date_prefix="2026-05-19",
                pipeline_runs_table="llm_pipeline_runs",
            )
        )
    )

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["request_id"] for row in event_rows] == ["req-1", "req-2"]
    assert {row["source_feed_path"] for row in event_rows} == {source_path}
    run_details = rows_for_table(fake_client, "llm_pipeline_runs")[-1][
        "details_json"
    ].to_json()
    assert run_details["partial_files"] == 1
    assert run_details["skipped_complete_files"] == 0


def test_retain_revisits_stranded_retained_file_for_date_prefix(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "feeds" / "llm"
    retained_dir = tmp_path / "llm-logger-files"
    feed_dir.mkdir(parents=True)
    file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    retained_file = retained_dir / "2026" / "05" / "19" / file_name
    write_feed_file(retained_file)

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                file_retention="retain",
                retained_files_dir=retained_dir,
                retained_source_prefix="room://llm-logger-files",
                date_prefix="2026-05-19",
            )
        )
    )

    assert retained_file.exists()
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{file_name}"
    ]


def test_none_retention_skips_files_already_in_event_table(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "llm-logger-files"
    old_file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    new_file_name = "2026-05-19T01_02_03Z_abcdef.jsonl"
    old_file = feed_dir / "2026" / "05" / "19" / old_file_name
    new_file = feed_dir / "2026" / "05" / "19" / new_file_name
    write_feed_file(old_file)
    write_feed_file(new_file)
    fake_client.datasets.ingested_source_paths.add(
        f"room://llm-logger-files/2026/05/19/{old_file_name}"
    )

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                source_prefix="room://llm-logger-files",
                file_retention="none",
            )
        )
    )

    assert old_file.exists()
    assert new_file.exists()
    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["source_feed_path"] for row in event_rows] == [
        f"room://llm-logger-files/2026/05/19/{new_file_name}"
    ]


def test_none_retention_reprocesses_partially_ingested_file(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    source_file = feed_dir / "2026" / "05" / "19" / file_name
    write_feed_file(source_file, request_ids=["req-1", "req-2"])
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.datasets.ingested_source_paths.add(source_path)
    fake_client.datasets.ingested_source_counts[source_path] = 1

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                source_prefix="room://llm-logger-files",
                file_retention="none",
            )
        )
    )

    event_rows = rows_for_table(fake_client, "llm_feed_events")
    assert [row["request_id"] for row in event_rows] == ["req-1", "req-2"]
    assert {row["source_feed_path"] for row in event_rows} == {source_path}


def test_none_retention_can_skip_existing_source_paths_without_partial_check(
    tmp_path: Path,
    fake_client: FakeClient,
) -> None:
    feed_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    source_file = feed_dir / "2026" / "05" / "19" / file_name
    write_feed_file(source_file, request_ids=["req-1", "req-2"])
    source_path = f"room://llm-logger-files/2026/05/19/{file_name}"
    fake_client.datasets.ingested_source_paths.add(source_path)
    fake_client.datasets.ingested_source_counts[source_path] = 1

    asyncio.run(
        ingest_llm_feed_events.ingest(
            ingest_args(
                feed_dir=feed_dir,
                source_prefix="room://llm-logger-files",
                file_retention="none",
                skip_existing_source_paths=True,
            )
        )
    )

    assert rows_for_table(fake_client, "llm_feed_events") == []


def test_prepare_preserves_nested_source_path_for_directory_input(
    tmp_path: Path,
) -> None:
    input_dir = tmp_path / "llm-logger-files"
    file_name = "2026-05-19T00_02_03Z_abcdef.jsonl"
    write_feed_file(input_dir / "2026" / "05" / "19" / file_name)
    output_path = tmp_path / "rows.json"

    prepare_llm_feed_events.write_rows(
        input_paths=[input_dir],
        output_path=output_path,
        source_prefix="room://llm-logger-files",
        date_prefix=None,
        ingest_run_id="test-run",
        output_format="json",
    )

    rows = json.loads(output_path.read_text(encoding="utf-8"))
    assert rows[0]["source_feed_path"] == (
        f"room://llm-logger-files/2026/05/19/{file_name}"
    )


def test_invalid_metadata_timestamp_does_not_crash() -> None:
    row = prepare_llm_feed_events.row_from_envelope(
        envelope={
            "metadata": {
                "request_id": "req-1",
                "timestamp": "not-a-timestamp",
            },
            "payload": {"ok": True},
        },
        feed_path="room://feeds/llm-logger/file.jsonl",
        file_name="file.jsonl",
        line_number=1,
        ingest_run_id="test-run",
        ingested_at=prepare_llm_feed_events.datetime.now(prepare_llm_feed_events.UTC),
    )

    assert row["event_timestamp"] is None
