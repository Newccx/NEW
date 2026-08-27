"""知识库文件夹 API 测试（monkeypatch service + 真实 JWT 绕过鉴权）"""

import asyncio
from fastapi.testclient import TestClient
from app.main import app
from app.gateway.auth import create_access_token


def _admin_headers():
    token = create_access_token({
        "user_id": 1, "tenant_id": 1, "username": "admin",
        "real_name": "管理员", "is_super_admin": True,
        "roles": ["admin"], "permissions": [], "warehouse_ids": [],
        "region_ids": [], "customer_ids": [], "product_ids": [],
    })
    return {"Authorization": f"Bearer {token}"}


def test_list_folders(monkeypatch):
    from app.routers import knowledge
    async def fake_list(tid, kid):
        return [{"id": 1, "parent_id": 0, "name": "采购"}]
    monkeypatch.setattr(knowledge.knowledge_service, "list_folders", fake_list)

    client = TestClient(app)
    res = client.get("/api/v1/knowledge/bases/1/folders", headers=_admin_headers())
    assert res.status_code == 200
    assert res.json()["folders"][0]["name"] == "采购"


def test_create_folder(monkeypatch):
    from app.routers import knowledge
    async def fake_create(tid, kid, name, parent_id=0, created_by=None):
        return {"folder_id": 7}
    monkeypatch.setattr(knowledge.knowledge_service, "create_folder", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/folders", json={"name": "采购", "parent_id": 0},
                      headers=_admin_headers())
    assert res.status_code == 200
    assert res.json()["folder_id"] == 7


def test_delete_folder_blocked(monkeypatch):
    from app.routers import knowledge
    async def fake_delete(tid, kid, fid):
        return {"deleted": False, "reason": "存在子文件夹，请先删除子文件夹"}
    monkeypatch.setattr(knowledge.knowledge_service, "delete_folder", fake_delete)

    client = TestClient(app)
    res = client.delete("/api/v1/knowledge/bases/1/folders/1", headers=_admin_headers())
    assert res.status_code == 400
    assert "子文件夹" in res.json()["detail"]


def test_delete_folder_not_found(monkeypatch):
    from app.routers import knowledge
    async def fake_delete(tid, kid, fid):
        return {"deleted": False, "reason": ""}
    monkeypatch.setattr(knowledge.knowledge_service, "delete_folder", fake_delete)

    client = TestClient(app)
    res = client.delete("/api/v1/knowledge/bases/1/folders/999", headers=_admin_headers())
    assert res.status_code == 404
    assert "文件夹不存在" in res.json()["detail"]
