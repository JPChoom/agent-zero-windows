# Python Function Extensions DOX

## Purpose

- Own implicit `@extensible` backend hook implementations.
- Preserve nested module, class/function, method, and `start`/`end` extension layout.

## Ownership

- Each nested path mirrors a Python module and qualname segment.
- Leaf `start/` and `end/` directories own ordered extension files for that extensible function point.

## Local Contracts

- Do not flatten nested qualname paths into retired legacy folder names.
- Extension functions must match the implicit hook's supplied arguments.
- Preserve ordering prefixes where exception handling, watchdog registration, or cleanup depends on them.
- `agent/AgentContext/remove/start/_50_workspace_release.py` hands a parallel worker's apps to the chat that started it (or marks them orphaned) before the context is removed (`helpers/workspace.py`); plugins add their own hooks beside it (browser and terminal cleanup).
- `agent/Agent/hist_add_user_message/start/_10_native_attachment_paths.py` gives the agent attachments at their real path on a native install (helpers/files.native_path) by replacing the message argument with a copy; the stored message keeps "/a0/usr/uploads/..." because the chat UI previews files by that path.
- `agent/Agent/process_tools/start/_20_complete_final_call.py` completes a finished tool call that lacks only its last closing brace by replacing the message argument (`extract_tools.repair_final_tool_request`), so it is not refused and repeated until the stall guard ends the turn.
- Hooks that mirror persisted AI responses into UI logs must reuse existing stream log items and avoid duplicating live response-tool logs.

## Work Guidance

- Keep implicit hook extensions narrow and colocated with the exact function point they extend.

## Verification

- Run targeted tests for the affected function point after changes.

## Child DOX Index

No child DOX files.
