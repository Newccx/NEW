import json

import pytest

from app.agent import llm_client as llm_client_module
from app.agent.llm_client import LLMClient, llm_stream_scope


class FakeStreamResponse:
    status_code = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def aiter_lines(self):
        return FakeLines([
            'data: ' + json.dumps({
                "choices": [{"delta": {"content": "你好"}}],
            }, ensure_ascii=False),
            'data: ' + json.dumps({
                "choices": [{"delta": {"content": "，世界"}}],
            }, ensure_ascii=False),
            "data: [DONE]",
        ])

    async def aread(self):
        return b""

    @property
    def text(self):
        return ""


class FakeLines:
    def __init__(self, lines):
        self.lines = iter(lines)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.lines)
        except StopIteration:
            raise StopAsyncIteration


class FakeAsyncClient:
    def __init__(self, **kwargs):
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, *, headers, json):
        self.request = {
            "method": method,
            "url": url,
            "headers": headers,
            "json": json,
        }
        return FakeStreamResponse()


@pytest.mark.asyncio
async def test_openai_compatible_chat_streams_tokens(monkeypatch):
    fake_client = FakeAsyncClient()
    monkeypatch.setattr(
        llm_client_module.httpx,
        "AsyncClient",
        lambda **kwargs: fake_client,
    )
    client = LLMClient()
    chunks = []

    async def on_token(text):
        chunks.append(text)

    async with llm_stream_scope(on_token):
        result = await client.chat(
            "请问候",
            provider="deepseek",
            model="deepseek-chat",
            api_key="test-key",
            base_url="https://example.test",
        )

    assert result == "你好，世界"
    assert chunks == ["你好", "，世界"]
    assert fake_client.request["json"]["stream"] is True
    assert fake_client.request["url"] == "https://example.test/v1/chat/completions"
