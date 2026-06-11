"""Skill availability and load attribution columns."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import PurePosixPath
from typing import Any

from ..helpers import decode_payload, event_data
from ..schema import JsonObject, Row
from .tools import (
    OPENAI_CONTEXT_TOOL_OUTPUT_TYPES,
    OPENAI_TOOL_ITEM_TYPES,
    anthropic_tool_name,
    openai_tool_name,
)


SkillLoadKey = tuple[str, str, str, str, str]

SKILL_NAME_PATTERN = r"[A-Za-z0-9:_-]+"
SKILL_MD_PATH_RE = re.compile(
    rf"(?P<path>(?:~|/)[^\"'\s]*?/(?P<name>{SKILL_NAME_PATTERN})/SKILL\.md)"
    r"(?=$|[\"'\s,)}\]])"
)
AVAILABLE_SKILLS_BLOCK_RE = re.compile(
    r"<available_skills\b[^>]*>(?P<body>.*?)</available_skills>",
    re.DOTALL | re.IGNORECASE,
)
AVAILABLE_SKILL_ENTRY_RE = re.compile(
    r"<skill\b[^>]*>(?P<body>.*?)</skill>",
    re.DOTALL | re.IGNORECASE,
)
SKILLS_INSTRUCTIONS_BLOCK_RE = re.compile(
    r"<skills_instructions\b[^>]*>(?P<body>.*?)</skills_instructions>",
    re.DOTALL | re.IGNORECASE,
)
CODEX_AVAILABLE_LINE_RE = re.compile(
    rf"^\s*-\s+(?P<name>{SKILL_NAME_PATTERN}):\s*(?P<description>.*?)"
    r"\s+\(file:\s*(?P<path>[^)]+)\)\s*$",
    re.MULTILINE,
)
CLAUDE_SKILL_HEADER = "The following skills are available for use with the Skill tool:"
CLAUDE_AVAILABLE_LINE_RE = re.compile(
    rf"^\s*-\s+(?P<name>{SKILL_NAME_PATTERN}):\s*(?P<description>.*?)\s*$",
    re.MULTILINE,
)
SHELL_READ_COMMANDS = {
    "bat",
    "cat",
    "head",
    "less",
    "more",
    "sed",
    "tail",
}
SHELL_SEARCH_COMMANDS = {
    "ag",
    "fd",
    "find",
    "grep",
    "rg",
}
NATIVE_SKILL_TOOL_NAMES = {"skill", "use_skill", "load_skill"}
SKILL_NAME_ARGUMENT_KEYS = {"skill", "skill_name", "name"}
PROMPT_AVAILABILITY_ROLES = {"developer", "system", "user"}
PROMPT_TEXT_BLOCK_TYPES = {"input_text", "text"}
PROMPT_MESSAGE_ITEM_TYPES = {"message", "input_message"}
SKIP_AVAILABILITY_ITEM_TYPES = (
    OPENAI_TOOL_ITEM_TYPES
    | OPENAI_CONTEXT_TOOL_OUTPUT_TYPES
    | {
        "tool_result",
        "tool_use",
        "server_tool_use",
        "mcp_tool_use",
        "web_search_tool_use",
        "web_fetch_tool_use",
    }
)


def empty_skill_payload() -> Row:
    return {
        "available_skill_count": 0,
        "available_skill_names_json": [],
        "available_skills_json": [],
        "skill_load_count": 0,
        "loaded_skill_names_json": [],
        "skill_loads_json": [],
        "skill_loaded_outside_available_count": 0,
    }


def _as_non_empty_str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _sorted_unique(values: list[str]) -> list[str]:
    return sorted(set(values))


def _sorted_dicts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda item: (
            str(item.get("source") or ""),
            str(item.get("name") or ""),
            str(item.get("path") or ""),
            str(item.get("detection") or ""),
        ),
    )


def _entry_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry.get("source") or ""),
        str(entry.get("name") or ""),
        str(entry.get("path") or ""),
    )


def _load_key(entry: Mapping[str, Any]) -> SkillLoadKey:
    return (
        str(entry.get("tool_call_index") or ""),
        str(entry.get("provider_type") or ""),
        str(entry.get("tool_name") or ""),
        str(entry.get("skill_name") or ""),
        str(entry.get("path") or ""),
    )


def _is_unavailable_skill(description: str | None) -> bool:
    if description is None:
        return False
    normalized = description.strip().lower()
    return normalized.startswith("configured skill could not be loaded") or (
        "missing skill.md" in normalized and "cannot be loaded" in normalized
    )


def _skill_entry(
    *,
    source: str,
    name: str,
    description: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "source": source,
        "name": name,
        "available": not _is_unavailable_skill(description),
    }
    if path is not None:
        entry["path"] = path
    if description is not None:
        entry["description"] = description
    if not entry["available"]:
        entry["status"] = "unavailable"
    return entry


def _xml_text(block: str, tag: str) -> str | None:
    match = re.search(
        rf"<{tag}\b[^>]*>(?P<value>.*?)</{tag}>",
        block,
        re.DOTALL | re.IGNORECASE,
    )
    if match is None:
        return None
    return html.unescape(match.group("value")).strip()


def _parse_available_skills_xml(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for block_match in AVAILABLE_SKILLS_BLOCK_RE.finditer(text):
        for entry_match in AVAILABLE_SKILL_ENTRY_RE.finditer(block_match.group("body")):
            body = entry_match.group("body")
            name = _xml_text(body, "name")
            if name is None:
                continue
            entries.append(
                _skill_entry(
                    source="available_skills_xml",
                    name=name,
                    description=_xml_text(body, "description"),
                    path=_xml_text(body, "location"),
                )
            )
    return entries


def _parse_skills_instructions(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for block_match in SKILLS_INSTRUCTIONS_BLOCK_RE.finditer(text):
        body = block_match.group("body")
        available_section = body
        available_match = re.search(
            r"###\s+Available skills(?P<body>.*?)(?:###\s+How to use skills|$)",
            body,
            re.DOTALL | re.IGNORECASE,
        )
        if available_match is not None:
            available_section = available_match.group("body")
        for line_match in CODEX_AVAILABLE_LINE_RE.finditer(available_section):
            entries.append(
                _skill_entry(
                    source="skills_instructions",
                    name=line_match.group("name"),
                    description=line_match.group("description").strip(),
                    path=line_match.group("path").strip(),
                )
            )
    return entries


def _parse_claude_skill_reminder(text: str) -> list[dict[str, Any]]:
    if CLAUDE_SKILL_HEADER not in text:
        return []
    _, after_header = text.split(CLAUDE_SKILL_HEADER, 1)
    body = after_header.split("</system-reminder>", 1)[0]
    entries: list[dict[str, Any]] = []
    for line_match in CLAUDE_AVAILABLE_LINE_RE.finditer(body):
        entries.append(
            _skill_entry(
                source="claude_skill_tool_reminder",
                name=line_match.group("name"),
                description=line_match.group("description").strip(),
            )
        )
    return entries


def _iter_text_content(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
        return

    if isinstance(value, list):
        for child in value:
            yield from _iter_text_content(child)
        return

    if not isinstance(value, Mapping):
        return

    block_type = value.get("type")
    if isinstance(block_type, str) and block_type not in PROMPT_TEXT_BLOCK_TYPES:
        return

    text = value.get("text")
    if isinstance(text, str):
        yield text


def _iter_prompt_item_texts(item: Any) -> Iterable[str]:
    if isinstance(item, str):
        yield item
        return

    if not isinstance(item, Mapping):
        return

    item_type = item.get("type")
    if isinstance(item_type, str) and item_type in SKIP_AVAILABILITY_ITEM_TYPES:
        return

    role = item.get("role")
    if isinstance(role, str) and role not in PROMPT_AVAILABILITY_ROLES:
        return

    if (
        role is None
        and isinstance(item_type, str)
        and item_type not in (PROMPT_MESSAGE_ITEM_TYPES | PROMPT_TEXT_BLOCK_TYPES)
    ):
        return

    if "content" in item:
        yield from _iter_text_content(item.get("content"))
        return

    if isinstance(item_type, str) and item_type in PROMPT_TEXT_BLOCK_TYPES:
        yield from _iter_text_content(item)


def _iter_prompt_sequence_texts(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
        return

    if isinstance(value, list):
        for item in value:
            yield from _iter_prompt_item_texts(item)
        return

    yield from _iter_prompt_item_texts(value)


def _iter_availability_texts(request_payload: Mapping[str, Any]) -> Iterable[str]:
    for key in ("instructions", "system"):
        yield from _iter_text_content(request_payload.get(key))

    for key in ("input", "messages"):
        yield from _iter_prompt_sequence_texts(request_payload.get(key))


def _extract_available_skills(
    request_payload: JsonObject | None,
) -> list[dict[str, Any]]:
    if not isinstance(request_payload, dict):
        return []

    entries: list[dict[str, Any]] = []
    for text in _iter_availability_texts(request_payload):
        if "<available_skills" in text:
            entries.extend(_parse_available_skills_xml(text))
        if "<skills_instructions" in text:
            entries.extend(_parse_skills_instructions(text))
        if CLAUDE_SKILL_HEADER in text:
            entries.extend(_parse_claude_skill_reminder(text))

    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entry in entries:
        unique.setdefault(_entry_key(entry), entry)
    return _sorted_dicts(list(unique.values()))


def _parse_jsonish(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return value
    if stripped[0] not in "[{":
        return value
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


def _serialized(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str, sort_keys=True)
    except TypeError:
        return str(value)


def _declared_maps(
    available_entries: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_name: dict[str, dict[str, Any]] = {}
    by_path: dict[str, dict[str, Any]] = {}
    for entry in available_entries:
        name = _as_non_empty_str(entry.get("name"))
        path = _as_non_empty_str(entry.get("path"))
        if name is not None:
            by_name.setdefault(name, entry)
        if path is not None:
            by_path.setdefault(path, entry)
    return by_name, by_path


def _is_skill_md_path(path: str) -> bool:
    return PurePosixPath(path).name.lower() == "skill.md"


@cache
def _declared_path_pattern(path: str) -> re.Pattern[str]:
    return re.compile(re.escape(path))


def _contains_declared_skill_path(value: str, path: str) -> bool:
    if not _is_skill_md_path(path):
        return False
    for match in _declared_path_pattern(path).finditer(value):
        end = match.end()
        if end == len(value) or value[end] in "\"' \t\r\n,)}]":
            return True
    return False


def _command_tokens(command: Any) -> list[str]:
    # Best-effort first-token detection for skill-load filtering, not real shell
    # parsing. Only the first token (the command name) is consumed downstream;
    # quoting and metacharacters in later args are intentionally ignored.
    if isinstance(command, list):
        return [str(part) for part in command if str(part)]
    if isinstance(command, str):
        return [part for part in command.strip().split() if part]
    return []


def _command_name(command: Any) -> str | None:
    tokens = _command_tokens(command)
    if not tokens:
        return None
    first = tokens[0]
    return PurePosixPath(first).name.lower()


def _is_search_command(command: Any) -> bool:
    command_name = _command_name(command)
    return command_name in SHELL_SEARCH_COMMANDS


def _is_read_command(command: Any) -> bool:
    command_name = _command_name(command)
    return command_name in SHELL_READ_COMMANDS


def _command_values(arguments: Any) -> list[Any]:
    if not isinstance(arguments, Mapping):
        return []
    commands: list[Any] = []
    for key in ("cmd", "command"):
        value = arguments.get(key)
        if isinstance(value, str | list):
            commands.append(value)
    return commands


def _commands_allow_skill_load(arguments: Any) -> bool:
    commands = _command_values(arguments)
    if not commands:
        return True
    if any(_is_search_command(command) for command in commands):
        return False
    return any(_is_read_command(command) for command in commands)


def _iter_string_values(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for child in value.values():
            yield from _iter_string_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_string_values(child)


def _native_skill_name(arguments: Any) -> str | None:
    parsed = _parse_jsonish(arguments)
    if not isinstance(parsed, Mapping):
        return None
    for key in SKILL_NAME_ARGUMENT_KEYS:
        value = _as_non_empty_str(parsed.get(key))
        if value is not None:
            return value
    return None


def _skill_load_entry(
    *,
    provider: str,
    provider_type: str,
    tool_name: str | None,
    skill_name: str,
    available_by_name: dict[str, dict[str, Any]],
    path: str | None = None,
    detection: str,
    confidence: str,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "provider": provider,
        "provider_type": provider_type,
        "skill_name": skill_name,
        "detection": detection,
        "confidence": confidence,
        "available_declared": skill_name in available_by_name,
    }
    if tool_name is not None:
        entry["tool_name"] = tool_name
    if path is not None:
        entry["path"] = path
    return entry


def _match_declared_paths(
    *,
    provider: str,
    provider_type: str,
    tool_name: str | None,
    arguments: Any,
    serialized_arguments: str,
    available_by_name: dict[str, dict[str, Any]],
    available_by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not available_by_path:
        return []
    if not _commands_allow_skill_load(arguments):
        return []
    entries: list[dict[str, Any]] = []
    for path, available in available_by_path.items():
        if not _is_skill_md_path(path):
            continue
        if not (
            _contains_declared_skill_path(serialized_arguments, path)
            or any(
                _contains_declared_skill_path(value, path)
                for value in _iter_string_values(arguments)
            )
        ):
            continue
        skill_name = _as_non_empty_str(available.get("name"))
        if skill_name is None:
            continue
        entries.append(
            _skill_load_entry(
                provider=provider,
                provider_type=provider_type,
                tool_name=tool_name,
                skill_name=skill_name,
                available_by_name=available_by_name,
                path=path,
                detection="declared_skill_location",
                confidence="high",
            )
        )
    return entries


def _match_skill_md_paths(
    *,
    provider: str,
    provider_type: str,
    tool_name: str | None,
    arguments: Any,
    serialized_arguments: str,
    available_by_name: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not _commands_allow_skill_load(arguments):
        return []

    entries: list[dict[str, Any]] = []
    for match in SKILL_MD_PATH_RE.finditer(serialized_arguments):
        entries.append(
            _skill_load_entry(
                provider=provider,
                provider_type=provider_type,
                tool_name=tool_name,
                skill_name=match.group("name"),
                available_by_name=available_by_name,
                path=match.group("path"),
                detection="skill_md_path",
                confidence="medium",
            )
        )
    return entries


def _recognize_skill_loads(
    *,
    provider: str,
    provider_type: str,
    tool_name: str | None,
    arguments: Any,
    available_by_name: dict[str, dict[str, Any]],
    available_by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    parsed = _parse_jsonish(arguments)
    serialized = _serialized(parsed)
    loads: list[dict[str, Any]] = []
    is_native_tool = (tool_name or "").strip().lower() in NATIVE_SKILL_TOOL_NAMES
    if is_native_tool:
        skill_name = _native_skill_name(parsed)
        if skill_name is not None:
            loads.append(
                _skill_load_entry(
                    provider=provider,
                    provider_type=provider_type,
                    tool_name=tool_name,
                    skill_name=skill_name,
                    available_by_name=available_by_name,
                    detection="native_skill_tool",
                    confidence="high",
                )
            )
    loads.extend(
        _match_declared_paths(
            provider=provider,
            provider_type=provider_type,
            tool_name=tool_name,
            arguments=parsed,
            serialized_arguments=serialized,
            available_by_name=available_by_name,
            available_by_path=available_by_path,
        )
    )
    loads.extend(
        _match_skill_md_paths(
            provider=provider,
            provider_type=provider_type,
            tool_name=tool_name,
            arguments=parsed,
            serialized_arguments=serialized,
            available_by_name=available_by_name,
        )
    )

    unique: dict[SkillLoadKey, dict[str, Any]] = {}
    for load in loads:
        unique.setdefault(_load_key(load), load)
    return _sorted_dicts(list(unique.values()))


def _with_tool_call_index(
    loads: list[dict[str, Any]],
    tool_call_index: int,
) -> list[dict[str, Any]]:
    return [{**load, "tool_call_index": tool_call_index} for load in loads]


def _openai_tool_arguments(item: Mapping[str, Any]) -> Any:
    for key in ("arguments", "input", "action"):
        value = item.get(key)
        if value is not None:
            return value
    return item


def _extract_openai_skill_loads(
    event_rows: list[Row],
    *,
    available_by_name: dict[str, dict[str, Any]],
    available_by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    loads: list[dict[str, Any]] = []
    tool_call_index = 0
    for row in event_rows:
        if row.get("provider_event_type") != "response.output_item.done":
            continue
        item = event_data(decode_payload(row)).get("item") or {}
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if not isinstance(item_type, str) or item_type not in OPENAI_TOOL_ITEM_TYPES:
            continue
        tool_call_index += 1
        tool_name = openai_tool_name(item, item_type)
        loads.extend(
            _with_tool_call_index(
                _recognize_skill_loads(
                    provider="openai",
                    provider_type=item_type,
                    tool_name=tool_name,
                    arguments=_openai_tool_arguments(item),
                    available_by_name=available_by_name,
                    available_by_path=available_by_path,
                ),
                tool_call_index,
            )
        )
    return loads


def _is_anthropic_tool_block_type(block_type: Any) -> bool:
    return isinstance(block_type, str) and (
        block_type
        in {
            "tool_use",
            "server_tool_use",
            "mcp_tool_use",
            "web_search_tool_use",
            "web_fetch_tool_use",
        }
        or block_type.endswith("_tool_use")
    )


def _anthropic_input_from_block(block: Mapping[str, Any]) -> Any:
    return block.get("input", {})


def _assemble_anthropic_input(block: Mapping[str, Any], fragments: list[str]) -> Any:
    if fragments:
        text = "".join(fragments)
        parsed = _parse_jsonish(text)
        if isinstance(parsed, Mapping | list):
            return parsed
        return text
    return _anthropic_input_from_block(block)


def _extract_anthropic_skill_loads(
    event_rows: list[Row],
    *,
    available_by_name: dict[str, dict[str, Any]],
    available_by_path: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    loads: list[dict[str, Any]] = []
    active_blocks: dict[int, dict[str, Any]] = {}
    tool_call_index = 0

    for row in event_rows:
        event_type = row.get("provider_event_type")
        data = event_data(decode_payload(row))
        index = data.get("index")
        index = index if isinstance(index, int) else 0

        if event_type == "content_block_start":
            content_block = data.get("content_block") or {}
            if not isinstance(content_block, dict):
                continue
            block_type = content_block.get("type")
            if not _is_anthropic_tool_block_type(block_type):
                continue
            tool_call_index += 1
            active_blocks[index] = {
                "block": content_block,
                "fragments": [],
                "tool_call_index": tool_call_index,
            }
            continue

        if event_type == "content_block_delta":
            active = active_blocks.get(index)
            if active is None:
                continue
            delta = data.get("delta") or {}
            if not isinstance(delta, dict):
                continue
            partial_json = delta.get("partial_json")
            if isinstance(partial_json, str):
                active["fragments"].append(partial_json)
            continue

        if event_type == "content_block_stop":
            active = active_blocks.pop(index, None)
            if active is None:
                continue
            block = active["block"]
            block_type = str(block.get("type") or "tool_use")
            tool_name = anthropic_tool_name(
                block_type,
                _as_non_empty_str(block.get("name")),
            )
            loads.extend(
                _with_tool_call_index(
                    _recognize_skill_loads(
                        provider="anthropic",
                        provider_type=block_type,
                        tool_name=tool_name,
                        arguments=_assemble_anthropic_input(block, active["fragments"]),
                        available_by_name=available_by_name,
                        available_by_path=available_by_path,
                    ),
                    active["tool_call_index"],
                )
            )

    for active in active_blocks.values():
        block = active["block"]
        block_type = str(block.get("type") or "tool_use")
        tool_name = anthropic_tool_name(
            block_type,
            _as_non_empty_str(block.get("name")),
        )
        loads.extend(
            _with_tool_call_index(
                _recognize_skill_loads(
                    provider="anthropic",
                    provider_type=block_type,
                    tool_name=tool_name,
                    arguments=_assemble_anthropic_input(block, active["fragments"]),
                    available_by_name=available_by_name,
                    available_by_path=available_by_path,
                ),
                active["tool_call_index"],
            )
        )

    return loads


def _skill_payload(
    available_entries: list[dict[str, Any]],
    loads: list[dict[str, Any]],
) -> Row:
    unique_loads: dict[SkillLoadKey, dict[str, Any]] = {}
    for load in loads:
        unique_loads.setdefault(_load_key(load), load)
    load_entries = _sorted_dicts(list(unique_loads.values()))
    return {
        "available_skill_count": len(available_entries),
        "available_skill_names_json": _sorted_unique(
            [
                name
                for entry in available_entries
                if entry.get("available")
                and (name := _as_non_empty_str(entry.get("name")))
            ]
        ),
        "available_skills_json": available_entries,
        "skill_load_count": len(load_entries),
        "loaded_skill_names_json": _sorted_unique(
            [
                name
                for entry in load_entries
                if (name := _as_non_empty_str(entry.get("skill_name")))
            ]
        ),
        "skill_loads_json": load_entries,
        "skill_loaded_outside_available_count": sum(
            1 for entry in load_entries if not entry.get("available_declared")
        ),
    }


def extract_openai_skills(
    event_rows: list[Row],
    request_payload: JsonObject | None = None,
) -> Row:
    available_entries = _extract_available_skills(request_payload)
    available_by_name, available_by_path = _declared_maps(available_entries)
    loads = _extract_openai_skill_loads(
        event_rows,
        available_by_name=available_by_name,
        available_by_path=available_by_path,
    )
    return _skill_payload(available_entries, loads)


def extract_anthropic_skills(
    event_rows: list[Row],
    request_payload: JsonObject | None = None,
) -> Row:
    available_entries = _extract_available_skills(request_payload)
    available_by_name, available_by_path = _declared_maps(available_entries)
    loads = _extract_anthropic_skill_loads(
        event_rows,
        available_by_name=available_by_name,
        available_by_path=available_by_path,
    )
    return _skill_payload(available_entries, loads)
