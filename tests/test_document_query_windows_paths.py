"""A local Windows path has to find its own chunks again."""

import pytest

from helpers.vector_db import get_comparator
from plugins._document_query.helpers.document_query import _uri_filter


@pytest.mark.parametrize(
    "uri",
    [r"C:\Users\someone\a0\new statement.pdf", r"C:\x\owner's file.pdf", "https://example.com/a.pdf"],
)
def test_the_filter_matches_its_own_document_only(uri):
    matches = get_comparator(_uri_filter(uri))
    assert matches({"document_uri": uri})
    assert not matches({"document_uri": uri + "x"})


def test_an_edited_file_is_read_again(monkeypatch, tmp_path):
    import asyncio

    from plugins._document_query.helpers import document_query as module
    from tests.test_document_query_plugin import _FakeVectorDB, _StoreAgent

    class Agent(_StoreAgent):
        async def handle_intervention(self):
            pass

    monkeypatch.setattr(module, "_load_config", lambda _agent: {"allow_local": True})
    monkeypatch.setattr(module.DocumentQueryStore, "init_vector_db", lambda _self: _FakeVectorDB())
    helper = module.DocumentQueryHelper(Agent("edited-file"), progress_callback=lambda _m: None)
    note = tmp_path / "note.txt"
    seen = []
    for text in ("first version", "first version", "second version"):
        note.write_text(text, encoding="utf-8")
        seen.append(asyncio.run(helper.document_get_content(str(note), add_to_db=True)))
    assert seen == ["first version", "first version", "second version"]
