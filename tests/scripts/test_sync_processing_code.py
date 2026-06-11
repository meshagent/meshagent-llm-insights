from __future__ import annotations

import pytest

from scripts.sync_processing_code import iter_source_files


def test_iter_source_files_fails_when_expected_worker_folder_is_missing(
    tmp_path,
) -> None:
    (tmp_path / "request_insights").mkdir()
    (tmp_path / "request_insights" / "build.py").write_text("print('ok')\n")
    (tmp_path / "llm_insights").mkdir()
    (tmp_path / "llm_insights" / "pipeline_health.py").write_text("print('ok')\n")

    with pytest.raises(SystemExit, match="expected worker folder is missing"):
        list(
            iter_source_files(
                tmp_path,
                ("llm_insights", "raw_ingest", "request_insights"),
            )
        )


def test_iter_source_files_fails_when_worker_folder_has_no_python_files(
    tmp_path,
) -> None:
    (tmp_path / "raw_ingest").mkdir()
    (tmp_path / "request_insights").mkdir()
    (tmp_path / "request_insights" / "build.py").write_text("print('ok')\n")
    (tmp_path / "llm_insights").mkdir()
    (tmp_path / "llm_insights" / "pipeline_health.py").write_text("print('ok')\n")

    with pytest.raises(SystemExit, match="no python files found"):
        list(
            iter_source_files(
                tmp_path,
                ("llm_insights", "raw_ingest", "request_insights"),
            )
        )


def test_iter_source_files_includes_worker_files_and_shared_package(tmp_path) -> None:
    shared_file = tmp_path / "llm_insights" / "pipeline_health.py"
    raw_file = tmp_path / "raw_ingest" / "ingest.py"
    insights_file = tmp_path / "request_insights" / "build.py"
    shared_file.parent.mkdir()
    raw_file.parent.mkdir()
    insights_file.parent.mkdir()
    shared_file.write_text("print('pipeline')\n")
    raw_file.write_text("print('raw')\n")
    insights_file.write_text("print('insights')\n")

    relative_paths = [
        relative_path.as_posix()
        for _, relative_path in iter_source_files(
            tmp_path, ("llm_insights", "raw_ingest", "request_insights")
        )
    ]

    assert relative_paths == [
        "llm_insights/pipeline_health.py",
        "raw_ingest/ingest.py",
        "request_insights/build.py",
    ]
