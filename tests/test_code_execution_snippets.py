"""Python and Node snippets must actually run on a native Windows install:
quotes, several lines, non-ASCII text, and a snippet that fails."""

import shutil
import subprocess
import sys

import pytest

from plugins._code_execution.tools import code_execution_tool as tool

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Windows runner")


def run(runtime_name, code, cwd):
    command = tool._windows_snippet_command(runtime_name, code)
    done = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=cwd, capture_output=True, timeout=120,
    )
    return done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")


def test_python_runs_several_lines_with_quotes_and_prints_the_last_value(tmp_path):
    (tmp_path / "helper_mod.py").write_text("VALUE = 'from the folder'\n", encoding="utf-8")
    code = "import helper_mod\nfor word in ('it\\'s', \"two words\"):\n    print(word)\nprint(helper_mod.VALUE)\n6 * 7"
    out = run("python", code, tmp_path)
    assert "it's" in out and "two words" in out and "from the folder" in out
    assert out.strip().endswith("42")


def test_python_top_level_await_and_an_error(tmp_path):
    out = run("python", "import asyncio\nawait asyncio.sleep(0)\nraise ValueError('broken here')", tmp_path)
    assert "ValueError: broken here" in out and "<code>" in out and "run_snippet" not in out


def test_the_code_file_is_removed(tmp_path):
    command = tool._windows_snippet_command("python", "print(1)")
    path = command.rsplit("'", 2)[1]
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                   cwd=tmp_path, capture_output=True, timeout=120)
    assert not __import__("os").path.exists(path)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_node_runs_several_lines_with_quotes_and_await(tmp_path):
    (tmp_path / "local.js").write_text("module.exports = 'from the folder';\n", encoding="utf-8")
    code = "const value = require('./local');\nawait new Promise(r => setTimeout(r, 1));\nconsole.log(`it's ${value}`);"
    assert "it's from the folder" in run("nodejs", code, tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ["terminal", "python", "nodejs", "input"])
@pytest.mark.parametrize("code", [["ls", "-la"], {"cmd": "ls"}, 42, None])
async def test_code_that_is_not_a_string_is_sent_back_for_repair(runtime, code):
    from helpers.errors import RepairableException
    from plugins._code_execution.tools.code_execution_tool import CodeExecution

    class Agent:
        async def handle_intervention(self):
            pass

    tool = CodeExecution(agent=Agent(), name="code_execution_tool", method=None, args={"runtime": runtime, "code": code}, message="", loop_data=None)
    with pytest.raises(RepairableException, match="must be a string|requires code to be a string"):
        await tool.execute()
