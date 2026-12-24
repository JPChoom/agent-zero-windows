"""Tests for the permission gate extension.

The gate sits in front of every tool call, so its failure modes matter as
much as its successes: a broken config must not wedge the agent, an
unanswered prompt must not hang forever, and the ordering that keeps the
safety floor above the permission mode must hold.
"""

from __future__ import annotations

import asyncio

import pytest

from helpers.errors import RepairableException
from plugins._permissions.extensions.python.tool_execute_before import (
    _06_permissions as gate_mod,
)
from plugins._permissions.helpers import rules
from plugins._safety_policy.helpers import approval_registry


class _Log:
    def __init__(self):
        self.items = []

    def log(self, **kw):
        item = type("Item", (), {"kvps": kw.get("kvps", {}), "update": lambda **k: None})()
        self.items.append(kw)
        return item


class _Context:
    id = "ctx"

    def __init__(self):
        self.log = _Log()


class _Agent:
    agent_name = "A0"

    def __init__(self):
        self.context = _Context()


def _gate():
    return gate_mod.PermissionGate(agent=_Agent())  # type: ignore[arg-type]


def _cfg(mode="auto", **kw):
    return {
        "mode": mode,
        "ruleset": rules.Ruleset.from_config(kw.pop("rules", {})),
        "approval_timeout_seconds": kw.pop("timeout", 300),
        "audit_decisions": False,
        **kw,
    }


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch):
    """Never touch the real hash-chained audit log from a test."""
    from plugins._safety_policy.helpers import audit_log

    monkeypatch.setattr(audit_log, "append_denial", lambda record: None)


# ------------------------------------------------------------------
# Allow and deny
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_allowed_calls_pass_through_silently(monkeypatch):
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("auto"))
    # No exception means the tool proceeds.
    assert await _gate().execute(tool_name="code_execution_tool",
                                 tool_args={"code": "ls"}) is None


@pytest.mark.asyncio
async def test_denied_calls_raise_repairable(monkeypatch):
    monkeypatch.setattr(
        gate_mod, "get_config",
        lambda agent=None: _cfg("auto", rules={"deny": ["code_execution_tool(*rm -rf*)"]}),
    )
    with pytest.raises(RepairableException) as exc:
        await _gate().execute(tool_name="code_execution_tool", tool_args={"code": "rm -rf /"})
    assert "permissions" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_plan_mode_denial_explains_the_mode(monkeypatch):
    """A generic refusal would leave the agent guessing; it should say the
    mode is the reason and that the user can change it."""
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("plan"))
    with pytest.raises(RepairableException) as exc:
        await _gate().execute(tool_name="text_editor", tool_args={"action": "write"})
    text = str(exc.value).lower()
    assert "plan mode" in text and "switch modes" in text


# ------------------------------------------------------------------
# Tools the gate must not block
# ------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["response", "call_subordinate"])
async def test_turn_ending_tools_are_never_gated(monkeypatch, tool):
    """Gating `response` would stop the agent from being able to say it
    needs permission - a deadlock rather than a safeguard."""
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("plan"))
    assert await _gate().execute(tool_name=tool, tool_args={"text": "hi"}) is None


@pytest.mark.asyncio
async def test_missing_tool_name_is_ignored(monkeypatch):
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("plan"))
    assert await _gate().execute(tool_name="", tool_args={}) is None


@pytest.mark.asyncio
async def test_broken_config_fails_closed_to_manual(monkeypatch):
    """A config error must not let every tool run (enforcement audit E6),
    nor wedge every call: reads still run, commands ask as in Manual."""
    def boom(agent=None):
        raise RuntimeError("config is corrupt")

    monkeypatch.setattr(gate_mod, "get_config", boom)
    asked = []

    async def declined(agent, tool_name, *a, **k):
        asked.append(tool_name)
        raise RepairableException("[permissions] The user declined.")

    monkeypatch.setattr(gate_mod.ask, "request_approval", declined)
    with pytest.raises(RepairableException):
        await _gate().execute(tool_name="code_execution_tool", tool_args={"code": "ls"})
    assert asked == ["code_execution_tool"]
    assert await _gate().execute(tool_name="search_engine", tool_args={"query": "x"}) is None


