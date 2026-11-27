"""Windows Sandbox host driver (plugins/_sandbox/helpers/sandbox.py) - T3.
A fake in-guest helper (a thread answering the control folder) exercises the
whole file-drop RPC without launching a real sandbox."""

from __future__ import annotations

import glob
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins._sandbox.helpers import sandbox


def _fake_helper(folder: str, stop: threading.Event, answer=True):
    """Mimics the in-guest PowerShell helper: heartbeat + answer commands."""
    while not stop.is_set():
        try:
            with open(os.path.join(folder, "alive"), "w") as fh:
                fh.write("x")
        except OSError:
            pass
        if answer:
            for ready in glob.glob(os.path.join(folder, "cmd-*.ready")):
                seq = os.path.basename(ready)[len("cmd-"):-len(".ready")]
                cmd_file = os.path.join(folder, f"cmd-{seq}.json")
                try:
                    spec = json.load(open(cmd_file, encoding="utf-8"))
                except Exception:
                    continue
                res = {"seq": seq, "exit_code": 0, "stdout": f"ran:{spec['command']} as {spec['shell']}", "stderr": ""}
                with open(os.path.join(folder, f"res-{seq}.json"), "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(res))
                with open(os.path.join(folder, f"res-{seq}.done"), "w") as fh:
                    fh.write("1")
                os.remove(cmd_file)
                os.remove(ready)
        time.sleep(0.02)


@pytest.fixture
def no_kill(monkeypatch):
    # stop() would taskkill real processes; neutralise it for tests.
    monkeypatch.setattr(sandbox, "_kill_sandbox_processes", lambda: None)
    monkeypatch.setattr(sandbox, "available", lambda: True)


def _launcher_with_helper(stop: threading.Event, answer=True):
    def launch(wsb_path):
        folder = os.path.dirname(wsb_path)
        threading.Thread(target=_fake_helper, args=(folder, stop, answer), daemon=True).start()
    return launch


def test_full_round_trip(tmp_path, no_kill):
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), launcher=_launcher_with_helper(stop))
    try:
        r = sess.run("Get-Date", shell="powershell")
        assert r["exit_code"] == 0 and "ran:Get-Date as powershell" in r["stdout"]
        r2 = sess.run("dir", shell="cmd")
        assert "as cmd" in r2["stdout"]
        # the result markers are cleaned up after reading
        assert not glob.glob(os.path.join(sess.folder, "res-*"))
    finally:
        stop.set()


def test_start_writes_helper_and_a_sealed_config(tmp_path, no_kill):
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), launcher=_launcher_with_helper(stop))
    try:
        cfg = open(os.path.join(sess.folder, "config.wsb"), encoding="utf-8").read()
        assert "<Networking>Disable</Networking>" in cfg          # no network by default
        assert "<ReadOnly>false</ReadOnly>" in cfg and sandbox.GUEST_CONTROL in cfg
        assert "helper.ps1" in cfg
        assert os.path.isfile(os.path.join(sess.folder, "helper.ps1"))
    finally:
        stop.set()


def test_networking_opt_in(tmp_path, no_kill):
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), networking=True, launcher=_launcher_with_helper(stop))
    try:
        assert "<Networking>Default</Networking>" in open(os.path.join(sess.folder, "config.wsb"), encoding="utf-8").read()
    finally:
        stop.set()


def test_run_times_out_when_the_guest_never_answers(tmp_path, no_kill):
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), launcher=_launcher_with_helper(stop, answer=False))  # heartbeat only
    try:
        with pytest.raises(sandbox.SandboxError, match="did not answer"):
            sess.run("hang", timeout=1)
    finally:
        stop.set()


def test_start_fails_without_the_feature(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "available", lambda: False)
    with pytest.raises(sandbox.SandboxError, match="not installed"):
        sandbox.start(str(tmp_path), launcher=lambda wsb: None)


def test_empty_command_is_refused(tmp_path, no_kill):
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), launcher=_launcher_with_helper(stop))
    try:
        with pytest.raises(sandbox.SandboxError, match="Nothing to run"):
            sess.run("   ")
    finally:
        stop.set()


def test_the_ready_signal_follows_a_complete_json(tmp_path, no_kill):
    # A helper that reads cmd-N.json the instant cmd-N.ready appears must never
    # see a partial file: run() writes the json first, the .ready marker second.
    stop = threading.Event()
    sess = sandbox.start(str(tmp_path), launcher=_launcher_with_helper(stop))
    try:
        r = sess.run('Write-Output "x"')
        assert r["exit_code"] == 0
    finally:
        stop.set()
