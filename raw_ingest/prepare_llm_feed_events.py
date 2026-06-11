"""Prepare raw LLM feed JSONL rows for a MeshAgent room dataset.

This script maps each non-empty JSONL line shaped like
{"metadata": {...}, "payload": ...} into one `llm_feed_events` row. It does
not parse conversation messages from payloads; it only lifts metadata fields,
keeps payload JSON intact, and adds deterministic hashes for idempotent merge
and duplicate checks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa


KNOWN_METADATA_KEYS = {
    "annotations",
    "api_host",
    "api_path",
    "latency_ms",
    "method",
    "model",
    "participant_name",
    "project_id",
    "provider",
    "request_id",
    "room_name",
    "status_code",
    "timestamp",
    "type",
    "user_agent",
}


RAW_TABLE_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("raw_event_hash", pa.string()),
        ("payload_hash", pa.string()),
        ("source_feed_path", pa.string()),
        ("source_file_name", pa.string()),
        ("source_line_number", pa.int64()),
        ("ingest_run_id", pa.string()),
        ("ingested_at", pa.timestamp("us")),
        ("request_id", pa.string()),
        ("user_agent", pa.string()),
        ("project_id", pa.string()),
        ("participant_name", pa.string()),
        ("room_name", pa.string()),
        ("event_timestamp", pa.timestamp("us")),
        ("api_host", pa.string()),
        ("api_path", pa.string()),
        ("provider", pa.string()),
        ("model", pa.string()),
        ("metadata_type", pa.string()),
        ("method", pa.string()),
        ("latency_ms", pa.float64()),
        ("status_code", pa.int64()),
        ("annotations_json", pa.json_()),
        ("metadata_extra_json", pa.json_()),
        ("provider_event_type", pa.string()),
        ("payload_top_level_keys", pa.string()),
        ("payload_json_text", pa.string()),
        ("payload_json", pa.json_()),
    ]
)

JSON_COLUMNS = {"annotations_json", "metadata_extra_json", "payload_json"}


def create_columns_sql(schema: pa.Schema) -> str:
    type_map = {
        pa.string(): "text",
        pa.int64(): "int",
        pa.float64(): "float",
        pa.timestamp("us"): "timestamp",
        pa.json_(): "json",
    }
    return ", ".join(f"{field.name} {type_map[field.type]}" for field in schema)


def create_table_columns_sql() -> str:
    return create_columns_sql(RAW_TABLE_SCHEMA)


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    ).encode("utf-8")


def canonical_json_text(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def sha256_hex(value: bytes | str | Any) -> str:
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str):
        data = value.encode("utf-8")
    else:
        data = canonical_json_bytes(value)
    return hashlib.sha256(data).hexdigest()


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(UTC).replace(tzinfo=None)


def parse_jsonl_line(line: str) -> dict[str, Any] | None:
    """Decode a single feed envelope line.

    Returns ``None`` for any line we cannot use — malformed JSON, a payload
    that isn't a JSON object, or an envelope missing a ``metadata`` dict.
    The caller treats ``None`` as a skipped line and retains the source file
    instead of deleting it after merge so a human can re-inspect later.
    """
    try:
        value = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
    if not isinstance(value, dict):
        return None
    metadata = value.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if "payload" not in value:
        value["payload"] = None
    return value


def iter_jsonl_files(
    paths: Iterable[Path], *, date_prefix: str | None
) -> Iterable[tuple[Path, Path | None]]:
    for path in paths:
        if path.is_dir():
            files = sorted(path.rglob("*.jsonl"))
            root_path: Path | None = path
        else:
            files = [path]
            root_path = None
        for file_path in files:
            if date_prefix and not file_path.name.startswith(date_prefix):
                continue
            if file_path.is_file():
                yield file_path, root_path


def source_feed_path(
    file_path: Path, *, source_prefix: str, root_path: Path | None = None
) -> str:
    if root_path is not None:
        relative_path = file_path.relative_to(root_path).as_posix()
    else:
        relative_path = file_path.name
    return f"{source_prefix.rstrip('/')}/{relative_path}"


def provider_event_type(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("type", "event"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
    data = payload.get("data")
    if isinstance(data, dict):
        value = data.get("type")
        if isinstance(value, str):
            return value
    return None


def payload_top_level_keys(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    return ",".join(sorted(str(key) for key in payload))


def metadata_extra(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        str(key): value
        for key, value in sorted(metadata.items())
        if str(key) not in KNOWN_METADATA_KEYS
    }


def row_from_envelope(
    *,
    envelope: dict[str, Any],
    feed_path: str,
    file_name: str,
    line_number: int,
    ingest_run_id: str,
    ingested_at: datetime,
) -> dict[str, Any]:
    metadata = envelope["metadata"]
    payload = envelope.get("payload")
    raw_event_hash = sha256_hex(envelope)
    event_key = {
        "source_feed_path": feed_path,
        "source_line_number": line_number,
        "raw_event_hash": raw_event_hash,
    }
    return {
        "event_id": sha256_hex(event_key),
        "raw_event_hash": raw_event_hash,
        "payload_hash": sha256_hex(payload),
        "source_feed_path": feed_path,
        "source_file_name": file_name,
        "source_line_number": line_number,
        "ingest_run_id": ingest_run_id,
        "ingested_at": ingested_at,
        "request_id": metadata.get("request_id"),
        "user_agent": metadata.get("user_agent"),
        "project_id": metadata.get("project_id"),
        "participant_name": metadata.get("participant_name"),
        "room_name": metadata.get("room_name"),
        "event_timestamp": parse_timestamp(metadata.get("timestamp")),
        "api_host": metadata.get("api_host"),
        "api_path": metadata.get("api_path"),
        "provider": metadata.get("provider"),
        "model": metadata.get("model"),
        "metadata_type": metadata.get("type"),
        "method": metadata.get("method"),
        "latency_ms": metadata.get("latency_ms"),
        "status_code": metadata.get("status_code"),
        "annotations_json": metadata.get("annotations") or {},
        "metadata_extra_json": metadata_extra(metadata),
        "provider_event_type": provider_event_type(payload),
        "payload_top_level_keys": payload_top_level_keys(payload),
        "payload_json_text": canonical_json_text(payload),
        "payload_json": payload,
    }


def json_column_value(value: Any) -> str | None:
    if value is None:
        return None
    return canonical_json_text(value)


def arrow_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for row in rows:
        converted.append(
            {
                key: json_column_value(value) if key in JSON_COLUMNS else value
                for key, value in row.items()
            }
        )
    return converted


def json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def infer_output_format(path: Path, output_format: str) -> str:
    if output_format != "auto":
        return output_format
    if path.suffix.lower() in {".arrow", ".ipc"}:
        return "arrow"
    return "json"


def write_output(
    *,
    rows: list[dict[str, Any]],
    output_path: Path,
    output_format: str,
) -> None:
    resolved_format = infer_output_format(output_path, output_format)
    if resolved_format == "arrow":
        table = pa.Table.from_pylist(arrow_rows(rows), schema=RAW_TABLE_SCHEMA)
        with pa.ipc.new_file(str(output_path), table.schema) as writer:
            writer.write_table(table)
        return

    if resolved_format == "json":
        with output_path.open("w", encoding="utf-8") as handle:
            json.dump(
                rows,
                handle,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=json_default,
            )
            handle.write("\n")
        return

    raise ValueError(f"unsupported output format: {output_format}")


def write_rows(
    *,
    input_paths: list[Path],
    output_path: Path,
    source_prefix: str,
    date_prefix: str | None,
    ingest_run_id: str,
    output_format: str,
) -> None:
    ingested_at = datetime.now(UTC).replace(tzinfo=None)
    rows: list[dict[str, Any]] = []
    line_count_by_file: Counter[str] = Counter()

    for file_path, root_path in iter_jsonl_files(input_paths, date_prefix=date_prefix):
        feed_path = source_feed_path(
            file_path,
            source_prefix=source_prefix,
            root_path=root_path,
        )
        with file_path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                envelope = parse_jsonl_line(line)
                if envelope is None:
                    continue
                rows.append(
                    row_from_envelope(
                        envelope=envelope,
                        feed_path=feed_path,
                        file_name=file_path.name,
                        line_number=line_number,
                        ingest_run_id=ingest_run_id,
                        ingested_at=ingested_at,
                    )
                )
                line_count_by_file[file_path.name] += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_output(rows=rows, output_path=output_path, output_format=output_format)

    provider_counts = Counter(row.get("provider") or "unknown" for row in rows)
    metadata_type_counts = Counter(
        row.get("metadata_type") or "unknown" for row in rows
    )
    print(f"wrote {len(rows)} rows to {output_path}")
    print(f"files: {len(line_count_by_file)}")
    print(f"providers: {dict(sorted(provider_counts.items()))}")
    print(f"metadata_types: {dict(sorted(metadata_type_counts.items()))}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--print-create-table-columns",
        action="store_true",
        help="Print the column spec for `meshagent room dataset create` and exit.",
    )
    parser.add_argument(
        "input", nargs="*", type=Path, help="Local JSONL files or directories"
    )
    parser.add_argument("--output", type=Path, help="JSON file for dataset merge")
    parser.add_argument(
        "--output-format",
        choices=("auto", "arrow", "json"),
        default="auto",
        help="Output format. Defaults to arrow for .arrow/.ipc and json otherwise.",
    )
    parser.add_argument(
        "--source-prefix",
        default="room://feeds/llm-logger",
        help="Room storage prefix used to reconstruct source_feed_path",
    )
    parser.add_argument(
        "--date-prefix",
        help='Optional filename date prefix, for example "2026-05-04"',
    )
    parser.add_argument(
        "--ingest-run-id",
        default=f"manual-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
        help="Identifier attached to every prepared row",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.print_create_table_columns:
        print(create_table_columns_sql())
        return
    if not args.input:
        raise SystemExit("at least one input path is required")
    if args.output is None:
        raise SystemExit("--output is required")
    write_rows(
        input_paths=args.input,
        output_path=args.output,
        source_prefix=args.source_prefix,
        date_prefix=args.date_prefix,
        ingest_run_id=args.ingest_run_id,
        output_format=args.output_format,
    )


if __name__ == "__main__":
    main()
