from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from dashboards._data import DashboardDateRange
from dashboards.build_dashboard import (
    build_html,
    classify_missing_raw_request,
    enrich_request_row,
    fetch_scheduled_task_health,
)


EXAMPLE_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class FakeMetadata:
    name: str | None


@dataclass
class FakeSpec:
    metadata: FakeMetadata


@dataclass
class FakeTask:
    id: str
    room_name: str
    spec: FakeSpec
    schedule: str
    active: bool
    last_status: str | None
    last_start_time: datetime | None
    last_end_time: datetime | None
    last_return_message: str | None


@dataclass
class FakeRun:
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    error: str | None


class FakeAccountClient:
    def __init__(self) -> None:
        self.tasks = [
            FakeTask(
                id="raw-task",
                room_name="llm-logger",
                spec=FakeSpec(FakeMetadata("llm-feed-events-ingest")),
                schedule="0 * * * *",
                active=True,
                last_status="submitted",
                last_start_time=datetime(2026, 5, 27, 10, 0, tzinfo=UTC),
                last_end_time=datetime(2026, 5, 27, 10, 1, tzinfo=UTC),
                last_return_message="processed 12 files",
            ),
            FakeTask(
                id="other-task",
                room_name="llm-logger",
                spec=FakeSpec(FakeMetadata("unrelated")),
                schedule="0 * * * *",
                active=True,
                last_status="submitted",
                last_start_time=None,
                last_end_time=None,
                last_return_message=None,
            ),
            FakeTask(
                id="wrong-room",
                room_name="llm",
                spec=FakeSpec(FakeMetadata("llm-request-insights-build")),
                schedule="0 */6 * * *",
                active=True,
                last_status="failed",
                last_start_time=None,
                last_end_time=None,
                last_return_message=None,
            ),
        ]

    async def list_scheduled_tasks(
        self, *, project_id: str, limit: int
    ) -> list[FakeTask]:
        assert project_id == "project_123"
        assert limit == 100
        return self.tasks

    async def list_scheduled_task_runs(
        self, *, project_id: str, task_id: str, limit: int
    ) -> list[FakeRun]:
        assert project_id == "project_123"
        assert task_id == "raw-task"
        assert limit == 1
        return [
            FakeRun(
                status="submitted",
                started_at=datetime(2026, 5, 27, 10, 0, tzinfo=UTC),
                completed_at=datetime(2026, 5, 27, 10, 1, tzinfo=UTC),
                error=None,
            )
        ]


def test_dashboard_dockerfile_packages_dashboard_pipeline_health_dependency() -> None:
    dockerfile = EXAMPLE_ROOT / "Dockerfile.dashboard"

    assert "COPY llm_insights /app/llm_insights" in dockerfile.read_text(
        encoding="utf-8"
    )


def test_missing_raw_request_gap_classification_distinguishes_expected_from_problem() -> (
    None
):
    latest_insight_processed_at = datetime(2026, 5, 27, 12, 0, tzinfo=UTC)
    now = datetime(2026, 5, 27, 14, 0, tzinfo=UTC)

    expected = classify_missing_raw_request(
        {"last_ingested_at": "2026-05-27T13:00:00+00:00"},
        latest_insight_processed_at=latest_insight_processed_at,
        now=now,
    )
    pending_lag = classify_missing_raw_request(
        {"last_ingested_at": "2026-05-27T08:00:00+00:00"},
        latest_insight_processed_at=latest_insight_processed_at,
        now=now,
    )
    problem = classify_missing_raw_request(
        {"last_ingested_at": "2026-05-26T20:00:00+00:00"},
        latest_insight_processed_at=latest_insight_processed_at,
        now=now,
    )

    assert expected == "expected_pending"
    assert pending_lag == "expected_pending"
    assert problem == "problem_stale"


