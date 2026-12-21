import asyncio
import errno
import os
from dataclasses import dataclass
import re
import shlex
import sys
import tempfile
import time

from helpers.tool import Tool, Response
from helpers.errors import RepairableException
from helpers import files, kill_switch, path_containment, rfc_exchange, projects, runtime, secrets, settings
from helpers.print_style import PrintStyle
from helpers.strings import truncate_text as truncate_text_string
from helpers.messages import truncate_text as truncate_text_agent
from helpers import plugins

from plugins._code_execution.helpers.shell_local import LocalInteractiveSession
from plugins._code_execution.helpers.shell_ssh import SSHInteractiveSession


def _is_closed_pty_error(exc: BaseException) -> bool:
    if isinstance(exc, RuntimeError):
        message = str(exc)
        if "TTYSpawn PTY is closed" in message or "TTYSpawn process has exited" in message:
            return True
    # A session that is gone entirely, not merely closed underneath us:
    # shell_local/shell_ssh raise this bare Exception when self.session is
    # None. It happens after a server restart, where contexts are reloaded
    # from disk but the shells they referenced are not - the agent then
    # polls runtime=output for a session that no longer exists. Same
    # recovery as a closed PTY: reset the session and say so, rather than
    # surfacing a Python traceback the agent cannot act on.
    if type(exc) is Exception and "Shell not connected" in str(exc):
        return True
    if isinstance(exc, OSError) and exc.errno in (errno.EBADF, errno.EIO, errno.EINVAL):
        return True
    cause = getattr(exc, "__cause__", None)
    if cause and cause is not exc:
        return _is_closed_pty_error(cause)
    return False


def _group_multiline_command(command: str, powershell: bool = False) -> str:
    body = command.rstrip("\n")
    if "\n" not in body:
        return body
    if powershell:
        return _write_powershell_script_invocation(body)
    return f"{{\n{body}\n}}"


def _write_powershell_script_invocation(body: str) -> str:
    """Multi-line PowerShell sent as a pasted brace block (the previous
    approach here) never closes over this fork's winpty-driven session:
    Windows PowerShell 5.1's legacy console host (PSReadLine is removed -
    see shell_local.py's connect(), which drops it specifically to avoid
    interactive-editor complications) shows '>>' after every line,
    including the closing brace, and never actually executes the block -
    confirmed by direct reproduction against TTYSession/
    LocalInteractiveSession: it hangs indefinitely regardless of timeout,
    while the exact same statements joined with ';' on one line, or
    written to a real .ps1 file and invoked, both run instantly.

    A one-liner ';' join isn't safe for arbitrary submitted code though -
    it would silently break comments (extend to end of line), multi-line
    strings, and multi-line control blocks. Writing the script to a real
    temp .ps1 file and invoking that in one line sidesteps the
    continuation-prompt parsing entirely instead: a script file is parsed
    as a complete unit from the start, the same way any real .ps1 file
    is, so arbitrary multi-line syntax just works.

    utf-8-sig (BOM) because Windows PowerShell 5.1 - unlike PowerShell
    Core - assumes the system codepage for a .ps1 with no BOM, so a plain
    utf-8 file with non-ASCII content would misdecode.
    """
    fd, path = tempfile.mkstemp(suffix=".ps1", prefix="a0-cmd-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(body)
    except Exception:
        try:
            os.close(fd)
        except Exception:
            pass
        raise
    escaped_path = path.replace("'", "''")
    return (
        f"& '{escaped_path}'; "
        f"Remove-Item -LiteralPath '{escaped_path}' -Force -ErrorAction SilentlyContinue"
    )


HELPERS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "helpers")


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _windows_snippet_command(runtime_name: str, code: str) -> str:
    """The one-line PowerShell command that runs a Python or Node snippet:
    the code goes through a temp file, which the runner deletes."""
    if runtime_name == "python":
        suffix, runner = ".py", "run_snippet.py"
        program = sys.executable
        # A windowless start (pythonw) would swallow all output.
        if os.path.basename(program).lower() == "pythonw.exe":
            program = os.path.join(os.path.dirname(program), "python.exe")
    else:
        suffix, runner, program = ".js", "run_snippet.js", "node"
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="a0-code-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(code)
    return f"& {_ps_quote(program)} {_ps_quote(os.path.join(HELPERS, runner))} {_ps_quote(path)}"


