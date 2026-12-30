"""The /v1/extract request must stay valid for reasoning models."""

import sys
from types import SimpleNamespace

from api.routers import extract


async def test_llm_request_has_no_sampling_options(monkeypatch):
    sent = {}

    class FakeOpenAI:
        def __init__(self, **_):
            self.chat = SimpleNamespace(completions=self)

        async def create(self, **kwargs):
            sent.update(kwargs)
            message = SimpleNamespace(content='{"title": "x"}')
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(AsyncOpenAI=FakeOpenAI))

    assert await extract._llm_extract("page", {"type": "object"}, "") == {"title": "x"}
    # Reasoning models such as gpt-6-luna reject these.
    assert not {"temperature", "top_p", "max_tokens"} & sent.keys()