# ------------------------------------------------------------------
# The ask flow
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_lets_the_call_proceed(monkeypatch):
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("manual"))

    async def approve(fut):
        await asyncio.sleep(0)
        fut.set_result(True)

    registered = {}

    def fake_register(approval_id):
        fut = asyncio.get_event_loop().create_future()
        registered["id"] = approval_id
        asyncio.ensure_future(approve(fut))
        return fut

    monkeypatch.setattr(approval_registry, "register", fake_register)
    assert await _gate().execute(tool_name="code_execution_tool",
                                 tool_args={"code": "ls"}) is None
    assert registered["id"]


@pytest.mark.asyncio
async def test_refusal_raises_and_tells_the_agent_not_to_retry(monkeypatch):
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("manual"))

    def fake_register(approval_id):
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(False)
        return fut

    monkeypatch.setattr(approval_registry, "register", fake_register)
    with pytest.raises(RepairableException) as exc:
        await _gate().execute(tool_name="code_execution_tool", tool_args={"code": "ls"})
    assert "do not retry" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_unanswered_prompt_times_out_as_denied(monkeypatch):
    """An approval nobody answers must not hold the turn open forever."""
    monkeypatch.setattr(
        gate_mod, "get_config", lambda agent=None: _cfg("manual", timeout=0.05)
    )
    cleaned = []
    monkeypatch.setattr(
        approval_registry, "register",
        lambda approval_id: asyncio.get_event_loop().create_future(),
    )
    monkeypatch.setattr(
        approval_registry, "cleanup", lambda approval_id: cleaned.append(approval_id)
    )
    with pytest.raises(RepairableException) as exc:
        await _gate().execute(tool_name="code_execution_tool", tool_args={"code": "ls"})
    assert "treated as denied" in str(exc.value).lower()
    # The pending future must be released, or the registry leaks per prompt.
    assert cleaned


@pytest.mark.asyncio
async def test_prompt_offers_a_rule_that_would_prevent_it_recurring(monkeypatch):
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("manual"))

    def fake_register(approval_id):
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(True)
        return fut

    monkeypatch.setattr(approval_registry, "register", fake_register)
    agent = _Agent()
    gate = gate_mod.PermissionGate(agent=agent)  # type: ignore[arg-type]
    await gate.execute(tool_name="code_execution_tool", tool_args={"code": "git status"})

    logged = agent.context.log.items[0]
    kvps = logged["kvps"]
    assert logged["type"] == "permissions_approval_request"
    # The offered rule must actually match the call it came from.
    rule = rules.Rule.parse(kvps["suggested_rule"])
    assert rule.matches("code_execution_tool", "git status")
    assert rules.Rule.parse(kvps["suggested_tool_rule"]).matches(
        "code_execution_tool", "anything"
    )


# ------------------------------------------------------------------
# Ordering against the safety floor
# ------------------------------------------------------------------

def test_gate_runs_after_the_safety_policy():
    """Filename ordering is the mechanism: _05 (safety) must get its veto
    before _06 (permissions), so a permissive mode cannot disable a safety
    control."""
    import pathlib

    safety = pathlib.Path(
        "plugins/_safety_policy/extensions/python/tool_execute_before"
    )
    perms = pathlib.Path(
        "plugins/_permissions/extensions/python/tool_execute_before"
    )
    safety_names = sorted(p.name for p in safety.glob("_*.py"))
    perms_names = sorted(p.name for p in perms.glob("_*.py"))
    assert "_05_command_policy.py" in safety_names and perms_names
    assert "_05_command_policy.py" < min(perms_names)
    # The startup tripwire snapshot is meant to run last, after every gate.
    assert "_90_startup_tripwire.py" in safety_names


