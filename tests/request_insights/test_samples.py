"""Stress test: run the extractor against synthetic edge case rows and
assert invariants for each. Prints a compact summary table.

Edge cases covered:
- OpenAI Responses usage, reasoning, missing terminal, error, and utility paths
- OpenAI Chat Completions streamed and response usage paths
- OpenAI audio transcription usage path
- Anthropic message start/delta/stop and response message usage paths
- OpenAI orphan with response.create fallback
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

import pytest

from meshagent.llm_proxy.usage import ModelUsage
from request_insights import process_request
from request_insights.build_llm_request_insights import fetch_request_ids
from request_insights.helpers import derive_client_family
from request_insights.providers.openai_responses import (
    ResponseUsage,
    _attach_response_pricing,
)


def synthetic_anthropic_multi_delta_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-multi-delta",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "messages": [{"role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {
                        "usage": {
                            "input_tokens": 3,
                            "cache_creation_input_tokens": 0,
                            "cache_read_input_tokens": 0,
                            "output_tokens": 1,
                        }
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_delta",
            "payload_json": {
                "event": "message_delta",
                "data": {"usage": {"output_tokens": 5}},
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_delta",
            "payload_json": {
                "event": "message_delta",
                "data": {"usage": {"output_tokens": 8}},
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        },
    ]


def synthetic_anthropic_response_message_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-response-message-usage",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-haiku-4-5-20251001",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-haiku-4-5-20251001",
                "messages": [{"role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": "message",
            "payload_json": {
                "id": "msg_synthetic",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-4-5-20251001",
                "content": [{"type": "text", "text": "Hello"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 936,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "output_tokens": 1,
                    "service_tier": "standard",
                },
            },
        },
    ]


def synthetic_openai_models_utility_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-models-utility",
        "provider": "openai",
        "api_path": "/v1/models",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": None,
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {},
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "payload_json": {"object": "list", "data": []},
        },
    ]


def synthetic_openai_input_tokens_utility_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-input-tokens-utility",
        "provider": "openai",
        "api_path": "/v1/responses/input_tokens",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {"model": "gpt-5.5", "input": "hello"},
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "payload_json": {"input_tokens": 42},
        },
    ]


def synthetic_openai_reasoning_breakdown_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-reasoning-breakdown",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "o3",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "o3",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic",
                    "model": "o3",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 12,
                        "output_tokens_details": {"reasoning_tokens": 7},
                        "total_tokens": 22,
                    },
                },
            },
        },
    ]


def synthetic_openai_websocket_response_done_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-websocket-response-done",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "meshagent/0.40.2",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "service_tier": "flex",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.create",
            "payload_json": {
                "event": "response.create",
                "data": {
                    "model": "gpt-5.5",
                    "service_tier": "flex",
                    "input": [{"type": "message", "role": "user", "content": "hello"}],
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.done",
            "payload_json": {
                "event": "response.done",
                "data": {
                    "id": "resp_synthetic_done",
                    "model": "gpt-5.5-2026-04-23",
                    "service_tier": "flex",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                        "input_tokens_details": {"cached_tokens": 4},
                    },
                },
            },
        },
    ]


def synthetic_openai_chat_completions_stream_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-chat-completions-stream",
        "provider": "openai",
        "api_path": "/v1/chat/completions",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "chat.completion.chunk",
            "payload_json": {
                "event": "chat.completion.chunk",
                "data": {
                    "id": "chatcmpl_stream_synthetic",
                    "object": "chat.completion.chunk",
                    "model": "gpt-4.1-mini",
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 6,
                        "completion_tokens": 2,
                        "total_tokens": 8,
                    },
                },
            },
        },
    ]


def synthetic_openai_chat_completions_response_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-chat-completions-response",
        "provider": "openai",
        "api_path": "/v1/chat/completions",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "messages": [
                    {"role": "system", "content": "Be concise."},
                    {"role": "user", "content": "Hello"},
                ],
                "service_tier": "default",
            },
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "payload_json": {
                "id": "chatcmpl_synthetic",
                "object": "chat.completion",
                "model": "gpt-4.1-mini",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Hi.",
                            "tool_calls": [
                                {
                                    "id": "call_synthetic",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup_order",
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 9,
                    "prompt_tokens_details": {"cached_tokens": 2},
                    "completion_tokens": 5,
                    "completion_tokens_details": {"reasoning_tokens": 1},
                    "total_tokens": 14,
                },
            },
        },
    ]


def synthetic_openai_chat_completions_error_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-chat-completions-error",
        "provider": "openai",
        "api_path": "/v1/chat/completions",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "model": "gpt-5.5",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "status_code": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": "this is a responses-style payload",
            },
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "status_code": 400,
            "payload_json": {
                "error": {
                    "code": "missing_required_parameter",
                    "message": "Missing required parameter: 'messages'.",
                    "param": "messages",
                    "type": "invalid_request_error",
                }
            },
        },
    ]


def synthetic_openai_chat_completions_error_with_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-chat-completions-error-with-usage",
        "provider": "openai",
        "api_path": "/v1/chat/completions",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "status_code": 200,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "messages": [{"role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "status_code": 500,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "choices": [],
                "usage": {
                    "prompt_tokens": 6,
                    "completion_tokens": 2,
                    "total_tokens": 8,
                },
                "error": {
                    "message": "The request failed after partial model usage.",
                    "type": "server_error",
                },
            },
        },
    ]


def synthetic_openai_audio_transcription_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-audio-transcription",
        "provider": "openai",
        "api_path": "/v1/audio/transcriptions",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4o-mini-transcribe",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {"model": "gpt-4o-mini-transcribe"},
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "payload_json": {
                "text": "Synthetic transcript.",
                "usage": {
                    "input_token_details": {"audio_tokens": 22, "text_tokens": 1},
                    "input_tokens": 23,
                    "output_tokens": 9,
                    "total_tokens": 32,
                    "type": "tokens",
                },
            },
        },
    ]


def synthetic_openai_realtime_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-realtime-usage",
        "provider": "openai",
        "api_path": "/v1/realtime",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-realtime-2",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {"model": "gpt-realtime-2"},
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "session.updated",
            "payload_json": {
                "event": "session.updated",
                "data": {
                    "type": "session.updated",
                    "session": {
                        "audio": {
                            "input": {
                                "transcription": {
                                    "model": "gpt-realtime-whisper",
                                }
                            }
                        }
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.done",
            "payload_json": {
                "event": "response.done",
                "data": {
                    "type": "response.done",
                    "response": {
                        "id": "resp_realtime_synthetic",
                        "model": "gpt-realtime-2",
                        "usage": {
                            "input_tokens": 110,
                            "output_tokens": 14,
                            "total_tokens": 124,
                            "input_token_details": {
                                "text_tokens": 10,
                                "audio_tokens": 100,
                            },
                            "output_token_details": {
                                "text_tokens": 4,
                                "audio_tokens": 10,
                            },
                        },
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": (
                "conversation.item.input_audio_transcription.completed"
            ),
            "payload_json": {
                "event": "conversation.item.input_audio_transcription.completed",
                "data": {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "item_id": "item_realtime_transcript",
                    "usage": {"audio_seconds": 30},
                },
            },
        },
    ]


def synthetic_openai_realtime_session_only_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-realtime-session-only",
        "provider": "openai",
        "api_path": "/v1/realtime",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "openai/python 2.25.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-realtime-2",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {"model": "gpt-realtime-2"},
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "session.created",
            "payload_json": {
                "event": "session.created",
                "data": {
                    "type": "session.created",
                    "session": {"model": "gpt-realtime-2"},
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "session.updated",
            "payload_json": {
                "event": "session.updated",
                "data": {
                    "type": "session.updated",
                    "session": {"model": "gpt-realtime-2"},
                },
            },
        },
    ]


def synthetic_openai_late_provider_metadata_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-late-provider-metadata",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    provider_base = {
        **base,
        "provider": "openai",
        "api_path": "/v1/responses",
        "api_host": "api.openai.com",
    }
    return [
        {
            **base,
            "provider": None,
            "api_path": None,
            "api_host": None,
            "metadata_type": "event",
            "provider_event_type": None,
            "payload_json": {},
        },
        {
            **provider_base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **provider_base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_late_provider",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
    ]


def synthetic_openai_tool_taxonomy_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-tool-taxonomy",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    tool_items = [
        {"type": "function_call", "name": "lookup"},
        {"type": "function_call", "name": "exec_command"},
        {"type": "function_call", "name": "run_in_container"},
        {"type": "function_call", "name": "read_file"},
        {"type": "function_call", "name": "get_file_download_url"},
        {"type": "function_call", "name": "write_file"},
        {"type": "function_call", "name": "web_fetch"},
        {"type": "function_call", "name": "web_grep"},
        {"type": "function_call", "name": "save_file_from_url"},
        {"type": "function_call", "name": "mcp__workspace__search_docs"},
        {"type": "custom_tool_call", "name": "custom_runner"},
        {"type": "custom_tool_call", "name": "apply_patch"},
        {"type": "shell_call"},
        {"type": "local_shell_call"},
        {"type": "mcp_call", "server_label": "docs", "name": "search"},
        {"type": "mcp_list_tools", "server_label": "docs"},
        {"type": "code_interpreter_call"},
        {"type": "apply_patch_call"},
        {"type": "web_search_call"},
        {"type": "file_search_call"},
        {"type": "computer_call"},
        {"type": "image_generation_call"},
    ]
    rows = [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
                "tools": [
                    {
                        "type": "mcp",
                        "server_label": "docs",
                        "allowed_tools": ["search", "fetch"],
                    }
                ],
            },
        }
    ]
    rows.extend(
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {"item": item},
            },
        }
        for item in tool_items
    )
    rows.append(
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_tools",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        }
    )
    return rows


def synthetic_openai_image_generation_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-image-generation-usage",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [{"type": "message", "role": "user", "content": "draw"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {"item": {"type": "image_generation_call", "id": "ig_1"}},
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_image_usage",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 3,
                        "output_tokens": 4,
                        "total_tokens": 7,
                    },
                    "output": [
                        {
                            "type": "image_generation_call",
                            "id": "ig_1",
                            "usage": {
                                "input_tokens": 12,
                                "input_tokens_details": {
                                    "text_tokens": 2,
                                    "image_tokens": 10,
                                },
                                "output_tokens": 20,
                                "total_tokens": 32,
                            },
                        }
                    ],
                },
            },
        },
    ]


def synthetic_openai_image_generation_missing_usage_rows() -> list[dict[str, Any]]:
    rows = synthetic_openai_image_generation_usage_rows()
    rows[-1]["payload_json"]["data"]["output"][0].pop("usage")
    return rows


def synthetic_openai_multi_response_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-multi-response-usage",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.created",
            "payload_json": {
                "event": "response.created",
                "data": {
                    "id": "resp_multi_ignored_created",
                    "model": "gpt-4.1-mini",
                    "usage": None,
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_multi_a",
                    "model": "gpt-4.1-mini",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_multi_a",
                    "model": "gpt-4.1-mini",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.in_progress",
            "payload_json": {
                "event": "response.in_progress",
                "data": {
                    "id": "resp_multi_ignored_in_progress",
                    "model": "gpt-4.1-mini",
                    "usage": None,
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_multi_b",
                    "model": "gpt-4.1-mini",
                    "usage": {
                        "input_tokens": 30,
                        "output_tokens": 4,
                        "total_tokens": 34,
                    },
                },
            },
        },
    ]


def synthetic_openai_response_row_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-response-row-usage",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "response",
            "provider_event_type": None,
            "payload_json": {
                "id": "resp_response_row_usage",
                "model": "gpt-4.1-mini",
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 3,
                    "total_tokens": 15,
                },
            },
        },
    ]


def synthetic_openai_completed_missing_usage_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-completed-missing-usage",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-4.1-mini",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-4.1-mini",
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_missing_usage",
                    "model": "gpt-4.1-mini",
                    "usage": None,
                },
            },
        },
    ]


def synthetic_openai_alias_missing_usage_rows() -> list[dict[str, Any]]:
    rows = synthetic_openai_completed_missing_usage_rows()
    for row in rows:
        row["request_id"] = "synthetic-openai-alias-missing-usage"
        row["model"] = "gpt-5.5"
        payload = row.get("payload_json")
        if isinstance(payload, dict):
            if "model" in payload:
                payload["model"] = "gpt-5.5"
            data = payload.get("data")
            if isinstance(data, dict) and "model" in data:
                data["model"] = "gpt-5.5"
    return rows


def synthetic_openai_multi_response_image_usage_rows() -> list[dict[str, Any]]:
    rows = synthetic_openai_image_generation_usage_rows()
    second = {
        **rows[-1],
        "payload_json": {
            "event": "response.completed",
            "data": {
                "id": "resp_synthetic_image_usage_second",
                "model": "gpt-5.5",
                "usage": {
                    "input_tokens": 2,
                    "output_tokens": 3,
                    "total_tokens": 5,
                },
            },
        },
    }
    rows.append(second)
    return rows


def synthetic_anthropic_tool_taxonomy_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-tool-taxonomy",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "stress-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    tool_blocks = [
        {"type": "tool_use", "name": "lookup"},
        {"type": "tool_use", "name": "Bash"},
        {"type": "tool_use", "name": "BashOutput"},
        {"type": "tool_use", "name": "run_in_container"},
        {"type": "tool_use", "name": "Read"},
        {"type": "tool_use", "name": "Grep"},
        {"type": "tool_use", "name": "Glob"},
        {"type": "tool_use", "name": "LS"},
        {"type": "tool_use", "name": "NotebookRead"},
        {"type": "tool_use", "name": "Edit"},
        {"type": "tool_use", "name": "MultiEdit"},
        {"type": "tool_use", "name": "NotebookEdit"},
        {"type": "tool_use", "name": "Write"},
        {"type": "tool_use", "name": "read_file"},
        {"type": "tool_use", "name": "get_file_download_url"},
        {"type": "tool_use", "name": "write_file"},
        {"type": "tool_use", "name": "WebFetch"},
        {"type": "tool_use", "name": "web_grep"},
        {"type": "tool_use", "name": "WebSearch"},
        {"type": "mcp_tool_use", "server_name": "knowledge", "name": "search"},
        {"type": "tool_use", "name": "mcp__workspace__search_docs"},
        {"type": "web_search_tool_use", "query": "meshagent"},
        {"type": "server_tool_use", "name": "web_fetch"},
        {"type": "server_tool_use", "name": "code_execution"},
        {"type": "server_tool_use", "name": "unknown_builtin"},
    ]
    rows = [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "messages": [{"role": "user", "content": "hello"}],
                "mcp_servers": [
                    {
                        "type": "url",
                        "name": "knowledge",
                        "url": "https://example.test/mcp",
                    }
                ],
                "tools": [
                    {
                        "type": "mcp_toolset",
                        "mcp_server_name": "knowledge",
                        "configs": {"search": {}, "read": {}},
                    },
                    {
                        "type": "mcp_toolset",
                        "mcp_server_name": "unlisted",
                    },
                    {"type": "function", "name": "mcp__chat__message_search"},
                    {"type": "function", "name": "mcp__workspace__search_docs"},
                ],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {
                        "usage": {
                            "input_tokens": 10,
                            "output_tokens": 2,
                        }
                    }
                },
            },
        },
    ]
    rows.extend(
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "content_block_start",
            "payload_json": {
                "event": "content_block_start",
                "data": {"content_block": block},
            },
        }
        for block in tool_blocks
    )
    rows.append(
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        }
    )
    return rows


def synthetic_openai_codex_skill_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-codex-skill",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "codex-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    skills_text = """<skills_instructions>
### Available skills
- openai-docs: Use official OpenAI docs. (file: /sample/home/.codex/skills/.system/openai-docs/SKILL.md)
- sample-test-skill: Test skill. (file: /sample/home/.codex/skills/sample-test-skill/SKILL.md)
### How to use skills
Load a skill by reading its SKILL.md.
</skills_instructions>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": skills_text}],
                    },
                    {"type": "message", "role": "user", "content": "hello"},
                ],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "exec_command",
                        "arguments": (
                            '{"cmd":"sed -n \'1,120p\' '
                            '/sample/home/.codex/skills/.system/openai-docs/SKILL.md"}'
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "exec_command",
                        "arguments": (
                            '{"cmd":"cat '
                            '/sample/home/.codex/skills/.system/openai-docs/SKILL.md"}'
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_skill",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
    ]


def synthetic_openai_meshagent_skill_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-meshagent-skill",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "meshagent/0.40.2",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    skills_text = """<available_skills>
<skill>
<name>creating-meshagent-examples</name>
<description>Create MeshAgent examples</description>
<location>/data/skills/creating-meshagent-examples/SKILL.md</location>
</skill>
<skill>
<name>missing-skill</name>
<description>Configured skill could not be loaded: SKILL.md not found</description>
<location>/data/skills/missing-skill</location>
</skill>
</available_skills>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "instructions": skills_text,
                "input": [{"type": "message", "role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "read_file",
                        "arguments": json.dumps(
                            {
                                "path": (
                                    "/data/skills/creating-meshagent-examples/SKILL.md"
                                ),
                                "offset": 0,
                            }
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_meshagent_skill",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
    ]


def synthetic_anthropic_claude_skill_availability_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-claude-skill-availability",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "claude-cli/1.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    reminder = """<system-reminder>
The following skills are available for use with the Skill tool:
- openai-docs: Use official OpenAI docs
- sample-test-skill: Test skill
</system-reminder>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "messages": [{"role": "user", "content": reminder}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        },
    ]


def synthetic_anthropic_native_skill_tool_rows(
    tool_name: str = "Skill",
) -> list[dict[str, Any]]:
    base = {
        "request_id": f"synthetic-anthropic-native-skill-tool-{tool_name}",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "claude-cli/1.0",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    reminder = """<system-reminder>
The following skills are available for use with the Skill tool:
- openai-docs: Use official OpenAI docs
</system-reminder>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "messages": [{"role": "user", "content": reminder}],
                "tools": [{"name": tool_name, "input_schema": {"type": "object"}}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "content_block_start",
            "payload_json": {
                "event": "content_block_start",
                "data": {
                    "index": 1,
                    "content_block": {"type": "tool_use", "name": tool_name},
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "content_block_delta",
            "payload_json": {
                "event": "content_block_delta",
                "data": {
                    "index": 1,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": '{"skill":"openai',
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "content_block_delta",
            "payload_json": {
                "event": "content_block_delta",
                "data": {
                    "index": 1,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": '-docs"}',
                    },
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "content_block_stop",
            "payload_json": {
                "event": "content_block_stop",
                "data": {"index": 1},
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        },
    ]


def synthetic_openai_skill_false_positive_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-skill-false-positive",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "codex-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "<skills_instructions>\n"
                                    "### Available skills\n"
                                    "- sample-test-skill: Test skill. "
                                    "(file: /sample/home/.codex/skills/"
                                    "sample-test-skill/SKILL.md)\n"
                                    "### How to use skills\n"
                                    "</skills_instructions>"
                                ),
                            }
                        ],
                    },
                    {"type": "message", "role": "user", "content": "hello"},
                ],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": (
                                    "rg SKILL.md /sample/home/.codex/skills/"
                                    "sample-test-skill"
                                )
                            }
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": (
                                    "rg Test /sample/home/.codex/skills/"
                                    "sample-test-skill/SKILL.md"
                                )
                            }
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.output_item.done",
            "payload_json": {
                "event": "response.output_item.done",
                "data": {
                    "item": {
                        "type": "function_call",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": (
                                    "cat /sample/home/.codex/skills/"
                                    "sample-test-skill/SKILL.md.bak"
                                )
                            }
                        ),
                    }
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_skill_false_positive",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
    ]


