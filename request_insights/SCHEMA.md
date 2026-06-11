# `llm_request_insights` Schema

This is the current column guide for the request-level insights table. The
authoritative machine-readable schema lives in `schema.py` as
`REQUEST_INSIGHTS_COLUMNS`; this document explains what each column means and
where the value comes from.

`llm_request_insights` has one row per `request_id`. The row is built by
`pipeline.py`, which dispatches to a provider extractor in `providers/` and then
fills columns from focused extractors in `columns/`.

## Core Shape

Most analysis should start with these columns:

| Column | Meaning |
|---|---|
| `request_id` | Stable key for one provider request. |
| `provider`, `api_path`, `model`, `service_tier`, `client_family` | Main dimensions for provider/model/client analysis. |
| `request_at`, `response_at`, `latency_ms`, `day` | Timing dimensions. |
| `is_complete`, `had_error`, `usage_present`, `pricing_available` | Quality gates for analysis. |
| `total_input_tokens`, `total_output_tokens`, `total_tokens` | Cross-provider token totals for the current request. |
| `total_cost_usd`, `input_cost_usd`, `output_cost_usd`, `surcharge_usd` | Billing-matched cost values. |
| `tool_call_count`, `tool_names_json` | Tool usage emitted by the current response. |
| `available_skill_count`, `skill_load_count` | Skill availability and current-response skill-load attribution. |
| `request_context_total_items` | Size of the request payload context sent on this request. |

The full table is intentionally wider than the normal query surface. Use the
drill-down columns when investigating cache behavior, context shape, tool
types, errors, or provider-specific configuration.

## Identity And Timing

Populated mainly by `columns/completeness.py`.

| Column | Type | How it is populated |
|---|---|---|
| `request_id` | text | `llm_feed_events.request_id`; merge key for the derived row. |
| `provider` | text | Provider selected by `pipeline.py` from the event group. Supported values are `openai` and `anthropic`; unsupported providers still get a row when possible. |
| `api_host` | text | `llm_feed_events.api_host`. Distinguishes endpoints (e.g. `api.openai.com` vs a custom Azure deployment vs a regional endpoint). |
| `api_path` | text | `llm_feed_events.api_path`. Supported paths are OpenAI `/v1/responses`, OpenAI `/v1/chat/completions`, OpenAI `/v1/realtime`, OpenAI `/v1/audio/transcriptions`, and Anthropic `/v1/messages`. |
| `api_path_supported` | bool | True only when a provider/path extractor exists. Unsupported rows keep identity/completeness metadata and null usage/cost/context values. |
| `model` | text | Request/client model when available, falling back to provider response/event metadata. Use this for user-facing model analysis. |
| `billing_model` | text | Model key resolved with the same preference order as MeshAgent billing: priced provider response model first, then request model, then other feed metadata. Use this for billing comparisons and pricing. |
| `service_tier` | text | OpenAI: request payload or terminal response service tier. Anthropic: `message_start.data.message.usage.service_tier` when present. |
| `project_id`, `room_name`, `participant_name` | text | Lifted from `llm_feed_events`. |
| `user_agent` | text | Raw user agent lifted from `llm_feed_events`. |
| `client_family` | text | Heuristic derived from `user_agent`, such as `codex`, `claude_code`, `meshagent_sdk`, `external_sdk`, or `unknown`. |
| `request_at` | timestamp | Earliest `event_timestamp` in the `request_id` group. |
| `response_at` | timestamp | Timestamp of the terminal row/event when found. |
| `latency_ms` | int | `response_at - request_at`, null if either side is missing. |
| `day` | date | UTC calendar day derived from `request_at`. Matches the daily bucketing used by the Studio / Accounts LLM proxy usage API (`toStartOfInterval(time, INTERVAL 1 DAY)` against the UTC `time` column in ClickHouse), so day-level totals can be compared one-to-one against Studio. Override the bucketing timezone via the `LLM_INSIGHTS_DAY_TZ` env var on the worker if you specifically want local-day buckets; that breaks parity with Studio. Filter on `day` (not `request_at`) when you want a calendar-day window. |
| `processed_at` | timestamp | Time the insights worker built the row. |

## Completeness

These columns let analysts choose whether to include partial rows.

| Column | Type | How it is populated |
|---|---|---|
| `saw_initial_request` | bool | True when the extractor found a request payload from a `metadata_type='request'` row, an OpenAI `response.create` event fallback, or a response-row fallback. |
| `saw_terminal_event` | bool | True when the extractor found a terminal provider event or a response row. |
| `is_complete` | bool | `saw_initial_request AND saw_terminal_event`. Use this as the default clean-row filter for usage/cost dashboards. |
| `event_count` | int | Total feed rows in the `request_id` group. |
| `stream_event_count` | int | Count of rows where `metadata_type='event'`. |
| `request_row_count` | int | Count of rows where `metadata_type='request'`. |
| `response_row_count` | int | Count of rows where `metadata_type='response'`. |
| `source_fingerprint` | text | Stable fingerprint of the raw rows used to build the insight, based on event ids, raw/payload hashes, and whether `payload_json_text` is populated. Pending rebuilds use it to detect same-row payload repairs that do not change row counts. |
| `status_code` | int | HTTP status code from the terminal/response row when available. |

