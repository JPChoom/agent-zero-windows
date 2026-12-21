"""Office and config files get a type even when the OS knows none (no Office installed)."""

import mimetypes

import pytest

from plugins._document_query.helpers import fetch


@pytest.fixture(autouse=True)
def _os_knows_nothing(monkeypatch):
    monkeypatch.setattr(mimetypes, "guess_type", lambda path, strict=True: (None, None))


@pytest.mark.parametrize("name,expected", [
    ("C:\\docs\\policy.docx", "wordprocessingml"),
    ("budget.XLSX", "spreadsheetml"),
    ("deck.pptx", "presentationml"),
    ("notes.odt", "opendocument.text"),
    ("server.log", "text/plain"),
    ("settings.yaml", "yaml"),
])
def test_known_document_types_are_recognised(name, expected):
    mimetype, encoding = fetch.guess_mimetype(name)
    assert expected in mimetype and encoding is None


def test_an_unknown_type_stays_unknown():
    assert fetch.guess_mimetype("mystery.xyz") == (None, None)


def test_a_url_with_a_query_keeps_its_extension():
    assert "wordprocessingml" in fetch.guess_mimetype("/files/report.docx?download=1")[0]


def test_the_os_answer_wins_when_it_has_one(monkeypatch):
    monkeypatch.setattr(mimetypes, "guess_type", lambda path, strict=True: ("text/csv", None))
    assert fetch.guess_mimetype("x.docx") == ("text/csv", None)
