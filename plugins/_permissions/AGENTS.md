# Permissions Plugin DOX

## Purpose

- Own the per-tool permission gate (deny/ask/allow rules), the per-chat permission mode, and the password-locked Bypass mode.

## Ownership

- `helpers/rules.py` owns modes, rule parsing, and the decision engine (no Agent Zero imports).
- `helpers/config.py` owns resolved rules/timeouts and reads the chat's mode from `mode_state`.
- `helpers/mode_state.py` owns the in-memory per-chat mode, default mode, and Bypass expiry.
- `helpers/bypass_lock.py` owns the Bypass password (PBKDF2 hash in `usr/permissions_bypass.json`) and `throttle`, the single wrong-password limiter; every caller that accepts the password uses `check(password, client)` or that throttle, so attempts add up across the Bypass unlock and Settings > Security.
- `helpers/ask.py` owns the Approve/Deny card (`request_approval`), shared by the gate and tools that need an extra specific confirmation (`computer_use`, `skill_learn`).
- `extensions/python/tool_execute_before/_06_permissions.py` owns the gate; `extensions/webui/` and `webui/` own the selector and the unlock modal.
- Endpoints live in core `api/`: `permissions_mode.py`, `permissions_respond.py`, `permissions_bypass_password.py`.

## Local Contracts

- An agent stopped while it waits for an answer (the Stop button, a stopped child) closes its question: the approval is dropped from the registry, the card shows "cancelled" and the phone code is forgotten. `plugins/_safety_policy` and `plugins/_infection_check` do the same.
- Fail closed: an unreadable config makes the gate decide as Manual with no rules (`config.fallback_config`); an invalid channel cap counts as Manual.

- The mode and messaging cap come from the chat a call acts for: a parallel worker uses its parent chat (`helpers/parallel_tools.governing_context`), never above Manual if that chat is gone; scheduled tasks carry their creating chat's channel (`helpers/channels.py`). Approval cards are posted to that visible chat.
- Channel identity lives in `helpers/channels.py`; `config.CHANNEL_MARKERS` / `config.channel_of` re-export it.

- The mode is per chat (`AgentContext` id) and never persisted: restart, new chat, and project switch return to settings `permissions_default_mode` (default `manual`; can never be `bypass`). A `mode` key in plugin config is ignored.
- `bypass` needs the Bypass password and expires after settings `bypass_auto_off_hours` (0 = only on restart/new chat/project switch). The gate logs a chat warning when it expires.
- The gate refuses, in every mode, any tool call whose args reference `permissions_bypass`, `permissions_mode`, `security_audit` (the agent must not unlock itself or erase the trail), or the safety plugins' code and settings (`plugins/_safety_policy`, `plugins/_infection_check`, `plugins/_permissions`, which also covers their `usr/plugins/` folders): changing them switches a floor off, and reading them is how an agent looks for a way around a refusal. For `text_editor` and `office_artifact` the file the path opens is checked too (folder links and Windows short names followed).
- `_safety_policy`'s `_05_` floor runs before this `_06_` gate; deny rules bind even in bypass.
- A rule made from a call (`rules.rule_for`, the Always allow button) matches that call's target and nothing wider: its `*`, `?` and `[` are escaped, and line breaks are written as `\u23ce` in the rule and when matching. Rules are stored one per line; `config.add_rule` refuses a rule with a break. Hand-written patterns keep their wildcards.
- Messaging chats are capped: `config.get_config` detects the channel from context data (`CHANNEL_MARKERS`: telegram, whatsapp, email, discord, slack) and lowers the mode to `channel_mode_caps[channel]` (default manual; bypass is never a valid cap). New channel plugins must set their marker key on the chat context.
- Messaging chats can answer approval cards from the phone (`helpers/channel_approvals.py`): Telegram, WhatsApp, Discord and Slack with a non-empty allowlist, never email.
- Honest limit: an agent already in Bypass runs as the same Windows user; the lock protects against other people and accidental Bypass, not a compromised unlocked agent.

## Work Guidance

- Keep selector labels/colors in `api/permissions_mode.py` in rules.MODES order (safest first).

## Verification

- `pytest tests/test_permissions_rules.py tests/test_permissions_api.py tests/test_permissions_bypass_lock.py tests/test_permissions_gate.py tests/test_tool_gates_fail_loud.py` (the last one goes through the real extension dispatcher; the gate tests call `execute()` directly and cannot see a swallowed refusal).

## Child DOX Index

No child DOX files.
