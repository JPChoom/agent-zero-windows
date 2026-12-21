# Document Query Plugin DOX

## Purpose

- Own document loading, parsing, indexing, and Q&A over local and remote documents.

## Ownership

- `tools/document_query.py` owns the agent-facing query tool.
- `helpers/` owns fetching, parser routing, indexing, and query orchestration.
- `prompts/` owns document-query tool and optimization prompts.
- `hooks.py`, `default_config.yaml`, `plugin.yaml`, `skills/`, `extensions/`, and `webui/` own dependency bootstrap, settings, metadata, skill guidance, hooks, and UI.

## Local Contracts

- Respect configured size, timeout, retry, parser concurrency, and OCR limits.
- Remote (http/https) downloads go only through `helpers/network.fetch_public_http_resource`, which refuses non-public targets at every redirect hop; a refusal is final (not retried). Do not fetch a URL with a plain client here.
- An indexed document is reused only while its content hash is unchanged.
- Filter a document's chunks only through `_uri_filter`: a Windows path in plain quotes matches nothing.
- A PDF page that is mostly one picture (a scan) is also read by the vision model (`helpers/scan_reader.py`): the reading goes ahead of the extracted text, which is marked as machine-read. Extracted text alone loses decimal points, and a prompt asking the Main model to look at the page did not work. `pdf_vision_read: auto` sends page images only to a model on this PC or a private network; any failure keeps the extracted text with the warning.
- Fetch local and remote resources safely and avoid leaking document contents beyond intended prompt/tool use.
- Keep optional dependency installation targeted to the framework runtime.

## Work Guidance

- Coordinate parser changes with timeout handling and fallback behavior.
- File types come from `fetch.guess_mimetype`: the OS answer first, then a built-in table (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.rtf`, `.log`, `.yaml`...), because on a PC without Office Python knows no type for them and the file was refused as unsupported.
- Parser order matters: LiteParse (needs LibreOffice for Office files), then the built-in `OfficeXmlParser` (zipped-XML text of docx/xlsx/pptx/odt, no dependencies, fast), then Unstructured (slow to load, timed out on a first call).
- Keep prompt and skill guidance clear that image files, screenshots, scans, charts, photos, and diagrams should go to vision tools first when available; `document_query` image OCR is a text-focused fallback when vision is unavailable or cannot read the needed text.

## Verification

- Smoke-test representative PDF, text/HTML, image/OCR, and remote-document queries after parser changes.

## Child DOX Index

No child DOX files.
