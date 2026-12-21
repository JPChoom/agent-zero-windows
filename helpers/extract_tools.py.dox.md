# extract_tools.py DOX

## Purpose

- Own the `extract_tools.py` helper module.
- This module normalizes and repairs model-emitted tool-call JSON.
- Keep this file-level DOX profile synchronized with `extract_tools.py` because this directory is intentionally flat.

## Ownership

- `extract_tools.py` owns the runtime implementation.
- `extract_tools.py.dox.md` owns durable notes about responsibilities, contracts, side effects, and verification for that implementation.
- Top-level functions:
- `json_parse_dirty(json: str) -> dict[str, Any] | None`
- `normalize_tool_request(tool_request: Any) -> tuple[str, dict]`
- `extract_json_root_string(content: str) -> str | None`
- `extract_json_root_strings(content: str) -> list[str]`
- `extract_json_object_string(content)`
- `extract_json_string(content)`
- `fix_json_string(json_string)`

## Runtime Contracts

- `extract_tool_request` runs on every token of a stream, so it returns at once unless the text ends in `}` or `>`.
- Helper modules own reusable framework APIs and must preserve public callers unless all callers, tests, and docs are updated together.
- Update this file whenever public functions, classes, persistence behavior, path/security assumptions, side effects, or cross-module contracts change.
- Observed side-effect areas: settings/state persistence.
- Dirty parsing scans complete JSON object roots in prose and prefers the first object that normalizes as a valid tool request, so a leading text preamble or incidental non-tool object does not force a misformat warning when a valid tool call follows.
- Streaming tool snapshots use the same valid-tool preference through `extract_json_root_string`, while preserving the first complete object fallback when no valid tool-call object is present.
- A tool request whose `"thoughts"` array was never closed (`"headline"`, `"tool_name"`, `"tool_args"` swallowed as array strings) is repaired by closing the array at the first stray key, and only accepted if the result is a valid tool request.
- `extract_tool_request` accepts a whole-message tool call, or one prose sentence followed by exactly one valid tool call that ends the message (`_trailing_tool_request`). A call followed by more text, two competing calls, or a call quoted mid-reply is still not executed.
- `repair_final_tool_request` accepts a finished reply that is one tool call missing only its last closing brace (exactly the root left open, the last thing closed is the value of `tool_args`, no prose around it); it is never used on a stream, adds that one brace and nothing else, and the result must be a valid tool request. `is_misformatted_tool_request` reports such a reply as a tool call, and the `process_tools/start` hook completes it (`extensions/python/_functions/agent/Agent/process_tools/start/_20_complete_final_call.py`). Measured on the benchmark: 2 of 29 runs were abandoned by the repeat guard before this.
- A call wrapped in a model's native tool-call tags (`<tool_call>`, `<tool>`, `<invoke>`, `<function_call>` and their closing tags) is accepted only when the reply ends in a closing tag (`_tagged_tool_request`): that marks the end of the call, so a call still streaming is never completed early. The repair may add up to two missing closing braces or unescape a final `\"` before them; it never edits a value, never strips tags inside the call, and the result must be the single valid tool request at the end of the reply.
- Root extraction ignores objects nested inside an open parent object, so streamed wrapper tools such as `parallel` cannot stop early on the first nested `tool_calls` item.
- Imported dependency areas include: `dirty_json`, `helpers.modules`, `re`, `regex`, `typing`.

## Key Concepts

- Important called helpers/classes observed in the source: `extract_json_object_string`, `content.find`, `DirtyJson`, `content.rfind`, `regex.search`, `re.sub`, `json.strip`, `ValueError`, `tool_name.split`, `parser.parse`, `match.group`, `match.group.replace`, `DirtyJson.parse_string`.
- Keep request/response, tool, or helper semantics documented here at the same time as source changes.

## Work Guidance

- Preserve public helper APIs used by core code and plugins unless every caller is updated.
- Keep path, auth, secret, persistence, network, and subprocess behavior explicit and bounded.
- Prefer adding cohesive helper functions here only when behavior is reused across modules.

## Verification

- Run targeted tests for changed helper behavior; run security regressions for auth, filesystem, WebSocket, tunnel, upload, or secret-handling helpers.
- Related tests observed by source search:
  - `tests/test_stream_tool_early_stop.py`
  - `tests/test_tool_request_normalization.py`

## Child DOX Index

No child DOX files.
