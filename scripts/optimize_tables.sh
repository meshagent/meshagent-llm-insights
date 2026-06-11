#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: optimize_tables.sh [--project-id PROJECT_ID] --room ROOM [--skip-insights] [--skip-dashboard-rollups] [--skip-operational] [--table TABLE ...]

Runs Lance dataset maintenance for the LLM insights tables. Optimization
compacts fragments, refreshes existing indexes with newly ingested rows, and
cleans up old table versions according to the options passed here.
USAGE
}

ROOM="${MESHAGENT_ROOM:-}"
PROJECT_ID="${MESHAGENT_PROJECT_ID:-}"
INCLUDE_INSIGHTS="1"
INCLUDE_DASHBOARD_ROLLUPS="1"
INCLUDE_OPERATIONAL="1"
TABLES=()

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
    --skip-insights)
      INCLUDE_INSIGHTS="0"
      shift
      ;;
    --skip-dashboard-rollups)
      INCLUDE_DASHBOARD_ROLLUPS="0"
      shift
      ;;
    --skip-operational)
      INCLUDE_OPERATIONAL="0"
      shift
      ;;
    --table)
      TABLES+=("${2:-}")
      shift 2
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
  echo "--room is required unless MESHAGENT_ROOM is set" >&2
  usage >&2
  exit 2
fi

if [[ "${#TABLES[@]}" -eq 0 ]]; then
  TABLES=(llm_feed_events)
  if [[ "$INCLUDE_OPERATIONAL" == "1" ]]; then
    TABLES+=(llm_feed_file_ingest_status llm_pipeline_runs)
  fi
  if [[ "$INCLUDE_INSIGHTS" == "1" ]]; then
    TABLES+=(llm_request_insights)
  fi
  if [[ "$INCLUDE_DASHBOARD_ROLLUPS" == "1" ]]; then
    TABLES+=(llm_dashboard_rollups_daily)
  fi
fi

optimize_table() {
  local table="$1"
  local optimize_args=(
    room dataset optimize
    --room "$ROOM"
    --table "$table"
    --compact-files
    --optimize-indices
    --cleanup-old-versions
    --retain-versions 10
  )

  if [[ -n "$PROJECT_ID" ]]; then
    optimize_args+=(--project-id "$PROJECT_ID")
  fi

  printf 'Optimizing %s...\n' "$table"
  meshagent "${optimize_args[@]}"
}

for table in "${TABLES[@]}"; do
  if [[ -z "$table" ]]; then
    echo "--table cannot be empty" >&2
    exit 2
  fi
  optimize_table "$table"
done