def test_scheduled_task_health_filters_to_pipeline_tasks_in_room() -> None:
    rows = asyncio.run(
        fetch_scheduled_task_health(
            FakeAccountClient(),
            project_id="project_123",
            room_name="llm-logger",
        )
    )

    assert len(rows) == 1
    assert rows[0]["task_name"] == "llm-feed-events-ingest"
    assert rows[0]["latest_run_status"] == "submitted"


def test_dashboard_pipeline_health_section_shows_expected_and_problem_gaps() -> None:
    row = _priced_row()
    html = build_html(
        [row],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[row],
        detail_limit=25,
        pipeline_health={
            "freshness": {
                "raw_event_rows": 100,
                "raw_request_ids": 20,
                "latest_raw_event_at": "2026-05-27T13:00:00+00:00",
                "latest_raw_ingested_at": "2026-05-27T13:01:00+00:00",
                "insight_request_ids": 18,
                "latest_insight_processed_at": "2026-05-27T12:00:00+00:00",
                "raw_ingest_ahead_seconds": 3660,
            },
            "missing_raw_request_summary": {
                "expected_pending": 1,
                "problem_stale": 2,
                "unknown_no_insight_run": 0,
            },
            "missing_raw_request_rows": [
                {
                    "gap_status": "problem_stale",
                    "request_id": "req_missing",
                    "raw_event_rows": 4,
                    "first_event_at": "2026-05-26T10:00:00+00:00",
                    "last_event_at": "2026-05-26T10:01:00+00:00",
                    "last_ingested_at": "2026-05-26T10:02:00+00:00",
                }
            ],
            "pipeline_run_rows": [
                {
                    "stage": "request_insights",
                    "status": "completed_with_failures",
                    "started_at": "2026-05-27T12:00:00+00:00",
                    "completed_at": "2026-05-27T12:03:00+00:00",
                    "failed_request_ids": 1,
                }
            ],
            "scheduled_task_rows": [
                {
                    "task_name": "llm-request-insights-build",
                    "schedule": "0 */6 * * *",
                    "active": True,
                    "last_status": "submitted",
                }
            ],
            "errors": [],
        },
    )

    assert "Pipeline Health" in html
    assert "Raw IDs missing insights" in html
    assert "Expected gaps are raw request IDs" in html
    assert "problem_stale" in html
    assert "expected pending" in html
    assert "llm-request-insights-build" in html
    assert "Missing expected scheduled tasks" in html
    assert "llm-feed-events-ingest" in html
    assert "completed_with_failures" in html


def test_dashboard_pipeline_health_section_shows_file_status_without_insights() -> None:
    html = build_html(
        [],
        project_name="Fallback",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
        pipeline_health={
            "freshness": {
                "raw_event_rows": 100,
                "raw_request_ids": 20,
                "latest_raw_event_at": "2026-05-27T13:00:00+00:00",
                "latest_raw_ingested_at": "2026-05-27T13:01:00+00:00",
            },
            "insights_available": False,
            "missing_raw_request_summary": {},
            "missing_raw_request_rows": [],
            "file_status": {
                "active_count": 1,
                "failed_count": 1,
                "stale_count": 1,
                "stale_after_minutes": 30,
                "oldest_active_updated_at": "2026-05-27T12:00:00+00:00",
                "summary_rows": [
                    {"status": "complete", "file_count": 10},
                    {"status": "failed", "file_count": 1},
                ],
                "active_rows": [
                    {
                        "status": "failed",
                        "stale": True,
                        "age_minutes": 90,
                        "source_path": "room://llm-logger-files/2026/05/27/file.jsonl",
                        "updated_at": "2026-05-27T12:00:00+00:00",
                        "attempt_count": 3,
                        "last_error": "download failed",
                    }
                ],
                "failed_rows": [
                    {
                        "source_path": "room://llm-logger-files/2026/05/27/file.jsonl",
                        "updated_at": "2026-05-27T12:00:00+00:00",
                        "attempt_count": 3,
                        "last_error": "download failed",
                    }
                ],
            },
            "pipeline_run_rows": [
                {
                    "stage": "raw_ingest",
                    "status": "running",
                    "heartbeat_phase": "processing",
                    "last_heartbeat_at": "2026-05-27T12:01:00+00:00",
                }
            ],
            "scheduled_task_rows": [],
            "errors": [],
        },
    )

    assert "Request insights are unavailable" in html
    assert "Raw file ingest status" in html
    assert "Active or stalled raw files" in html
    assert "Latest failed raw files" in html
    assert "room://llm-logger-files/2026/05/27/file.jsonl" in html
    assert "processing" in html


