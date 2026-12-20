"""Scanned PDF pages are read by the vision model too; extracted text alone
turned a $81,500.00 balance into $815,000.00."""

import asyncio

import fitz
import pytest

from plugins._document_query.helpers import scan_reader


@pytest.fixture
def pdf(tmp_path):
    """Page 1 is a picture of a page; page 2 is ordinary text with a small logo."""
    source = fitz.open()
    source.new_page().insert_text((72, 72), "Original principal balance $81,500.00")
    picture = source[0].get_pixmap(dpi=50).tobytes("png")
    doc = fitz.open()
    doc.new_page().insert_image(doc[0].rect, stream=picture)
    page = doc.new_page()
    page.insert_text((72, 72), "A text page")
    page.insert_image(fitz.Rect(10, 10, 60, 60), stream=picture)
    path = tmp_path / "scan.pdf"
    doc.save(path)
    return str(path)


class Agent:
    async def handle_intervention(self):
        pass


def add(pdf, monkeypatch, reading, **config):
    async def read_image(agent, data_url, timeout, model):
        assert data_url.startswith("data:image/png;base64,")
        if isinstance(reading, Exception):
            raise reading
        return reading

    monkeypatch.setattr(scan_reader, "reading_model", lambda agent, setting: object())
    monkeypatch.setattr(scan_reader.vision_read, "read_image", read_image)
    return asyncio.run(scan_reader.add_page_readings(Agent(), pdf, "balance $8150000", config, lambda text: None))


def test_only_the_picture_page_counts_as_scanned(pdf):
    assert scan_reader.scanned_pages(pdf) == [0]


def test_the_reading_goes_ahead_of_the_extracted_text(pdf, monkeypatch):
    out = add(pdf, monkeypatch, "Original principal balance $81,500.00")
    assert out.index("$81,500.00") < out.index("$8150000")
    assert "these are right" in out and scan_reader.WARNING in out


def test_a_failed_reading_keeps_the_text_and_says_it_is_unverified(pdf, monkeypatch):
    out = add(pdf, monkeypatch, TimeoutError())
    assert out == f"{scan_reader.WARNING}\n\nbalance $8150000"


def test_pages_past_the_limit_are_named(pdf, monkeypatch):
    out = add(pdf, monkeypatch, "read", pdf_vision_max_pages=0)
    assert out.startswith(scan_reader.WARNING)


def test_auto_sends_pages_only_to_a_model_on_this_network(monkeypatch):
    slot = {"api_base": "http://10.0.0.10:1234/v1"}
    config = scan_reader.model_config
    monkeypatch.setattr(config, "is_vision_model_configured", lambda agent=None: True)
    monkeypatch.setattr(config, "get_vision_model_config", lambda agent=None: dict(slot))
    monkeypatch.setattr(config, "build_vision_model", lambda agent=None: "model")
    assert scan_reader.reading_model(None, "auto") == "model"
    for base in ("", "https://93.184.216.34/v1"):
        slot["api_base"] = base
        assert scan_reader.reading_model(None, "auto") is None
        assert scan_reader.reading_model(None, True) == "model"
    assert scan_reader.reading_model(None, False) is None
