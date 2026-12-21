"""A finished tool call that is missing only its last closing brace is accepted."""

import json

import pytest

from helpers import extract_tools

CALL = {
    "thoughts": ["Read the files back to check the line numbers."],
    "headline": "Verifying output files",
    "tool_name": "code_execution_tool",
    "tool_args": {"runtime": "python", "session": 1, "reset": False, "code": "print('{}')\nprint(\"a}\")"},
}


def _one_brace_short(call=CALL) -> str:
    text = json.dumps(call)
    assert text.endswith("}}")
    return text[:-1]


def test_a_call_missing_its_last_brace_is_repaired():
    text = _one_brace_short()
    assert extract_tools.extract_tool_request(text) is None  # the case that used to be refused
    request = extract_tools.repair_final_tool_request(text)
    assert request is not None and request["tool_name"] == "code_execution_tool"
    assert request["tool_args"]["code"] == CALL["tool_args"]["code"]


def test_it_counts_as_a_tool_request_not_a_plain_answer():
    assert extract_tools.is_misformatted_tool_request(_one_brace_short())


def test_a_complete_call_is_left_alone():
    assert extract_tools.repair_final_tool_request(json.dumps(CALL)) is None


@pytest.mark.parametrize("text", [
    json.dumps(CALL)[:-2],                                   # ends inside the code string
    json.dumps(CALL)[:-3] + "}",                             # args cut off before the closing quote of the value
    '{"thoughts": ["x"], "tool_name": "response", "tool_args": {"text": "hi"',  # does not end with a brace
    "Sure, here it is: " + _one_brace_short(),               # prose before the call
    _one_brace_short() + "\nDone.",                          # prose after the call
    json.dumps({**CALL, "tool_args": {"a": {"b": 1}}})[:-2],  # a nested object closed last, tool_args itself left open
    '{"thoughts": ["x"], "tool_name": "", "tool_args": {}',   # not a valid request even when completed
    "",
    "plain text }",
])
def test_anything_else_is_not_repaired(text):
    assert extract_tools.repair_final_tool_request(text) is None


def test_the_hook_completes_the_message_the_agent_processes():
    import importlib

    module = importlib.import_module(
        "extensions.python._functions.agent.Agent.process_tools.start._20_complete_final_call"
    )
    hook = module.CompleteFinalCall(agent=None)
    text = _one_brace_short()
    data = {"args": ("self-agent", text), "kwargs": {}}
    hook.execute(data=data)
    assert data["args"][0] == "self-agent"
    assert extract_tools.extract_tool_request(data["args"][1]) is not None

    plain = {"args": ("self-agent", "hello"), "kwargs": {}}
    hook.execute(data=plain)
    assert plain["args"] == ("self-agent", "hello")