def synthetic_openai_skill_tool_result_pollution_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-openai-skill-tool-result-pollution",
        "provider": "openai",
        "api_path": "/v1/responses",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "codex-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "gpt-5.5",
    }
    poisoned_output = """<available_skills>
<skill>
<name>poisoned-xml</name>
<description>Should not count</description>
<location>/tmp/poisoned-xml/SKILL.md</location>
</skill>
</available_skills>
<skills_instructions>
### Available skills
- poisoned-md: Should not count. (file: /tmp/poisoned-md/SKILL.md)
### How to use skills
</skills_instructions>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "gpt-5.5",
                "input": [
                    {
                        "type": "function_call_output",
                        "call_id": "call_1",
                        "output": poisoned_output,
                    },
                    {"type": "message", "role": "user", "content": "hello"},
                ],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "response.completed",
            "payload_json": {
                "event": "response.completed",
                "data": {
                    "id": "resp_synthetic_skill_pollution",
                    "model": "gpt-5.5",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "total_tokens": 12,
                    },
                },
            },
        },
    ]


def synthetic_anthropic_skill_tool_result_pollution_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-skill-tool-result-pollution",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "claude-code-test",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    poisoned_output = """<available_skills>
<skill>
<name>poisoned-anthropic-xml</name>
<description>Should not count</description>
<location>/tmp/poisoned-anthropic-xml/SKILL.md</location>
</skill>
</available_skills>
<skills_instructions>
### Available skills
- poisoned-anthropic-md: Should not count. (file: /tmp/poisoned-anthropic-md/SKILL.md)
### How to use skills
</skills_instructions>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": poisoned_output,
                            },
                            {"type": "text", "text": "continue"},
                        ],
                    }
                ],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        },
    ]


