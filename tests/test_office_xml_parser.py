"""The built-in Office reader pulls text out of zipped XML with no Office installed."""

import io
import zipfile

import pytest

from plugins._document_query.helpers.fetch import FetchedDocument
from plugins._document_query.helpers.parsers import get_parsers_for_mimetype
from plugins._document_query.helpers.parsers import office_xml
from plugins._document_query.helpers.parsers.office_xml import OfficeXmlParser

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
O = 'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'


def _zip(parts: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _doc(mimetype, parts) -> FetchedDocument:
    return FetchedDocument(uri="x", source_uri="x", scheme="file", mimetype=mimetype, encoding=None, content=_zip(parts))


def _parse(mimetype, parts) -> str:
    return OfficeXmlParser()._parse_sync(_doc(mimetype, parts), {})


def test_docx_paragraphs_and_tabs():
    text = _parse(office_xml.WORD, {"word/document.xml": f"<w:document {W}><w:body>"
        "<w:p><w:r><w:t>Loaner devices</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>at most</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>17 business days</w:t></w:r></w:p>"
        "<w:p></w:p></w:body></w:document>"})
    assert text == "Loaner devices\nat most\t17 business days"


def test_xlsx_cells_use_shared_strings():
    text = _parse(office_xml.SHEET, {
        "xl/sharedStrings.xml": f"<sst {S}><si><t>name</t></si><si><t>total</t></si><si><t>rent</t></si></sst>",
        "xl/worksheets/sheet1.xml": f'<worksheet {S}><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
                                    '<row><c t="s"><v>2</v></c><c><v>1250.5</v></c></row></sheetData></worksheet>'})
    assert text == "Sheet 1\nname\ttotal\nrent\t1250.5"


def test_pptx_slides_are_numbered_in_order():
    parts = {f"ppt/slides/slide{n}.xml": f"<p {A}><a:p><a:r><a:t>Title {n}</a:t></a:r></a:p></p>" for n in (2, 10, 1)}
    assert _parse(office_xml.SLIDES, parts) == "Slide 1\nTitle 1\n\nSlide 2\nTitle 2\n\nSlide 3\nTitle 10"


def test_odt_text():
    assert _parse(office_xml.ODT, {"content.xml": f"<office {O}><text:h>Heading</text:h><text:p>Body <text:span>text</text:span></text:p></office>"}) == "Heading\nBody text"


def test_an_empty_document_is_an_error_not_an_empty_answer():
    with pytest.raises(ValueError):
        _parse(office_xml.WORD, {"word/document.xml": f"<w:document {W}><w:body/></w:document>"})


def test_a_huge_xml_part_is_refused(monkeypatch):
    monkeypatch.setattr(office_xml, "MAX_MEMBER_BYTES", 10)
    with pytest.raises(ValueError):
        _parse(office_xml.WORD, {"word/document.xml": f"<w:document {W}><w:body><w:p><w:r><w:t>text</w:t></w:r></w:p></w:body></w:document>"})


def test_it_is_registered_before_the_slow_fallback():
    names = [type(p).__name__ for p in get_parsers_for_mimetype(office_xml.WORD)]
    assert names.index("OfficeXmlParser") < names.index("UnstructuredParser")
