"""Plain-text reader for Office files that needs no Office, LibreOffice or model.

.docx, .xlsx, .pptx and .odt are zip files of XML, so the text can be pulled
out directly. It sits after LiteParse (which needs LibreOffice) and before
Unstructured (slow to load, and it timed out on a first call).
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree

from plugins._document_query.helpers.fetch import FetchedDocument
from .base import BaseParser

WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SLIDES = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
ODT = "application/vnd.oasis.opendocument.text"

MAX_MEMBER_BYTES = 64 * 1024 * 1024  # one XML part, uncompressed
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    info = archive.getinfo(name)
    if info.file_size > MAX_MEMBER_BYTES:
        raise ValueError(f"{name} is too large to read ({info.file_size} bytes)")
    return ElementTree.fromstring(archive.read(name))


def _runs(paragraph: ElementTree.Element, text_tag: str, break_tags: tuple[str, ...]) -> str:
    out = []
    for node in paragraph.iter():
        if node.tag == text_tag:
            out.append(node.text or "")
        elif node.tag in break_tags:
            out.append("\t" if node.tag.endswith("}tab") else "\n")
    return "".join(out)


def _docx(archive: zipfile.ZipFile) -> str:
    root = _xml(archive, "word/document.xml")
    lines = [_runs(p, _W + "t", (_W + "tab", _W + "br")).strip() for p in root.iter(_W + "p")]
    return "\n".join(line for line in lines if line)


def _pptx(archive: zipfile.ZipFile) -> str:
    slides = sorted((n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml", n).group(1)))
    parts = []
    for number, name in enumerate(slides, 1):
        lines = [_runs(p, _A + "t", (_A + "br",)).strip() for p in _xml(archive, name).iter(_A + "p")]
        parts.append(f"Slide {number}\n" + "\n".join(line for line in lines if line))
    return "\n\n".join(parts)


def _xlsx(archive: zipfile.ZipFile) -> str:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.namelist():
        for item in _xml(archive, "xl/sharedStrings.xml").iter(_S + "si"):
            shared.append("".join(t.text or "" for t in item.iter(_S + "t")))
    sheets = sorted((n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml", n).group(1)))
    parts = []
    for number, name in enumerate(sheets, 1):
        rows = []
        for row in _xml(archive, name).iter(_S + "row"):
            cells = []
            for cell in row.iter(_S + "c"):
                kind = cell.get("t")
                value = cell.find(_S + "v")
                if kind == "s" and value is not None and (value.text or "").isdigit() and int(value.text) < len(shared):
                    cells.append(shared[int(value.text)])
                elif kind == "inlineStr":
                    cells.append("".join(t.text or "" for t in cell.iter(_S + "t")))
                else:
                    cells.append((value.text or "") if value is not None else "")
            if any(cells):
                rows.append("\t".join(cells))
        parts.append(f"Sheet {number}\n" + "\n".join(rows))
    return "\n\n".join(parts)


def _odt(archive: zipfile.ZipFile) -> str:
    root = _xml(archive, "content.xml")
    lines = ["".join(node.itertext()).strip() for node in root.iter() if node.tag in (_T + "p", _T + "h")]
    return "\n".join(line for line in lines if line)


_READERS = {WORD: _docx, SHEET: _xlsx, SLIDES: _pptx, ODT: _odt}


class OfficeXmlParser(BaseParser):
    mimetypes = list(_READERS)

    def _parse_sync(self, document: FetchedDocument, config: dict) -> str:
        with zipfile.ZipFile(io.BytesIO(document.content)) as archive:
            text = _READERS[document.mimetype](archive)
        if not text.strip():
            raise ValueError("The document has no readable text")
        return text
