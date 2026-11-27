# Sandbox Plugin DOX

## Purpose

- Own the `sandbox` tool: drive a **Windows Sandbox** - a built-in, disposable Windows VM that resets completely when it closes - as an interactive execution target. A lighter, throwaway complement to `plugins/_vm` (VirtualBox), for "run this in a VM that I throw away after".

## Ownership

- `helpers/sandbox.py` owns the host driver: generating the `.wsb` config (one writable mapped control folder, networking off by default, a `LogonCommand` that starts the in-guest helper), launching `WindowsSandbox.exe`, the file-drop RPC, the single current `Session`, and teardown (`taskkill` the sandbox processes - no clean shutdown API exists). The in-guest helper is `HELPER_PS1`, a PowerShell 5.1 loop (that is what a fresh sandbox has) that heartbeats `alive` and answers `cmd-<seq>` files with `res-<seq>`.
- `tools/sandbox.py` owns the tool actions; `prompts/sandbox.tool.md` its description.
- `extensions/python/_functions/_11_tools_prompt/build_prompt/end/_73_include_sandbox_tool.py` adds that description only when Windows Sandbox is installed and capabilities do not refuse the tool.

## Local Contracts

- Actions: `status` (a read - `_permissions`), `start` (`networking` default off), `run` (`command`, `shell` powershell|cmd, `timeout`), `stop`. Capability ids are `sandbox:<action>`.
- **One sandbox at a time** (a Windows limit); `start` refuses when one is already open.
- Control is a **file-drop RPC over one writable mapped folder** (`tmp/sandbox/<id>/` on the host, `C:\a0ctl` in the guest). The host writes `cmd-<seq>.json` then `cmd-<seq>.ready` (signal only after the JSON is complete); the helper answers `res-<seq>.json` + `res-<seq>.done`.
- **A driven sandbox is NOT "isolated"**: the writable control folder is a guest->host write path, so `plugins/_vm.vbox.vm_is_isolated`'s rule does not hold and the infection check stays on. The sandbox's safety value is the **disposable blast radius** (reset on `stop`) and `networking` off, not a no-floor exemption. For a sealed, no-floor VM the agent uses `vm` with an isolated clone instead.
- `stop` discards the VM (kills the sandbox host processes) and cleans the host folder. The guest can only write inside the mapped folder on the host; its results are untrusted content like any tool output.
- Windows only, and only where `WindowsSandbox.exe` exists (the feature is enabled).

## Verification

- `pytest tests/test_sandbox.py` (a fake in-guest helper thread answers the control folder; no real sandbox).
- `pytest tests/test_default_prompt_budget.py` (the tool's prompt section has its own small cap).
- Live: `sandbox status`, then `start` -> `run` a command -> `stop`; confirm the sandbox window appears and the VM is gone after stop.

## Child DOX Index

No child DOX files.
