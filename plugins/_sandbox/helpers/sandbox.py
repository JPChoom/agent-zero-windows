"""Drive a Windows Sandbox - a built-in, disposable Windows VM that resets
completely when it closes - as an interactive execution target.

Windows Sandbox has no host->guest control API (nothing like VirtualBox
`guestcontrol`). The only way in is a `LogonCommand` at startup and mapped
folders; the only way out is a *writable* mapped folder. So A0W drives it with
a small in-guest PowerShell helper (started by the LogonCommand) that polls one
shared control folder for command files and writes results back - a file-drop
RPC. Because that control folder is a guest->host write path, a driven sandbox
is NOT "isolated" by `plugins/_vm.vbox.vm_is_isolated`'s rule, so the safety
check stays on; the sandbox's value is the disposable blast radius (reset on
close) and optional no-network, not a no-floor exemption.

Only one Windows Sandbox can run at a time (a Windows limit).
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

CREATE_NO_WINDOW = 0x08000000
WINDOWS_SANDBOX = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsSandbox.exe")
GUEST_CONTROL = r"C:\a0ctl"      # where the shared folder is mounted in the guest
BOOT_TIMEOUT = 90.0              # POC measured ~38 s boot+run; generous headroom
RUN_TIMEOUT = 120
MAX_OUTPUT_CHARS = 20000
POLL_SECONDS = 0.2
# Sandbox host processes to end on stop (the Hyper-V worker exits with them).
SANDBOX_PROCESSES = ["WindowsSandbox.exe", "WindowsSandboxClient.exe", "WindowsSandboxServer.exe", "WindowsSandboxRemoteSession.exe"]


class SandboxError(Exception):
    pass


# The in-guest helper. PowerShell 5.1 (that is what a fresh sandbox has).
# Writes `alive` as a heartbeat, then for each ready command runs it and writes
# res-<seq>.json + res-<seq>.done. A `stop` marker ends the loop cleanly.
HELPER_PS1 = r"""
$ErrorActionPreference = 'Continue'
$ctl = 'C:\a0ctl'
while ($true) {
  try { Set-Content -LiteralPath "$ctl\alive" (Get-Date -Format o) -Force } catch {}
  if (Test-Path "$ctl\stop") { break }
  $ready = @(Get-ChildItem -LiteralPath $ctl -Filter 'cmd-*.ready' -ErrorAction SilentlyContinue | Sort-Object Name)
  foreach ($r in $ready) {
    $seq = ($r.BaseName -replace '^cmd-','')
    $cmdFile = Join-Path $ctl ("cmd-$seq.json")
    $res = $null
    try {
      $spec = Get-Content -LiteralPath $cmdFile -Raw | ConvertFrom-Json
      if ($spec.shell -eq 'cmd') { $out = & cmd.exe /c $spec.command 2>&1 | Out-String }
      else { $out = & powershell.exe -NoProfile -NonInteractive -Command $spec.command 2>&1 | Out-String }
      $res = @{ seq = $seq; exit_code = [int]$LASTEXITCODE; stdout = $out; stderr = '' }
    } catch {
      $res = @{ seq = $seq; exit_code = 1; stdout = ''; stderr = ("$_") }
    }
    try { ($res | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $ctl "res-$seq.json") -Force } catch {}
    Set-Content -LiteralPath (Join-Path $ctl "res-$seq.done") '1' -Force
    Remove-Item -LiteralPath $cmdFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $r.FullName -Force -ErrorAction SilentlyContinue
  }
  Start-Sleep -Milliseconds 300
}
"""


def available() -> bool:
    """Windows Sandbox is installed on this PC."""
    return os.path.isfile(WINDOWS_SANDBOX)


def _wsb_config(host_folder: str, networking: bool) -> str:
    net = "Default" if networking else "Disable"
    # The control folder is writable (the helper writes results back).
    return (
        "<Configuration>\n"
        f"  <Networking>{net}</Networking>\n"
        "  <MappedFolders>\n"
        "    <MappedFolder>\n"
        f"      <HostFolder>{host_folder}</HostFolder>\n"
        f"      <SandboxFolder>{GUEST_CONTROL}</SandboxFolder>\n"
        "      <ReadOnly>false</ReadOnly>\n"
        "    </MappedFolder>\n"
        "  </MappedFolders>\n"
        "  <LogonCommand>\n"
        f"    <Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -File {GUEST_CONTROL}\\helper.ps1</Command>\n"
        "  </LogonCommand>\n"
        "</Configuration>\n"
    )


def _cap(text: str) -> str:
    text = text or ""
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + f"\n... ({len(text) - MAX_OUTPUT_CHARS} more characters)"


class Session:
    """One running sandbox and its control folder."""

    def __init__(self, folder: str, launcher=None):
        self.folder = folder
        self.seq = 0
        self._launcher = launcher  # injectable for tests (default: WindowsSandbox.exe)

    # -- lifecycle ------------------------------------------------------------

    def wait_alive(self, timeout: float = BOOT_TIMEOUT) -> bool:
        deadline = time.time() + timeout
        alive = os.path.join(self.folder, "alive")
        while time.time() < deadline:
            if os.path.isfile(alive):
                return True
            time.sleep(POLL_SECONDS)
        return False

    def run(self, command: str, shell: str = "powershell", timeout: int = RUN_TIMEOUT) -> dict:
        if not str(command or "").strip():
            raise SandboxError("Nothing to run.")
        shell = "cmd" if str(shell).lower() == "cmd" else "powershell"
        self.seq += 1
        seq = self.seq
        spec = {"seq": str(seq), "shell": shell, "command": command}
        self._write(f"cmd-{seq}.json", json.dumps(spec))
        self._write(f"cmd-{seq}.ready", "1")  # signal only after the json is complete
        done = os.path.join(self.folder, f"res-{seq}.done")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if os.path.isfile(done):
                try:
                    res = json.loads(self._read(f"res-{seq}.json"))
                except Exception as exc:
                    raise SandboxError(f"Could not read the sandbox result: {exc}")
                self._cleanup_result(seq)
                return {"exit_code": int(res.get("exit_code", 1)), "stdout": _cap(res.get("stdout", "")), "stderr": _cap(res.get("stderr", ""))}
            time.sleep(POLL_SECONDS)
        raise SandboxError(f"The sandbox did not answer within {timeout}s (it may still be running the command).")

    def stop(self) -> None:
        try:
            self._write("stop", "1")  # let the helper loop exit cleanly first
        except Exception:
            pass
        _kill_sandbox_processes()
        # The mapped-folder handle releases a moment after the sandbox dies, so
        # the first rmtree can fail with the folder still locked; retry briefly.
        for _ in range(6):
            shutil.rmtree(self.folder, ignore_errors=True)
            if not os.path.exists(self.folder):
                break
            time.sleep(1.0)

    # -- control folder io ----------------------------------------------------

    def _path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def _write(self, name: str, text: str) -> None:
        with open(self._path(name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def _read(self, name: str) -> str:
        with open(self._path(name), "r", encoding="utf-8") as fh:
            return fh.read()

    def _cleanup_result(self, seq: int) -> None:
        for name in (f"res-{seq}.json", f"res-{seq}.done"):
            try:
                os.remove(self._path(name))
            except OSError:
                pass


def _kill_sandbox_processes() -> None:
    for name in SANDBOX_PROCESSES:
        subprocess.run(["taskkill", "/F", "/IM", name], capture_output=True, creationflags=CREATE_NO_WINDOW)


def running() -> bool:
    """A Windows Sandbox host process is alive."""
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq WindowsSandboxClient.exe"],
                             capture_output=True, text=True, creationflags=CREATE_NO_WINDOW).stdout
        return "WindowsSandboxClient.exe" in out
    except Exception:
        return False


def start(folder_root: str, networking: bool = False, launcher=None) -> Session:
    """Create the control folder, launch a sandbox running the helper, and
    wait for its heartbeat. `launcher(wsb_path)` is injectable for tests."""
    if not available():
        raise SandboxError("Windows Sandbox is not installed on this PC (WindowsSandbox.exe not found).")
    if launcher is None and running():
        raise SandboxError("A Windows Sandbox is already running (only one at a time). Stop it first.")
    os.makedirs(folder_root, exist_ok=True)
    folder = tempfile.mkdtemp(prefix="a0sbx-", dir=folder_root)
    with open(os.path.join(folder, "helper.ps1"), "w", encoding="utf-8") as fh:
        fh.write(HELPER_PS1)
    wsb = os.path.join(folder, "config.wsb")
    with open(wsb, "w", encoding="utf-8") as fh:
        fh.write(_wsb_config(folder, networking))
    session = Session(folder, launcher=launcher)
    (launcher or _launch_sandbox)(wsb)
    if not session.wait_alive():
        _kill_sandbox_processes()
        shutil.rmtree(folder, ignore_errors=True)
        raise SandboxError(f"The sandbox did not start within {int(BOOT_TIMEOUT)}s.")
    return session


def _launch_sandbox(wsb_path: str) -> None:
    subprocess.Popen([WINDOWS_SANDBOX, wsb_path])


# ------------------------------------------------------------------ the one current session

_CURRENT: Session | None = None


def get_current() -> Session | None:
    return _CURRENT


def open_session(folder_root: str, networking: bool = False, launcher=None) -> Session:
    """Start a sandbox and make it the current session (one at a time)."""
    global _CURRENT
    if _CURRENT is not None:
        raise SandboxError("A sandbox is already open. Use it, or stop it first.")
    _CURRENT = start(folder_root, networking=networking, launcher=launcher)
    return _CURRENT


def close_session() -> bool:
    """Stop the current session (and discard the VM). True if one was open."""
    global _CURRENT
    session, _CURRENT = _CURRENT, None
    if session is None:
        _kill_sandbox_processes()  # tidy any stray sandbox the tool did not open
        return False
    session.stop()
    return True


def status() -> dict:
    session = _CURRENT
    return {
        "available": available(),
        "running": running(),
        "session_open": session is not None,
        "networking": None,
    }