## Tokens

Populated by `columns/tokens.py` from provider usage and the same preprocessed
usage that is passed to MeshAgent pricing. MeshAgent does not estimate tokens
locally here.

The component token columns are intended to be disjoint:

```text
total_input_tokens  = non_cached_input_tokens + cached_input_tokens + cache_creation_input_tokens
total_output_tokens = non_reasoning_output_tokens + reasoning_tokens
total_tokens        = total_input_tokens + total_output_tokens
```

For OpenAI Responses, `reasoning_tokens` is an observed breakdown inside
`total_output_tokens`, not additional tokens. Pricing uses the preprocessed
usage passed to MeshAgent's billing line-item builder, so the insights layer
does not add reasoning tokens on top of aggregate output tokens. For Anthropic
Messages, thinking tokens are not separately exposed as a distinct usage token
type in the payloads this extractor sees, so they remain part of
`non_reasoning_output_tokens`.

| Column | Type | How it is populated |
|---|---|---|
| `usage_present` | bool | True when provider usage numbers were found, false when no usage numbers were found, and null for utility endpoints where usage is not applicable. Use `cost_status` to distinguish usage that was expected but missing from rows where no billable usage was expected. |
| `total_input_tokens` | int | Sum of uncached input, cached input, and cache creation input tokens. |
| `non_cached_input_tokens` | int | Uncached input token types after preprocessing, including text/image/audio input tokens. |
| `cached_input_tokens` | int | Cached input token types after preprocessing, including OpenAI `cached_tokens` and Anthropic `cache_read_input_tokens`. |
| `cache_creation_input_tokens` | int | Cache-write input tokens, currently Anthropic `cache_creation_input_tokens`. |
| `total_output_tokens` | int | Provider output tokens after preprocessing. |
| `non_reasoning_output_tokens` | int | `total_output_tokens - reasoning_tokens` when both are known. |
| `reasoning_tokens` | int | OpenAI reasoning tokens from `output_tokens_details.reasoning_tokens` or equivalent usage details. Zero for supported rows where usage is present but reasoning is absent. |
| `total_tokens` | int | `total_input_tokens + total_output_tokens`. |
| `cached_input_share` | float | `cached_input_tokens / total_input_tokens` when denominator is positive. |
| `provider_usage_json` | json | Raw provider usage object used as the input to token normalization and pricing preprocessing. |
| `preprocessed_usage_json` | json | Usage after MeshAgent pricing preprocessing, including tier/long-context suffixes where billing applies them. This is the usage passed to the pricing line-item builder. |

## Cost

Populated by `columns/cost.py`. Cost is not recomputed from a separate analytics
rate table. The extractor calls `meshagent.llm_proxy.pricing.preprocess()` and
then `build_usage_pricing_line_items()`, matching the MeshAgent billing pricing
path.

The cost columns should be read as a billing-compatible line-item result. They
are not derived by multiplying the normalized analytics token columns by a
separate rate table, and they should not price provider-specific breakdowns
twice.

| Column | Type | How it is populated |
|---|---|---|
| `pricing_available` | bool | Result of `is_pricing_available(provider, billing_model, service_tier)`, falling back to `model` when `billing_model` is absent. |
| `cost_status` | text | `priced` when usage was found and priced, even if `had_error` is true; `partial_priced` when a multi-response OpenAI Responses row had at least one usage-bearing response that priced and at least one usage-bearing response that could not be converted to billing usage; `no_billable_usage` when no usage was found and the absence is expected, such as a provider validation error or realtime session/control-only rows; `usage_missing` when usage was expected for a supported path but not observed; `pricing_unavailable` when usage exists but no pricing row matches; `unsupported_api_path` for unsupported request endpoints; `utility_endpoint` for endpoints where request usage does not apply. |
| `total_cost_usd` | float | Sum of every pricing line item, including surcharge. |
| `input_cost_usd` | float | Sum of non-surcharge pricing line items classified as input token types. |
| `output_cost_usd` | float | Sum of non-surcharge pricing line items classified as output token types. |
| `surcharge_usd` | float | Sum of line items where `is_surcharge` is true. |
| `other_cost_usd` | float | Sum of priced non-surcharge line items that are not classified as input or output. Realtime transcription minute pricing appears here because it is duration-based rather than token-based. |
| `pricing_line_items_json` | json | Full pricing line items with type, quantity, unit price, amount, description, and surcharge flag. |

