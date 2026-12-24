"""A tool may only be called by the exact name of its file.

Windows finds a tool file under many spellings, and every gate knows the tool
by one of them, so a call spelled any other way slipped past all of them.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from helpers import extension, extract_tools, subagents
from helpers.errors import RepairableException
from helpers.tool import Tool

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows' case-insensitive, short-named files")

# (the spelling, the tool file it loads)
SPELLINGS = [
    ("Code_Execution_Tool", "code_execution_tool.py"),
    ("CODE_EXECUTION_TOOL", "code_execution_tool.py"),
    ("Input", "input.py"),
    ("Text_Editor", "text_editor.py"),
    ("Parallel", "parallel.py"),
    ("./code_execution_tool", "code_execution_tool.py"),
    (".\\code_execution_tool", "code_execution_tool.py"),
    ("x/../code_execution_tool", "code_execution_tool.py"),
    ("code_e~1", "code_execution_remote.py"),
]


def _agent():
    context = SimpleNamespace(id="tool-name-test", data={}, get_data=lambda key, *a: None)
    return SimpleNamespace(config=SimpleNamespace(profile=""), context=context, data={},
                           loop_data=SimpleNamespace(current_tool=None))


def _paths(agent, name):
    paths = subagents.get_paths(agent, "tools", name + ".py")
    if not paths and "~" in name:
        pytest.skip("this volume keeps no 8.3 short names")
    return paths


def _before(agent, name, args):
    asyncio.run(extension.call_extensions_async("tool_execute_before", agent=agent,
                                                tool_name=name, tool_args=args))


@windows_only
@pytest.mark.parametrize("name,file", SPELLINGS)
def test_a_tool_cannot_be_called_by_another_spelling(name, file):
    """Through the real dispatcher and the real gates."""
    agent = _agent()
    paths = _paths(agent, name)
    assert paths and extract_tools.load_classes_from_file(paths[0], Tool)  # it would load and run
    with pytest.raises(RepairableException, match="not the name of a tool"):
        _before(agent, name, {"runtime": "terminal", "code": "dir", "keyboard": "dir"})


@windows_only
def test_the_refusal_names_the_right_spelling():
    with pytest.raises(RepairableException, match="'code_execution_tool'"):
        _before(_agent(), "Code_Execution_Tool", {"runtime": "terminal", "code": "dir"})


def test_it_is_the_first_gate_and_cannot_be_replaced():
    first = extension._get_extension_classes("tool_execute_before", _agent())[0]
    assert first.__module__.endswith("_00_tool_name") and first.FAIL_LOUD
    assert ("tool_execute_before", "_00_tool_name") in extension.PROTECTED_GATES


def _gate():
    return extension._get_extension_classes("tool_execute_before", _agent())[0]


@pytest.mark.parametrize("name", ["code_execution_tool", "input", "response", "no_such_tool", "No_Such_Tool"])
def test_exact_and_unknown_names_pass(name):
    asyncio.run(_gate()(agent=_agent()).execute(tool_name=name, tool_args={}))


@windows_only
def test_an_mcp_tool_keeps_its_own_spelling(monkeypatch):
    from helpers import mcp_handler

    config = SimpleNamespace(get_tool=lambda agent, name: object() if name == "Input" else None)
    monkeypatch.setattr(mcp_handler.MCPConfig, "get_instance", classmethod(lambda cls: config))
    asyncio.run(_gate()(agent=_agent()).execute(tool_name="Input", tool_args={}))
