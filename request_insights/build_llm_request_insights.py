"""Build request-level LLM proxy insights from `llm_feed_events`.

The raw feed table stores one row per request envelope, stream event, or final
response. This entrypoint groups those rows by `request_id`, dispatches by
`(provider, api_path)`, extracts one normalized analytics row, and merges it
into `llm_request_insights`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from meshagent.api import RoomClient, WebSocketClientProtocol
from meshagent.api.client import Meshagent, RoomConnectionInfo

from request_insights.helpers import (
    chunked,
    json_default,
    sql_in,
    sql_literal,
    validate_table_name,
)
from request_insights.pipeline import (
    create_table_columns_sql,
    dataset_record,
    process_request,
)
from request_insights.schema import (
    DEFAULT_SOURCE_TABLE,
    DEFAULT_TARGET_TABLE,
    Row,
)
from llm_insights.pipeline_health import (
    DEFAULT_PIPELINE_RUNS_TABLE,
    create_pipeline_runs_table_columns_sql,
    pipeline_run_id,
    pipeline_run_record,
    record_pipeline_run,
    utc_now_naive,
)


TERMINAL_EVENT_TYPES = (
    "response.completed",
    "response.done",
    "response.failed",
    "response.incomplete",
    "message_stop",
    "error",
)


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


async def resolve_project_id(project_id: str | None) -> str:
    if project_id is None:
        from meshagent.cli.local_settings import get_active_project

        project_id = os.getenv("MESHAGENT_PROJECT_ID") or get_active_project()
    if project_id is None:
        raise SystemExit(
            "Project ID not specified. Activate a project or pass --project-id."
        )
    return project_id


def resolve_room(room_name: str | None) -> str | None:
    return room_name or os.getenv("MESHAGENT_ROOM")


@asynccontextmanager
async def connect_room(args: argparse.Namespace) -> AsyncIterator[RoomClient]:
    if args.connection_mode == "ambient":
        async with RoomClient() as client:
            yield client
        return

    if args.room is None:
        raise SystemExit("--room is required when --connection-mode account")

    account_client = await get_account_client()
    try:
        project_id = await resolve_project_id(args.project_id)
        room_name = resolve_room(args.room)
        if room_name is None:
            raise SystemExit("--room is required when --connection-mode account")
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


def _where_clauses(args: argparse.Namespace) -> list[str]:
    clauses = ["request_id is not null"]
    since = args.since
    if args.since_hours is not None:
        since = (
            (datetime.now(UTC) - timedelta(hours=args.since_hours))
            .isoformat()
            .replace("+00:00", "Z")
        )
    if since:
        clauses.append(f"ingested_at >= {sql_literal(since)}")
    if args.until:
        clauses.append(f"ingested_at < {sql_literal(args.until)}")
    if args.since_event_at:
        clauses.append(f"event_timestamp >= {sql_literal(args.since_event_at)}")
    if args.until_event_at:
        clauses.append(f"event_timestamp < {sql_literal(args.until_event_at)}")
    if args.provider:
        clauses.append(f"provider = {sql_literal(args.provider)}")
    if args.api_path:
        clauses.append(f"api_path = {sql_literal(args.api_path)}")
    if args.request_id:
        clauses.append(f"request_id in ({sql_in(args.request_id)})")
    return clauses


async def fetch_request_ids(
    *,
    client: RoomClient,
    source_table: str,
    target_table: str,
    args: argparse.Namespace,
) -> list[str]:
    where_sql = " and ".join(_where_clauses(args))
    limit_sql = f"limit {args.limit_request_ids}" if args.limit_request_ids else ""
    target_cost_status = args.target_cost_status or []
    if args.pending_only or target_cost_status:
        target_filters: list[str] = []
        if args.pending_only:
            target_filters.append(
                """
                (
                    target_requests.request_id is null
                    or target_requests.processed_at is null
                    or source_requests.last_ingested_at > target_requests.processed_at
                    or target_requests.event_count is null
                    or source_requests.event_count != target_requests.event_count
                    or target_requests.stream_event_count is null
                    or source_requests.stream_event_count != target_requests.stream_event_count
                    or target_requests.request_row_count is null
                    or source_requests.request_row_count != target_requests.request_row_count
                    or target_requests.response_row_count is null
                    or source_requests.response_row_count != target_requests.response_row_count
                    or target_requests.source_fingerprint is null
                    or source_requests.source_fingerprint != target_requests.source_fingerprint
                    or (
                        source_requests.saw_terminal_event
                        and (
                            target_requests.saw_terminal_event is null
                            or target_requests.saw_terminal_event = false
                        )
                    )
                )
                """
            )
        if target_cost_status:
            target_filters.append(
                f"target_requests.cost_status in ({sql_in(target_cost_status)})"
            )
        target_where_sql = " and ".join(target_filters)
        join_type = "left join" if args.pending_only else "join"
        table = await client.datasets.sql(
            query=f"""
                with source_requests as (
                    select request_id,
                           min(ingested_at) as first_ingested_at,
                           max(ingested_at) as last_ingested_at,
                           min(event_timestamp) as first_event_at,
                           count(*) as event_count,
                           sum(case when metadata_type = 'event' then 1 else 0 end)
                               as stream_event_count,
                           sum(case when metadata_type = 'request' then 1 else 0 end)
                               as request_row_count,
                           sum(case when metadata_type = 'response' then 1 else 0 end)
                               as response_row_count,
                           md5(
                               string_agg(
                                   coalesce(event_id, '')
                                   || ':'
                                   || coalesce(raw_event_hash, '')
                                   || ':'
                                   || coalesce(payload_hash, '')
                                   || ':'
                                   || case
                                       when payload_json_text is null then '0'
                                       else '1'
                                   end,
                                   '|'
                                   order by event_timestamp,
                                            source_line_number nulls last,
                                            event_id
                               )
                           ) as source_fingerprint,
                           sum(
                               case
                                   when metadata_type = 'response'
                                        or provider_event_type in ({sql_in(TERMINAL_EVENT_TYPES)})
                                   then 1
                                   else 0
                               end
                           ) > 0 as saw_terminal_event
                    from {source_table}
                    where {where_sql}
                    group by request_id
                )
                select source_requests.request_id
                from source_requests
                {join_type} {target_table} target_requests
                    on source_requests.request_id = target_requests.request_id
                where {target_where_sql}
                order by source_requests.first_ingested_at nulls last,
                         source_requests.first_event_at nulls last,
                         source_requests.request_id
                {limit_sql}
            """,
            tables=[source_table, target_table],
        )
        return [row["request_id"] for row in table.to_pylist()]

    table = await client.datasets.sql(
        query=f"""
            select request_id
            from (
                select request_id,
                       min(ingested_at) as first_ingested_at,
                       min(event_timestamp) as first_event_at
                from {source_table}
                where {where_sql}
                group by request_id
            )
            order by first_ingested_at nulls last, first_event_at nulls last, request_id
            {limit_sql}
        """,
        tables=[source_table],
    )
    return [row["request_id"] for row in table.to_pylist()]


async def fetch_rows_for_request_ids(
    *, client: RoomClient, source_table: str, request_ids: list[str]
) -> dict[str, list[Row]]:
    if not request_ids:
        return {}
    table = await client.datasets.sql(
        query=f"""
            select event_id, request_id, user_agent, project_id, participant_name,
                   room_name, event_timestamp, api_host, api_path, provider, model,
                   metadata_type, method, latency_ms, status_code,
                   provider_event_type, source_line_number, raw_event_hash,
                   payload_hash, payload_json_text, payload_json
            from {source_table}
            where request_id in ({sql_in(request_ids)})
            order by request_id, event_timestamp, source_line_number, event_id
        """,
        tables=[source_table],
    )
    grouped: dict[str, list[Row]] = defaultdict(list)
    for row in table.to_pylist():
        grouped[row["request_id"]].append(row)
    return grouped


async def merge_insight_rows(
    *,
    client: RoomClient,
    target_table: str,
    rows: list[Row],
    merge_batch_size: int,
) -> None:
    for batch in chunked(rows, merge_batch_size):
        await client.datasets.merge(
            table=target_table,
            on="request_id",
            records=[dataset_record(row) for row in batch],
        )


async def build_request_insights(args: argparse.Namespace) -> None:
    source_table = validate_table_name(args.source_table)
    target_table = validate_table_name(args.target_table)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be greater than zero")
    if args.merge_batch_size <= 0:
        raise SystemExit("--merge-batch-size must be greater than zero")

    run_started_at = utc_now_naive()
    run_id = pipeline_run_id("request_insights", args.pipeline_run_id)

    async with connect_room(args) as client:
        request_ids = await fetch_request_ids(
            client=client,
            source_table=source_table,
            target_table=target_table,
            args=args,
        )
        print(f"matched {len(request_ids)} request_ids")

        processed_count = 0
        merged_count = 0
        failures: list[tuple[str, str]] = []
        provider_counts: Counter[str] = Counter()
        cost_status_counts: Counter[str] = Counter()
        path_counts: Counter[tuple[str | None, str | None]] = Counter()

        # Pipeline the batches: while batch N extracts + merges, batch N+1's row
        # fetch runs in the background. SQL roundtrips and CPU work overlap.
        batches = list(chunked(request_ids, args.batch_size))
        prefetch: asyncio.Task[dict[str, list[Row]]] | None = None
        if batches:
            prefetch = asyncio.create_task(
                fetch_rows_for_request_ids(
                    client=client,
                    source_table=source_table,
                    request_ids=batches[0],
                )
            )

        for index, request_id_batch in enumerate(batches):
            assert prefetch is not None
            groups = await prefetch
            prefetch = None
            if index + 1 < len(batches):
                prefetch = asyncio.create_task(
                    fetch_rows_for_request_ids(
                        client=client,
                        source_table=source_table,
                        request_ids=batches[index + 1],
                    )
                )

            insight_rows: list[Row] = []
            for request_id in request_id_batch:
                rows = groups.get(request_id) or []
                if not rows:
                    failures.append((request_id, "no rows returned"))
                    continue
                try:
                    insight = process_request(rows)
                except Exception as exc:
                    failures.append((request_id, f"{type(exc).__name__}: {exc}"))
                    continue
                insight_rows.append(insight)
                provider_counts[insight.get("provider") or "unknown"] += 1
                cost_status_counts[insight.get("cost_status") or "unknown"] += 1
                path_counts[(insight.get("provider"), insight.get("api_path"))] += 1

            processed_count += len(insight_rows)
            if args.dry_run:
                for row in insight_rows[: args.preview_rows]:
                    print(json.dumps(row, indent=2, default=json_default))
            else:
                await merge_insight_rows(
                    client=client,
                    target_table=target_table,
                    rows=insight_rows,
                    merge_batch_size=args.merge_batch_size,
                )
                merged_count += len(insight_rows)
            print(
                f"processed batch: {len(insight_rows)} rows "
                f"({processed_count}/{len(request_ids)} total)"
            )

        await record_pipeline_run(
            client,
            table=args.pipeline_runs_table,
            row=pipeline_run_record(
                run_id=run_id,
                stage="request_insights",
                status="succeeded" if not failures else "completed_with_failures",
                started_at=run_started_at,
                completed_at=utc_now_naive(),
                source_table=source_table,
                target_table=target_table,
                matched_request_ids=len(request_ids),
                processed_request_ids=processed_count,
                merged_request_ids=merged_count,
                failed_request_ids=len(failures),
                details={
                    "providers": dict(sorted(provider_counts.items())),
                    "cost_status": dict(sorted(cost_status_counts.items())),
                    "paths": {
                        f"{provider}:{path}": count
                        for (provider, path), count in sorted(path_counts.items())
                    },
                    "sample_failures": failures[:20],
                },
            ),
        )

    print(f"processed rows: {processed_count}")
    if not args.dry_run:
        print(f"merged rows: {merged_count}")
    print(f"failures: {len(failures)}")
    if failures:
        for request_id, message in failures[:20]:
            print(f"  {request_id}: {message}")
    print(f"providers: {dict(sorted(provider_counts.items()))}")
    print(f"cost_status: {dict(sorted(cost_status_counts.items()))}")
    print(
        "paths: "
        + json.dumps(
            {
                f"{provider}:{path}": count
                for (provider, path), count in path_counts.items()
            },
            sort_keys=True,
        )
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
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
    parser.add_argument("--source-table", default=DEFAULT_SOURCE_TABLE)
    parser.add_argument("--target-table", default=DEFAULT_TARGET_TABLE)
    parser.add_argument("--since", help="Inclusive lower ingested_at bound.")
    parser.add_argument("--until", help="Exclusive upper ingested_at bound.")
    parser.add_argument(
        "--since-hours",
        type=float,
        help="Process requests with raw rows ingested in the last N hours.",
    )
    parser.add_argument(
        "--since-event-at", help="Optional inclusive event_timestamp bound."
    )
    parser.add_argument(
        "--until-event-at", help="Optional exclusive event_timestamp bound."
    )
    parser.add_argument("--provider", choices=("openai", "anthropic"))
    parser.add_argument("--api-path")
    parser.add_argument("--request-id", action="append", help="Specific request_id.")
    parser.add_argument(
        "--target-cost-status",
        action="append",
        help=(
            "Reprocess request_ids whose existing target insight row has this "
            "cost_status. Repeat for multiple statuses."
        ),
    )
    parser.add_argument(
        "--pending-only",
        action="store_true",
        help=(
            "Only process request_ids whose raw rows are missing from the target "
            "table or have a newer ingested_at than the target processed_at."
        ),
    )
    parser.add_argument("--limit-request-ids", type=int)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--merge-batch-size", type=int, default=500)
    parser.add_argument("--preview-rows", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--print-create-table-columns",
        action="store_true",
        help="Print the column spec for `meshagent room dataset create` and exit.",
    )
    parser.add_argument(
        "--print-pipeline-runs-table-columns",
        action="store_true",
        help=(
            "Print the pipeline run table column spec for "
            "`meshagent room dataset create` and exit."
        ),
    )
    parser.add_argument(
        "--pipeline-run-id",
        help=(
            "Optional id suffix for this run in the pipeline health table. "
            "Defaults to a timestamped id."
        ),
    )
    parser.add_argument(
        "--pipeline-runs-table",
        default=DEFAULT_PIPELINE_RUNS_TABLE,
        help="Dataset table for persisted pipeline run health.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.print_create_table_columns:
        print(create_table_columns_sql())
        return
    if args.print_pipeline_runs_table_columns:
        print(create_pipeline_runs_table_columns_sql())
        return
    asyncio.run(build_request_insights(args))


if __name__ == "__main__":
    main()
