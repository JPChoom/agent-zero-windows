"""The vision sidecar must hand a Main model without vision the figures on a
document page, not a short summary of it."""

import asyncio

from plugins._model_config.helpers import model_config, vision_read
from tools import vision_load


def test_the_request_travels_with_the_image_and_asks_for_exact_figures(monkeypatch):
    calls = []

    class Vision:
        async def unified_call(self, **kwargs):
            calls.append(kwargs)
            return "Original principal balance $81,500.00", ""

    async def call_development_function(func, *args):
        return "data:image/png;base64,AAAA"

    monkeypatch.setattr(model_config, "build_vision_model", lambda agent=None: Vision())
    monkeypatch.setattr(vision_load.runtime, "call_development_function", call_development_function)
    tool = vision_load.VisionLoad.__new__(vision_load.VisionLoad)
    tool.agent = None

    result = asyncio.run(tool._describe_via_sidecar("page.png", "page.png"))

    text, image = calls[0]["user_message"]
    assert text["text"] == vision_read.REQUEST
    assert image["image_url"]["url"].startswith("data:image/png")
    assert "character for character" in text["text"] and "describe it" in text["text"]
    assert "$81,500.00" in result["text"]


def test_the_vision_model_does_not_think_unless_the_slot_says_so(monkeypatch):
    seen = {}

    class Model:
        pass

    def get_chat_model(provider, name, model_config=None, **kwargs):
        seen.update(kwargs)
        return Model()

    monkeypatch.setattr(model_config.models, "get_chat_model", get_chat_model)
    slot = {"provider": "lm_studio", "name": "v", "api_base": "http://127.0.0.1:1/v1", "kwargs": {}}
    monkeypatch.setattr(model_config, "get_vision_model_config", lambda agent=None: dict(slot))
    model_config.build_vision_model()
    assert seen["extra_body"]["reasoning_effort"] == "none"

    slot["kwargs"] = {"extra_body": {"reasoning_effort": "high"}}
    model_config.build_vision_model()
    assert seen["extra_body"]["reasoning_effort"] == "high"
