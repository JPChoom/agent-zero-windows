### sandbox
drive a disposable Windows Sandbox: a throwaway Windows VM that resets completely when stopped
args: `action`, then:
- `status` (is it installed / a session open?), `start` (`networking: true` for internet, default none), `stop` (discard it)
- `run` (`command`, `shell`: powershell|cmd, `timeout`)
one sandbox at a time; `start` boots a fresh Windows (~40 s), then `run` reuses it. It is NOT a sealed VM (A0W drives it through a shared folder), so the usual safety checks still apply; its value is that it is disposable and resets on `stop`. For a sealed, no-floor VM use `vm` with an isolated clone instead.
~~~json
{"tool_name": "sandbox", "tool_args": {"action": "run", "command": "Get-ComputerInfo | Select-Object OsName, CsName"}}
~~~
