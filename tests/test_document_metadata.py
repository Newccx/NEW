"""文档元数据单元测试（monkeypatch 隔离 DB，验证 INSERT/UPDATE 携带新列）"""

import asyncio
from app.services import knowledge_service


def test_create_document_inserts_metadata(monkeypatch):
    captured = {}

    async def fake_insert(sql, params):
        # 只捕获首次 INSERT（knowledge_documents）；后续 chunks INSERT 会覆盖 captured，需忽略
        if "sql" not in captured:
            captured["sql"] = sql
            captured["params"] = params
        return 1  # doc_id
    async def fake_write(sql, params=None):
        return 1
    async def fake_index(*args, **kwargs):
        return None
    async def fake_read(sql, params=None):
        return [{"id": 3}]  # folder_id=3 存在

    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    asyncio.run(knowledge_service.create_document(
        1, 1, "退货流程", "正文内容", category="采购",
        source_type="upload", file_name="退货.docx", created_by=9,
        folder_id=3, file_type="docx",
    ))
    assert "chunk_size" in captured["params"]
    assert "chunk_method" in captured["params"]
    assert captured["params"]["folder_id"] == 3
    assert captured["params"]["file_type"] == "docx"
    assert captured["params"]["created_by"] == 9


def test_update_document_records_updated_by(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return [{"id": 5}]  # folder_id=5 存在
    async def fake_write(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    monkeypatch.setattr(knowledge_service, "get_document", lambda tid, kid, did: asyncio.Future())
    async def fake_get(tid, kid, did):
        return {"id": 1, "kb_id": 1, "title": "t", "content": "c", "category": "", "tags": ""}
    monkeypatch.setattr(knowledge_service, "get_document", fake_get)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)

    asyncio.run(knowledge_service.update_document(
        1, 1, 1, folder_id=5, file_type="md", updated_by=12,
    ))
    assert "updated_by" in captured["params"]
    assert captured["params"]["updated_by"] == 12
    assert captured["params"]["folder_id"] == 5
