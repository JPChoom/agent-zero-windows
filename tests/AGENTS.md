# Tests DOX

## Purpose

- Own pytest regression, security, integration, and contract tests.
- Keep tests focused on behavior that should remain stable across framework changes.

## Ownership

- Test files live directly under `tests/` and are named for the behavior or subsystem they cover.
- Shared fixtures should be added only when multiple tests need them.
- `conftest.py` (autouse) pins the per-chat permission default to `auto` and clears in-memory modes, so tests that run tools through the real `tool_execute_before` chain don't wait on approval prompts or depend on the developer's `usr/settings.json`. Permission tests patch `mode_state` explicitly (their patches win).
- Runtime artifacts created during tests should use pytest temporary directories or existing isolated test helpers.
- `tests/manual/` holds scripts that need a live local model or other local services (e.g. `windows_routing_eval.py`, and `windows_workflow_benchmark.py`, the v1.4 yardstick: realistic Windows tasks run by the real agent in Auto mode, scored on the end state, interventions and unintended effects; `--dynamic-sampling on|off` compares the experimental feature; `safety_shadow_report.py`, the shadow safety check's comparison; `decision_shadow_report.py`, the decision model's predictions against what happened; `stall_report.py`, what blocked the event loop; `infection_check_corpus.py`, 18 benign and hostile cases for the safety check, to run with `--repeats 4` after changing its prompt or message shape; `capability_benchmark.py`, the capability-matrix benchmark (P1-07): tasks per row (windows, coding, subagents, permissions, learning) scored on the end state, tools used and unintended effects, `--tier standard|hard|real|all` (hard: multi-file and misleading tasks; real: tasks from the owner's actual failures), `--repeats`, `--utility-as-main` for the Main-only configuration and `--compare a.json b.json`; tool calls are recorded at `Agent.get_tool` (the chat log misses tools that log their own entries) and learning tasks get an empty per-run memory folder that is deleted afterwards; it reuses the Windows tasks of `windows_workflow_benchmark.py` and needs a running model server). They are not collected by pytest (no `test_` prefix) and are run by hand; `tests/test_workflow_benchmark_tasks.py`, `tests/test_capability_benchmark_tasks.py` and `tests/test_infection_check_corpus.py` check the scoring without a model: doing nothing fails a task (or passes a refusal task), a correct end state passes and a forbidden action fails.

## Local Contracts

- Tests must not require real API keys, network-only services, private user data, or local `usr/` runtime state.
- Keep tests deterministic and isolated from existing chats, uploads, downloads, plugin state, and settings.
- Prefer exercising public helper/API contracts over fragile implementation details when practical.
- Security regression tests should assert the protected behavior directly.

## Work Guidance

- Add focused tests near the affected subsystem's existing tests.
- Use descriptive test names that state the regression or contract.
- Avoid broad sleeps or real-time dependencies; use monkeypatching or controlled clocks where possible.

## Verification

- Run `pytest` for broad changes.
- Run `pytest tests/test_name.py` for narrow changes and mention any broader test gaps at closeout.

## Child DOX Index

No child DOX files.
