"""图片 service 单元测试（monkeypatch 隔离 DB/Milvus/文件系统）"""

import asyncio
from app.services import knowledge_service


def test_mime_ext_mapping():
    assert knowledge_service._mime_ext("image/jpeg") == ".jpg"
    assert knowledge_service._mime_ext("image/png") == ".png"
    assert knowledge_service._mime_ext("image/webp") == ".webp"
    assert knowledge_service._mime_ext("application/octet-stream") == ".jpg"  # 兜底


def test_create_image_deduplicates(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 99}]  # 已存在
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.create_image(1, 1, b"imgdata"))
    assert result == {"image_id": 99, "duplicated": True}


def test_create_image_inserts_and_indexes(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return []  # 未存在
    async def fake_insert(sql, params):
        captured["insert_sql"] = sql
        captured["insert_params"] = params
        return 7
    async def fake_write(sql, params=None):
        return 1
    async def fake_save(tid, kid, h, ext, data):
        return f"{tid}/{kid}/{h}{ext}"
    async def fake_index(tid, kid, iid, data, mime, caption):
        captured["indexed"] = iid
    async def fake_validate_folder(tid, kid, fid):
        return True

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_save_image_file", fake_save)
    monkeypatch.setattr(knowledge_service, "_index_image", fake_index)
    monkeypatch.setattr(knowledge_service, "_validate_folder", fake_validate_folder)

    result = asyncio.run(knowledge_service.create_image(
        1, 1, b"imgdata", mime_type="image/png", caption="采购单截图", folder_id=3,
    ))
    assert result == {"image_id": 7, "duplicated": False}
    assert captured["insert_params"]["folder_id"] == 3
    assert captured["insert_params"]["caption"] == "采购单截图"
    assert captured["indexed"] == 7


def test_create_image_rejects_invalid_folder(monkeypatch):
    async def fake_validate_folder(tid, kid, fid):
        return False
    monkeypatch.setattr(knowledge_service, "_validate_folder", fake_validate_folder)

    try:
        asyncio.run(knowledge_service.create_image(1, 1, b"imgdata", folder_id=3))
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "文件夹不存在" in str(e)


def test_list_images_returns_items(monkeypatch):
    async def fake_read(sql, params=None):
        if "COUNT(*)" in sql:
            return [{"c": 1}]
        return [{"id": 1, "file_path": "1/1/a.jpg", "caption": "采购单", "index_status": "indexed"}]
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.list_images(1, 1))
    assert result["total"] == 1
    assert result["items"][0]["caption"] == "采购单"
    assert result["items"][0]["file_path"] == "1/1/a.jpg"


def test_list_images_filters_by_folder(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        if "COUNT(*)" in sql:
            return [{"c": 0}]
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    asyncio.run(knowledge_service.list_images(1, 1, folder_id=3))
    assert "folder_id = :fid" in captured["sql"]
    assert captured["params"]["fid"] == 3


def test_delete_image_removes_row_and_file(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return [{"id": 5, "file_path": "1/1/abc.jpg"}]
    async def fake_write(sql, params=None):
        captured["write_sql"] = sql
        return 1
    async def fake_delete_milvus(filter_expr):
        captured["milvus_filter"] = filter_expr
    def fake_remove(path):
        captured["removed"] = path
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_delete_milvus_by_filter", fake_delete_milvus)
    monkeypatch.setattr(knowledge_service.os, "remove", fake_remove)

    result = asyncio.run(knowledge_service.delete_image(1, 1, 5))
    assert result is True
    assert "DELETE FROM knowledge_images" in captured["write_sql"]
    assert "source_type == 'image'" in captured["milvus_filter"]
    assert captured["removed"].replace("\\", "/").endswith("1/1/abc.jpg")


def test_delete_image_returns_false_when_missing(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_image(1, 1, 999))
    assert result is False
