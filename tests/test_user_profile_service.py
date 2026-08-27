"""用户画像 service 单元测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import user_profile_service


def test_get_profile_returns_none_when_empty(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    monkeypatch.setattr(user_profile_service, "_execute_read", fake_read)

    result = asyncio.run(user_profile_service.get_profile(1, 5))
    assert result is None


def test_get_profile_returns_row(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"tenant_id": 1, "user_id": 5, "department": "采购部", "role_name": "采购员"}]
    monkeypatch.setattr(user_profile_service, "_execute_read", fake_read)

    result = asyncio.run(user_profile_service.get_profile(1, 5))
    assert result["department"] == "采购部"


def test_upsert_profile_calls_write(monkeypatch):
    captured = {}
    async def fake_write(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1
    monkeypatch.setattr(user_profile_service, "_execute_write", fake_write)

    asyncio.run(user_profile_service.upsert_profile(1, 5, department="采购部", role_name="采购员"))
    assert "user_profile" in captured["sql"]
    assert captured["params"]["department"] == "采购部"
    assert captured["params"]["role_name"] == "采购员"


def test_upsert_profile_inserts_when_no_row(monkeypatch):
    calls = []
    async def fake_write(sql, params=None):
        calls.append({"sql": sql, "params": params})
        return 0 if len(calls) == 1 else 1  # 第一次 UPDATE 无影响行→0，第二次 INSERT→1
    monkeypatch.setattr(user_profile_service, "_execute_write", fake_write)

    asyncio.run(user_profile_service.upsert_profile(1, 5, department="采购部"))
    assert len(calls) == 2
    assert "INSERT INTO user_profile" in calls[1]["sql"]
    assert "tenant_id" in calls[1]["params"]  # 键是全名而非 tid，验证修复
    assert calls[1]["params"]["tenant_id"] == 1
    assert calls[1]["params"]["department"] == "采购部"
