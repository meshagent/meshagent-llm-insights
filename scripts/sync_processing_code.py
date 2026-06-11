"""Sync LLM proxy processing code to room storage for scheduled tasks."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Iterable
from pathlib import Path

from meshagent.api import RoomClient, WebSocketClientProtocol
from meshagent.cli.helper import get_client, resolve_project_id, resolve_room


DEFAULT_WORKER_SUBPATH = ".jobs/llm_proxy_processing/current"
PRODUCTION_FOLDERS = ("llm_insights", "raw_ingest", "request_insights")
PRODUCTION_FILES: tuple[str, ...] = ()


def normalize_storage_subpath(value: str) -> str:
    return value.strip().strip("/")


def iter_source_files(
    root: Path, folder_names: Iterable[str]
) -> Iterable[tuple[Path, Path]]:
    for folder_name in folder_names:
        folder = root / folder_name
        if not folder.is_dir():
            raise SystemExit(
                f"expected worker folder is missing: {folder}; run this script "
                "from a checkout that contains the full example directory"
            )
        found_any = False
        for path in sorted(folder.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            found_any = True
            yield path, path.relative_to(root)
        if not found_any:
            raise SystemExit(f"no python files found under {folder}")

    for file_name in PRODUCTION_FILES:
        path = root / file_name
        if not path.exists():
            raise SystemExit(f"expected worker file is missing: {path}")
        yield path, path.relative_to(root)


async def sync_code(args: argparse.Namespace) -> None:
    root = Path(__file__).resolve().parents[1]
    worker_subpath = normalize_storage_subpath(args.worker_subpath)
    folders = tuple(args.folder or PRODUCTION_FOLDERS)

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
            synced_count = 0
            for source_path, relative_path in iter_source_files(root, folders):
                target_path = f"{worker_subpath}/{relative_path.as_posix()}"
                if args.dry_run:
                    print(f"would sync: {source_path} -> room://{target_path}")
                    continue
                await client.storage.upload(
                    path=target_path,
                    data=source_path.read_bytes(),
                    overwrite=True,
                    name=source_path.name,
                    mime_type="text/x-python",
                )
                synced_count += 1
                print(f"synced: room://{target_path}")
            if args.dry_run:
                print(f"dry run complete for room://{worker_subpath}")
            else:
                print(f"synced {synced_count} files to room://{worker_subpath}")
    finally:
        await account_client.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Upload the LLM proxy processing worker code to room storage so "
            "scheduled tasks can run it. MeshAgent SDK packages come from the "
            "scheduled-task container image and are not synced."
        )
    )
    parser.add_argument("--project-id", help="Project id. Defaults to active project.")
    parser.add_argument("--room", required=True, help="Room name.")
    parser.add_argument(
        "--worker-subpath",
        default=DEFAULT_WORKER_SUBPATH,
        help=(
            "Room storage subpath where processing code is synced. Defaults to "
            f"{DEFAULT_WORKER_SUBPATH}."
        ),
    )
    parser.add_argument(
        "--folder",
        choices=PRODUCTION_FOLDERS,
        action="append",
        help=(
            "Specific production folder to sync. Defaults to llm_insights, "
            "raw_ingest, and request_insights."
        ),
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> None:
    try:
        asyncio.run(sync_code(parse_args()))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
