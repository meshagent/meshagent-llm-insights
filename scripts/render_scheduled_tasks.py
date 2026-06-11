"""Render scheduled-task manifests for a target MeshAgent room."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path


DEFAULT_API_URL = "https://api.meshagent.com"
DEFAULT_SOURCE_PREFIX = "room://feeds/llm-logger"
DEFAULT_RETAINED_SOURCE_PREFIX = "room://llm-logger-files"
DEFAULT_OUTPUT_DIR = ".generated/scheduled_tasks"
TASK_TEMPLATE_PATHS = (
    Path("raw_ingest/scheduled_task.llm_feed_ingest.yaml"),
    Path("request_insights/scheduled_task.llm_request_insights.yaml"),
    Path("request_insights/scheduled_task.llm_dashboard_rollups.yaml"),
)


def _validate_single_token(name: str, value: str) -> None:
    if not value.strip():
        raise SystemExit(f"{name} cannot be empty")
    if any(character.isspace() for character in value):
        raise SystemExit(f"{name} cannot contain whitespace: {value!r}")


def _replace_environment_value(text: str, name: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^(\s*- name: {re.escape(name)}\n\s+value: ).*$")
    rendered, count = pattern.subn(rf"\g<1>{value}", text)
    if count == 0:
        raise SystemExit(f"manifest is missing environment value for {name}")
    return rendered


def _replace_command_flag(text: str, flag: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^(\s*){re.escape(flag)}\s+\S+(\s*)$")
    rendered, count = pattern.subn(rf"\g<1>{flag} {value}", text)
    if count == 0:
        raise SystemExit(f"manifest is missing command flag {flag}")
    return rendered


def _remove_command_flag(text: str, flag: str) -> str:
    pattern = re.compile(rf"(?m)^\s*{re.escape(flag)}\s+\S+\n?")
    return pattern.sub("", text)


def render_manifest(
    text: str,
    *,
    room: str,
    api_url: str,
    source_prefix: str,
    file_retention: str,
    retained_source_prefix: str,
) -> str:
    for name, value in (
        ("room", room),
        ("api-url", api_url),
        ("source-prefix", source_prefix),
        ("file-retention", file_retention),
        ("retained-source-prefix", retained_source_prefix),
    ):
        _validate_single_token(name, value)

    rendered = _replace_environment_value(text, "MESHAGENT_ROOM", room)
    rendered = _replace_environment_value(rendered, "MESHAGENT_API_URL", api_url)

    if "--source-prefix" in rendered:
        rendered = _replace_command_flag(rendered, "--source-prefix", source_prefix)
        rendered = _replace_command_flag(rendered, "--file-retention", file_retention)
        if file_retention == "retain":
            rendered = _replace_command_flag(
                rendered,
                "--retained-source-prefix",
                retained_source_prefix,
            )
        else:
            rendered = _remove_command_flag(rendered, "--retained-source-prefix")

    return rendered


def render_scheduled_tasks(
    *,
    root: Path,
    output_dir: Path,
    room: str,
    api_url: str,
    source_prefix: str,
    file_retention: str,
    retained_source_prefix: str,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    rendered_paths: list[Path] = []
    for relative_path in TASK_TEMPLATE_PATHS:
        template_path = root / relative_path
        if not template_path.exists():
            raise SystemExit(f"scheduled task template is missing: {template_path}")
        rendered = render_manifest(
            template_path.read_text(encoding="utf-8"),
            room=room,
            api_url=api_url,
            source_prefix=source_prefix,
            file_retention=file_retention,
            retained_source_prefix=retained_source_prefix,
        )
        output_path = output_dir / template_path.name
        output_path.write_text(rendered, encoding="utf-8")
        rendered_paths.append(output_path)
    return rendered_paths


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Render scheduled-task YAML files for a target MeshAgent room. "
            "This does not deploy tasks; inspect the generated files and pass "
            "them to `meshagent scheduled-task add`."
        )
    )
    parser.add_argument("--room", required=True, help="Room name for task env vars.")
    parser.add_argument(
        "--api-url",
        default=os.environ.get("MESHAGENT_API_URL", DEFAULT_API_URL),
        help=(
            "MeshAgent API URL for task env vars. Defaults to MESHAGENT_API_URL "
            f"or {DEFAULT_API_URL}."
        ),
    )
    parser.add_argument(
        "--source-prefix",
        default=DEFAULT_SOURCE_PREFIX,
        help=f"Room storage prefix for feed files. Defaults to {DEFAULT_SOURCE_PREFIX}.",
    )
    parser.add_argument(
        "--file-retention",
        choices=("retain", "delete"),
        default="retain",
        help="What the raw ingest task does after merging files. Defaults to retain.",
    )
    parser.add_argument(
        "--retained-source-prefix",
        default=DEFAULT_RETAINED_SOURCE_PREFIX,
        help=(
            "Archive prefix used when --file-retention retain. Defaults to "
            f"{DEFAULT_RETAINED_SOURCE_PREFIX}."
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory for rendered manifests. Defaults to {DEFAULT_OUTPUT_DIR}.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    root = Path(__file__).resolve().parents[1]
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = root / output_dir
    rendered_paths = render_scheduled_tasks(
        root=root,
        output_dir=output_dir,
        room=args.room,
        api_url=args.api_url,
        source_prefix=args.source_prefix,
        file_retention=args.file_retention,
        retained_source_prefix=args.retained_source_prefix,
    )
    for path in rendered_paths:
        try:
            display_path = path.relative_to(root)
        except ValueError:
            display_path = path
        print(f"rendered: {display_path}")


if __name__ == "__main__":
    main()
