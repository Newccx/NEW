"""父子分块写入链路单元测试（monkeypatch 隔离 DB/Milvus）

覆盖 _build_chunk_rows 归一、create_document 的 parent_child INSERT 携带
parent_chunk_index、以及 _index_doc_chunks 只对 to_index=True 的块向量化。
"""

import asyncio

from app.services import knowledge_service
from app.services.knowledge_service import _build_chunk_rows


# ============================================================
# _build_chunk_rows：归一为 list[dict]
# ============================================================

def test_build_chunk_rows_paragraph_flattens_to_index():
    """paragraph 方式：全部 to_index=True，parent_chunk_index 全 -1，chunk_index 连续"""
    rows = _build_chunk_rows("第一段。\n\n第二段。\n\n第三段。", 500, "paragraph")
    assert rows, "非空内容应产生分块"
    assert all(r["to_index"] is True for r in rows)
    assert all(r["parent_chunk_index"] == -1 for r in rows)
    assert [r["chunk_index"] for r in rows] == list(range(len(rows)))


def test_build_chunk_rows_parent_child_mapping():
    """parent_child 方式：父块 to_index=False，子块 to_index=True 且指向父块"""
    sentence = "这是用于测试父子分块写入链路的一个标准句子。"
    content = sentence * 100  # 约 1800 字，超过 parent_size，产生多父块多子块
    rows = _build_chunk_rows(content, 1000, "parent_child")

    parents = [r for r in rows if r["to_index"] is False]
    children = [r for r in rows if r["to_index"] is True]
    assert parents, "应至少有一个父块"
    assert children, "应至少有一个子块"

    # 父块 chunk_index 从 0 连续，parent_chunk_index=-1
    assert [p["chunk_index"] for p in parents] == list(range(len(parents)))
    for p in parents:
        assert p["parent_chunk_index"] == -1

    # 子块 parent_chunk_index 指向某个父块，且 to_index=True
    for c in children:
        assert c["parent_chunk_index"] >= 0
        assert c["parent_chunk_index"] < len(parents)
        assert c["to_index"] is True

    # chunk_index 全局唯一
    assert len({r["chunk_index"] for r in rows}) == len(rows)


# ============================================================
# create_document：parent_child 时 INSERT 携带 parent_chunk_index
# ============================================================

def test_create_document_parent_child_inserts_parent_chunk_index(monkeypatch):
    """chunk_method=parent_child 时 knowledge_chunks INSERT 携带 parent_chunk_index"""
    inserts = []

    async def fake_insert(sql, params):
        inserts.append((sql, params))
        return 1

    async def fake_write(sql, params=None):
        return 1

    async def fake_index(*args, **kwargs):
        return None

    async def fake_read(sql, params=None):
        return []

    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    sentence = "这是用于测试父子分块写入的一个标准句子。"
    content = sentence * 100

    asyncio.run(knowledge_service.create_document(
        1, 1, "退货流程", content, category="采购", chunk_method="parent_child",
    ))

    # 文档 INSERT 落库 chunk_method
    doc_insert = next((p for sql, p in inserts if "knowledge_documents" in sql), None)
    assert doc_insert is not None, "应存在 knowledge_documents INSERT"
    assert doc_insert["chunk_method"] == "parent_child"

    # 切片 INSERT 全部携带 parent_chunk_index（SQL 列 + 参数 pci）
    chunk_inserts = [(sql, p) for sql, p in inserts if "knowledge_chunks" in sql]
    assert chunk_inserts, "应存在 knowledge_chunks INSERT"
    for sql, p in chunk_inserts:
        assert "parent_chunk_index" in sql, "切片 INSERT SQL 必须携带 parent_chunk_index 列"
        assert "pci" in p, "切片 INSERT 参数必须携带 pci（parent_chunk_index 值）"
        assert "ci" in p
        assert "content" in p

    # 存在父块（-1）与子块（>=0）
    parent_indexes = [p["pci"] for _, p in chunk_inserts]
    assert any(pi == -1 for pi in parent_indexes), "应存在顶层父块"
    assert any(pi >= 0 for pi in parent_indexes), "应存在指向父块的子块"


