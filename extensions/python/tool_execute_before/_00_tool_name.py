"""Refuse a tool call not spelled exactly like the tool's file.

The agent finds a tool by file name, and Windows finds one file under many
spellings: other capitals ("Code_Execution_Tool"), a path
("./code_execution_tool") or an 8.3 short name ("code_e~1"). The tool would load
and run, but every gate after this one knows it by its one name, so the kill
switch, capability limits, safety floor and permission rules could all miss it.

Core and first (_00_), so it covers each of them. MCP tools are found by their
exact name, not by a file, and keep their own spelling.
"""

import os

from helpers import subagents
from helpers.errors import RepairableException
from helpers.extension import Extension


def _is_mcp_tool(agent, tool_name: str) -> bool:
    try:
        from helpers import mcp_handler

        return bool(mcp_handler.MCPConfig.get_instance().get_tool(agent, tool_name))
    except Exception:
        return False


class ToolNameGate(Extension):
    FAIL_LOUD = True  # its refusal is a raised exception; isolating it would let the tool run

    async def execute(self, tool_name: str = "", **kwargs):
        if not tool_name or not self.agent:
            return
        # The same lookup Agent.get_tool makes.
        paths = subagents.get_paths(self.agent, "tools", tool_name + ".py")
        if not paths:
            return  # no such file: the agent answers that the tool is unknown
        folders = [os.listdir(os.path.dirname(path)) for path in paths]
        if all(tool_name + ".py" in entries for entries in folders) or _is_mcp_tool(self.agent, tool_name):
            return
        wanted = os.path.basename(tool_name + ".py").lower()
        right = next((entry[:-3] for entry in folders[0] if entry.lower() == wanted), "")
        hint = f"Call it '{right}'." if right else "Call the tool by its plain name."
        raise RepairableException(f"'{tool_name}' is not the name of a tool. {hint}")
