"""RAG 知识鉴权测试：文档级可见范围（visible_roles）过滤。

monkeypatch 隔离 Milvus / DB，验证 search() 两条召回路径的角色过滤与配置入口。
"""

import asyncio

from app.services import knowledge_service


def _chunk(src_type, src_id, content, score):
    return {"source_type": src_type, "source_id": src_id, "kb_id": 1,
            "chunk_index": 0, "title": "t", "content": content, "answer": "",
            "category": "", "score": score}


def _patch_search(monkeypatch, chunks, faq_exact, read_rows):
    """公共 mock：search 全链路的依赖替身。"""
    async def fake_resolve_kb(tid, kb_ids):
        return [1]

    async def fake_exact(tid, kid, norm):
        return faq_exact

    async def fake_read(sql, params=None):
        return read_rows(sql, params)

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
            return FakeResults([FakeHit(c) for c in chunks])

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve_kb)
    monkeypatch.setattr(knowledge_service, "_faq_exact_recall", fake_exact)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())


def test_search_faq_exact_denied_by_role(monkeypatch):
    """FAQ 精确命中但角色无权 → 该 FAQ 被过滤，不返回 exact"""
    exact = {"match_type": "faq_exact", "faq_id": 99, "question": "q",
             "answer": "机密答案", "category": "", "kb_id": 1}

    def read_rows(sql, params=None):
        if "faq_pairs" in sql:
            return [{"visible_roles": "sales"}]
        return []

    _patch_search(monkeypatch, [], exact, read_rows)

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=5, roles=["hr"]))
    assert result["exact"] is None  # 用户 hr 无权看 sales 专属 FAQ
    assert result["chunks"] == []


def test_search_faq_exact_allowed_by_role(monkeypatch):
    """FAQ 精确命中且角色有权 → 正常返回 exact"""
    exact = {"match_type": "faq_exact", "faq_id": 99, "question": "q",
             "answer": "标准答案", "category": "", "kb_id": 1}

    def read_rows(sql, params=None):
        if "faq_pairs" in sql:
            return [{"visible_roles": "sales"}]
        return []

    _patch_search(monkeypatch, [], exact, read_rows)

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=5, roles=["sales"]))
    assert result["exact"] is not None
    assert result["exact"]["faq_id"] == 99


def test_search_filters_chunks_by_role(monkeypatch):
    """向量召回含无权 chunk → 过滤后只剩有权 chunk"""
    raw = [
        _chunk("doc", 1, "销售专属", 0.8),
        _chunk("doc", 2, "采购专属", 0.5),
    ]

    def read_rows(sql, params=None):
        if "knowledge_documents" in sql:
            return [
                {"id": 1, "visible_roles": "sales"},
                {"id": 2, "visible_roles": "purchase"},
            ]
        return []

    _patch_search(monkeypatch, raw, None, read_rows)

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=5, roles=["sales"]))
    chunks = result["chunks"]
    assert len(chunks) == 1
    assert chunks[0]["content"] == "销售专属"


def test_search_roles_none_bypasses_filter(monkeypatch):
    """roles=None（未启用鉴权）→ 不过滤，所有 chunk 保留"""
    raw = [
        _chunk("doc", 1, "销售专属", 0.8),
        _chunk("doc", 2, "采购专属", 0.5),
    ]

    def read_rows(sql, params=None):
        # 不应被调用（roles=None 跳过过滤），若调用则返回受限标记
        return [{"id": 1, "visible_roles": "sales"}, {"id": 2, "visible_roles": "purchase"}]

    _patch_search(monkeypatch, raw, None, read_rows)

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=5))
    assert len(result["chunks"]) == 2


def test_create_document_persists_visible_roles(monkeypatch):
    """create_document 写入 visible_roles 列"""
    captured = {}

    async def fake_insert(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    async def fake_write(sql, params=None):
        return None

    def fake_chunks(content, chunk_size, method):
        return []

    async def fake_index(*args, **kwargs):
        return None

    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_build_chunk_rows", fake_chunks)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    asyncio.run(knowledge_service.create_document(1, 1, "标题", "内容", visible_roles="sales,purchase"))

    assert "visible_roles" in captured["sql"]
    assert captured["params"]["visible_roles"] == "sales,purchase"