# ============================================================
# update_document / reindex_document：重切块沿用存库 chunk_size
# ============================================================

def test_update_document_uses_stored_chunk_size(monkeypatch):
    """编辑正文重切块时应读存库 chunk_size，而非 settings 默认"""
    captured = {}

    async def fake_read(sql, params=None):
        return [{"id": 5, "title": "标题", "category": "分类", "content": "旧正文",
                 "chunk_size": 300, "chunk_method": "paragraph"}]

    def fake_build(content, chunk_size, chunk_method):
        captured["chunk_size"] = chunk_size
        captured["chunk_method"] = chunk_method
        return []

    async def fake_write(sql, params=None):
        return 1

    async def fake_insert(sql, params):
        return 1

    async def fake_delete_milvus(filter_expr):
        return None

    async def fake_index(*args, **kwargs):
        return None

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_build_chunk_rows", fake_build)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_delete_milvus_by_filter", fake_delete_milvus)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    asyncio.run(knowledge_service.update_document(1, 1, 5, content="新正文"))

    assert captured["chunk_size"] == 300, "update_document 应传入存库 chunk_size=300"
    assert captured["chunk_method"] == "paragraph"


def test_reindex_document_uses_stored_chunk_size(monkeypatch):
    """重索引重切块时应读存库 chunk_size，而非 settings 默认"""
    captured = {}

    async def fake_read(sql, params=None):
        return [{"id": 5, "title": "标题", "category": "分类", "content": "正文内容",
                 "chunk_size": 300, "chunk_method": "fixed"}]

    def fake_build(content, chunk_size, chunk_method):
        captured["chunk_size"] = chunk_size
        captured["chunk_method"] = chunk_method
        return [{"chunk_index": 0, "parent_chunk_index": -1, "content": "x", "to_index": True}]

    async def fake_write(sql, params=None):
        return 1

    async def fake_insert(sql, params):
        return 1

    async def fake_delete_milvus(filter_expr):
        return None

    async def fake_index(*args, **kwargs):
        return None

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_build_chunk_rows", fake_build)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_delete_milvus_by_filter", fake_delete_milvus)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    result = asyncio.run(knowledge_service.reindex_document(1, 1, 5))

    assert result is True
    assert captured["chunk_size"] == 300, "reindex_document 应传入存库 chunk_size=300"
    assert captured["chunk_method"] == "fixed"


# ============================================================
# _index_doc_chunks：只对 to_index=True 的块向量化
# ============================================================

def test_index_doc_chunks_skips_parent_blocks(monkeypatch):
    """父块（to_index=False）不向量化，子块（to_index=True）向量化并 upsert"""
    embedded = []

    async def fake_embedding(text, dim):
        embedded.append(text)
        return [0.1] * dim

    upserted = []

    class FakeClient:
        def upsert(self, collection_name=None, data=None, **kwargs):
            upserted.extend(data)

    async def fake_write(sql, params=None):
        return 1

    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", lambda: True)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)

    chunks = [
        {"chunk_index": 0, "parent_chunk_index": -1, "content": "父块内容", "to_index": False},
        {"chunk_index": 1, "parent_chunk_index": 0, "content": "子块一", "to_index": True},
        {"chunk_index": 2, "parent_chunk_index": 0, "content": "子块二", "to_index": True},
    ]

    asyncio.run(knowledge_service._index_doc_chunks(1, 1, 5, "标题", "分类", chunks))

    # 只对 to_index=True 的两块向量化
    assert embedded == ["子块一", "子块二"], "父块不应参与向量化"

    # vector_id 使用全局 chunk_index，且只 upsert 子块
    assert [u["pk"] for u in upserted] == ["doc:1:5:1", "doc:1:5:2"]
    assert [u["chunk_index"] for u in upserted] == [1, 2]
