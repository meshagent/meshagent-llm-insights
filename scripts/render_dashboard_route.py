"""Render the dashboard route manifest with explicit service targets."""

from __future__ import annotations

import argparse
from pathlib import Path


DEFAULT_OUTPUT_PATH = ".generated/dashboard_route.yaml"
DEFAULT_WEB_SERVICE = "llm-dashboard-web"
DEFAULT_ASSISTANT_SERVICE = "llm-dashboard-assistant"


def _validate_single_token(name: str, value: str) -> None:
    if not value.strip():
        raise SystemExit(f"{name} cannot be empty")
    if any(character.isspace() for character in value):
        raise SystemExit(f"{name} cannot contain whitespace: {value!r}")


def render_dashboard_route(
    *,
    domain: str,
    room: str,
    web_service: str = DEFAULT_WEB_SERVICE,
    assistant_service: str = DEFAULT_ASSISTANT_SERVICE,
) -> str:
    for name, value in (
        ("domain", domain),
        ("room", room),
        ("web-service", web_service),
        ("assistant-service", assistant_service),
    ):
        _validate_single_token(name, value)

    return f"""version: v1
kind: Route
metadata:
  name: {domain}
  annotations:
    meshagent.service.id: {web_service}
domain: {domain}
backend:
  room:
    name: {room}
paths:
  - path: /messages
    pathType: prefix
    targetPort: {assistant_service}:3001
  - path: /
    pathType: prefix
    targetPort: {web_service}:8000
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Render dashboard route YAML with explicit service:port targets. "
            "This does not create or update the route."
        )
    )
    parser.add_argument("--domain", required=True, help="Dashboard domain name.")
    parser.add_argument("--room", required=True, help="Room name for route backend.")
    parser.add_argument(
        "--web-service",
        default=DEFAULT_WEB_SERVICE,
        help=f"Dashboard web service name. Defaults to {DEFAULT_WEB_SERVICE}.",
    )
    parser.add_argument(
        "--assistant-service",
        default=DEFAULT_ASSISTANT_SERVICE,
        help=(
            "Dashboard assistant service name. Defaults to "
            f"{DEFAULT_ASSISTANT_SERVICE}."
        ),
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output YAML path. Defaults to {DEFAULT_OUTPUT_PATH}.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    root = Path(__file__).resolve().parents[1]
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = root / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        render_dashboard_route(
            domain=args.domain,
            room=args.room,
            web_service=args.web_service,
            assistant_service=args.assistant_service,
        ),
        encoding="utf-8",
    )
    try:
        display_path = output_path.relative_to(root)
    except ValueError:
        display_path = output_path
    print(f"rendered: {display_path}")


if __name__ == "__main__":
    main()