## Tool Calls

Populated by `columns/tools.py` from stream events emitted by the current
response. These columns do not count tool results from later requests.

`tool_call_count` should equal the sum of the explicit normalized capability
count columns. MCP availability columns are request-payload metadata and are not
part of that sum.

| Column | Type | How it is populated |
|---|---|---|
| `tool_call_count` | int | Total tool calls emitted by the current response. |
| `web_search_tool_call_count` | int | Web-search calls, such as OpenAI `web_search_call`, Anthropic `web_search_tool_use`, Anthropic `server_tool_use` named `web_search`, or agent harness tool names like `WebSearch`. |
| `web_fetch_tool_call_count` | int | Web-fetch/read calls, such as Anthropic `web_fetch_tool_use`, `server_tool_use` named `web_fetch`, MeshAgent `web_fetch`/`web_grep`, or agent harness tool names like `WebFetch`. |
| `file_search_tool_call_count` | int | File-search, read, or discovery calls, such as OpenAI `file_search_call`, Claude Code `Read`/`Grep`/`Glob`/`LS`, or MeshAgent storage tools named `read_file`, `grep_file`, `list_files_in_room`, or `get_file_download_url`. |
| `file_edit_tool_call_count` | int | File-edit calls from known tool names such as Claude Code `Edit`/`MultiEdit`/`Write`, MeshAgent `write_file`, or Anthropic text-editor-style tool names. |
| `shell_tool_call_count` | int | Shell calls, such as OpenAI `shell_call`/`local_shell_call`, Codex-style `function_call` names like `exec_command`/`write_stdin`, or Anthropic `tool_use` named `Bash`. |
| `code_execution_tool_call_count` | int | Code execution calls, such as OpenAI `code_interpreter_call` or Anthropic server tool calls named like code execution tools. |
| `computer_tool_call_count` | int | Computer-use calls, such as OpenAI `computer_call`. |
| `mcp_tool_call_count` | int | MCP provider events, such as OpenAI `mcp_call`/`mcp_list_tools`, Anthropic `mcp_tool_use`, or Claude Code-style tool names matching `mcp__<server>__<tool>`. OpenAI `mcp_list_tools` is discovery/listing rather than business tool execution, but is counted here so provider tool events still sum to `tool_call_count`. |
| `apply_patch_tool_call_count` | int | Apply-patch calls, such as OpenAI `apply_patch_call` or OpenAI custom tool calls named `apply_patch`. |
| `image_generation_tool_call_count` | int | Image-generation calls, such as OpenAI `image_generation_call` or known image generation tool names. |
| `image_generation_usage_present` | bool | OpenAI Responses: true when an `image_generation_call` output item included nested usage that could be folded into pricing. False means an image-generation call was observed but no nested image usage was available in the terminal payload. Null for providers/paths where this signal is not implemented. |
| `structured_client_tool_call_count` | int | Regular caller-defined structured tools, such as OpenAI `function_call` and Anthropic `tool_use`, after known agent harness tools have been mapped to more specific capabilities. MeshAgent toolkit/app tools generally appear here unless their names map to a more specific capability. |
| `freeform_client_tool_call_count` | int | OpenAI Responses `custom_tool_call` free-form string tool calls, after known names like `apply_patch` have been mapped to more specific capabilities. Anthropic has no direct equivalent. |
| `unknown_tool_call_count` | int | Recognized provider tool-call events whose capability is not yet mapped. |
| `tool_names_json` | json | Sorted distinct tool names emitted by the current response. |
| `tool_provider_type_counts_json` | json | Raw provider item/block type counts for audit and forward compatibility, keyed as `<provider>:<provider_type>`. |
| `mcp_calls_json` | json | MCP provider event details captured from response events, including provider, provider type, server name, tool name, and status when present. |
| `available_mcp_server_count` | int | Count of distinct MCP servers visible in the request payload. |
| `available_mcp_tool_count` | int | Count of distinct MCP tools visible in the request payload. This is best-effort because some providers expose servers without listing every tool; `0` tools with nonzero servers means the request named servers but did not enumerate their tools. |
| `available_mcp_tools_json` | json | Best-effort available MCP tool details parsed from request payload `tools`, Anthropic `mcp_servers`, Anthropic `mcp_toolset` configs, or Claude Code-style `mcp__server__tool` names. |

## Skills

Populated by `columns/skills.py`. Skill columns are attribution metadata over
normal provider/tool events; they are not a separate tool capability bucket and
are not included in the `tool_call_count` capability sum.

