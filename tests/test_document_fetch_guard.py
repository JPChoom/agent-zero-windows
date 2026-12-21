"""Document downloads must not reach private addresses, also by redirect."""

import asyncio

import pytest

from helpers import network
from plugins._document_query.helpers import fetch


class _Response:
    def __init__(self, status=200, headers=None, body=b"hello"):
        self.status_code, self.headers, self.encoding, self._body = status, headers or {}, "utf-8", body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size):
        yield self._body


def _network(monkeypatch, pages, addresses):
    """Fake DNS and HTTP: `addresses` maps a host to its IP, `pages` a URL to its response."""
    requested = []
    monkeypatch.setattr(
        network, "resolve_host_ips", lambda host: (network.ipaddress.ip_address(addresses[host]),)
    )

    def get(self, url, **kwargs):
        requested.append(url)
        return pages[url]

    monkeypatch.setattr(network.requests.Session, "get", get)
    return requested


def _fetch(uri):
    return asyncio.run(fetch.fetch_public_resource(uri, {"fetch_retries": 3, "fetch_retry_backoff": 0}))


def test_a_public_document_is_fetched(monkeypatch):
    requested = _network(
        monkeypatch,
        {"https://docs.example.com/a.txt": _Response(headers={"Content-Type": "text/plain"})},
        {"docs.example.com": "93.184.216.34"},
    )
    document = _fetch("https://docs.example.com/a.txt")
    assert document.content == b"hello" and document.mimetype == "text/plain"
    assert requested == ["https://docs.example.com/a.txt"]


@pytest.mark.parametrize("host,ip", [("router.example.com", "10.0.0.1"), ("metadata.example.com", "169.254.169.254"), ("lo.example.com", "127.0.0.1")])
def test_a_name_that_points_at_a_private_address_is_refused(monkeypatch, host, ip):
    requested = _network(monkeypatch, {}, {host: ip})
    with pytest.raises(ValueError, match="refused"):
        _fetch(f"https://{host}/a.txt")
    assert requested == []  # nothing was sent, and a refusal is not retried


def test_a_redirect_to_a_private_address_is_refused(monkeypatch):
    requested = _network(
        monkeypatch,
        {"https://docs.example.com/a.txt": _Response(302, {"Location": "http://internal.example.com/secret.txt"})},
        {"docs.example.com": "93.184.216.34", "internal.example.com": "10.0.0.5"},
    )
    with pytest.raises(ValueError, match="refused"):
        _fetch("https://docs.example.com/a.txt")
    assert requested == ["https://docs.example.com/a.txt"]  # the private hop was never requested


def test_localhost_is_refused_by_name():
    with pytest.raises(ValueError, match="refused"):
        _fetch("http://localhost:5000/api/status.txt")
