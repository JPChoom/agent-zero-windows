"""The account proxy needs a credential: being on this PC is not enough."""

from pathlib import Path

import pytest
from flask import Flask

from plugins._oauth.helpers import routes
from plugins._oauth.helpers.providers import DUMMY_API_KEY


@pytest.fixture
def authorized(monkeypatch):
    monkeypatch.setattr(routes, "codex_config", lambda: {"proxy_token": "external-secret", "require_proxy_token": False})
    app = Flask(__name__)

    def check(headers=None, remote_addr="127.0.0.1", query=""):
        with app.test_request_context(f"/oauth/codex/v1/models{query}", headers=headers or {}, environ_base={"REMOTE_ADDR": remote_addr}):
            return routes._proxy_authorized()

    return check


def test_a_local_program_without_a_credential_is_refused(authorized):
    assert authorized() is False
    assert authorized(headers={"Authorization": "Bearer "}) is False


def test_a_tunnel_client_is_refused_even_from_loopback(authorized):
    assert authorized(headers={"X-Forwarded-For": "203.0.113.9"}) is False


def test_the_process_credential_is_accepted(authorized):
    assert authorized(headers={"Authorization": f"Bearer {DUMMY_API_KEY}"}) is True


def test_the_configured_external_token_is_accepted(authorized):
    assert authorized(headers={"Authorization": "Bearer external-secret"}) is True
    assert authorized(headers={"X-API-Key": "external-secret"}) is True


def test_a_wrong_token_and_the_old_literal_key_are_refused(authorized):
    assert authorized(headers={"Authorization": "Bearer wrong"}) is False
    assert authorized(headers={"Authorization": "Bearer oauth"}) is False


def test_the_credential_is_random_per_process():
    assert DUMMY_API_KEY != "oauth" and len(DUMMY_API_KEY) >= 32


def _run_extension(api_base, **extra):
    """Run the model-call extension the way the framework hands it its data."""
    from importlib import import_module

    module = import_module(
        "plugins._oauth.extensions.python._functions.models._merge_provider_defaults.end._20_oauth_proxy_key"
    )
    kwargs = {"api_base": api_base, "api_key": "stale-or-empty", **extra}
    data = {"args": ("chat", "codex_oauth"), "kwargs": {}, "result": ("codex_oauth", kwargs)}
    module.OAuthProxyKey(agent=None).execute(data=data)
    return kwargs


def test_a0w_signs_its_own_calls_to_the_local_proxy():
    from helpers import runtime
    from plugins._oauth.helpers.providers import get_provider

    proxy_path = get_provider("codex_oauth").metadata().proxy_base_path
    api_base = f"http://127.0.0.1:{runtime.get_web_ui_port()}{proxy_path}/v1"
    kwargs = _run_extension(api_base, extra_headers={"Authorization": "Bearer old", "X-Keep": "1"})
    assert kwargs["api_key"] == DUMMY_API_KEY
    assert kwargs["extra_headers"] == {"X-Keep": "1"}


def test_a_call_to_some_other_address_never_gets_the_credential():
    assert _run_extension("https://example.com/v1")["api_key"] != DUMMY_API_KEY


def test_the_model_call_hook_is_wired():
    """The extension above only runs if models.py exposes the hook."""
    source = (Path(__file__).resolve().parents[1] / "models.py").read_text(encoding="utf-8")
    assert "@extensible\ndef _merge_provider_defaults(" in source.replace("\r\n", "\n")
