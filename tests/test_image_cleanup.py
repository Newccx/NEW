"""图片删除级联单元测试（monkeypatch 隔离 DB/Milvus）"""

import asyncio
from app.services import knowledge_service


def test_delete_folder_blocks_with_images(monkeypatch):
    async def fake_read(sql, params=None):
        if "knowledge_images" in sql:
            return [{"id": 1}]
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "图片" in result["reason"]


def test_delete_document_cleans_images(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        if "SELECT id, file_path FROM knowledge_images" in sql:
            return [{"id": 5, "file_path": "1/1/abc.jpg"}]
        return []
    async def fake_write(sql, params=None):
        captured.setdefault("write_sqls", []).append(sql)
        return 1
    async def fake_delete_milvus(filter_expr):
        captured["milvus_filter"] = captured.get("milvus_filter", "") + filter_expr + " "
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_delete_milvus_by_filter", fake_delete_milvus)
    monkeypatch.setattr(knowledge_service.os, "path", __import__("posixpath"))

    asyncio.run(knowledge_service.delete_document(1, 1, 1))
    assert any("knowledge_images" in s for s in captured["write_sqls"])
    assert "source_type == 'image'" in captured["milvus_filter"]
