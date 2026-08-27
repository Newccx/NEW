"""rerank 精排函数单元测试（monkeypatch settings / httpx）"""

import asyncio
from app.tools import embedding


def test_rerank_returns_none_when_unconfigured(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "")
    result = asyncio.run(embedding.rerank("查询", ["候选1", "候选2"]))
    assert result is None


def test_rerank_returns_none_when_no_key(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "rerank_api_key", "")
    result = asyncio.run(embedding.rerank("查询", ["候选1"]))
    assert result is None


def test_rerank_parses_scores(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "rerank_api_key", "sk")
    monkeypatch.setattr(embedding.settings, "rerank_model", "bge-reranker")

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"results": [
                {"index": 0, "relevance_score": 0.9},
                {"index": 1, "relevance_score": 0.3},
            ]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())

    result = asyncio.run(embedding.rerank("查询", ["候选1", "候选2"]))
    assert result == [0.9, 0.3]
