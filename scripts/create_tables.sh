#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: create_tables.sh [--project-id PROJECT_ID] --room ROOM [--mode create_if_not_exists] [--skip-insights] [--skip-dashboard-rollups]

Creates the LLM proxy processing dataset tables:
  - llm_feed_events
  - llm_feed_file_ingest_status
  - llm_pipeline_runs
  - llm_request_insights, unless --skip-insights is passed
  - llm_dashboard_rollups_daily, unless --skip-dashboard-rollups is passed
USAGE
}

ROOM=""
PROJECT_ID=""
MODE="create_if_not_exists"
INCLUDE_INSIGHTS="1"
INCLUDE_DASHBOARD_ROLLUPS="1"
PYTHON_OVERRIDE="${PYTHON:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --room)
      ROOM="${2:-}"
      shift 2
      ;;
    --project-id)
      PROJECT_ID="${2:-}"
      shift 2
      ;;
    --mode)
      MODE="${2:-}"
      shift 2
      ;;
    --skip-insights)
      INCLUDE_INSIGHTS="0"
      shift
      ;;
    --skip-dashboard-rollups)
      INCLUDE_DASHBOARD_ROLLUPS="0"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$ROOM" ]]; then
  echo "--room is required" >&2
  usage >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXAMPLE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ -n "$PYTHON_OVERRIDE" ]]; then
  PYTHON_BIN="$PYTHON_OVERRIDE"
elif [[ -x "$EXAMPLE_ROOT/.venv/bin/python" ]]; then
  PYTHON_BIN="$EXAMPLE_ROOT/.venv/bin/python"
else
  PYTHON_BIN="python3"
fi

create_table() {
  local table="$1"
  local columns="$2"
  local output
  local create_args=(
    room dataset create
    --room "$ROOM"
    --mode "$MODE"
    --table "$table"
    --columns "$columns"
  )
  if [[ -n "$PROJECT_ID" ]]; then
    create_args+=(--project-id "$PROJECT_ID")
  fi

  if output="$(meshagent "${create_args[@]}" 2>&1)"; then
    printf '%s\n' "$output"
    return 0
  fi

  if [[ "$MODE" == "create_if_not_exists" && "$output" == *"already exists"* ]]; then
    printf "Table '%s' already exists; leaving it unchanged.\n" "$table" >&2
    printf '%s\n' "$output" >&2
    return 0
  fi

  printf '%s\n' "$output" >&2
  return 1
}

create_table \
  llm_feed_events \
  "$("$PYTHON_BIN" "$EXAMPLE_ROOT/raw_ingest/prepare_llm_feed_events.py" --print-create-table-columns)"

create_table \
  llm_feed_file_ingest_status \
  "$(cd "$EXAMPLE_ROOT" && "$PYTHON_BIN" -m raw_ingest.ingest_llm_feed_events --print-file-status-table-columns)"

create_table \
  llm_pipeline_runs \
  "$(cd "$EXAMPLE_ROOT" && "$PYTHON_BIN" -m raw_ingest.ingest_llm_feed_events --print-pipeline-runs-table-columns)"

if [[ "$INCLUDE_INSIGHTS" == "1" ]]; then
  create_table \
    llm_request_insights \
    "$(cd "$EXAMPLE_ROOT" && "$PYTHON_BIN" -m request_insights.build_llm_request_insights --print-create-table-columns)"
fi

if [[ "$INCLUDE_DASHBOARD_ROLLUPS" == "1" ]]; then
  create_table \
    llm_dashboard_rollups_daily \
    "$(cd "$EXAMPLE_ROOT" && "$PYTHON_BIN" -m request_insights.build_dashboard_rollups --print-create-table-columns)"
fi
