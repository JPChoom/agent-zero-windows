import asyncio

from helpers import files
from helpers.errors import RepairableException
from helpers.tool import Response, Tool
from plugins._sandbox.helpers import sandbox

READ_ACTIONS = {"status"}


class Sandbox(Tool):
    """Drive a disposable Windows Sandbox (plugins/_sandbox/helpers/sandbox.py)."""

    async def execute(self, action: str = "", **kwargs):
        action = str(action or self.method or "status").strip().lower()
        try:
            message = await asyncio.to_thread(self._dispatch, action, kwargs)
        except sandbox.SandboxError as exc:
            raise RepairableException(f"[sandbox] {exc}") from exc
        return Response(message=message, break_loop=False)

    def _dispatch(self, action: str, args: dict) -> str:
        if action == "status":
            state = sandbox.status()
            if not state["available"]:
                return "Windows Sandbox is not installed on this PC."
            if state["session_open"]:
                return "Windows Sandbox: a session is open (use `sandbox run`, or `sandbox stop`)."
            if state["running"]:
                return "Windows Sandbox is installed; a sandbox is running but was not opened by this tool."
            return "Windows Sandbox is installed. No session open - `sandbox start` to open one."
        if action == "start":
            networking = _flag(args.get("networking"))
            sandbox.open_session(files.get_abs_path("tmp", "sandbox"), networking=networking)
            return ("Opened a disposable Windows Sandbox" + (" with network access." if networking else " with no network.")
                    + " It resets completely when stopped. Run commands with `sandbox run`; `sandbox stop` discards it. "
                    "It is not a sealed VM (A0W drives it through a shared folder), so the usual safety checks still apply.")
        if action == "stop":
            return "Stopped the sandbox and discarded it." if sandbox.close_session() else "No sandbox was open."
        session = sandbox.get_current()
        if session is None:
            raise sandbox.SandboxError("No sandbox is open. Start one with `sandbox start`.")
        if action == "run":
            result = session.run(str(args.get("command") or ""), str(args.get("shell") or "powershell"),
                                 _opt_int(args.get("timeout")) or sandbox.RUN_TIMEOUT)
            parts = [f"exit code {result['exit_code']}"]
            if result["stdout"]:
                parts.append("stdout:\n" + result["stdout"])
            if result["stderr"]:
                parts.append("stderr:\n" + result["stderr"])
            return "\n".join(parts)
        raise sandbox.SandboxError("action must be status, start, run or stop.")


def _flag(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _opt_int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
