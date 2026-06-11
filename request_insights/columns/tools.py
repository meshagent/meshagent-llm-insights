"""Tool-call count columns."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from ..helpers import decode_payload, event_data
from ..schema import JsonObject, Row


CAPABILITY_COLUMNS = {
    "web_search": "web_search_tool_call_count",
    "web_fetch": "web_fetch_tool_call_count",
    "file_search": "file_search_tool_call_count",
    "file_edit": "file_edit_tool_call_count",
    "shell": "shell_tool_call_count",
    "code_execution": "code_execution_tool_call_count",
    "computer": "computer_tool_call_count",
    "mcp": "mcp_tool_call_count",
    "apply_patch": "apply_patch_tool_call_count",
    "image_generation": "image_generation_tool_call_count",
    "structured_client": "structured_client_tool_call_count",
    "freeform_client": "freeform_client_tool_call_count",
    "unknown": "unknown_tool_call_count",
}

OPENAI_TOOL_ITEM_TYPES = {
    "function_call",
    "custom_tool_call",
    "shell_call",
    "local_shell_call",
    "mcp_call",
    "mcp_list_tools",
    "code_interpreter_call",
    "apply_patch_call",
    "web_search_call",
    "file_search_call",
    "computer_call",
    "image_generation_call",
}
OPENAI_CONTEXT_TOOL_OUTPUT_TYPES = {
    "function_call_output",
    "custom_tool_call_output",
    "shell_call_output",
    "local_shell_call_output",
    "mcp_call_output",
    "code_interpreter_call_output",
    "apply_patch_call_output",
    "computer_call_output",
    "image_generation_call_output",
}

ANTHROPIC_KNOWN_TOOL_BLOCK_TYPES = {
    "tool_use",
    "server_tool_use",
    "mcp_tool_use",
    "web_search_tool_use",
    "web_fetch_tool_use",
}
ANTHROPIC_CODE_EXECUTION_NAMES = {
    "code_execution",
    "code_interpreter",
    "python",
}
SHELL_TOOL_NAMES = {
    "bash",
    "bash_output",
    "bashoutput",
    "bash_tool",
    "container_shell",
    "exec_command",
    "local_shell",
    "process_shell",
    "run_in_container",
    "shell",
    "write_stdin",
}
WEB_FETCH_TOOL_NAMES = {"save_file_from_url", "web_fetch", "web_grep", "webfetch"}
WEB_SEARCH_TOOL_NAMES = {"web_search", "websearch"}
FILE_SEARCH_TOOL_NAMES = {
    "glob",
    "grep",
    "grep_file",
    "get_file_download_url",
    "ls",
    "list_files_in_room",
    "notebook_read",
    "notebookread",
    "read",
    "read_file",
    "view",
}
APPLY_PATCH_TOOL_NAMES = {"apply_patch"}
FILE_EDIT_TOOL_NAMES = {
    "edit",
    "edit_file",
    "multi_edit",
    "multiedit",
    "notebook_edit",
    "notebookedit",
    "str_replace_based_edit_tool",
    "str_replace_editor",
    "text_editor",
    "write",
    "write_file",
}
IMAGE_GENERATION_TOOL_NAMES = {"generate_image", "image_generation", "imagegen"}


def _sorted_unique(values: list[str]) -> list[str]:
    return sorted(set(values))


def _as_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _qualified_tool_name(server_name: str | None, tool_name: str | None) -> str | None:
    if tool_name is None:
        return None
    if server_name is None:
        return tool_name
    return f"{server_name}.{tool_name}"


def _mcp_tool_entry(
    *,
    server_name: str | None,
    tool_name: str | None,
    provider: str | None = None,
    provider_type: str | None = None,
    status: str | None = None,
) -> dict[str, str]:
    entry: dict[str, str] = {}
    if provider is not None:
        entry["provider"] = provider
    if provider_type is not None:
        entry["provider_type"] = provider_type
    if server_name is not None:
        entry["server_name"] = server_name
    if tool_name is not None:
        entry["tool_name"] = tool_name
    if status is not None:
        entry["status"] = status
    return entry


def _provider_type(provider: str, item_type: str) -> str:
    return f"{provider}:{item_type}"


def _tool_name_key(name: str | None) -> str | None:
    if name is None:
        return None
    return name.strip().lower()


def _capability_from_tool_name(name: str | None) -> str | None:
    if name is None:
        return None
    if _mcp_tool_name_from_safe_name(name) is not None:
        return "mcp"

    key = _tool_name_key(name)
    if key in SHELL_TOOL_NAMES:
        return "shell"
    if key in WEB_FETCH_TOOL_NAMES:
        return "web_fetch"
    if key in WEB_SEARCH_TOOL_NAMES:
        return "web_search"
    if key in FILE_SEARCH_TOOL_NAMES:
        return "file_search"
    if key in APPLY_PATCH_TOOL_NAMES:
        return "apply_patch"
    if key in FILE_EDIT_TOOL_NAMES:
        return "file_edit"
    if key in IMAGE_GENERATION_TOOL_NAMES:
        return "image_generation"
    if key in ANTHROPIC_CODE_EXECUTION_NAMES:
        return "code_execution"
    return None


def _openai_capability(item_type: str, name: str | None) -> str:
    if item_type == "function_call":
        return _capability_from_tool_name(name) or "structured_client"
    if item_type == "custom_tool_call":
        return _capability_from_tool_name(name) or "freeform_client"
    if item_type in {"shell_call", "local_shell_call"}:
        return "shell"
    if item_type in {"mcp_call", "mcp_list_tools"}:
        return "mcp"
    if item_type == "code_interpreter_call":
        return "code_execution"
    if item_type == "apply_patch_call":
        return "apply_patch"
    if item_type == "web_search_call":
        return "web_search"
    if item_type == "file_search_call":
        return "file_search"
    if item_type == "computer_call":
        return "computer"
    if item_type == "image_generation_call":
        return "image_generation"
    return "unknown"


def _anthropic_capability(block_type: str, name: str | None) -> str:
    if block_type == "tool_use":
        return _capability_from_tool_name(name) or "structured_client"
    if block_type == "mcp_tool_use":
        return "mcp"
    if block_type == "web_search_tool_use":
        return "web_search"
    if block_type == "web_fetch_tool_use":
        return "web_fetch"
    if block_type == "server_tool_use":
        return _capability_from_tool_name(name) or "unknown"
    return "unknown"


def openai_tool_name(item: Mapping[str, Any], item_type: str) -> str:
    name = item.get("name")
    if isinstance(name, str) and name:
        return name
    defaults = {
        "shell_call": "shell",
        "local_shell_call": "local_shell",
        "code_interpreter_call": "code_interpreter",
        "apply_patch_call": "apply_patch",
        "web_search_call": "web_search",
        "file_search_call": "file_search",
        "computer_call": "computer",
        "mcp_call": "mcp",
        "mcp_list_tools": "list_tools",
        "custom_tool_call": "custom_tool",
        "image_generation_call": "image_generation",
    }
    return defaults.get(item_type, item_type or "<unknown_tool>")


def anthropic_tool_name(block_type: str, name: str | None) -> str:
    if name is not None:
        return name
    defaults = {
        "mcp_tool_use": "mcp",
        "web_search_tool_use": "web_search",
        "web_fetch_tool_use": "web_fetch",
        "server_tool_use": "server_tool",
    }
    return defaults.get(block_type, block_type or "<unknown_tool>")


def _is_anthropic_tool_block_type(block_type: Any) -> bool:
    return isinstance(block_type, str) and (
        block_type in ANTHROPIC_KNOWN_TOOL_BLOCK_TYPES
        or block_type.endswith("_tool_use")
    )


def _mcp_tool_name_from_safe_name(name: str) -> tuple[str, str] | None:
    if not name.startswith("mcp__"):
        return None
    parts = name.split("__", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def _executed_mcp_entry(
    *,
    provider: str,
    provider_type: str,
    server_name: str | None = None,
    tool_name: str | None = None,
    status: str | None = None,
) -> dict[str, str]:
    if tool_name is not None:
        parsed = _mcp_tool_name_from_safe_name(tool_name)
        if parsed is not None:
            server_name, tool_name = parsed
    return _mcp_tool_entry(
        provider=provider,
        provider_type=provider_type,
        server_name=server_name,
        tool_name=tool_name,
        status=status,
    )


def _extract_available_mcp_from_tools(
    tools: Any,
) -> tuple[list[str], list[dict[str, str]]]:
    server_names: list[str] = []
    tool_entries: list[dict[str, str]] = []
    if not isinstance(tools, list):
        return server_names, tool_entries

    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_type = tool.get("type")
        if tool_type == "mcp":
            server_name = _as_str(tool.get("server_label"))
            if server_name is not None:
                server_names.append(server_name)
            allowed_tools = tool.get("allowed_tools")
            if isinstance(allowed_tools, list):
                for tool_name_value in allowed_tools:
                    tool_name = _as_str(tool_name_value)
                    if tool_name is not None:
                        tool_entries.append(
                            _mcp_tool_entry(
                                server_name=server_name,
                                tool_name=tool_name,
                            )
                        )
            continue

        if tool_type == "mcp_toolset":
            server_name = _as_str(tool.get("mcp_server_name"))
            if server_name is not None:
                server_names.append(server_name)
            configs = tool.get("configs")
            if isinstance(configs, dict):
                for tool_name in configs:
                    if isinstance(tool_name, str) and tool_name:
                        tool_entries.append(
                            _mcp_tool_entry(
                                server_name=server_name,
                                tool_name=tool_name,
                            )
                        )
            continue

        name = _as_str(tool.get("name"))
        if name is None:
            continue
        parsed = _mcp_tool_name_from_safe_name(name)
        if parsed is None:
            continue
        server_name, tool_name = parsed
        server_names.append(server_name)
        tool_entries.append(
            _mcp_tool_entry(server_name=server_name, tool_name=tool_name)
        )

    return server_names, tool_entries


def _extract_available_mcp(payload: JsonObject | None) -> Row:
    if not isinstance(payload, dict):
        return _available_mcp_payload([], [])

    server_names: list[str] = []
    mcp_servers = payload.get("mcp_servers")
    if isinstance(mcp_servers, list):
        for server in mcp_servers:
            if isinstance(server, dict):
                server_name = _as_str(server.get("name"))
                if server_name is not None:
                    server_names.append(server_name)

    tool_servers, tool_entries = _extract_available_mcp_from_tools(payload.get("tools"))
    server_names.extend(tool_servers)
    return _available_mcp_payload(server_names, tool_entries)


def _available_mcp_payload(
    server_names: list[str],
    tool_entries: list[dict[str, str]],
) -> Row:
    qualified_tool_names = [
        qualified
        for entry in tool_entries
        if (
            qualified := _qualified_tool_name(
                entry.get("server_name"),
                entry.get("tool_name"),
            )
        )
        is not None
    ]
    unique_tool_entries = sorted(
        {tuple(sorted(entry.items())) for entry in tool_entries}
    )
    return {
        "available_mcp_server_count": len(set(server_names)),
        "available_mcp_tool_count": len(set(qualified_tool_names)),
        "available_mcp_tools_json": [dict(entry) for entry in unique_tool_entries],
    }


def tool_count_payload(
    names: list[str],
    capability_counts: Counter[str] | None = None,
    provider_type_counts: Counter[str] | None = None,
    mcp_calls: list[dict[str, str]] | None = None,
    available_mcp: Row | None = None,
) -> Row:
    capability_counts = capability_counts or Counter()
    provider_type_counts = provider_type_counts or Counter()
    mcp_calls = mcp_calls or []

    row: Row = {
        "tool_call_count": len(names),
        **{
            column: capability_counts.get(capability, 0)
            for capability, column in CAPABILITY_COLUMNS.items()
        },
        "tool_names_json": _sorted_unique(names),
        "tool_provider_type_counts_json": dict(sorted(provider_type_counts.items())),
        "mcp_calls_json": mcp_calls,
    }
    row.update(available_mcp or _available_mcp_payload([], []))
    return row


def extract_openai_tools(
    event_rows: list[Row],
    request_payload: JsonObject | None = None,
) -> Row:
    names: list[str] = []
    capability_counts: Counter[str] = Counter()
    provider_type_counts: Counter[str] = Counter()
    mcp_calls: list[dict[str, str]] = []
    for row in event_rows:
        if row.get("provider_event_type") != "response.output_item.done":
            continue
        item = event_data(decode_payload(row)).get("item") or {}
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if not isinstance(item_type, str) or item_type not in OPENAI_TOOL_ITEM_TYPES:
            continue
        name = openai_tool_name(item, item_type)
        names.append(name)
        capability = _openai_capability(item_type, name)
        capability_counts[capability] += 1
        provider_type_counts[_provider_type("openai", item_type)] += 1
        if capability == "mcp":
            mcp_calls.append(
                _executed_mcp_entry(
                    provider="openai",
                    provider_type=item_type,
                    server_name=_as_str(item.get("server_label")),
                    tool_name=("list_tools" if item_type == "mcp_list_tools" else name),
                    status=_as_str(item.get("status")),
                )
            )
    return tool_count_payload(
        names,
        capability_counts,
        provider_type_counts,
        mcp_calls,
        _extract_available_mcp(request_payload),
    )


def extract_anthropic_tools(
    event_rows: list[Row],
    request_payload: JsonObject | None = None,
) -> Row:
    names: list[str] = []
    capability_counts: Counter[str] = Counter()
    provider_type_counts: Counter[str] = Counter()
    mcp_calls: list[dict[str, str]] = []
    for row in event_rows:
        if row.get("provider_event_type") != "content_block_start":
            continue
        data = event_data(decode_payload(row))
        content_block = data.get("content_block") or {}
        if not isinstance(content_block, dict):
            continue
        block_type = content_block.get("type")
        if not _is_anthropic_tool_block_type(block_type):
            continue
        block_type = str(block_type)
        name = _as_str(content_block.get("name"))
        names.append(anthropic_tool_name(block_type, name))
        capability = _anthropic_capability(block_type, name)
        capability_counts[capability] += 1
        provider_type_counts[_provider_type("anthropic", block_type)] += 1
        if capability == "mcp":
            mcp_calls.append(
                _executed_mcp_entry(
                    provider="anthropic",
                    provider_type=block_type,
                    server_name=(
                        _as_str(content_block.get("server_name"))
                        or _as_str(content_block.get("server_label"))
                    ),
                    tool_name=name,
                )
            )
    return tool_count_payload(
        names,
        capability_counts,
        provider_type_counts,
        mcp_calls,
        _extract_available_mcp(request_payload),
    )
