#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: create_indexes.sh [--project-id PROJECT_ID] --room ROOM [--replace] [--skip-insights] [--skip-dashboard-rollups] [--skip-operational]

Creates the recommended scalar indexes for the LLM insights dataset tables.
Run this after scripts/create_tables.sh. Indexes are setup-time metadata; use
scripts/optimize_tables.sh for recurring maintenance after writes.
USAGE
}

ROOM="${MESHAGENT_ROOM:-}"
PROJECT_ID="${MESHAGENT_PROJECT_ID:-}"
REPLACE_INDEXES="0"
INCLUDE_INSIGHTS="1"
INCLUDE_DASHBOARD_ROLLUPS="1"
INCLUDE_OPERATIONAL="1"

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
    --replace)
      REPLACE_INDEXES="1"
      shift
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

create_index() {
  local table="$1"
  local column="$2"
  local index_type="$3"
  local name="$4"
  local output
  local index_args=(
    room dataset index-create
    --room "$ROOM"
    --table "$table"
    --column "$column"
    --index-type "$index_type"
    --name "$name"
    --train
  )

  if [[ -n "$PROJECT_ID" ]]; then
    index_args+=(--project-id "$PROJECT_ID")
  fi
  if [[ "$REPLACE_INDEXES" == "1" ]]; then
    index_args+=(--replace)
  fi

  printf 'Creating %s index %s on %s.%s...\n' "$index_type" "$name" "$table" "$column"
  local command_failed="0"
  if ! output="$(meshagent "${index_args[@]}" 2>&1)"; then
    command_failed="1"
  fi

  if [[ "$REPLACE_INDEXES" == "0" ]] && {
    [[ "$output" == *"already exists"* ]] ||
    [[ "$output" == *"AlreadyExists"* ]] ||
    [[ "$output" == *"duplicate"* ]];
  }; then
    printf 'Index %s already exists; leaving it unchanged.\n' "$name" >&2
    printf '%s\n' "$output" >&2
    return 0
  fi

  if [[ "$command_failed" == "1" ]] || [[ "$output" == Status=[1-9]* ]] || [[ "$output" == *$'\n'Status=[1-9]* ]]; then
    printf '%s\n' "$output" >&2
    return 1
  fi

  printf '%s\n' "$output"
  return 0
}

create_index llm_feed_events event_id BTREE llm_feed_events_event_id_btree
create_index llm_feed_events request_id BTREE llm_feed_events_request_id_btree
create_index llm_feed_events source_feed_path BTREE llm_feed_events_source_feed_path_btree
create_index llm_feed_events ingested_at BTREE llm_feed_events_ingested_at_btree
create_index llm_feed_events event_timestamp BTREE llm_feed_events_event_timestamp_btree
create_index llm_feed_events provider BITMAP llm_feed_events_provider_bitmap
create_index llm_feed_events metadata_type BITMAP llm_feed_events_metadata_type_bitmap

if [[ "$INCLUDE_OPERATIONAL" == "1" ]]; then
  create_index llm_feed_file_ingest_status source_path BTREE llm_feed_file_ingest_status_source_path_btree
  create_index llm_feed_file_ingest_status status BITMAP llm_feed_file_ingest_status_status_bitmap
  create_index llm_feed_file_ingest_status updated_at BTREE llm_feed_file_ingest_status_updated_at_btree
  create_index llm_pipeline_runs run_id BTREE llm_pipeline_runs_run_id_btree
  create_index llm_pipeline_runs stage BITMAP llm_pipeline_runs_stage_bitmap
  create_index llm_pipeline_runs status BITMAP llm_pipeline_runs_status_bitmap
  create_index llm_pipeline_runs started_at BTREE llm_pipeline_runs_started_at_btree
fi

if [[ "$INCLUDE_INSIGHTS" == "1" ]]; then
  create_index llm_request_insights request_id BTREE llm_request_insights_request_id_btree
  create_index llm_request_insights request_at BTREE llm_request_insights_request_at_btree
  create_index llm_request_insights day BTREE llm_request_insights_day_btree
  create_index llm_request_insights source_fingerprint BTREE llm_request_insights_source_fingerprint_btree
  create_index llm_request_insights model BTREE llm_request_insights_model_btree
  create_index llm_request_insights billing_model BTREE llm_request_insights_billing_model_btree
  create_index llm_request_insights room_name BTREE llm_request_insights_room_name_btree
  create_index llm_request_insights provider BITMAP llm_request_insights_provider_bitmap
  create_index llm_request_insights cost_status BITMAP llm_request_insights_cost_status_bitmap
  create_index llm_request_insights client_family BITMAP llm_request_insights_client_family_bitmap
  create_index llm_request_insights had_error BITMAP llm_request_insights_had_error_bitmap
  create_index llm_request_insights api_path BITMAP llm_request_insights_api_path_bitmap
  create_index llm_request_insights error_type BITMAP llm_request_insights_error_type_bitmap
fi

if [[ "$INCLUDE_DASHBOARD_ROLLUPS" == "1" ]]; then
  create_index llm_dashboard_rollups_daily rollup_key BTREE llm_dashboard_rollups_daily_rollup_key_btree
  create_index llm_dashboard_rollups_daily build_id BTREE llm_dashboard_rollups_daily_build_id_btree
  create_index llm_dashboard_rollups_daily day BTREE llm_dashboard_rollups_daily_day_btree
  create_index llm_dashboard_rollups_daily request_at BTREE llm_dashboard_rollups_daily_request_at_btree
  create_index llm_dashboard_rollups_daily model BTREE llm_dashboard_rollups_daily_model_btree
  create_index llm_dashboard_rollups_daily room_name BTREE llm_dashboard_rollups_daily_room_name_btree
  create_index llm_dashboard_rollups_daily provider BITMAP llm_dashboard_rollups_daily_provider_bitmap
  create_index llm_dashboard_rollups_daily client_family BITMAP llm_dashboard_rollups_daily_client_family_bitmap
  create_index llm_dashboard_rollups_daily cost_status BITMAP llm_dashboard_rollups_daily_cost_status_bitmap
  create_index llm_dashboard_rollups_daily error_type BITMAP llm_dashboard_rollups_daily_error_type_bitmap
fi
