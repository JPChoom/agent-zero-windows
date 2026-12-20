"""Scanned PDF pages: read the page image with a vision model too.

Text taken from a scan is machine-read and loses decimal points and commas
(a $81,500.00 balance came out as "$8150000", and the Main model then made
$815,000.00 of it). For each page that is a picture, a vision model's reading
of it goes ahead of the extracted text.
"""

from __future__ import annotations

import base64
import ipaddress
import socket
import time
from urllib.parse import urlsplit

from helpers.print_style import PrintStyle
from plugins._model_config.helpers import model_config, vision_read

SCAN_COVERAGE = 0.8  # share of the page one picture covers for it to be a scan
RENDER_DPI = 120
WARNING = (
    "[This PDF is a scan. The extracted text below is machine-read from pictures of the pages and "
    "may have lost decimal points or commas or swapped digits. Do not repair figures by guessing.]"
)


def scanned_pages(path: str) -> list[int]:
    """Indexes of the pages that are mostly one picture."""
    import fitz

    found = []
    with fitz.open(path) as doc:
        for index, page in enumerate(doc):
            area = abs(page.rect.width * page.rect.height) or 1
            for image in page.get_image_info():
                shown = fitz.Rect(image["bbox"]) & page.rect
                if abs(shown.width * shown.height) >= SCAN_COVERAGE * area:
                    found.append(index)
                    break
    return found


def _page_image(path: str, index: int) -> str:
    import fitz

    with fitz.open(path) as doc:
        png = doc[index].get_pixmap(dpi=RENDER_DPI).tobytes("png")
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _on_this_network(api_base: str) -> bool:
    """A model server on this PC or a private network address."""
    host = urlsplit(str(api_base or "")).hostname
    if not host:
        return False  # a cloud provider's default address
    try:
        address = ipaddress.ip_address(socket.gethostbyname(host))
    except (OSError, ValueError):
        return False
    return address.is_private or address.is_loopback or address.is_link_local


def reading_model(agent, setting):
    """The model that reads pages, or None. "auto" reads only with a model on
    this PC or network: page images are a new thing to send to a cloud."""
    setting = str(setting).strip().lower()
    if setting in ("false", "off", "0", "no"):
        return None
    if model_config.is_vision_model_configured(agent):
        slot, build = model_config.get_vision_model_config(agent), model_config.build_vision_model
    else:
        slot = model_config.get_chat_model_config(agent)
        if not slot.get("vision"):
            return None
        build = model_config.build_chat_model
    if setting == "auto" and not _on_this_network(slot.get("api_base", "")):
        return None
    return build(agent)


async def add_page_readings(agent, path: str, text: str, config: dict, progress) -> str:
    """`text` with a scanned PDF's page readings ahead of it. Any problem
    keeps the text, marked as unverified."""
    try:
        pages = scanned_pages(path)
    except Exception as exc:
        PrintStyle.error(f"Could not look for scanned pages: {exc}")
        return text
    if not pages:
        return text

    readings, unread = [], list(pages)
    try:
        model = reading_model(agent, config.get("pdf_vision_read", "auto"))
        if model is not None:
            deadline = time.monotonic() + float(config.get("pdf_vision_budget_seconds", 150))
            for index in pages[: int(config.get("pdf_vision_max_pages", 10))]:
                left = deadline - time.monotonic()
                if left < 5:
                    break
                await agent.handle_intervention()
                progress(f"Reading scanned page {index + 1} from its image")
                reading = await vision_read.read_image(
                    agent, _page_image(path, index), min(left, vision_read.TIMEOUT_SECONDS), model
                )
                readings.append(f"--- Page {index + 1} ---\n{reading}")
                unread.remove(index)
    except Exception as exc:
        PrintStyle.error(f"Reading scanned pages failed: {type(exc).__name__}: {exc}")

    if not readings:
        return f"{WARNING}\n\n{text}"
    parts = [
        "[Read from the page images of this scanned PDF. Use these figures; where the extracted "
        "text further down differs, these are right.]",
        "\n\n".join(readings),
    ]
    if unread:
        parts.append(f"[Not read from images: page(s) {', '.join(str(i + 1) for i in unread)}.]")
    parts += [WARNING, text]
    return "\n\n".join(parts)
