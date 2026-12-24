"""Gates every tool call on the configured permission mode and rules.

Runs on tool_execute_before, which already receives tool_name and
tool_args for *every* tool - _safety_policy uses the same hook but scopes
itself to code_execution_tool by early-returning.

Named _06_ so it runs *after* _safety_policy's _05_. That ordering is the
point: the safety policy is a floor for operations that are dangerous
regardless of intent (credential access, disk wipes, persistence), and it
must get its veto before any permission mode is consulted. Otherwise
"bypass" - a workflow preference - would silently disable a safety
control, which is not what "accepts all permissions" means in Claude
Code either, where prohibited actions stay prohibited in every mode.

An "ask" verdict goes through helpers/ask.py, which reuses the
approval-future registry that _safety_policy already ships (a plain future
map with no dependency on its plugin being enabled); the Approve/Deny UI
is this plugin's own, keyed on its own message type. Tools that need an
extra, specific confirmation (computer_use) use the same helper.

Chats that arrived over a messaging channel are capped below their
selector's mode (helpers/config.py channel_mode_caps).
"""

import json
import os

from helpers.errors import RepairableException
from helpers.extension import Extension
from helpers.print_style import PrintStyle
from plugins._permissions.helpers import ask, rules
from plugins._permissions.helpers.config import fallback_config, get_config


PROTECTED_MARKERS = (
    "permissions_bypass",          # usr/permissions_bypass.json + /api/permissions_bypass_password
    "permissions_mode",            # /api/permissions_mode
    "security_audit",              # usr/security_audit.jsonl
    # The safety plugins' code and settings: changing them switches the
    # floor off, and reading them is how an agent looks for a way around a
    # refusal (observed 2026-10-18). The user changes them in Settings.
    "plugins/_safety_policy",
    "plugins/_infection_check",
    "plugins/_permissions",
)


def _references_protected_target(tool_args) -> str:
    try:
        text = json.dumps(tool_args or {}, default=str).lower()
    except Exception:
        text = str(tool_args or "").lower()
    text = text.replace("\\\\", "/").replace("\\", "/")
    for marker in PROTECTED_MARKERS:
        if marker in text:
            return marker
    return ""


# Tools that open the file named by their `path` argument.
_FILE_TOOLS = ("text_editor", "office_artifact")


def _opened_protected_target(tool_name: str, tool_args) -> str:
    """The same check on the file a path opens. Folder links and Windows short
    names (`_SAFET~1`) reach a protected file under a name the written call does
    not show."""
    path = str((tool_args or {}).get("path") or "").strip()
    if tool_name not in _FILE_TOOLS or not path:
        return ""
    try:
        from plugins._text_editor.helpers import file_ops

        opened = file_ops.confine_to_workdir(path)
        inside = os.path.relpath(opened, os.path.realpath(file_ops.get_workdir_root()))
    except Exception:
        return ""  # outside the allowed folders: the tool refuses it itself
    full = opened.lower().replace("\\", "/")
    # a bare word is looked for below the working folder only, so that a working
    # folder that happens to carry it in its name stays usable
    below = full if inside.startswith("..") else inside.lower().replace("\\", "/")
    for marker in PROTECTED_MARKERS:
        if marker in (full if "/" in marker else below):
            return marker
    return ""


class PermissionGate(Extension):
    FAIL_LOUD = True  # deny, Plan mode and a Deny click are raised exceptions; isolating them would let the tool run

    async def execute(self, tool_name: str = "", tool_args: dict | None = None, **kwargs):
        if not tool_name or not self.agent:
            return

        # The response tool ends a turn and writes nothing; gating it would
        # make the agent unable to reply that it needs permission, which is
        # a deadlock rather than a safeguard.
        if tool_name in ("response", "call_subordinate"):
            return

        try:
            cfg = get_config(self.agent)
        except Exception as exc:
            # Fail closed, but not into a lockout: with the config unreadable,
            # decide as Manual mode with no rules, so reads still run and
            # edits/commands ask (enforcement audit E6; it used to return
            # here and let every tool run unchecked).
            PrintStyle.warning(f"[permissions] config unreadable ({exc}); using Manual mode with no rules.")
            cfg = fallback_config()

        # The agent must never be able to unlock Bypass for itself or wipe
        # the trail: refuse, in every mode, any tool call that references
        # the Bypass password file, the mode/password endpoints, or the
        # security audit log.
        protected = _references_protected_target(tool_args) or _opened_protected_target(
            tool_name, tool_args
        )
        if protected:
            message = (
                f"[permissions] Refused: {tool_name} references {protected}, which "
                "only the user may change from the web UI."
            )
            PrintStyle(font_color="#FFA500", padding=False).print(message)
            raise RepairableException(message)

        if cfg.get("bypass_expired"):
            try:
                self.agent.context.log.log(
                    type="warning",
                    content=(
                        "[permissions] Bypass permissions turned off: its time limit "
                        f"was reached. This chat is back in {cfg['mode']} mode."
                    ),
                )
            except Exception:
                pass

        verdict = rules.decide(
            tool_name, tool_args or {}, cfg["mode"], cfg["ruleset"]
        )
        if verdict.decision == "allow":
            return

        if verdict.decision == "deny":
            self._audit(cfg, tool_name, tool_args, verdict, "denied")
            message = (
                f"[permissions] Refused: {tool_name} - {verdict.reason}. "
                "Tell the user what you wanted to do and why; do not retry "
                "the same call."
            )
            if cfg["mode"] == "plan":
                message = (
                    f"[permissions] Plan mode is on, so {tool_name} cannot make "
                    "changes yet. Describe what you would do instead, and the "
                    "user can switch modes to let you proceed."
                )
            PrintStyle(font_color="#FFA500", padding=False).print(message)
            raise RepairableException(message)

        self._audit(cfg, tool_name, tool_args, verdict, "pending")
        reason = verdict.reason
        if cfg.get("capped_from"):
            reason += (
                f" (this {cfg['channel']} chat is capped at {cfg['mode']}; "
                f"its selector says {cfg['capped_from']})"
            )
        # Answering through the shared card also offers "always allow", so
        # answering once can stop the same question recurring.
        await ask.request_approval(
            self.agent, tool_name, tool_args or {}, reason,
            cfg["mode"], cfg["approval_timeout_seconds"],
        )

    def _audit(self, cfg, tool_name, tool_args, verdict, outcome: str) -> None:
        if not cfg.get("audit_decisions"):
            return
        try:
            from plugins._safety_policy.helpers import audit_log

            audit_log.append_denial(
                {
                    "source": "permissions",
                    "context_id": str(
                        getattr(getattr(self.agent, "context", None), "id", "") or ""
                    ),
                    "agent_name": getattr(self.agent, "agent_name", ""),
                    "tool": tool_name,
                    "target": rules.target_text(tool_name, tool_args or {}),
                    "mode": cfg["mode"],
                    "decision": verdict.decision,
                    "reason": verdict.reason,
                    "outcome": outcome,
                }
            )
        except Exception:
            # Audit failure must never block the decision itself.
            pass