def synthetic_openai_undeclared_skill_load_rows() -> list[dict[str, Any]]:
    rows = synthetic_openai_codex_skill_rows()
    rows[0]["request_id"] = "synthetic-openai-undeclared-skill-load"
    rows[0]["payload_json"]["input"][0]["content"][0]["text"] = (
        "<skills_instructions>\n"
        "### Available skills\n"
        "- sample-test-skill: Test skill. "
        "(file: /sample/home/.codex/skills/sample-test-skill/SKILL.md)\n"
        "### How to use skills\n"
        "</skills_instructions>"
    )
    rows[1]["request_id"] = rows[0]["request_id"]
    rows[1]["payload_json"]["data"]["item"]["arguments"] = json.dumps(
        {"cmd": "cat /sample/home/.codex/skills/undeclared-skill/SKILL.md"}
    )
    del rows[2]
    rows[2]["request_id"] = rows[0]["request_id"]
    return rows


def synthetic_anthropic_available_skills_system_rows() -> list[dict[str, Any]]:
    base = {
        "request_id": "synthetic-anthropic-available-skills-system",
        "provider": "anthropic",
        "api_path": "/v1/messages",
        "project_id": "test",
        "room_name": "test",
        "participant_name": "tester",
        "user_agent": "meshagent/0.40.2",
        "event_timestamp": "2026-05-12T00:00:00Z",
        "status_code": 200,
        "model": "claude-sonnet-4-6",
    }
    skills_text = """<available_skills>
<skill>
<name>anthropic-meshagent-skill</name>
<description>Anthropic MeshAgent skill</description>
<location>/data/skills/anthropic-meshagent-skill/SKILL.md</location>
</skill>
</available_skills>"""
    return [
        {
            **base,
            "metadata_type": "request",
            "provider_event_type": None,
            "payload_json": {
                "model": "claude-sonnet-4-6",
                "system": [{"type": "text", "text": skills_text}],
                "messages": [{"role": "user", "content": "hello"}],
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_start",
            "payload_json": {
                "event": "message_start",
                "data": {
                    "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}
                },
            },
        },
        {
            **base,
            "metadata_type": "event",
            "provider_event_type": "message_stop",
            "payload_json": {"event": "message_stop", "data": {}},
        },
    ]


def check_synthetic_cases(failures: list[tuple[str, list[str]]]) -> None:
    label = "synthetic anthropic multi-delta cumulative usage"
    insights = process_request(synthetic_anthropic_multi_delta_rows())
    issues = check_invariants(label, insights)
    if insights.get("total_output_tokens") != 8:
        issues.append(
            "expected cumulative total_output_tokens=8, "
            f"got {insights.get('total_output_tokens')}"
        )
    if (insights.get("provider_usage_json") or {}).get("output_tokens") != 8:
        issues.append(
            "expected provider_usage_json.output_tokens=8, "
            f"got {(insights.get('provider_usage_json') or {}).get('output_tokens')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic response message usage"
    insights = process_request(synthetic_anthropic_response_message_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "total_input_tokens": 936,
        "total_output_tokens": 1,
        "service_tier": "standard",
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic utility endpoint usage not applicable"
    insights = process_request(synthetic_openai_models_utility_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": False,
        "usage_present": None,
        "cost_status": "utility_endpoint",
        "total_input_tokens": None,
        "total_output_tokens": None,
        "total_cost_usd": None,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai input tokens utility endpoint"
    insights = process_request(synthetic_openai_input_tokens_utility_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": False,
        "model": "gpt-5.5",
        "billing_model": "gpt-5.5-2026-04-23",
        "usage_present": None,
        "cost_status": "utility_endpoint",
        "total_cost_usd": None,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai reasoning breakdown"
    insights = process_request(synthetic_openai_reasoning_breakdown_rows())
    issues = check_invariants(label, insights)
    if insights.get("total_output_tokens") != 12:
        issues.append(
            f"expected total_output_tokens=12, got {insights.get('total_output_tokens')}"
        )
    if insights.get("reasoning_tokens") != 7:
        issues.append(
            f"expected reasoning_tokens=7, got {insights.get('reasoning_tokens')}"
        )
    if insights.get("non_reasoning_output_tokens") != 5:
        issues.append(
            "expected non_reasoning_output_tokens=5, "
            f"got {insights.get('non_reasoning_output_tokens')}"
        )
    priced_types = {
        item.get("type") for item in insights.get("pricing_line_items_json") or []
    }
    if "reasoning_tokens" in priced_types:
        issues.append("reasoning_tokens was priced separately from output_tokens")
    if (insights.get("preprocessed_usage_json") or {}).get("reasoning_tokens"):
        issues.append("reasoning_tokens leaked into pricing-compatible usage")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai websocket response.done"
    insights = process_request(synthetic_openai_websocket_response_done_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "model": "gpt-5.5",
        "billing_model": "gpt-5.5-2026-04-23",
        "total_input_tokens": 10,
        "cached_input_tokens": 4,
        "total_output_tokens": 2,
        "service_tier": "flex",
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai multi-response usage"
    insights = process_request(synthetic_openai_multi_response_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_input_tokens": 40,
        "total_output_tokens": 6,
        "total_tokens": 46,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    provider_usage = insights.get("provider_usage_json") or {}
    model_usages = provider_usage.get("model_usages") or []
    if len(model_usages) != 2:
        issues.append(f"expected two model_usages, got {provider_usage}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai response row usage"
    insights = process_request(synthetic_openai_response_row_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_input_tokens": 12,
        "total_output_tokens": 3,
        "total_tokens": 15,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    provider_usage = insights.get("provider_usage_json") or {}
    model_usages = provider_usage.get("model_usages") or []
    if len(model_usages) != 1:
        issues.append(f"expected one response-row model_usage, got {provider_usage}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai completed missing usage"
    insights = process_request(synthetic_openai_completed_missing_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": False,
        "cost_status": "usage_missing",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_cost_usd": None,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai alias missing usage"
    insights = process_request(synthetic_openai_alias_missing_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "model": "gpt-5.5",
        "billing_model": "gpt-5.5-2026-04-23",
        "usage_present": False,
        "cost_status": "usage_missing",
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai chat completions stream usage"
    insights = process_request(synthetic_openai_chat_completions_stream_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_input_tokens": 6,
        "total_output_tokens": 2,
        "total_tokens": 8,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai chat completions response usage"
    insights = process_request(synthetic_openai_chat_completions_response_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_input_tokens": 9,
        "cached_input_tokens": 2,
        "total_output_tokens": 5,
        "reasoning_tokens": 1,
        "total_tokens": 14,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai audio transcription usage"
    insights = process_request(synthetic_openai_audio_transcription_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "total_input_tokens": 23,
        "total_output_tokens": 9,
        "total_tokens": 32,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    line_items = insights.get("pricing_line_items_json") or []
    if not any(item.get("type") == "audio_input_tokens" for item in line_items):
        issues.append(f"expected audio_input_tokens line item, got {line_items}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai chat completions error without usage"
    insights = process_request(synthetic_openai_chat_completions_error_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": False,
        "cost_status": "no_billable_usage",
        "had_error": True,
        "error_type": "missing_required_parameter",
        "status_code": 400,
        "total_cost_usd": None,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai chat completions error with usage"
    insights = process_request(
        synthetic_openai_chat_completions_error_with_usage_rows()
    )
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": True,
        "cost_status": "priced",
        "had_error": True,
        "error_type": "server_error",
        "status_code": 500,
        "total_input_tokens": 6,
        "total_output_tokens": 2,
        "total_tokens": 8,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if (insights.get("total_cost_usd") or 0) <= 0:
        issues.append("expected errored request with usage to have a positive cost")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai realtime usage"
    insights = process_request(synthetic_openai_realtime_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "provider": "openai",
        "api_path": "/v1/realtime",
        "api_path_supported": True,
        "usage_present": True,
        "pricing_available": True,
        "cost_status": "priced",
        "is_complete": True,
        "saw_terminal_event": True,
        "model": "gpt-realtime-2",
        "billing_model": "gpt-realtime-2",
        "total_input_tokens": 110,
        "non_cached_input_tokens": 110,
        "total_output_tokens": 14,
        "non_reasoning_output_tokens": 14,
        "total_tokens": 124,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    preprocessed = insights.get("preprocessed_usage_json") or {}
    expected_preprocessed = {
        "input_tokens": 10.0,
        "audio_input_tokens": 100.0,
        "output_tokens": 4.0,
        "audio_output_tokens": 10.0,
        "audio_minutes": 0.5,
    }
    for token_type, expected in expected_preprocessed.items():
        if preprocessed.get(token_type) != expected:
            issues.append(
                f"expected preprocessed {token_type}={expected}, "
                f"got {preprocessed.get(token_type)}"
            )
    line_items = insights.get("pricing_line_items_json") or []
    priced_types = {item.get("type") for item in line_items}
    for token_type in (
        "input_tokens",
        "audio_input_tokens",
        "output_tokens",
        "audio_output_tokens",
        "audio_minutes",
        "llm_proxy_surcharge",
    ):
        if token_type not in priced_types:
            issues.append(f"missing {token_type} pricing line item")
    audio_minutes_item = next(
        (item for item in line_items if item.get("type") == "audio_minutes"),
        None,
    )
    if audio_minutes_item is None:
        issues.append("missing audio_minutes pricing detail")
    else:
        if audio_minutes_item.get("unit_price") != pytest.approx(0.017):
            issues.append(
                "expected audio_minutes unit_price=0.017, "
                f"got {audio_minutes_item.get('unit_price')}"
            )
        if audio_minutes_item.get("amount") != pytest.approx(0.0085):
            issues.append(
                "expected audio_minutes amount=0.0085, "
                f"got {audio_minutes_item.get('amount')}"
            )
    if insights.get("other_cost_usd") != pytest.approx(0.0085):
        issues.append(
            f"expected other_cost_usd=0.0085, got {insights.get('other_cost_usd')}"
        )
    if insights.get("total_cost_usd") != pytest.approx(0.0130998):
        issues.append(
            f"expected total_cost_usd=0.0130998, got {insights.get('total_cost_usd')}"
        )
    provider_usage = insights.get("provider_usage_json") or {}
    if len(provider_usage.get("model_usages") or []) != 2:
        issues.append(f"expected two model_usages, got {provider_usage}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai realtime session-only"
    insights = process_request(synthetic_openai_realtime_session_only_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "api_path_supported": True,
        "usage_present": False,
        "cost_status": "no_billable_usage",
        "had_error": False,
        "is_complete": False,
        "saw_terminal_event": False,
        "total_cost_usd": None,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai late provider metadata"
    insights = process_request(synthetic_openai_late_provider_metadata_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "provider": "openai",
        "api_path": "/v1/responses",
        "api_path_supported": True,
        "cost_status": "priced",
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai tool taxonomy"
    insights = process_request(synthetic_openai_tool_taxonomy_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 22,
        "web_search_tool_call_count": 1,
        "web_fetch_tool_call_count": 3,
        "file_search_tool_call_count": 3,
        "file_edit_tool_call_count": 1,
        "shell_tool_call_count": 4,
        "code_execution_tool_call_count": 1,
        "computer_tool_call_count": 1,
        "mcp_tool_call_count": 3,
        "apply_patch_tool_call_count": 2,
        "image_generation_tool_call_count": 1,
        "structured_client_tool_call_count": 1,
        "freeform_client_tool_call_count": 1,
        "unknown_tool_call_count": 0,
        "available_mcp_server_count": 1,
        "available_mcp_tool_count": 2,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    expected_type_counts = {
        "openai:apply_patch_call": 1,
        "openai:code_interpreter_call": 1,
        "openai:computer_call": 1,
        "openai:custom_tool_call": 2,
        "openai:file_search_call": 1,
        "openai:function_call": 10,
        "openai:image_generation_call": 1,
        "openai:local_shell_call": 1,
        "openai:mcp_call": 1,
        "openai:mcp_list_tools": 1,
        "openai:shell_call": 1,
        "openai:web_search_call": 1,
    }
    if insights.get("tool_provider_type_counts_json") != expected_type_counts:
        issues.append(
            "unexpected tool_provider_type_counts_json="
            f"{insights.get('tool_provider_type_counts_json')}"
        )
    expected_mcp_calls = [
        {
            "provider": "openai",
            "provider_type": "function_call",
            "server_name": "workspace",
            "tool_name": "search_docs",
        },
        {
            "provider": "openai",
            "provider_type": "mcp_call",
            "server_name": "docs",
            "tool_name": "search",
        },
        {
            "provider": "openai",
            "provider_type": "mcp_list_tools",
            "server_name": "docs",
            "tool_name": "list_tools",
        },
    ]
    if insights.get("mcp_calls_json") != expected_mcp_calls:
        issues.append(f"unexpected mcp_calls_json={insights.get('mcp_calls_json')}")
    expected_available_mcp_tools = [
        {"server_name": "docs", "tool_name": "fetch"},
        {"server_name": "docs", "tool_name": "search"},
    ]
    if insights.get("available_mcp_tools_json") != expected_available_mcp_tools:
        issues.append(
            "unexpected available_mcp_tools_json="
            f"{insights.get('available_mcp_tools_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic openai image generation usage"
    insights = process_request(synthetic_openai_image_generation_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "total_input_tokens": 15,
        "total_output_tokens": 24,
        "total_tokens": 39,
        "image_generation_tool_call_count": 1,
        "image_generation_usage_present": True,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    preprocessed = insights.get("preprocessed_usage_json") or {}
    expected_preprocessed = {
        "input_tokens": 5.0,
        "image_input_tokens": 10.0,
        "output_tokens": 4.0,
        "image_output_tokens": 20.0,
        "total_tokens": 39.0,
    }
    for token_type, expected in expected_preprocessed.items():
        if preprocessed.get(token_type) != expected:
            issues.append(
                f"expected preprocessed {token_type}={expected}, "
                f"got {preprocessed.get(token_type)}"
            )
    priced_types = {
        item.get("type") for item in insights.get("pricing_line_items_json") or []
    }
    for token_type in ("image_input_tokens", "image_output_tokens"):
        if token_type not in priced_types:
            issues.append(f"missing {token_type} pricing line item")
    provider_usage = insights.get("provider_usage_json") or {}
    model_usages = provider_usage.get("model_usages") or []
    if len(model_usages) != 1:
        issues.append(f"expected one image model_usage, got {provider_usage}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai multi-response image generation usage"
    insights = process_request(synthetic_openai_multi_response_image_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "total_input_tokens": 17,
        "total_output_tokens": 27,
        "total_tokens": 44,
        "image_generation_tool_call_count": 1,
        "image_generation_usage_present": True,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    preprocessed = insights.get("preprocessed_usage_json") or {}
    expected_preprocessed = {
        "input_tokens": 7.0,
        "image_input_tokens": 10.0,
        "output_tokens": 7.0,
        "image_output_tokens": 20.0,
        "total_tokens": 44.0,
    }
    for token_type, expected in expected_preprocessed.items():
        if preprocessed.get(token_type) != expected:
            issues.append(
                f"expected preprocessed {token_type}={expected}, "
                f"got {preprocessed.get(token_type)}"
            )
    provider_usage = insights.get("provider_usage_json") or {}
    model_usages = provider_usage.get("model_usages") or []
    if len(model_usages) != 2:
        issues.append(f"expected two image model_usages, got {provider_usage}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai image generation missing usage"
    insights = process_request(synthetic_openai_image_generation_missing_usage_rows())
    issues = check_invariants(label, insights)
    expected_values = {
        "usage_present": True,
        "cost_status": "priced",
        "total_input_tokens": 3,
        "total_output_tokens": 4,
        "total_tokens": 7,
        "image_generation_tool_call_count": 1,
        "image_generation_usage_present": False,
    }
    for column, expected in expected_values.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    priced_types = {
        item.get("type") for item in insights.get("pricing_line_items_json") or []
    }
    for token_type in ("image_input_tokens", "image_output_tokens"):
        if token_type in priced_types:
            issues.append(f"unexpected {token_type} pricing line item")
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic tool taxonomy"
    insights = process_request(synthetic_anthropic_tool_taxonomy_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 25,
        "web_search_tool_call_count": 2,
        "web_fetch_tool_call_count": 3,
        "file_search_tool_call_count": 7,
        "file_edit_tool_call_count": 5,
        "shell_tool_call_count": 3,
        "code_execution_tool_call_count": 1,
        "computer_tool_call_count": 0,
        "mcp_tool_call_count": 2,
        "apply_patch_tool_call_count": 0,
        "image_generation_tool_call_count": 0,
        "structured_client_tool_call_count": 1,
        "freeform_client_tool_call_count": 0,
        "unknown_tool_call_count": 1,
        "available_mcp_server_count": 4,
        "available_mcp_tool_count": 4,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    expected_type_counts = {
        "anthropic:mcp_tool_use": 1,
        "anthropic:server_tool_use": 3,
        "anthropic:tool_use": 20,
        "anthropic:web_search_tool_use": 1,
    }
    if insights.get("tool_provider_type_counts_json") != expected_type_counts:
        issues.append(
            "unexpected tool_provider_type_counts_json="
            f"{insights.get('tool_provider_type_counts_json')}"
        )
    expected_mcp_calls = [
        {
            "provider": "anthropic",
            "provider_type": "mcp_tool_use",
            "server_name": "knowledge",
            "tool_name": "search",
        },
        {
            "provider": "anthropic",
            "provider_type": "tool_use",
            "server_name": "workspace",
            "tool_name": "search_docs",
        },
    ]
    if insights.get("mcp_calls_json") != expected_mcp_calls:
        issues.append(f"unexpected mcp_calls_json={insights.get('mcp_calls_json')}")
    expected_available_mcp_tools = [
        {"server_name": "chat", "tool_name": "message_search"},
        {"server_name": "knowledge", "tool_name": "read"},
        {"server_name": "knowledge", "tool_name": "search"},
        {"server_name": "workspace", "tool_name": "search_docs"},
    ]
    if insights.get("available_mcp_tools_json") != expected_available_mcp_tools:
        issues.append(
            "unexpected available_mcp_tools_json="
            f"{insights.get('available_mcp_tools_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic openai codex skill load"
    insights = process_request(synthetic_openai_codex_skill_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 2,
        "shell_tool_call_count": 2,
        "available_skill_count": 2,
        "skill_load_count": 2,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != [
        "openai-docs",
        "sample-test-skill",
    ]:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if insights.get("loaded_skill_names_json") != ["openai-docs"]:
        issues.append(
            "unexpected loaded_skill_names_json="
            f"{insights.get('loaded_skill_names_json')}"
        )
    skill_loads = insights.get("skill_loads_json") or []
    if len(skill_loads) != 2 or any(
        load.get("confidence") != "high" for load in skill_loads
    ):
        issues.append(f"expected high confidence skill load, got {skill_loads}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai undeclared skill load"
    insights = process_request(synthetic_openai_undeclared_skill_load_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 1,
        "shell_tool_call_count": 1,
        "available_skill_count": 1,
        "skill_load_count": 1,
        "skill_loaded_outside_available_count": 1,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("loaded_skill_names_json") != ["undeclared-skill"]:
        issues.append(
            "unexpected loaded_skill_names_json="
            f"{insights.get('loaded_skill_names_json')}"
        )
    skill_loads = insights.get("skill_loads_json") or []
    if (
        len(skill_loads) != 1
        or skill_loads[0].get("available_declared") is not False
        or skill_loads[0].get("confidence") != "medium"
    ):
        issues.append(f"expected undeclared medium-confidence load, got {skill_loads}")
    if issues:
        failures.append((label, issues))

    label = "synthetic openai meshagent skill load"
    insights = process_request(synthetic_openai_meshagent_skill_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 1,
        "file_search_tool_call_count": 1,
        "available_skill_count": 2,
        "skill_load_count": 1,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != ["creating-meshagent-examples"]:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if insights.get("loaded_skill_names_json") != ["creating-meshagent-examples"]:
        issues.append(
            "unexpected loaded_skill_names_json="
            f"{insights.get('loaded_skill_names_json')}"
        )
    unavailable = [
        entry
        for entry in insights.get("available_skills_json") or []
        if entry.get("status") == "unavailable"
    ]
    if len(unavailable) != 1:
        issues.append(
            "expected one unavailable skill detail, "
            f"got {insights.get('available_skills_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic claude skill availability"
    insights = process_request(synthetic_anthropic_claude_skill_availability_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 0,
        "available_skill_count": 2,
        "skill_load_count": 0,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != [
        "openai-docs",
        "sample-test-skill",
    ]:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic available skills system"
    insights = process_request(synthetic_anthropic_available_skills_system_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 0,
        "available_skill_count": 1,
        "skill_load_count": 0,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != ["anthropic-meshagent-skill"]:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic native skill tool"
    insights = process_request(synthetic_anthropic_native_skill_tool_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 1,
        "structured_client_tool_call_count": 1,
        "available_skill_count": 1,
        "skill_load_count": 1,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("loaded_skill_names_json") != ["openai-docs"]:
        issues.append(
            "unexpected loaded_skill_names_json="
            f"{insights.get('loaded_skill_names_json')}"
        )
    skill_loads = insights.get("skill_loads_json") or []
    if not skill_loads or skill_loads[0].get("detection") != "native_skill_tool":
        issues.append(f"expected native skill tool load, got {skill_loads}")
    if issues:
        failures.append((label, issues))

    for tool_name in ("skill", "use_skill", "load_skill"):
        label = f"synthetic anthropic native skill tool variant {tool_name}"
        insights = process_request(
            synthetic_anthropic_native_skill_tool_rows(tool_name)
        )
        issues = check_invariants(label, insights)
        expected_counts = {
            "tool_call_count": 1,
            "structured_client_tool_call_count": 1,
            "available_skill_count": 1,
            "skill_load_count": 1,
            "skill_loaded_outside_available_count": 0,
        }
        for column, expected in expected_counts.items():
            if insights.get(column) != expected:
                issues.append(
                    f"expected {column}={expected}, got {insights.get(column)}"
                )
        if insights.get("loaded_skill_names_json") != ["openai-docs"]:
            issues.append(
                "unexpected loaded_skill_names_json="
                f"{insights.get('loaded_skill_names_json')}"
            )
        if issues:
            failures.append((label, issues))

    label = "synthetic openai skill false positive"
    insights = process_request(synthetic_openai_skill_false_positive_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "tool_call_count": 3,
        "shell_tool_call_count": 3,
        "available_skill_count": 1,
        "skill_load_count": 0,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("loaded_skill_names_json") != []:
        issues.append(
            "unexpected loaded_skill_names_json="
            f"{insights.get('loaded_skill_names_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic openai skill tool-result pollution"
    insights = process_request(synthetic_openai_skill_tool_result_pollution_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "available_skill_count": 0,
        "skill_load_count": 0,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != []:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if issues:
        failures.append((label, issues))

    label = "synthetic anthropic skill tool-result pollution"
    insights = process_request(synthetic_anthropic_skill_tool_result_pollution_rows())
    issues = check_invariants(label, insights)
    expected_counts = {
        "available_skill_count": 0,
        "skill_load_count": 0,
        "skill_loaded_outside_available_count": 0,
    }
    for column, expected in expected_counts.items():
        if insights.get(column) != expected:
            issues.append(f"expected {column}={expected}, got {insights.get(column)}")
    if insights.get("available_skill_names_json") != []:
        issues.append(
            "unexpected available_skill_names_json="
            f"{insights.get('available_skill_names_json')}"
        )
    if issues:
        failures.append((label, issues))


def check_invariants(label: str, insights: dict[str, Any]) -> list[str]:
    issues: list[str] = []

    # Invariant 1: cost split should add up to total.
    total = insights.get("total_cost_usd") or 0
    split = (
        (insights.get("input_cost_usd") or 0)
        + (insights.get("output_cost_usd") or 0)
        + (insights.get("other_cost_usd") or 0)
        + (insights.get("surcharge_usd") or 0)
    )
    if abs(total - split) > 1e-9:
        issues.append(f"cost split mismatch: total={total} != split={split}")

    # Invariant 2: usage_present=False implies all token columns are null or 0.
    # Supported rows with missing usage and unsupported paths both keep costs null.
    if insights.get("usage_present") is False:
        for k in (
            "total_input_tokens",
            "non_cached_input_tokens",
            "cached_input_tokens",
            "cache_creation_input_tokens",
            "total_output_tokens",
            "non_reasoning_output_tokens",
            "reasoning_tokens",
            "total_tokens",
        ):
            v = insights.get(k)
            if v not in (None, 0):
                issues.append(f"usage_present=False but {k}={v}")
        for k in (
            "total_cost_usd",
            "input_cost_usd",
            "output_cost_usd",
            "other_cost_usd",
            "surcharge_usd",
        ):
            if insights.get(k) is not None:
                issues.append(f"usage_present=False but {k}={insights.get(k)}")

    # Invariant 3: if usage_present=True, total_cost_usd > 0 OR pricing_available=False
    if insights.get("usage_present") is True:
        if (insights.get("total_cost_usd") or 0) == 0 and insights.get(
            "pricing_available"
        ):
            issues.append(
                "usage_present=True and pricing_available=True but total_cost_usd=0"
            )

    if insights.get("usage_present") is True and not insights.get("cost_status"):
        issues.append("usage_present=True but cost_status is missing")

    if insights.get("usage_present") is True:
        total_input_tokens = insights.get("total_input_tokens")
        input_parts = (
            (insights.get("non_cached_input_tokens") or 0)
            + (insights.get("cached_input_tokens") or 0)
            + (insights.get("cache_creation_input_tokens") or 0)
        )
        if total_input_tokens != input_parts:
            issues.append(
                "input token sum mismatch: "
                f"total_input_tokens={total_input_tokens} != parts={input_parts}"
            )

        total_output_tokens = insights.get("total_output_tokens")
        output_parts = (insights.get("non_reasoning_output_tokens") or 0) + (
            insights.get("reasoning_tokens") or 0
        )
        if total_output_tokens != output_parts:
            issues.append(
                "output token sum mismatch: "
                f"total_output_tokens={total_output_tokens} != parts={output_parts}"
            )

        total_tokens = insights.get("total_tokens")
        expected_total_tokens = (total_input_tokens or 0) + (total_output_tokens or 0)
        if total_tokens != expected_total_tokens:
            issues.append(
                "total token sum mismatch: "
                f"total_tokens={total_tokens} != expected={expected_total_tokens}"
            )

    # Invariant 4: is_complete equals (saw_initial AND saw_terminal)
    expected_complete = bool(insights.get("saw_initial_request")) and bool(
        insights.get("saw_terminal_event")
    )
    if insights.get("is_complete") != expected_complete:
        issues.append(
            f"is_complete inconsistent: {insights.get('is_complete')} vs {expected_complete}"
        )

    # Invariant 5: had_error=True should have an error_type or a request-level signal
    if insights.get("had_error") is True and not insights.get("error_type"):
        issues.append("had_error=True but error_type is null")

    tool_call_count = insights.get("tool_call_count")
    if isinstance(tool_call_count, int):
        explicit_tool_total = sum(
            insights.get(column) or 0
            for column in (
                "web_search_tool_call_count",
                "web_fetch_tool_call_count",
                "file_search_tool_call_count",
                "file_edit_tool_call_count",
                "shell_tool_call_count",
                "code_execution_tool_call_count",
                "computer_tool_call_count",
                "mcp_tool_call_count",
                "apply_patch_tool_call_count",
                "image_generation_tool_call_count",
                "structured_client_tool_call_count",
                "freeform_client_tool_call_count",
                "unknown_tool_call_count",
            )
        )
        if tool_call_count != explicit_tool_total:
            issues.append(
                "tool call sum mismatch: "
                f"tool_call_count={tool_call_count} != explicit columns={explicit_tool_total}"
            )

    return issues


def main() -> None:
    failures: list[tuple[str, list[str]]] = []
    check_synthetic_cases(failures)
    if failures:
        print(f"FAILURES: {len(failures)}")
        for label, issues in failures:
            print(f"  - {label}:")
            for issue in issues:
                print(f"      {issue}")
        raise SystemExit(1)
    else:
        print("ALL SYNTHETIC REQUEST INSIGHT CASES PASSED")


def test_sample_invariants() -> None:
    failures: list[tuple[str, list[str]]] = []
    check_synthetic_cases(failures)
    assert not failures


def test_external_sdk_client_family() -> None:
    assert derive_client_family("OpenAI/Python 2.25.0") == "external_sdk"
    assert derive_client_family("anthropic-sdk-python/0.69.0") == "external_sdk"


def test_openai_responses_partial_pricing_keeps_priceable_usage() -> None:
    row = {
        "request_id": "partial-openai-responses",
        "provider": "openai",
        "model": "gpt-4.1-mini",
        "billing_model": "gpt-4.1-mini",
        "api_path_supported": True,
    }
    response_usages = [
        ResponseUsage(
            key=("response_id", "resp_priceable"),
            sequence=1,
            row={},
            payload={},
            response_obj={},
            provider_usage={
                "input_tokens": 100,
                "output_tokens": 20,
                "output_tokens_details": {"reasoning_tokens": 4},
            },
            model_usage=ModelUsage(
                provider="openai",
                model="gpt-4.1-mini",
                tokens={"input_tokens": 100, "output_tokens": 20},
            ),
            image_generation_usage_present=False,
            rank=4,
        ),
        ResponseUsage(
            key=("response_id", "resp_unpriceable"),
            sequence=2,
            row={},
            payload={},
            response_obj={},
            provider_usage={"input_tokens": 3, "output_tokens": 2},
            model_usage=None,
            image_generation_usage_present=False,
            rank=4,
        ),
    ]

    insights = _attach_response_pricing(row, response_usages)

    assert insights["cost_status"] == "partial_priced"
    assert insights["usage_present"] is True
    assert insights["pricing_available"] is True
    assert insights["total_input_tokens"] == 100
    assert insights["total_output_tokens"] == 20
    assert insights["reasoning_tokens"] == 4
    assert insights["non_reasoning_output_tokens"] == 16
    assert (insights["total_cost_usd"] or 0) > 0


def test_openai_audio_transcription_pricing() -> None:
    """Audio transcription extractor prices through the same path billing uses.

    Uses a compact synthetic `/v1/audio/transcriptions` request with
    `gpt-4o-mini-transcribe`. Verifies the path is supported, audio input
    tokens flow through `audio_input_tokens` pricing, and the extractor does
    not emit spurious tool / skill counts.
    """
    insights = process_request(synthetic_openai_audio_transcription_rows())

    assert insights["provider"] == "openai"
    assert insights["api_path"] == "/v1/audio/transcriptions"
    assert insights["api_path_supported"] is True
    assert insights["model"] == "gpt-4o-mini-transcribe"
    assert insights["is_complete"] is True
    assert insights["usage_present"] is True
    assert insights["pricing_available"] is True
    assert insights["cost_status"] == "priced"
    assert (insights["total_cost_usd"] or 0) > 0
    assert insights["tool_call_count"] == 0
    assert insights["available_skill_count"] == 0
    assert insights["request_context_total_items"] is None
    # audio_input_tokens should appear in pricing line items
    line_items = insights.get("pricing_line_items_json") or []
    types = {item["type"] for item in line_items}
    assert "audio_input_tokens" in types
    audio_item = next(
        item for item in line_items if item["type"] == "audio_input_tokens"
    )
    assert audio_item["unit_price"] == pytest.approx(0.000003)
    assert audio_item["amount"] == pytest.approx(0.000066)
    assert insights["total_cost_usd"] == pytest.approx(0.0001178625)
    # preprocessed usage should expose audio tokens separately
    preprocessed = insights.get("preprocessed_usage_json") or {}
    assert preprocessed.get("audio_input_tokens", 0) > 0


def test_openai_chat_completions_pricing_and_context() -> None:
    rows = synthetic_openai_chat_completions_response_rows()
    request_payload = rows[0]["payload_json"]
    insights = process_request(rows)

    assert insights["provider"] == "openai"
    assert insights["api_path"] == "/v1/chat/completions"
    assert insights["api_path_supported"] is True
    assert insights["model"] == "gpt-4.1-mini"
    assert insights["billing_model"] == "gpt-4.1-mini"
    assert insights["is_complete"] is True
    assert insights["usage_present"] is True
    assert insights["pricing_available"] is True
    assert insights["cost_status"] == "priced"
    assert insights["total_input_tokens"] == 9
    assert insights["non_cached_input_tokens"] == 7
    assert insights["cached_input_tokens"] == 2
    assert insights["total_output_tokens"] == 5
    assert insights["reasoning_tokens"] == 1
    assert insights["non_reasoning_output_tokens"] == 4
    assert insights["total_tokens"] == 14
    assert insights["request_context_total_items"] == 2
    assert insights["request_context_user_messages"] == 1
    assert insights["request_context_assistant_messages"] == 0
    assert insights["instructions_length_chars"] == len(
        request_payload["messages"][0]["content"]
    )
    assert insights["tool_call_count"] == 1
    assert insights["structured_client_tool_call_count"] == 1
    assert insights["tool_names_json"] == ["lookup_order"]


class _FakeTable:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def to_pylist(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeDatasets:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.tables: list[list[str]] = []

    async def sql(self, *, query: str, tables: list[str]) -> _FakeTable:
        self.queries.append(query)
        self.tables.append(tables)
        return _FakeTable([{"request_id": "req_late_ingest"}])


class _FakeClient:
    def __init__(self) -> None:
        self.datasets = _FakeDatasets()


def _request_id_args(**overrides: Any) -> argparse.Namespace:
    defaults = {
        "since": None,
        "since_hours": None,
        "until": None,
        "since_event_at": None,
        "until_event_at": None,
        "provider": None,
        "api_path": None,
        "request_id": None,
        "target_cost_status": None,
        "pending_only": True,
        "limit_request_ids": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_pending_only_selects_missing_or_stale_insights() -> None:
    client = _FakeClient()

    request_ids = asyncio.run(
        fetch_request_ids(
            client=client,  # type: ignore[arg-type]
            source_table="llm_feed_events",
            target_table="llm_request_insights",
            args=_request_id_args(),
        )
    )

    assert request_ids == ["req_late_ingest"]
    assert client.datasets.tables == [["llm_feed_events", "llm_request_insights"]]
    query = client.datasets.queries[0]
    assert "left join llm_request_insights" in query
    assert "target_requests.request_id is null" in query
    assert "target_requests.processed_at is null" in query
    assert "source_requests.last_ingested_at > target_requests.processed_at" in query
    assert "source_requests.event_count != target_requests.event_count" in query
    assert (
        "source_requests.stream_event_count != target_requests.stream_event_count"
        in query
    )
    assert (
        "source_requests.request_row_count != target_requests.request_row_count"
        in query
    )
    assert (
        "source_requests.response_row_count != target_requests.response_row_count"
        in query
    )
    assert "target_requests.source_fingerprint is null" in query
    assert (
        "source_requests.source_fingerprint != target_requests.source_fingerprint"
        in query
    )
    assert "md5(" in query
    assert "raw_event_hash" in query
    assert "payload_json_text is null" in query
    assert "source_requests.saw_terminal_event" in query
    assert "provider_event_type in" in query
    assert "'response.completed'" in query
    assert "'message_stop'" in query


def test_target_cost_status_selects_existing_insight_rows() -> None:
    client = _FakeClient()

    request_ids = asyncio.run(
        fetch_request_ids(
            client=client,  # type: ignore[arg-type]
            source_table="llm_feed_events",
            target_table="llm_request_insights",
            args=_request_id_args(
                pending_only=False,
                provider="anthropic",
                api_path="/v1/messages",
                since_event_at="2026-05-01T00:00:00Z",
                until_event_at="2026-06-03T00:00:00Z",
                target_cost_status=["pricing_unavailable", "usage_missing"],
            ),
        )
    )

    assert request_ids == ["req_late_ingest"]
    assert client.datasets.tables == [["llm_feed_events", "llm_request_insights"]]
    query = client.datasets.queries[0]
    assert "join llm_request_insights target_requests" in query
    assert "provider = 'anthropic'" in query
    assert "api_path = '/v1/messages'" in query
    assert "event_timestamp >= '2026-05-01T00:00:00Z'" in query
    assert "event_timestamp < '2026-06-03T00:00:00Z'" in query
    assert (
        "target_requests.cost_status in ('pricing_unavailable', 'usage_missing')"
        in query
    )


if __name__ == "__main__":
    main()
