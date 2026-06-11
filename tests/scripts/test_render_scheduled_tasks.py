from __future__ import annotations

from pathlib import Path

import pytest

from scripts.render_scheduled_tasks import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_RETAINED_SOURCE_PREFIX,
    DEFAULT_SOURCE_PREFIX,
    TASK_TEMPLATE_PATHS,
    render_manifest,
    render_scheduled_tasks,
)
from scripts.render_scheduled_tasks import main as render_main


EXAMPLE_ROOT = Path(__file__).resolve().parents[2]


def test_render_scheduled_tasks_writes_room_specific_manifests(tmp_path) -> None:
    rendered_paths = render_scheduled_tasks(
        root=EXAMPLE_ROOT,
        output_dir=tmp_path,
        room="test-room",
        api_url="http://example.local",
        source_prefix="room://feeds/test-feed",
        file_retention="retain",
        retained_source_prefix="room://archive/test-feed",
    )

    assert [path.name for path in rendered_paths] == [
        path.name for path in TASK_TEMPLATE_PATHS
    ]
    rendered_text = "\n".join(
        path.read_text(encoding="utf-8") for path in rendered_paths
    )
    assert "value: test-room" in rendered_text
    assert "value: http://example.local" in rendered_text
    assert "room://feeds/test-feed" in rendered_text
    assert "room://archive/test-feed" in rendered_text
    assert "value: llm-logger" not in rendered_text
    assert "https://api.meshagent.com" not in rendered_text


def test_render_manifest_delete_retention_removes_archive_prefix() -> None:
    template_text = (
        "command: >-\n"
        "  worker\n"
        "  --source-prefix room://feeds/llm-logger\n"
        "  --file-retention retain\n"
        "  --retained-source-prefix room://llm-logger-files\n"
        "environment:\n"
        "  - name: MESHAGENT_ROOM\n"
        "    value: llm-logger\n"
        "  - name: MESHAGENT_API_URL\n"
        "    value: https://api.meshagent.com\n"
    )

    rendered = render_manifest(
        template_text,
        room="test-room",
        api_url="http://example.local",
        source_prefix="room://feeds/test-feed",
        file_retention="delete",
        retained_source_prefix="room://archive/test-feed",
    )

    assert "--file-retention delete" in rendered
    assert "--retained-source-prefix" not in rendered


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("room", ""),
        ("source-prefix", "room://feeds/with space"),
    ],
)
def test_render_manifest_rejects_empty_or_whitespace_values(name, value) -> None:
    template_text = (
        "environment:\n"
        "  - name: MESHAGENT_ROOM\n"
        "    value: llm-logger\n"
        "  - name: MESHAGENT_API_URL\n"
        "    value: https://api.meshagent.com\n"
    )
    kwargs = {
        "room": "test-room",
        "api_url": "http://example.local",
        "source_prefix": "room://feeds/test-feed",
        "file_retention": "retain",
        "retained_source_prefix": "room://archive/test-feed",
    }
    kwargs[name.replace("-", "_")] = value

    with pytest.raises(SystemExit):
        render_manifest(template_text, **kwargs)


def test_default_output_dir_is_gitignored_path() -> None:
    assert DEFAULT_OUTPUT_DIR == ".generated/scheduled_tasks"


def test_default_rendered_feed_ingest_uses_llm_logger_archive(tmp_path) -> None:
    rendered_paths = render_scheduled_tasks(
        root=EXAMPLE_ROOT,
        output_dir=tmp_path,
        room="llm-logger",
        api_url="https://api.meshagent.com",
        source_prefix=DEFAULT_SOURCE_PREFIX,
        file_retention="retain",
        retained_source_prefix=DEFAULT_RETAINED_SOURCE_PREFIX,
    )

    feed_manifest = next(
        path
        for path in rendered_paths
        if path.name == "scheduled_task.llm_feed_ingest.yaml"
    )
    rendered = feed_manifest.read_text(encoding="utf-8")
    assert "--source-prefix room://feeds/llm-logger" in rendered
    assert "--retained-source-prefix room://llm-logger-files" in rendered


def test_cli_accepts_absolute_output_dir(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "render_scheduled_tasks",
            "--room",
            "test-room",
            "--api-url",
            "http://example.local",
            "--output-dir",
            str(tmp_path),
        ],
    )

    render_main()

    output = capsys.readouterr().out
    assert str(tmp_path / "scheduled_task.llm_feed_ingest.yaml") in output
    rendered = (tmp_path / "scheduled_task.llm_feed_ingest.yaml").read_text(
        encoding="utf-8"
    )
    assert "value: test-room" in rendered
    assert "value: http://example.local" in rendered
