"""文件夹归属校验与 FAQ folder_id 写入测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import knowledge_service


def test_create_document_rejects_invalid_folder(monkeypatch):
    async def fake_read(sql, params=None):
        return []  # folder 不存在
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    async def _run():
        await knowledge_service.create_document(1, 1, "标题", "正文", folder_id=99)
    try:
        asyncio.run(_run())
        assert False, "应抛 ValueError"
    except ValueError as e:
        assert "文件夹不存在" in str(e)


def test_create_document_accepts_valid_folder(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return [{"id": 99}]
    async def fake_insert(sql, params):
        if "sql" not in captured:
            captured["sql"] = sql
            captured["params"] = params
        return 1
    async def fake_write(sql, params=None):
        return 1
    async def fake_index(*a, **k):
        return None
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    asyncio.run(knowledge_service.create_document(1, 1, "标题", "正文", folder_id=99))
    assert captured["params"]["folder_id"] == 99


def test_update_document_rejects_invalid_folder(monkeypatch):
    async def fake_get(tid, kid, did):
        return {"id": 1, "kb_id": 1, "title": "t", "content": "c"}
    async def fake_read(sql, params=None):
        return []
    monkeypatch.setattr(knowledge_service, "get_document", fake_get)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    async def _run():
        await knowledge_service.update_document(1, 1, 1, folder_id=99)
    try:
        asyncio.run(_run())
        assert False, "应抛 ValueError"
    except ValueError as e:
        assert "文件夹不存在" in str(e)


def test_create_faq_writes_folder_id(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return [{"id": 3}]
    async def fake_insert(sql, params):
        captured["sql"] = sql
        captured["params"] = params
        return 1
    async def fake_index(*a, **k):
        return None
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_index_faq", fake_index)

    asyncio.run(knowledge_service.create_faq(1, 1, "问", "答", folder_id=3))
    assert captured["params"]["folder_id"] == 3


def test_create_faq_rejects_invalid_folder(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    async def _run():
        await knowledge_service.create_faq(1, 1, "问", "答", folder_id=99)
    try:
        asyncio.run(_run())
        assert False, "应抛 ValueError"
    except ValueError as e:
        assert "文件夹不存在" in str(e)