Availability is parsed from prompt-visible request slots using the shape on the
wire, not the client family: `<available_skills>` XML emitted by MeshAgent SDK
agents, `<skills_instructions>` markdown emitted by Codex-style harnesses, and
Anthropic/Claude-style system reminders that list skills available for the
native `Skill` tool. Prior tool calls and tool-result payloads are skipped so
reading skill-related files does not create phantom availability.

Skill loads are counted only from current-response tool events. Native `Skill`
tool calls are counted as provider-native skill invocations. For MeshAgent SDK
and Codex-style harnesses, `skill_load_count` means a tool call read or loaded a
`SKILL.md` path; this is a heuristic activation signal, not a count of all tool
executions performed while using the skill.

| Column | Type | How it is populated |
|---|---|---|
| `available_skill_count` | int | Count of skill entries declared in the current request payload. Placeholder/unavailable entries still count here because they were visible to the model. |
| `available_skill_names_json` | json | Sorted distinct names of available, successfully loaded skills. Placeholder/unavailable entries are excluded so analytics do not treat missing skills as usable. |
| `available_skills_json` | json | Detailed declared skill entries with source shape, name, path/location when present, description when present, and unavailable status when detected. |
| `skill_load_count` | int | Count of current-response skill activations. Native Anthropic `Skill` calls count directly; file/shell/storage calls count when they load a declared skill location or a `/<skill>/SKILL.md` path. |
| `loaded_skill_names_json` | json | Sorted distinct skill names loaded or invoked by the current response. |
| `skill_loads_json` | json | Detailed current-response skill load entries, including provider, provider type, tool name, skill name, path when present, detection method, confidence, and whether the loaded skill was declared as available. |
| `skill_loaded_outside_available_count` | int | Count of current-response skill loads whose name was not present in the request's declared skill availability list. This is useful for harnesses that can load local skills not prelisted in the prompt. |

## Errors

Populated by `columns/errors.py`.

| Column | Type | How it is populated |
|---|---|---|
| `had_error` | bool | True when a provider error event, failed response, non-2xx status, or other request-level error signal is found. |
| `error_type` | text | Provider error type when available, such as OpenAI `response.failed` error type or Anthropic SSE error type. |
| `error_message` | text | Provider error message when available. |
| `error_event_index` | int | Position of the error event in the stream event list when applicable. |

## Request Context

Populated by `columns/context_window.py` from the request payload sent to the
provider for this `request_id`.

These columns count request-body structure, not tokens. If a client resends
earlier conversation messages in a later request, those messages correctly
appear in that later request's context counts because they were sent again.
Token totals still come only from provider usage for the current request.

| Column | Type | How it is populated |
|---|---|---|
| `request_context_total_items` | int | OpenAI: count of `input[]` items. Anthropic: count of `messages[]` entries. |
| `request_context_user_messages` | int | OpenAI message items with `role='user'`; Anthropic messages with `role='user'`. |
| `request_context_assistant_messages` | int | OpenAI message items with `role='assistant'`; Anthropic messages with `role='assistant'`. |
| `request_context_tool_call_count` | int | Tool-call items already present in the request payload context. This is distinct from `tool_call_count`, which counts calls emitted by the current response. |
| `request_context_tool_result_count` | int | Tool-result items already present in the request payload context, such as OpenAI function call outputs or Anthropic `tool_result` blocks. |
| `request_context_reasoning_count` | int | OpenAI `reasoning` input items or Anthropic `thinking` content blocks already present in context. |
| `instructions_length_chars` | int | Character count of OpenAI `instructions` or Anthropic system text. |
| `anthropic_cache_control_ttl` | text | First Anthropic system-block `cache_control.ttl` value seen, such as `5m` or `1h`. |

## Provider-Specific Configuration

Populated by `columns/provider_specific.py`. Columns for the other provider are
left null.

| Column | Type | How it is populated |
|---|---|---|
| `openai_reasoning_effort` | text | OpenAI request payload `reasoning.effort`. |
| `openai_reasoning_summary_enabled` | bool | True when OpenAI request payload enables a reasoning summary. |
| `anthropic_thinking_enabled` | bool | True when Anthropic request payload has `thinking.type='enabled'`. |
| `anthropic_thinking_budget_tokens` | int | Anthropic request payload `thinking.budget_tokens`. |

## Adding Or Changing Columns

1. Add the extractor logic in a focused file under `columns/`, or update the
   relevant provider extractor under `providers/` when the data source is
   provider-specific.
2. Add the new column to `REQUEST_INSIGHTS_COLUMNS` in `schema.py`.
3. Add JSON column names to `JSON_COLUMNS` when needed.
4. Add or update synthetic regression assertions in
   `tests/request_insights/test_samples.py`.
5. Recreate or migrate `llm_request_insights` before writing rows with the new
   schema.
