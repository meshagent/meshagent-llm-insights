"""Shared dashboard data access helpers."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote

from meshagent.api import Meshagent, RoomClient, WebSocketClientProtocol
from meshagent.api.client import RoomConnectionInfo

from dashboards._lib.sql import sql_literal


DEFAULT_TABLE = "llm_request_insights"
DEFAULT_SOURCE_TABLE = "llm_feed_events"
DEFAULT_DASHBOARD_DAYS = 30


@dataclass(frozen=True)
class DashboardDateRange:
    """Server-side date range used to fetch rows before browser filters run."""

    mode: str
    days: int | None = None
    start_day: date | None = None
    end_day: date | None = None

    @property
    def cache_key(self) -> str:
        if self.mode == "all":
            return "all"
        if self.mode == "custom":
            return f"custom:{self.start_day}:{self.end_day}"
        return f"{self.days}d"

    @property
    def label(self) -> str:
        if self.mode == "all":
            return "all time"
        if self.mode == "custom" and self.start_day and self.end_day:
            return (
                f"{self.start_day.isoformat()} through {self.end_day.isoformat()} UTC"
            )
        if self.days == 1:
            return "today UTC"
        return f"last {self.days} days"

    @property
    def chart_grain(self) -> str:
        if self.mode == "all":
            return "month"
        if self.mode == "custom" and self.start_day and self.end_day:
            span_days = (self.end_day - self.start_day).days + 1
            return "month" if span_days > 90 else "day"
        if self.days == 1:
            return "hour"
        return "day"

    @property
    def chart_title(self) -> str:
        if self.chart_grain == "hour":
            return "Hourly feed spend"
        if self.chart_grain == "month":
            return "Monthly feed spend"
        return "Daily feed spend"

    def sql_predicate(self) -> str:
        if self.mode == "all":
            return "1 = 1"
        if self.mode == "custom":
            if not self.start_day or not self.end_day:
                raise ValueError("custom range requires start and end dates")
            start = datetime.combine(self.start_day, datetime.min.time(), tzinfo=UTC)
            end_exclusive = datetime.combine(
                self.end_day + timedelta(days=1), datetime.min.time(), tzinfo=UTC
            )
            return (
                f"request_at >= cast({sql_literal(start.isoformat())} as timestamp)"
                f" and request_at < cast({sql_literal(end_exclusive.isoformat())} as timestamp)"
            )
        if not self.days or self.days <= 0:
            raise ValueError("date range days must be greater than 0")
        return f"request_at >= now() - interval '{self.days} days'"

    def complete_day_rollup_sql_predicate(self) -> str:
        """Predicate for tables where `request_at` is truncated to the day."""

        current_day_start = "date_trunc('day', now())"
        if self.mode == "all":
            return f"request_at < {current_day_start}"
        if self.mode == "custom":
            return self.sql_predicate()
        if not self.days or self.days <= 0:
            raise ValueError("date range days must be greater than 0")
        start_expr = f"now() - interval '{self.days} days'"
        return (
            "request_at >= "
            f"date_trunc('day', {start_expr}) + interval '1 day'"
            f" and request_at < {current_day_start}"
        )

    def partial_start_day_sql_predicate(self) -> str | None:
        """Source-table predicate for the partial first day in rolling ranges."""

        if self.mode in {"all", "custom"}:
            return None
        if not self.days or self.days <= 0:
            raise ValueError("date range days must be greater than 0")
        start_expr = f"now() - interval '{self.days} days'"
        end_expr = f"date_trunc('day', {start_expr}) + interval '1 day'"
        return f"request_at >= {start_expr} and request_at < {end_expr}"

    def partial_current_day_sql_predicate(self) -> str | None:
        """Source-table predicate for the current partial UTC day."""

        if self.mode == "custom":
            return None
        current_day_start = "date_trunc('day', now())"
        if self.mode == "all":
            return f"request_at >= {current_day_start}"
        if not self.days or self.days <= 0:
            raise ValueError("date range days must be greater than 0")
        return (
            f"request_at >= now() - interval '{self.days} days'"
            f" and request_at >= {current_day_start}"
        )

    def as_render_state(self) -> dict[str, str | bool | None]:
        if self.mode == "custom":
            range_key = "custom"
        elif self.mode == "all":
            range_key = "all"
        elif self.days == 1:
            range_key = "today"
        else:
            range_key = f"{self.days}d"
        return {
            "mode": self.mode,
            "range": range_key,
            "start": self.start_day.isoformat() if self.start_day else None,
            "end": self.end_day.isoformat() if self.end_day else None,
            "label": self.label,
            "serverSide": True,
        }


def parse_dashboard_day(value: str, *, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{option} must be an ISO date like 2026-05-09") from exc


def resolve_dashboard_date_range(
    *,
    range_value: str | None = None,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    default_days: int = DEFAULT_DASHBOARD_DAYS,
) -> DashboardDateRange:
    """Resolve CLI/query/env date inputs into one server-side dashboard range."""

    if (start and not end) or (end and not start):
        raise ValueError("start and end are required together")

    normalized = (range_value or "").strip().lower()
    if start and end and normalized in ("", "custom"):
        start_day = parse_dashboard_day(start, option="start")
        end_day = parse_dashboard_day(end, option="end")
        if end_day < start_day:
            raise ValueError("end must be on or after start")
        return DashboardDateRange(mode="custom", start_day=start_day, end_day=end_day)

    if normalized in ("all", "all-time", "all_time"):
        return DashboardDateRange(mode="all")
    if normalized == "today":
        return DashboardDateRange(mode="preset", days=1)
    if normalized in ("7d", "30d", "90d"):
        return DashboardDateRange(mode="preset", days=int(normalized[:-1]))
    if normalized == "custom":
        raise ValueError("custom range requires start and end")
    if normalized:
        raise ValueError(f"unsupported dashboard range: {range_value!r}")

    resolved_days = days if days is not None else default_days
    if resolved_days <= 0:
        raise ValueError("days must be greater than 0")
    return DashboardDateRange(mode="preset", days=resolved_days)


@asynccontextmanager
async def connect_room(*, project_id: str | None, room: str):
    account_client = await get_account_client()
    try:
        project_id = resolve_project_id(project_id)
        room_name = resolve_room(room)
        connection = await account_client.connect_room(
            project_id=project_id, room=room_name
        )
        async with RoomClient(
            protocol_factory=WebSocketClientProtocol(
                url=connection.room_url, token=connection.jwt
            ).create_factory()
        ) as client:
            yield account_client, client, project_id
    finally:
        await account_client.close()


class _EnvAwareMeshagentClient(Meshagent):
    async def connect_room(self, *, project_id: str, room: str) -> RoomConnectionInfo:
        jwt = os.getenv("MESHAGENT_TOKEN")
        if jwt is not None and room == os.getenv("MESHAGENT_ROOM"):
            return RoomConnectionInfo(
                jwt=jwt,
                room_name=room,
                project_id=project_id,
                room_url=f"{self.base_url}/rooms/{quote(room)}",
            )
        return await super().connect_room(project_id=project_id, room=room)


async def get_account_client() -> Meshagent:
    from meshagent.cli.auth_async import get_access_token
    from meshagent.cli.local_settings import resolve_api_url

    key = os.getenv("MESHAGENT_API_KEY") or os.getenv("MESHAGENT_TOKEN")
    if key is None and os.getenv("MESHAGENT_SESSION_ID") is None:
        key = await get_access_token()
    return _EnvAwareMeshagentClient(base_url=resolve_api_url(), token=key)


def resolve_project_id(project_id: str | None) -> str:
    if project_id is None:
        from meshagent.cli.local_settings import get_active_project

        project_id = os.getenv("MESHAGENT_PROJECT_ID") or get_active_project()
    if project_id is None:
        raise SystemExit(
            "Project ID not specified. Activate a project or pass --project-id."
        )
    return project_id


def resolve_room(room_name: str | None) -> str:
    room_name = room_name or os.getenv("MESHAGENT_ROOM")
    if room_name is None:
        raise SystemExit("Room not specified. Pass --room or set MESHAGENT_ROOM.")
    return room_name


async def run_sql(client: RoomClient, query: str, table: str) -> list[dict[str, Any]]:
    result = await client.datasets.sql(query=query, tables=[table])
    return result.to_pylist()


async def fetch_project_display_name(account_client: Any, project_id: str) -> str:
    try:
        project = await account_client.get_project(project_id)
    except Exception:
        return project_id
    if not isinstance(project, dict):
        return project_id
    name = project.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return project_id