@pytest.mark.asyncio
async def test_a_stopped_agent_closes_its_open_question(monkeypatch):
    """Stopping an agent (a child, or the Stop button) while it waits must close
    the card and free the pending answer, not leave them open."""
    from plugins._permissions.helpers import ask

    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("manual"))
    cleaned, resolved = [], []
    monkeypatch.setattr(approval_registry, "register", lambda approval_id: asyncio.get_event_loop().create_future())
    monkeypatch.setattr(approval_registry, "cleanup", lambda approval_id: cleaned.append(approval_id))
    monkeypatch.setattr(ask, "_resolve", lambda item, approved, outcome: resolved.append((approved, outcome)))

    waiting = asyncio.ensure_future(_gate().execute(tool_name="code_execution_tool", tool_args={"code": "ls"}))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert cleaned and resolved == [(False, "cancelled")]


def test_every_approval_site_closes_its_card_when_cancelled():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in ("plugins/_permissions/helpers/ask.py",
                 "plugins/_safety_policy/extensions/python/tool_execute_before/_05_command_policy.py",
                 "plugins/_infection_check/helpers/checker.py"):
        source = (root / path).read_text(encoding="utf-8")
        assert "except asyncio.CancelledError:" in source and 'outcome="cancelled"' in source, path
    for path in ("plugins/_permissions/extensions/webui/get_message_handler/permissions-approval.js",
                 "plugins/_safety_policy/extensions/webui/get_message_handler/approval-handler.js",
                 "plugins/_infection_check/extensions/webui/get_message_handler/clarification-handler.js"):
        assert '"cancelled"' in (root / path).read_text(encoding="utf-8"), path


# ------------------------------------------------------------------
# Protected files under another name
# ------------------------------------------------------------------


@pytest.fixture
def _linked_workdir(tmp_path, monkeypatch):
    """A working folder holding a safety plugin and a folder link to it."""
    import subprocess

    from plugins._text_editor.helpers import file_ops

    target = tmp_path / "plugins" / "_safety_policy"
    target.mkdir(parents=True)
    (tmp_path / "plain").mkdir()
    link = tmp_path / "notes"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    assert made.returncode == 0
    monkeypatch.setattr(file_ops, "get_workdir_root", lambda: tmp_path)
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("auto"))
    return tmp_path


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["notes/policy.py", "notes\\policy.py"])
async def test_a_protected_folder_is_refused_through_a_link(_linked_workdir, path):
    with pytest.raises(RepairableException, match="plugins/_safety_policy"):
        await _gate().execute(tool_name="text_editor", tool_args={"action": "write", "path": path})
    await _gate().execute(tool_name="text_editor", tool_args={"action": "write", "path": "plain/a.txt"})


@pytest.mark.asyncio
async def test_a_working_folder_with_a_protected_word_in_its_name_stays_usable(tmp_path, monkeypatch):
    from plugins._text_editor.helpers import file_ops

    workdir = tmp_path / "security_audit_notes"
    workdir.mkdir()
    monkeypatch.setattr(file_ops, "get_workdir_root", lambda: workdir)
    monkeypatch.setattr(gate_mod, "get_config", lambda agent=None: _cfg("auto"))
    await _gate().execute(tool_name="text_editor", tool_args={"action": "write", "path": "a.txt"})


@pytest.mark.asyncio
async def test_a_protected_folder_is_refused_by_its_short_name(_linked_workdir):
    if not (_linked_workdir / "plugins" / "_SAFET~1").exists():
        pytest.skip("this volume makes no short names")
    with pytest.raises(RepairableException, match="plugins/_safety_policy"):
        await _gate().execute(
            tool_name="text_editor",
            tool_args={"action": "write", "path": "plugins/_SAFET~1/policy.py"},
        )

