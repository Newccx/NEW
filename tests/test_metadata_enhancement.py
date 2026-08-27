"""知识库元数据补齐单元测试（monkeypatch 隔离 DB）

验证 list 接口 SQL 含 chunk_count 子查询 / sys_user JOIN 取 real_name，
以及 create_base/update_base/update_faq 写入 updated_by。
"""

import asyncio

from app.services import knowledge_service
from app.services import faq_cache


def _fake_read_with_capture(captured, count_value=0):
    """构造 _execute_read 假实现：收集 SQL，COUNT 查询返回 [{"c": n}]，其余返回空列表。"""
    async def fake_read(sql, params=None):
        captured.append(sql)
        if "COUNT(*)" in sql:
            return [{"c": count_value}]
        return []
    return fake_read


# ─────────────────────── list 接口返回增强 ───────────────────────


def test_list_bases_sql_contains_chunk_count_and_user_names(monkeypatch):
    """list_bases SQL 含 chunk_count 子查询 + sys_user JOIN + created_by_name/updated_by_name"""
    captured = []
    monkeypatch.setattr(knowledge_service, "_execute_read", _fake_read_with_capture(captured))
    asyncio.run(knowledge_service.list_bases(1))
    sql = captured[0]
    assert "chunk_count" in sql
    assert "knowledge_chunks" in sql
    assert "created_by_name" in sql
    assert "updated_by_name" in sql
    assert "sys_user" in sql


def test_list_documents_sql_contains_metadata(monkeypatch):
    """list_documents SQL 补 folder_id/file_type/chunk_method/chunk_size/updated_by + chunk_count + sys_user JOIN"""
    captured = []
    monkeypatch.setattr(knowledge_service, "_execute_read", _fake_read_with_capture(captured))
    asyncio.run(knowledge_service.list_documents(1, 1))
    items_sql = [s for s in captured if "chunk_count" in s][0]
    for col in ("folder_id", "file_type", "chunk_method", "chunk_size", "updated_by"):
        assert col in items_sql
    assert "updated_by_name" in items_sql
    assert "sys_user" in items_sql


def test_list_faqs_sql_contains_metadata(monkeypatch):
    """list_faqs SQL 补 folder_id/updated_by + sys_user JOIN + updated_by_name"""
    captured = []
    monkeypatch.setattr(knowledge_service, "_execute_read", _fake_read_with_capture(captured))
    asyncio.run(knowledge_service.list_faqs(1, 1))
    items_sql = [s for s in captured if "alias_count" in s][0]
    assert "folder_id" in items_sql
    assert "updated_by" in items_sql
    assert "updated_by_name" in items_sql
    assert "sys_user" in items_sql


# ─────────────────────── 写 updated_by ───────────────────────


def test_update_base_writes_updated_by(monkeypatch):
    """update_base 传 updated_by 后 SQL SET 含 updated_by"""
    captured = {}

    async def fake_write(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    async def fake_get_base(tid, kid):
        return {"id": kid}

    monkeypatch.setattr(knowledge_service, "get_base", fake_get_base)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    asyncio.run(knowledge_service.update_base(1, 1, name="新名称", updated_by=7))
    assert "updated_by" in captured["params"]
    assert captured["params"]["updated_by"] == 7
    assert "updated_by" in captured["sql"]


def test_update_faq_writes_updated_by(monkeypatch):
    """update_faq 传 updated_by 后 SQL SET 含 updated_by"""
    captured = {}

    async def fake_write(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    async def fake_get_faq(tid, kid, fid):
        return {"id": fid, "question": "q", "answer": "a", "category": ""}

    async def fake_invalidate(tid, kid, fid):
        return None

    async def fake_index(*args, **kwargs):
        return None

    monkeypatch.setattr(knowledge_service, "get_faq", fake_get_faq)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_index_faq", fake_index)
    monkeypatch.setattr(faq_cache, "invalidate_faq", fake_invalidate)
    asyncio.run(knowledge_service.update_faq(1, 1, 1, category="新分类", updated_by=7))
    assert "updated_by" in captured["params"]
    assert captured["params"]["updated_by"] == 7
    assert "updated_by" in captured["sql"]


def test_create_base_inserts_updated_by(monkeypatch):
    """create_base INSERT 含 updated_by（= created_by）"""
    captured = {}

    async def fake_read(sql, params=None):
        return []  # 无同名知识库

    async def fake_insert(sql, params):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    asyncio.run(knowledge_service.create_base(1, "采购知识库", created_by=5))
    assert "updated_by" in captured["sql"]
    assert captured["params"]["created_by"] == 5
    # updated_by 值 = created_by（复用 :created_by 绑定）
    assert captured["sql"].count(":created_by") == 2
