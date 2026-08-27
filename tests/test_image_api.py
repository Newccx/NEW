"""图片 API 测试（monkeypatch service + 真实 JWT）"""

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


def test_upload_image(monkeypatch):
    from app.routers import knowledge
    async def fake_create(tid, kid, data, mime_type="image/jpeg", caption="", folder_id=0,
                          doc_id=None, origin="upload", created_by=None):
        return {"image_id": 3, "duplicated": False}
    monkeypatch.setattr(knowledge.knowledge_service, "create_image", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/images",
                      files={"file": ("a.png", b"\x89PNG", "image/png")},
                      data={"caption": "采购单"},
                      headers=_admin_headers())
    assert res.status_code == 200
    assert res.json()["image_id"] == 3


def test_search_images_text(monkeypatch):
    from app.routers import knowledge
    async def fake_search(tid, kb_ids=None, query="", image_base64="", image_mime="image/jpeg",
                          mode="text_to_image", top_k=5):
        return {"status": "ok", "chunks": [{"source_type": "image", "content": "采购单"}]}
    monkeypatch.setattr(knowledge.knowledge_service, "search_images", fake_search)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/images/search",
                      data={"mode": "text_to_image", "query": "采购单"},
                      headers=_admin_headers())
    assert res.status_code == 200
    assert res.json()["chunks"][0]["source_type"] == "image"
