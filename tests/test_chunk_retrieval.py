"""父子分块检索单元测试（monkeypatch 隔离 DB）

覆盖 _expand_to_parent 的四种场景 + search 集成链路（命中子块返回父块）。
"""

import asyncio
from app.services import knowledge_service


def test_expand_non_doc_returns_unchanged(monkeypatch):
    """非 doc 命中（如 faq/image）原样返回，不查库。"""
    called = []

    async def fake_read(sql, params=None):
        called.append(sql)
        return []

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "faq", "source_id": 3, "chunk_index": 0, "content": "FAQ 答案"}
    result = asyncio.run(knowledge_service._expand_to_parent(1, chunk))
    assert result == chunk
    assert called == []  # 非 doc 不触发任何查询


def test_expand_top_level_returns_unchanged(monkeypatch):
    """命中顶层块（parent_chunk_index=-1）原样返回。"""
    async def fake_read(sql, params=None):
        return [{"parent_chunk_index": -1}]

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "doc", "source_id": 10, "chunk_index": 0, "content": "顶层块内容"}
    result = asyncio.run(knowledge_service._expand_to_parent(1, chunk))
    assert result["content"] == "顶层块内容"
    assert "parent_content" not in result


def test_expand_child_returns_parent_content(monkeypatch):
    """命中子块（parent_chunk_index=5）→ content 替换为父块、parent_content=True。"""
    async def fake_read(sql, params=None):
        if "parent_chunk_index" in sql:
            return [{"parent_chunk_index": 5}]
        if "content" in sql:
            return [{"content": "父块完整内容"}]
        return []

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "doc", "source_id": 10, "chunk_index": 3, "content": "子块内容"}
    result = asyncio.run(knowledge_service._expand_to_parent(1, chunk))
    assert result["content"] == "父块完整内容"
    assert result["parent_content"] is True


def test_expand_execute_read_error_degrades(monkeypatch):
    """_execute_read 抛异常 → 降级原样返回，不中断检索。"""
    async def fake_read(sql, params=None):
        raise RuntimeError("数据库不可用")

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "doc", "source_id": 10, "chunk_index": 3, "content": "子块内容"}
    result = asyncio.run(knowledge_service._expand_to_parent(1, chunk))
    assert result["content"] == "子块内容"
    assert "parent_content" not in result


def test_search_expands_child_to_parent(monkeypatch):
    """search 集成：命中子块后最终返回的 content 为父块内容。"""
    async def fake_read(sql, params=None):
        if "parent_chunk_index" in sql:
            return [{"parent_chunk_index": 5}]
        if "content" in sql:
            return [{"content": "父块完整内容"}]
        return []

    async def fake_source_meta(tenant_id, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}

    async def fake_embedding(*args, **kwargs):
        return [0.0]

    async def fake_rerank(query, contents):
        return None

    class FakeClient:
        def search(self, **kwargs):
            return [[{"entity": {
                "source_type": "doc",
                "source_id": 10,
                "kb_id": 1,
                "chunk_index": 3,
                "title": "标题",
                "content": "子块内容",
                "answer": "",
                "category": "",
            }, "distance": 0.9}]]

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_source_meta)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", lambda: True)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)

    result = asyncio.run(knowledge_service.search("查询", 1, kb_ids=[1], source_type="doc", top_k=1))
    chunks = result["chunks"]
    assert len(chunks) == 1
    assert chunks[0]["content"] == "父块完整内容"
    assert chunks[0]["parent_content"] is True