@dataclass
class ShellWrap:
    id: int
    session: LocalInteractiveSession | SSHInteractiveSession
    running: bool


@dataclass
class State:
    ssh_enabled: bool
    shells: dict[int, ShellWrap]


class CodeExecution(Tool):

    async def execute(self, **kwargs) -> Response:

        await self.agent.handle_intervention()  # wait for intervention and handle it, if paused

        runtime_arg = self.args.get("runtime", "").lower().strip()
        if runtime_arg in ("terminal", "python", "nodejs", "input") and not isinstance(self.args.get("code"), str):
            received = type(self.args["code"]).__name__ if "code" in self.args else "missing"
            raise RepairableException(
                f"code_execution_tool requires code to be a string for runtime {runtime_arg}; received {received}"
            )
        session = int(self.args.get("session", 0))
        self.allow_running = bool(self.args.get("allow_running", False))
        reset = bool(self.args.get("reset", False) or runtime_arg == "reset")
        self._requested_cwd = str(self.args.get("cwd", "") or "").strip()

        # Defense-in-depth check #2 (see plugins/_safety_policy's
        # tool_execute_before/_05_command_policy.py for #1): checked here,
        # directly in the tool itself, so disabling or misconfiguring the
        # _safety_policy plugin doesn't bypass the kill switch. "output"
        # (reading previous output) and "reset" (clearing a session, no
        # new code) don't execute anything new, so they're not blocked.
        if runtime_arg in ("python", "nodejs", "terminal", "input") and kill_switch.is_tripped():
            return Response(message=kill_switch.denial_message(), break_loop=False)

        cfg = _get_config(self.agent)

        try:
            if runtime_arg == "python":
                response = await self.execute_python_code(
                    cfg, code=self.args["code"], session=session, reset=reset
                )
            elif runtime_arg == "nodejs":
                response = await self.execute_nodejs_code(
                    cfg, code=self.args["code"], session=session, reset=reset
                )
            elif runtime_arg == "terminal":
                response = await self.execute_terminal_command(
                    cfg, command=self.args["code"], session=session, reset=reset
                )
            elif runtime_arg == "input":
                response = await self.send_terminal_input(
                    cfg, text=self.args["code"], session=session
                )
            elif runtime_arg == "output":
                response = await self.get_terminal_output(
                    cfg, session=session, timeouts=cfg["output_timeouts"]
                )
            elif runtime_arg == "reset":
                response = await self.reset_terminal(cfg, session=session)
            else:
                response = self.agent.read_prompt(
                    "fw.code.runtime_wrong.md", runtime=runtime_arg
                )
        except path_containment.PathNotAllowedError as exc:
            response = self.agent.read_prompt("fw.code.info.md", info=str(exc))

        if not response:
            response = self.agent.read_prompt(
                "fw.code.info.md", info=self.agent.read_prompt("fw.code.no_output.md")
            )
        return Response(message=response, break_loop=False)

    def get_log_object(self):
        import uuid
        return self.agent.context.log.log(
            type="code_exe",
            heading=self.get_heading(),
            content="",
            kvps=self.args,
            id=str(uuid.uuid4()),
        )

    def get_heading(self, text: str = ""):
        if not text:
            text = f"{self.name} - {self.args['runtime'] if 'runtime' in self.args else 'unknown'}"
        session = self.args.get("session", None)
        session_text = f"[{session}] " if session or session == 0 else ""
        return f"icon://terminal {session_text}{truncate_text_string(text, 200)}"

    async def after_execution(self, response, **kwargs):
        self.agent.hist_add_tool_result(self.name, response.message, id=self.log.id if self.log else "", **(response.additional or {}))

    async def prepare_state(self, cfg: dict, reset=False, session: int | None = None):
        self.state: State | None = self.agent.get_data("_cet_state")
        ssh_enabled = cfg["ssh_enabled"]

        # always reset state when ssh_enabled changes
        if not self.state or self.state.ssh_enabled != ssh_enabled:
            shells: dict[int, ShellWrap] = {}
        else:
            shells = self.state.shells.copy()

        # Only reset the specified session if provided
        if reset and session is not None and session in shells:
            await shells[session].session.close()
            del shells[session]
        elif reset and not session:
            # Close all sessions if full reset requested
            for s in list(shells.keys()):
                await shells[s].session.close()
            shells = {}

        # initialize local or remote interactive shell interface for session if needed
        if session is not None and session not in shells:
            cwd = await self.resolve_session_cwd(cfg)
            if ssh_enabled:
                ssh_pass = await _resolve_ssh_pass(cfg["ssh_pass"])
                shell = SSHInteractiveSession(
                    self.agent.context.log,
                    cfg["ssh_addr"],
                    cfg["ssh_port"],
                    cfg["ssh_user"],
                    ssh_pass,
                    cwd=cwd,
                )
            else:
                shell = LocalInteractiveSession(cwd=cwd)

            shells[session] = ShellWrap(id=session, session=shell, running=False)
            await shell.connect()

        self.state = State(shells=shells, ssh_enabled=ssh_enabled)
        self.agent.set_data("_cet_state", self.state)
        return self.state

    def _local_paths(self, cfg: dict, text: str, code: bool = False) -> str:
        """Commands run on this PC: "/a0/..." -> this install's folder."""
        return text if cfg.get("ssh_enabled") else files.rewrite_a0_paths(text, code=code)

    async def execute_python_code(self, cfg: dict, session: int, code: str, reset: bool = False):
        code = self._local_paths(cfg, code, code=True)
        if runtime.is_windows() and not cfg["ssh_enabled"]:
            command = _windows_snippet_command("python", code)
        else:
            command = f"ipython -c {shlex.quote(code)}"
        prefix = "python> " + self.format_command_for_output(code) + "\n\n"
        return await self.terminal_session(cfg, session, command, reset, prefix)

    async def execute_nodejs_code(self, cfg: dict, session: int, code: str, reset: bool = False):
        code = self._local_paths(cfg, code, code=True)
        if runtime.is_windows() and not cfg["ssh_enabled"]:
            command = _windows_snippet_command("nodejs", code)
        else:
            command = f"node /exe/node_eval.js {shlex.quote(code)}"
        prefix = "node> " + self.format_command_for_output(code) + "\n\n"
        return await self.terminal_session(cfg, session, command, reset, prefix)

    async def execute_terminal_command(
        self, cfg: dict, session: int, command: str, reset: bool = False
    ):
        command = self._local_paths(cfg, command)
        prefix = (
            ("bash>" if not runtime.is_windows() or cfg["ssh_enabled"] else "PS>")
            + self.format_command_for_output(command)
            + "\n\n"
        )
        command = _group_multiline_command(
            command, powershell=runtime.is_windows() and not cfg["ssh_enabled"]
        )
        return await self.terminal_session(cfg, session, command, reset, prefix)

    async def send_terminal_input(self, cfg: dict, session: int, text: str):
        """Type text at a prompt an already-running command is waiting on.

        The tool prompt has always told the agent to "use `input` for
        interactive terminal prompts", but the runtime was never
        implemented - it fell through to runtime_wrong. So the only way to
        answer a prompt was runtime=terminal, which appends the Windows
        completion marker and turns "Y" into
        "Y; Write-Output '__A0_COMMAND_DONE__'". PowerShell re-asks, nothing
        matches, and the session hangs until it times out. Every `curl` here
        hit this: PowerShell 5.1 aliases curl to Invoke-WebRequest, which
        asks "[Y] Yes [N] No" unless -UseBasicParsing is passed.

        Sent raw, and without the running-session guard - the session is
        supposed to be busy; that is what makes this a prompt to answer.
        """
        self.allow_running = True
        prefix = "input>" + self.format_command_for_output(text) + "\n\n"
        return await self.terminal_session(
            cfg, session=session, command=text, reset=False, prefix=prefix, raw=True
        )

    async def terminal_session(
        self, cfg: dict, session: int, command: str, reset: bool = False, prefix: str = "", timeouts: dict | None = None, raw: bool = False
    ):
        self.state = await self.prepare_state(cfg, reset=reset, session=session)

        await self.agent.handle_intervention()  # wait for intervention and handle it, if paused

        # Check if session is running and handle it
        if not self.allow_running:
            if response := await self.handle_running_session(cfg, session):
                return response

        # A strict-mode command can terminate the persistent shell itself.
        # Recreate such a session lazily before accepting the next command.
        if self.state.shells[session].session.is_terminated():
            await self.prepare_state(cfg, reset=True, session=session)

        # try again on lost connection
        for i in range(2):
            try:
                self.state.shells[session].running = True
                await self.state.shells[session].session.send_command(command, raw=raw)

                locl = (
                    " (local)"
                    if isinstance(self.state.shells[session].session, LocalInteractiveSession)
                    else (
                        " (remote)"
                        if isinstance(self.state.shells[session].session, SSHInteractiveSession)
                        else " (unknown)"
                    )
                )

                PrintStyle(
                    background_color="white", font_color="#1B4F72", bold=True
                ).print(f"{self.agent.agent_name} code execution output{locl}")
                return await self.get_terminal_output(
                    cfg,
                    session=session,
                    prefix=prefix,
                    timeouts=(timeouts or cfg["code_exec_timeouts"]),
                )

            except Exception as e:
                if _is_closed_pty_error(e) and i == 0:
                    PrintStyle.warning(f"Terminal session {session} was closed; resetting and retrying once.")
                    await self.prepare_state(cfg, reset=True, session=session)
                    continue
                PrintStyle.error(str(e))
                raise

    def format_command_for_output(self, command: str):
        short_cmd = command[:250]
        short_cmd = " ".join(short_cmd.split())
        short_cmd = secrets.get_secrets_manager(self.agent.context).mask_values(short_cmd)
        short_cmd = truncate_text_string(short_cmd, 100)
        return f"{short_cmd}"

    async def get_terminal_output(
        self,
        cfg: dict,
        session=0,
        reset_full_output=True,
        first_output_timeout=30,
        between_output_timeout=15,
        dialog_timeout=5,
        max_exec_timeout=240,
        sleep_time=0.5,
        prefix="",
        timeouts: dict | None = None,
    ):
        self.state = await self.prepare_state(cfg, session=session)

        # Override timeouts if a dict is provided
        if timeouts:
            first_output_timeout = timeouts.get("first_output_timeout", first_output_timeout)
            between_output_timeout = timeouts.get("between_output_timeout", between_output_timeout)
            dialog_timeout = timeouts.get("dialog_timeout", dialog_timeout)
            max_exec_timeout = timeouts.get("max_exec_timeout", max_exec_timeout)

        prompt_patterns = cfg["prompt_patterns"]
        dialog_patterns = cfg["dialog_patterns"]

        start_time = time.time()
        last_output_time = start_time
        full_output = ""
        truncated_output = ""
        got_output = False

        # if prefix, log right away
        if prefix:
            self.log.update(content=prefix)

        while True:
            await asyncio.sleep(sleep_time)
            try:
                full_output, partial_output = await self.state.shells[session].session.read_output(
                    timeout=1, reset_full_output=reset_full_output
                )
            except Exception as e:
                if _is_closed_pty_error(e):
                    await self.prepare_state(cfg, reset=True, session=session)
                    self.mark_session_idle(session)
                    sysinfo = "Terminal session was closed and has been reset. Please run the command again."
                    response = self.agent.read_prompt("fw.code.info.md", info=sysinfo)
                    self.log.update(content=prefix + response)
                    return response
                raise
            reset_full_output = False  # only reset once

            await self.agent.handle_intervention()

            now = time.time()
            if partial_output:
                PrintStyle(font_color="#85C1E9").stream(partial_output)
                truncated_output = self.fix_full_output(full_output)
                await self.set_progress(truncated_output)
                heading = self.get_heading_from_output(truncated_output, 0)
                self.log.update(content=prefix + truncated_output, heading=heading)
                last_output_time = now
                got_output = True

            # ``set -e``, ``exit``, or a lost SSH channel can end the managed
            # shell without ever producing another prompt. Treat that process
            # or channel termination as a definitive command end.
            shell = self.state.shells[session].session
            if shell.is_terminated():
                exit_code = shell.get_exit_code()
                status = f" with exit code {exit_code}" if exit_code is not None else ""
                sysinfo = self.agent.read_prompt(
                    "fw.code.shell_exit.md", status=status
                )
                response = self.agent.read_prompt("fw.code.info.md", info=sysinfo)
                if truncated_output:
                    response = truncated_output + "\n\n" + response
                PrintStyle.warning(sysinfo)
                heading = self.get_heading_from_output(truncated_output, 0, True)
                self.log.update(content=prefix + response, heading=heading)
                self.mark_session_idle(session)
                return response

            if partial_output:
                # Check for shell prompt at the end of output
                last_lines = (
                    truncated_output.splitlines()[-3:] if truncated_output else []
                )
                last_lines.reverse()
                for idx, line in enumerate(last_lines):
                    line = line.strip()
                    line = line if len(line) <= 500 else line[:250] + line[-250:] # only check start and end on long lines
                    for pat in prompt_patterns:
                        if pat.search(line):
                            PrintStyle.info(
                                "Detected shell prompt, returning output early."
                            )
                            last_lines.reverse()
                            heading = self.get_heading_from_output(
                                "\n".join(last_lines), idx + 1, True
                            )
                            self.log.update(heading=heading)
                            self.mark_session_idle(session)
                            return truncated_output

            # Check for max execution time
            if now - start_time > max_exec_timeout:
                sysinfo = self.agent.read_prompt(
                    "fw.code.max_time.md", timeout=max_exec_timeout
                )
                response = self.agent.read_prompt("fw.code.info.md", info=sysinfo)
                if truncated_output:
                    response = truncated_output + "\n\n" + response
                PrintStyle.warning(sysinfo)
                heading = self.get_heading_from_output(truncated_output, 0)
                self.log.update(content=prefix + response, heading=heading)
                return response

            # Waiting for first output
            if not got_output:
                if now - start_time > first_output_timeout:
                    sysinfo = self.agent.read_prompt(
                        "fw.code.no_out_time.md", timeout=first_output_timeout
                    )
                    response = self.agent.read_prompt("fw.code.info.md", info=sysinfo)
                    PrintStyle.warning(sysinfo)
                    self.log.update(content=prefix + response)
                    return response
            else:
                # Waiting for more output after first output
                if now - last_output_time > between_output_timeout:
                    sysinfo = self.agent.read_prompt(
                        "fw.code.pause_time.md", timeout=between_output_timeout
                    )
                    response = self.agent.read_prompt("fw.code.info.md", info=sysinfo)
                    if truncated_output:
                        response = truncated_output + "\n\n" + response
                    PrintStyle.warning(sysinfo)
                    heading = self.get_heading_from_output(truncated_output, 0)
                    self.log.update(content=prefix + response, heading=heading)
                    return response

                # potential dialog detection
                if now - last_output_time > dialog_timeout:
                    last_lines = (
                        truncated_output.splitlines()[-2:] if truncated_output else []
                    )
                    for line in last_lines:
                        for pat in dialog_patterns:
                            if pat.search(line.strip()):
                                PrintStyle.info(
                                    "Detected dialog prompt, returning output early."
                                )

                                sysinfo = self.agent.read_prompt(
                                    "fw.code.pause_dialog.md", timeout=dialog_timeout
                                )
                                response = self.agent.read_prompt(
                                    "fw.code.info.md", info=sysinfo
                                )
                                if truncated_output:
                                    response = truncated_output + "\n\n" + response
                                PrintStyle.warning(sysinfo)
                                heading = self.get_heading_from_output(
                                    truncated_output, 0
                                )
                                self.log.update(
                                    content=prefix + response, heading=heading
                                )
                                return response

    async def handle_running_session(
        self,
        cfg: dict,
        session=0,
        reset_full_output=True,
        prefix=""
    ):
        if not self.state or session not in self.state.shells:
            return None
        if not self.state.shells[session].running:
            return None

        prompt_patterns = cfg["prompt_patterns"]
        dialog_patterns = cfg["dialog_patterns"]

        try:
            full_output, _ = await self.state.shells[session].session.read_output(
                timeout=1, reset_full_output=reset_full_output
            )
        except Exception as e:
            if _is_closed_pty_error(e):
                await self.prepare_state(cfg, reset=True, session=session)
                self.mark_session_idle(session)
                return None
            raise
        truncated_output = self.fix_full_output(full_output)
        await self.set_progress(truncated_output)
        heading = self.get_heading_from_output(truncated_output, 0)

        if self.state.shells[session].session.is_terminated():
            self.mark_session_idle(session)
            return None

        last_lines = (
            truncated_output.splitlines()[-3:] if truncated_output else []
        )
        last_lines.reverse()
        for line in last_lines:
            for pat in prompt_patterns:
                if pat.search(line.strip()):
                    PrintStyle.info(
                        "Detected shell prompt, returning output early."
                    )
                    self.mark_session_idle(session)
                    return None

        has_dialog = False
        for line in last_lines:
            for pat in dialog_patterns:
                if pat.search(line.strip()):
                    has_dialog = True
                    break
            if has_dialog:
                break

        if has_dialog:
            sys_info = self.agent.read_prompt("fw.code.pause_dialog.md", timeout=1)
        else:
            sys_info = self.agent.read_prompt("fw.code.running.md", session=session)

        response = self.agent.read_prompt("fw.code.info.md", info=sys_info)
        if truncated_output:
            response = truncated_output + "\n\n" + response
        PrintStyle(font_color="#FFA500", bold=True).print(response)
        self.log.update(content=prefix + response, heading=heading)
        return response

    def mark_session_idle(self, session: int = 0):
        if self.state and session in self.state.shells:
            self.state.shells[session].running = False

    async def reset_terminal(self, cfg: dict, session=0, reason: str | None = None):
        if reason:
            PrintStyle(font_color="#FFA500", bold=True).print(
                f"Resetting terminal session {session}... Reason: {reason}"
            )
        else:
            PrintStyle(font_color="#FFA500", bold=True).print(
                f"Resetting terminal session {session}..."
            )

        await self.prepare_state(cfg, reset=True, session=session)
        response = self.agent.read_prompt(
            "fw.code.info.md", info=self.agent.read_prompt("fw.code.reset.md")
        )
        self.log.update(content=response)
        return response

    def get_heading_from_output(self, output: str, skip_lines=0, done=False):
        done_icon = " icon://done_all" if done else ""

        if not output:
            return self.get_heading() + done_icon

        lines = output.splitlines()
        for i in range(len(lines) - skip_lines - 1, -1, -1):
            line = lines[i].strip()
            if not line:
                continue
            return self.get_heading(line) + done_icon

        return self.get_heading() + done_icon

    def fix_full_output(self, output: str):
        output = re.sub(r"(?<!\\)\\x[0-9A-Fa-f]{2}", "", output)
        output = truncate_text_agent(agent=self.agent, output=output, threshold=1000000)
        return output

    async def ensure_cwd(self) -> str | None:
        project_name = projects.get_context_project_name(self.agent.context)
        if project_name:
            path = projects.get_project_folder(project_name)
        else:
            set = settings.get_settings()
            path = set.get("workdir_path")

        if not path:
            return None

        # the real folder on a native install: a process's working folder
        # "/a0/usr/workdir" would be <current drive>:/a0/usr/workdir
        normalized = files.native_path(files.normalize_a0_path(path))
        await runtime.call_development_function(make_dir, normalized)
        return normalized

    async def resolve_session_cwd(self, cfg: dict) -> str | None:
        """Resolve the cwd for a new session.

        Without an explicit `cwd` tool arg, behavior is unchanged (active
        project folder, else the default working directory). With one,
        where it's allowed to resolve depends on the configured
        access_tier: "workdir_only" restricts to the default working
        directory (ignoring allowed_external_roots even if populated -
        the tier gates it, not just adds to it), "allowlist" is today's
        behavior (working directory + allowed_external_roots), and
        "unrestricted" allows any path on the machine. Anything outside
        what the active tier allows is refused with a PathNotAllowedError.
        """
        requested = str(getattr(self, "_requested_cwd", "") or "").strip()
        if not requested:
            return await self.ensure_cwd()

        workdir = str(settings.get_settings().get("workdir_path") or "")
        tier = cfg["access_tier"]
        extra_roots = cfg["allowed_external_roots"] if tier == "allowlist" else []
        roots = [r for r in ([workdir] + extra_roots) if r]
        resolved = path_containment.resolve_with_tier(
            requested, tier, roots, default_root=workdir or None
        )
        await runtime.call_development_function(make_dir, resolved)
        return resolved


