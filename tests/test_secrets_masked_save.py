"""Saving the Secrets screen without changes must keep every value."""

import pytest

from helpers.secrets import SecretsManager


@pytest.mark.parametrize(
    "content",
    [
        "MyKey=abc123\nOTHER=xyz\n",  # stored with mixed-case name
        "lower=one\nUPPER=two\nMiXed=three\n",
        'PW=pässwörd-日本語!#$%\nNOTE="line one\\nline two"\n',
        'CERT="-----BEGIN-----\nAAAA\nBBBB\n-----END-----"\nTOKEN=t1\n',
    ],
)
def test_an_unchanged_save_keeps_every_value(tmp_path, content):
    path = tmp_path / "secrets.env"
    path.write_text(content, encoding="utf-8", newline="")
    manager = SecretsManager(str(path))
    before = manager.load_secrets()

    manager.save_secrets_with_merge(manager.get_masked_secrets())

    reloaded = SecretsManager(str(path))
    reloaded.clear_cache()
    assert reloaded.load_secrets() == before
