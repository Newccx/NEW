"""知识库文件夹 service 单元测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import knowledge_service


def test_list_folders_returns_rows(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 1, "parent_id": 0, "name": "采购"}]
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.list_folders(1, 1))
    assert result[0]["name"] == "采购"


def test_create_folder_rejects_empty_name():
    async def _run():
        return await knowledge_service.create_folder(1, 1, "  ")
    try:
        asyncio.run(_run())
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "文件夹名称不能为空" in str(e)


def test_create_folder_rejects_missing_parent(monkeypatch):
    async def fake_read(sql, params=None):
        return []  # 父文件夹不存在
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    async def _run():
        return await knowledge_service.create_folder(1, 1, "子目录", parent_id=99)
    try:
        asyncio.run(_run())
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "父文件夹不存在" in str(e)


def test_create_folder_inserts_and_returns_id(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 5}]  # 父文件夹存在
    async def fake_insert(sql, params):
        return 42
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)

    result = asyncio.run(knowledge_service.create_folder(1, 1, "采购", parent_id=5))
    assert result == {"folder_id": 42}


def test_delete_folder_blocks_with_children(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 1}]  # 有子文件夹
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "子文件夹" in result["reason"]


def test_delete_folder_blocks_with_docs(monkeypatch):
    calls = []

    async def fake_read(sql, params=None):
        calls.append(sql)
        if "knowledge_folders" in sql:
            return []  # 无子文件夹
        if "knowledge_documents" in sql:
            return [{"id": 1}]  # 有文档
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "文档" in result["reason"]


def test_delete_folder_succeeds_when_empty(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    async def fake_write(sql, params=None):
        return 1
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is True
