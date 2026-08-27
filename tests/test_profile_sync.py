"""ERP 登录画像同步单元测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import user_profile_service


def test_sync_from_login_writes_department_and_role(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        if "sys_dept" in sql:
            return [{"name": "采购部"}]
        return []
    async def fake_upsert(tid, uid, department=None, role_name=None, interests=None, profile=None):
        captured["department"] = department
        captured["role_name"] = role_name

    monkeypatch.setattr(user_profile_service, "_execute_read", fake_read)
    monkeypatch.setattr(user_profile_service, "upsert_profile", fake_upsert)

    asyncio.run(user_profile_service.sync_from_login(1, 5, dept_id=3, roles=["ROLE_SALES"]))
    assert captured["department"] == "采购部"
    assert captured["role_name"] == "ROLE_SALES"


def test_sync_from_login_falls_back_to_dept_id(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        raise RuntimeError("sys_dept 表不存在")
    async def fake_upsert(tid, uid, department=None, role_name=None, interests=None, profile=None):
        captured["department"] = department

    monkeypatch.setattr(user_profile_service, "_execute_read", fake_read)
    monkeypatch.setattr(user_profile_service, "upsert_profile", fake_upsert)

    asyncio.run(user_profile_service.sync_from_login(1, 5, dept_id=3, roles=[]))
    assert captured["department"] == "3"  # 降级为 dept_id 字符串


def test_sync_from_login_skips_when_empty(monkeypatch):
    called = []
    async def fake_upsert(tid, uid, department=None, role_name=None, interests=None, profile=None):
        called.append(1)

    monkeypatch.setattr(user_profile_service, "upsert_profile", fake_upsert)

    asyncio.run(user_profile_service.sync_from_login(1, 5, dept_id=None, roles=[]))
    assert called == []  # 无部门无角色 → 不写画像


def test_login_triggers_profile_sync(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.routers import auth as auth_router

    class FakeAuthService:
        async def authenticate(self, username, password):
            return {"user_id": 7, "tenant_id": 1, "username": "zhangsan",
                    "real_name": "张三", "dept_id": 3, "is_super_admin": False, "status": 1}
        async def get_user_permissions(self, uid):
            return {"warehouse_ids": [], "region_ids": [], "customer_ids": [], "product_ids": []}
        async def get_user_roles(self, uid):
            return ["ROLE_SALES"]
        async def get_user_permission_codes(self, uid):
            return ["AI_CHAT"]

    synced = {}
    async def fake_sync(tid, uid, dept_id=None, roles=None):
        synced["dept_id"] = dept_id
        synced["roles"] = roles

    monkeypatch.setattr(auth_router, "auth_service", FakeAuthService())
    monkeypatch.setattr("app.services.user_profile_service.sync_from_login", fake_sync)

    client = TestClient(app)
    res = client.post("/api/v1/auth/login", json={"username": "zhangsan", "password": "x"})
    assert res.status_code == 200
    assert synced.get("dept_id") == 3
    assert synced.get("roles") == ["ROLE_SALES"]