# ------------------------------------------------------------------
# Internal
# ------------------------------------------------------------------

def _resolve_ssh_enabled(raw_value) -> bool:
    val = str(raw_value).strip().lower()
    if val == "auto":
        return not runtime.is_dockerized()
    return val in ("true", "1", "yes", "on")


def _resolve_ssh_addr(cfg_addr: str) -> str:
    if cfg_addr:
        return cfg_addr
    set = settings.get_settings()
    host = set.get("rfc_url", "localhost")
    if "//" in host:
        host = host.split("//")[1]
    if ":" in host:
        host = host.split(":")[0]
    if host.endswith("/"):
        host = host.rstrip("/")
    return host or "localhost"


async def _resolve_ssh_pass(cfg_pass: str) -> str:
    if cfg_pass:
        return cfg_pass
    return await rfc_exchange.get_root_password()


def _parse_patterns(raw, flags=0) -> list[re.Pattern]:
    lines = [str(p) for p in raw] if isinstance(raw, list) else str(raw).splitlines()
    return [re.compile(p.strip(), flags) for p in lines if p.strip()]


def _parse_roots(raw) -> list[str]:
    lines = [str(p) for p in raw] if isinstance(raw, list) else str(raw).splitlines()
    return [p.strip() for p in lines if p.strip()]


