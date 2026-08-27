"""embedding 图片输入扩展单元测试（monkeypatch httpx 捕获请求）"""

import asyncio
from app.tools import embedding


def test_text_input_backward_compatible(monkeypatch):
    """既有文本调用方式仍可用，payload 含 input 文本"""
    monkeypatch.setattr(embedding.settings, "embedding_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "embedding_api_key", "sk")
    captured = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": [{"embedding": [0.1, 0.2]}]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, **kwargs):
            captured["json"] = kwargs["json"]
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())
    result = asyncio.run(embedding.get_embedding("采购流程", 1024))
    assert captured["json"]["input"] == "采购流程"
    assert result == [0.1, 0.2]


def test_image_input_sends_data_url(monkeypatch):
    """图片输入时 payload 传多模态 data URL"""
    monkeypatch.setattr(embedding.settings, "embedding_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "embedding_api_key", "sk")
    captured = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": [{"embedding": [0.3, 0.4]}]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, **kwargs):
            captured["json"] = kwargs["json"]
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())
    result = asyncio.run(embedding.get_embedding(dim=1024, image_base64="aGVsbG8=", image_mime="image/png"))
    assert captured["json"]["input"]["image_url"]["url"] == "data:image/png;base64,aGVsbG8="
    assert result == [0.3, 0.4]
