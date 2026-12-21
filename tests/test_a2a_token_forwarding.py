"""The A2A client must not attach the process-wide token to a destination the model picked."""

import pytest

from helpers import fasta2a_client

pytestmark = pytest.mark.skipif(
    not fasta2a_client.FASTA2A_CLIENT_AVAILABLE, reason="the FastA2A client is not installed"
)


def test_the_environment_token_is_not_sent(monkeypatch):
    monkeypatch.setenv("A2A_TOKEN", "process-wide-secret")
    connection = fasta2a_client.AgentConnection("https://somewhere.example.com")
    assert "authorization" not in connection._http_client.headers
    assert "x-api-key" not in connection._http_client.headers


def test_an_explicit_token_still_works(monkeypatch):
    monkeypatch.setenv("A2A_TOKEN", "process-wide-secret")
    connection = fasta2a_client.AgentConnection("https://peer.example.com", token="for-this-peer")
    assert connection._http_client.headers["authorization"] == "Bearer for-this-peer"
