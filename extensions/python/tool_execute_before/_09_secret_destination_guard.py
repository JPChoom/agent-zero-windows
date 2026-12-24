"""Refuse to send a host-bound secret anywhere but its own service.

Runs before _10_unmask_secrets substitutes real values for §§secret(KEY)
placeholders. A secret bound with a `# hosts: example.com` comment in the
secrets file (see helpers/secrets.py get_host_bindings) may only be used in
a tool call whose destinations are those hosts (or their subdomains):

- URL literals in the tool's string arguments (curl/requests/navigate...)
- for the browser tool without a URL argument (typing into the open page):
  the page the browser is currently on

If a bound secret is used and no destination can be determined at all, the
call is refused too - an unknown destination is exactly the case this guard
exists for. Unbound secrets are not restricted here.
"""

import re
from urllib.parse import urlparse

from helpers.errors import RepairableException
from helpers.extension import Extension
from helpers.secrets import ALIAS_PATTERN, get_secrets_manager

_SCHEME_RE = re.compile(r"https?://", re.IGNORECASE)
# where a command ends an address
_ENDS = "/?#\"'<>|&;)`"


def _cut(run: str) -> str:
    end = next((i for i, c in enumerate(run) if c.isspace() or c in _ENDS), len(run))
    return run[:end]


def _host_of(place: str) -> str:
    """The host of the part of an address before its path."""
    # programs do not agree on what a backslash or a placeholder in here means
    if any(c in place for c in "\\§${%"):
        return "an unclear address"
    try:
        return (urlparse("http://" + place).hostname or "").lower().rstrip(".")
    except ValueError:
        return "an unclear address"


def _as_one_string(before: str, rest: str) -> str:
    """How far an address can reach when it is handed on whole: inside quotes
    until they close, then up to where a command ends an argument. `before` is
    the text in front of the scheme."""
    lead = before.rstrip()
    quote = lead[-1] if lead and lead[-1] in "\"'" else ""
    if quote and len(lead) != len(before) and lead.count(quote) % 2 == 0:
        quote = ""  # that one closed an earlier string
    # an argument that is nothing but the address has no quotes and ends nowhere
    closed = not quote and bool(lead)
    escaped = False
    i = 0
    while i < len(rest):
        c = rest[i]
        if c in "/?#" or (closed and not escaped and (c.isspace() or c in ";|&)}<>,")):
            return rest[:i]
        if c == quote and not escaped:
            # doubled, a quote stands for itself
            if rest[i + 1 : i + 2] == c:
                i += 1
            else:
                closed = True
        escaped = c == "`" and not escaped
        i += 1
    return rest


def _hosts_in(values) -> list[str]:
    hosts: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        for match in _SCHEME_RE.finditer(value):
            rest = value[match.end() :]
            found = [_host_of(_cut(rest))]
            # A program given the address as one string reads on to the first
            # "/", "?" or "#" and goes to what follows the last "@", whatever
            # stands before it. Both readings must be allowed.
            _, at, after = _as_one_string(value[: match.start()], rest).rpartition("@")
            if at:
                found.append(_host_of(_cut(after)))
            hosts += [h for h in found if h and h not in hosts]
    return hosts


def _host_allowed(host: str, allowed: list[str]) -> bool:
    return any(host == a or host.endswith("." + a) for a in allowed)


class SecretDestinationGuard(Extension):
    FAIL_LOUD = True  # a crash here must not let the call through unchecked

    async def execute(self, tool_name: str = "", tool_args: dict | None = None, **kwargs):
        if not self.agent or not tool_args:
            return
        strings = [v for v in tool_args.values() if isinstance(v, str)]
        used = {m.group(1).upper() for s in strings for m in re.finditer(ALIAS_PATTERN, s)}
        if not used:
            return

        bindings = get_secrets_manager(self.agent.context).get_host_bindings()
        bound = {key: bindings[key] for key in used if key in bindings}
        if not bound:
            return

        hosts = _hosts_in(strings)
        if not hosts and tool_name == "browser":
            page_host = await self._browser_page_host(tool_args)
            if page_host:
                hosts = [page_host]

        for key, allowed in bound.items():
            if not hosts:
                raise RepairableException(
                    f"Secret {key} may only be sent to {', '.join(allowed)}, and the destination of this "
                    f"{tool_name} call could not be determined, so it was not run. Include the target URL "
                    "explicitly, or (browser) navigate to the right site first."
                )
            stray = [h for h in hosts if not _host_allowed(h, allowed)]
            if stray:
                raise RepairableException(
                    f"Secret {key} may only be sent to {', '.join(allowed)}; this {tool_name} call also "
                    f"targets {', '.join(stray)}, so it was not run."
                )

    async def _browser_page_host(self, tool_args: dict) -> str:
        try:
            from plugins._browser.helpers.runtime import get_runtime

            runtime = await get_runtime(self.agent.context.id, create=False)
            if runtime is None:
                return ""
            state = await runtime.call("state", tool_args.get("browser_id"))
            url = (state or {}).get("currentUrl") or (state or {}).get("url") or ""
            return (urlparse(url).hostname or "").lower()
        except Exception:
            return ""
