from typing import Any

from helpers import extract_tools
from helpers.extension import Extension


class CompleteFinalCall(Extension):
    """A finished reply that is a tool call missing only its last brace gets it.

    Without this the call is refused as misformatted and the model repeats it
    until the stall limit ends the turn.
    """

    def execute(self, data: dict[str, Any] | None = None, **kwargs):
        if not isinstance(data, dict):
            return
        args = data.get("args")
        if not isinstance(args, tuple) or len(args) < 2 or not isinstance(args[1], str):
            return
        message = args[1]
        if extract_tools.extract_tool_request(message) is not None:
            return
        if extract_tools.repair_final_tool_request(message) is None:
            return
        data["args"] = (args[0], message.rstrip() + "}") + args[2:]
