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
    assert "INSERT INTO user_profile" in captured["sql"]
    assert "ON DUPLICATE KEY UPDATE" in captured["sql"]
    assert captured["params"]["tenant_id"] == 1
    assert captured["params"]["user_id"] == 5
    assert captured["params"]["department"] == "采购部"
    assert captured["params"]["role_name"] == "采购员"


def test_upsert_profile_noop_when_empty(monkeypatch):
    called = []
    async def fake_write(sql, params=None):
        called.append(1)
    monkeypatch.setattr(user_profile_service, "_execute_write", fake_write)

    result = asyncio.run(user_profile_service.upsert_profile(1, 5))
    assert result == {"status": "noop"}
    assert called == []
