"""search 检索链路改造单元测试（monkeypatch Milvus/rerank/溯源）"""

import asyncio
from app.services import knowledge_service


def _chunk(src_type, src_id, content, score):
    return {"source_type": src_type, "source_id": src_id, "kb_id": 1,
            "chunk_index": 0, "title": "t", "content": content, "answer": "",
            "category": "", "score": score}


def test_search_uses_rerank_scores_when_available(monkeypatch):
    """rerank 可用时，chunk 按 rerank 分数重排且带 chunk_index/source"""
    async def fake_resolve_kb(tid, kb_ids):
        return [1]
    async def fake_exact(tid, kid, norm):
        return None
    async def fake_embedding(text, dim=1024):
        return [0.1] * dim
    async def fake_rerank(query, docs):
        return [0.9, 0.2]
    async def fake_meta(tid, chunk):
        return {"file_type": "docx", "file_name": "a.docx", "folder_path": "采购"}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, c):
            self._c = c
        def get(self, key, default=None):
            return {"entity": self._c}.get(key, default)

    class FakeResults:
        def __init__(self, chunks):
            self.chunks = chunks
        def __getitem__(self, i):
            return self.chunks

    class FakeClient:
        def search(self, **kwargs):
            raw = [_chunk("doc", 1, "候选A", 0.5), _chunk("doc", 2, "候选B", 0.8)]
            return FakeResults([FakeHit(c) for c in raw])

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve_kb)
    monkeypatch.setattr(knowledge_service, "_faq_exact_recall", fake_exact)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=2))
    chunks = result["chunks"]
    assert len(chunks) == 2
    # rerank 分数 [0.9, 0.2] 对应 [候选A, 候选B]，排序后候选A在前
    assert chunks[0]["content"] == "候选A"
    assert chunks[0]["score"] == 0.9
    assert "chunk_index" in chunks[0]
    assert chunks[0]["source"]["folder_path"] == "采购"


def test_search_falls_back_to_milvus_distance(monkeypatch):
    """rerank 返回 None 时，保持 Milvus 距离排序不报错"""
    async def fake_resolve_kb(tid, kb_ids):
        return [1]
    async def fake_exact(tid, kid, norm):
        return None
    async def fake_embedding(text, dim=1024):
        return [0.1] * dim
    async def fake_rerank(query, docs):
        return None
    async def fake_meta(tid, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, c):
            self._c = c
        def get(self, key, default=None):
            return {"entity": self._c, "distance": self._c["score"]}.get(key, default)

    class FakeResults:
        def __init__(self, chunks):
            self.chunks = chunks
        def __getitem__(self, i):
            return self.chunks

    class FakeClient:
        def search(self, **kwargs):
            raw = [_chunk("doc", 2, "候选B", 0.8), _chunk("doc", 1, "候选A", 0.5)]
            return FakeResults([FakeHit(c) for c in raw])

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve_kb)
    monkeypatch.setattr(knowledge_service, "_faq_exact_recall", fake_exact)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=2))
    chunks = result["chunks"]
    assert len(chunks) == 2
    # 降级时按 Milvus distance 降序，候选B(0.8)在前
    assert chunks[0]["content"] == "候选B"
    assert chunks[0]["score"] == 0.8