_ACCESS_TIERS = ("workdir_only", "allowlist", "unrestricted")


def _resolve_access_tier(raw) -> str:
    # An unrecognized/unset value falls back to the strictest tier, not the
    # most permissive - a typo or a stale/blank setting must never silently
    # widen filesystem access.
    value = str(raw or "").strip().lower()
    return value if value in _ACCESS_TIERS else "workdir_only"


_TIMEOUT_KEYS = ("first_output_timeout", "between_output_timeout", "max_exec_timeout", "dialog_timeout")


def _parse_timeouts(cfg: dict, prefix: str, defaults: tuple[int, ...]) -> dict:
    return {
        key: int(cfg.get(f"{prefix}_{key}", default))
        for key, default in zip(_TIMEOUT_KEYS, defaults)
    }


def _get_config(agent) -> dict:
    cfg = plugins.get_plugin_config("_code_execution", agent=agent) or {}

    return {
        "ssh_enabled": _resolve_ssh_enabled(cfg.get("ssh_enabled", "auto")),
        "ssh_addr": _resolve_ssh_addr(str(cfg.get("ssh_addr", ""))),
        "ssh_port": int(cfg.get("ssh_port", 55022)),
        "ssh_user": str(cfg.get("ssh_user", "root")),
        "ssh_pass": str(cfg.get("ssh_pass", "")),
        "code_exec_timeouts": _parse_timeouts(cfg, "code_exec", (30, 15, 240, 5)),
        "output_timeouts": _parse_timeouts(cfg, "output", (120, 60, 600, 5)),
        "prompt_patterns": _parse_patterns(cfg.get("prompt_patterns", "")),
        "dialog_patterns": _parse_patterns(cfg.get("dialog_patterns", ""), re.IGNORECASE),
        "allowed_external_roots": _parse_roots(cfg.get("allowed_external_roots", "")),
        "access_tier": _resolve_access_tier(cfg.get("access_tier", "workdir_only")),
    }


def make_dir(path: str):
    import os
    os.makedirs(path, exist_ok=True)
