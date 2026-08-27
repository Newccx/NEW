"""溯源辅助函数单元测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import knowledge_service


def test_folder_path_root_returns_empty(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    assert asyncio.run(knowledge_service._folder_path(1, 0)) == ""


def test_folder_path_builds_nested(monkeypatch):
    rows = {
        1: {"parent_id": 0, "name": "采购"},
        2: {"parent_id": 1, "name": "退货"},
    }
    async def fake_read(sql, params=None):
        fid = params["fid"]
        return [rows[fid]] if fid in rows else []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    assert asyncio.run(knowledge_service._folder_path(1, 2)) == "采购/退货"


def test_resolve_source_meta_for_doc(monkeypatch):
    async def fake_read(sql, params=None):
        if "knowledge_documents" in sql:
            return [{"file_type": "docx", "file_name": "退货.docx", "folder_id": 2}]
        if "knowledge_folders" in sql:
            return [{"parent_id": 1, "name": "退货"}]
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "doc", "source_id": 5}
    result = asyncio.run(knowledge_service._resolve_source_meta(1, chunk))
    assert result["file_type"] == "docx"
    assert result["file_name"] == "退货.docx"


def test_resolve_source_meta_for_faq(monkeypatch):
    async def fake_read(sql, params=None):
        if "faq_pairs" in sql:
            return [{"folder_id": 0}]
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    chunk = {"source_type": "faq", "source_id": 3}
    result = asyncio.run(knowledge_service._resolve_source_meta(1, chunk))
    assert result["file_type"] == ""
    assert result["folder_path"] == ""
