"""Build daily dashboard rollups from `llm_request_insights`.

The live dashboard reads this compact snapshot table for complete UTC days so
charts and KPIs do not need to scan all request rows on every page load. It
still reads `llm_request_insights` for request details and partial boundary
days.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from typing import Any

from llm_insights.pipeline_health import (
    DEFAULT_PIPELINE_RUNS_TABLE,
    pipeline_run_id,
    pipeline_run_record,
    record_pipeline_run,
    utc_now_naive,
)
from request_insights.build_llm_request_insights import connect_room
from request_insights.dashboard_rollups import (
    DEFAULT_DASHBOARD_ROLLUP_TABLE,
    create_dashboard_rollup_table_columns_sql,
    dashboard_rollup_build_id,
    dashboard_rollup_record,
    dashboard_rollup_select_sql,
)
from request_insights.helpers import chunked, sql_literal, validate_table_name
from request_insights.schema import DEFAULT_TARGET_TABLE


def _where_clauses(args: argparse.Namespace) -> list[str]:
    clauses = ["request_at is not null"]
    if args.since:
        clauses.append(f"request_at >= cast({sql_literal(args.since)} as timestamp)")
    if args.until:
        clauses.append(f"request_at < cast({sql_literal(args.until)} as timestamp)")
    return clauses


async def fetch_daily_rollup_rows(
    *,
    client: Any,
    source_table: str,
    where_clause: str,
) -> list[dict[str, Any]]:
    table = await client.datasets.sql(
        query=dashboard_rollup_select_sql(source_table, where_clause=where_clause),
        tables=[source_table],
    )
    return table.to_pylist()


async def merge_rollup_rows(
    *,
    client: Any,
    target_table: str,
    rows: list[dict[str, Any]],
    merge_batch_size: int,
) -> None:
    for batch in chunked(rows, merge_batch_size):
        await client.datasets.merge(
            table=target_table,
            on="rollup_key",
            records=batch,
        )


async def build_dashboard_rollups(args: argparse.Namespace) -> None:
    source_table = validate_table_name(args.source_table)
    target_table = validate_table_name(args.target_table)
    if args.merge_batch_size <= 0:
        raise SystemExit("--merge-batch-size must be greater than zero")

    run_started_at = utc_now_naive()
    run_id = pipeline_run_id("dashboard_rollups", args.pipeline_run_id)
    build_id = dashboard_rollup_build_id(args.build_id)
    built_at = datetime.now(UTC).replace(tzinfo=None)
    where_clause = " and ".join(_where_clauses(args))

    async with connect_room(args) as client:
        source_rows = await fetch_daily_rollup_rows(
            client=client,
            source_table=source_table,
            where_clause=where_clause,
        )
        rollup_rows = [
            dashboard_rollup_record(
                row=row,
                build_id=build_id,
                built_at=built_at,
                source_table=source_table,
            )
            for row in source_rows
        ]
        if args.dry_run:
            print(f"matched rollup rows: {len(rollup_rows)}")
            for row in rollup_rows[: args.preview_rows]:
                print(row)
            merged_count = 0
        else:
            await merge_rollup_rows(
                client=client,
                target_table=target_table,
                rows=rollup_rows,
                merge_batch_size=args.merge_batch_size,
            )
            merged_count = len(rollup_rows)
            await record_pipeline_run(
                client,
                table=args.pipeline_runs_table,
                row=pipeline_run_record(
                    run_id=run_id,
                    stage="dashboard_rollups",
                    status="succeeded",
                    started_at=run_started_at,
                    completed_at=utc_now_naive(),
                    source_table=source_table,
                    target_table=target_table,
                    merged_rows=merged_count,
                    details={
                        "build_id": build_id,
                        "where_clause": where_clause,
                        "matched_rollup_rows": len(source_rows),
                        "rollup_grain": "day",
                    },
                ),
            )

    print(f"build_id: {build_id}")
    print(f"matched rollup rows: {len(rollup_rows)}")
    if not args.dry_run:
        print(f"merged rollup rows: {merged_count}")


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
    parser.add_argument("--source-table", default=DEFAULT_TARGET_TABLE)
    parser.add_argument("--target-table", default=DEFAULT_DASHBOARD_ROLLUP_TABLE)
    parser.add_argument("--since", help="Inclusive lower request_at bound.")
    parser.add_argument("--until", help="Exclusive upper request_at bound.")
    parser.add_argument("--build-id", help="Optional snapshot build id.")
    parser.add_argument("--merge-batch-size", type=int, default=500)
    parser.add_argument("--preview-rows", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--print-create-table-columns",
        action="store_true",
        help="Print the column spec for `meshagent room dataset create` and exit.",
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
        print(create_dashboard_rollup_table_columns_sql())
        return
    asyncio.run(build_dashboard_rollups(args))


if __name__ == "__main__":
    main()