def test_dashboard_pipeline_summary_shows_operational_status() -> None:
    html = build_html(
        [],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
        pipeline_health={
            "diagnostics_level": "summary",
            "freshness": {
                "insight_request_ids": 120,
                "latest_insight_request_at": "2026-05-27T13:00:00+00:00",
                "latest_insight_processed_at": "2026-05-27T13:05:00+00:00",
            },
            "insights_available": True,
            "missing_raw_request_summary": {},
            "missing_raw_request_rows": [],
            "file_status": {
                "active_count": 0,
                "failed_count": 0,
                "stale_count": 0,
                "summary_rows": [{"status": "complete", "file_count": 8}],
                "active_rows": [],
                "failed_rows": [],
            },
            "pipeline_run_rows": [
                {
                    "stage": "raw_ingest",
                    "status": "succeeded",
                    "completed_at": "2026-05-27T13:01:00+00:00",
                    "processed_files": 8,
                    "merged_rows": 900,
                    "skipped_lines": 0,
                },
                {
                    "stage": "request_insights",
                    "status": "succeeded",
                    "completed_at": "2026-05-27T13:05:00+00:00",
                    "processed_request_ids": 120,
                    "merged_request_ids": 118,
                    "failed_request_ids": 2,
                },
            ],
            "scheduled_task_rows": [],
            "scheduled_tasks_available": False,
            "errors": [],
        },
    )

    assert "Showing fast Pipeline summary" not in html
    assert "Latest raw ingest" in html
    assert "Rows ingested" in html
    assert "900" in html
    assert "File failures" in html
    assert "Latest insights build" in html
    assert "Insight rows" in html
    assert "llm_request_insights processed" in html
    assert "Requests merged" in html
    assert "120" in html
    assert "Raw file ingest status" in html
    assert "Pipeline run history" not in html
    assert "deep mode only" not in html
    assert "Raw request IDs missing from insights" not in html


def test_dashboard_pipeline_skips_missing_task_warning_when_task_status_unavailable() -> (
    None
):
    html = build_html(
        [],
        project_name="Powerboards",
        date_range=DashboardDateRange(mode="all"),
        detail_rows=[],
        detail_limit=25,
        pipeline_health={
            "freshness": {"raw_event_rows": 100, "raw_request_ids": 20},
            "missing_raw_request_summary": {},
            "missing_raw_request_rows": [],
            "pipeline_run_rows": [],
            "scheduled_task_rows": [],
            "scheduled_tasks_available": False,
            "errors": ["Could not read scheduled task health: ValidationError"],
        },
    )

    assert "Could not read scheduled task health: ValidationError" in html
    assert "Scheduled-task status could not be fetched" in html
    assert "Missing expected scheduled tasks" not in html


def _priced_row() -> dict:
    row = {
        "request_id": "req_1234567890",
        "request_at": "2026-05-10T12:00:00+00:00",
        "day": "2026-05-10",
        "provider": "openai",
        "model": "gpt-5.5",
        "billing_model": "gpt-5.5-2026-04-23",
        "client_family": "codex",
        "participant_name": "user@example.com",
        "room_name": "llm-logger",
        "api_path": "/v1/responses",
        "service_tier": "default",
        "cost_status": "priced",
        "had_error": False,
        "status_code": 200,
        "is_complete": True,
        "usage_present": True,
        "saw_initial_request": True,
        "saw_terminal_event": True,
        "total_cost_usd": 1.5,
        "total_input_tokens": 1000,
        "total_output_tokens": 500,
    }
    enrich_request_row(row)
    return row
