"""Read one image with a vision model, for a caller that cannot see it
(vision_load for a Main model without vision; scanned PDF pages in
document_query)."""

from __future__ import annotations

import asyncio

from plugins._model_config.helpers import model_config

# One image at a time, bounded so it can never be the thing that hangs a tool.
# A dense document page takes about 40 s to transcribe on a small local model.
TIMEOUT_SECONDS = 120
SYSTEM_PROMPT = "You read images for another AI model that cannot see them. Follow the request exactly. No preamble."
# Sent beside the image: small local vision models follow a request there, and
# mostly ignore the same words in the system prompt. A summary is no use for a
# document: the Main model then guesses the figures it did not get.
REQUEST = (
    "If this is a page of a document (statement, invoice, receipt, form, letter or table), "
    "transcribe every label with its value and every table row, one per line, copying numbers, "
    "dates and codes character for character, including commas and decimal points; write "
    "[unreadable] rather than guess, and skip paragraphs of small print. For anything else "
    "(a photo, an app window, a diagram), describe it in 2-4 sentences: subjects, visible text, "
    "layout and colors."
)


async def read_image(agent, data_url: str, timeout: float = TIMEOUT_SECONDS, model=None) -> str:
    """The model's reading of the image; raises when there is none. `model`
    defaults to the vision sidecar."""
    model = model or model_config.build_vision_model(agent)
    text, _reasoning = await asyncio.wait_for(
        model.unified_call(
            system_message=SYSTEM_PROMPT,
            user_message=[
                {"type": "text", "text": REQUEST},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        ),
        timeout=timeout,
    )
    text = (text or "").strip()
    if not text:
        raise ValueError("empty reading")
    return text
