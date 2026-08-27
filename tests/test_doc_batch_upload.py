"""文档批量上传端点测试（monkeypatch service + 真实 JWT 绕过鉴权）"""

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


def test_upload_batch_calls_create_document_per_item(monkeypatch):
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append({
            "tenant_id": tenant_id, "kb_id": kb_id, "title": title, "content": content,
            "category": category, "source_type": source_type, "file_name": file_name,
            "created_by": created_by, "folder_id": folder_id, "file_type": file_type,
            "chunk_method": chunk_method, "chunk_size": chunk_size,
        })
        return {"doc_id": len(calls)}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "退货流程.md", "content": "正文A", "category": "采购",
             "folder_id": 0, "chunk_method": "paragraph", "chunk_size": 300},
            {"file_name": "供应商.txt", "content": "正文B", "chunk_size": 0},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert len(calls) == 2  # 逐条调用 create_document

    # chunk_size 透传：300 原样传入，0 传 None 走默认
    assert calls[0]["chunk_size"] == 300
    assert calls[1]["chunk_size"] is None

    # 标题去后缀、file_type 去点、created_by=user_id、source_type=upload
    assert calls[0]["title"] == "退货流程"
    assert calls[0]["file_type"] == "md"
    assert calls[0]["source_type"] == "upload"
    assert calls[0]["created_by"] == 1
    assert calls[0]["tenant_id"] == 1
    assert calls[0]["kb_id"] == 1
    assert calls[0]["category"] == "采购"

    assert calls[1]["title"] == "供应商"
    assert calls[1]["file_type"] == "txt"

    # 返回结果逐条带 doc_id / ok
    assert data["results"][0]["ok"] is True
    assert data["results"][0]["doc_id"] == 1
    assert data["results"][1]["ok"] is True
    assert data["results"][1]["doc_id"] == 2


def test_upload_batch_single_failure_not_interrupt(monkeypatch):
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append(title)
        if title == "坏文档":
            raise ValueError("所属文件夹不存在")
        return {"doc_id": len(calls)}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "好文档.txt", "content": "正文A"},
            {"file_name": "坏文档.md", "content": "正文B", "folder_id": 999},
            {"file_name": "又一篇.txt", "content": "正文C"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert len(calls) == 3  # 单条失败仍继续处理后续文件
    assert data["results"][0]["ok"] is True
    assert data["results"][1]["ok"] is False
    assert "文件夹不存在" in data["results"][1]["error"]
    assert data["results"][2]["ok"] is True


def test_upload_batch_empty_filename_rejected(monkeypatch):
    """空文件名（无后缀）应被后缀白名单拒绝，且不调用 create_document"""
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append(title)
        return {"doc_id": 1}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "", "content": "正文"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["results"][0]["ok"] is False
    assert "仅支持 .txt / .md" in data["results"][0]["error"]
    assert len(calls) == 0  # 非法文件名不调 create_document


def test_upload_batch_invalid_suffix_rejected(monkeypatch):
    """非法后缀（.exe）应记入该条 results 的 error，不中断其余合法文件"""
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append(title)
        return {"doc_id": len(calls)}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "evil.exe", "content": "恶意内容"},
            {"file_name": "正常.txt", "content": "正文A"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["results"][0]["ok"] is False
    assert "仅支持 .txt / .md" in data["results"][0]["error"]
    assert data["results"][1]["ok"] is True
    assert len(calls) == 1  # 仅合法文件调 create_document


def test_upload_batch_empty_content_rejected(monkeypatch):
    """空内容应记入该条 results 的 error，不中断其余合法文件"""
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append(title)
        return {"doc_id": len(calls)}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "空.md", "content": ""},
            {"file_name": "正常.txt", "content": "正文A"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["results"][0]["ok"] is False
    assert "文件内容为空" in data["results"][0]["error"]
    assert data["results"][1]["ok"] is True
    assert len(calls) == 1


def test_upload_batch_oversize_rejected(monkeypatch):
    """超大小内容应记入该条 results 的 error，不中断其余合法文件"""
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append(title)
        return {"doc_id": len(calls)}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    from app.config import settings
    max_bytes = settings.knowledge_max_upload_mb * 1024 * 1024
    big_content = "A" * (max_bytes + 1)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "超大.md", "content": big_content},
            {"file_name": "正常.txt", "content": "正文A"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["results"][0]["ok"] is False
    assert "MB 上限" in data["results"][0]["error"]
    assert data["results"][1]["ok"] is True
    assert len(calls) == 1


def test_upload_batch_basename_strips_path(monkeypatch):
    """file_name 含路径成分时，basename 去掉目录，file_type 取纯文件名后缀"""
    from app.routers import knowledge
    calls = []

    async def fake_create(tenant_id, kb_id, title, content, category="", tags="", source_type="text",
                          file_name="", created_by=None, folder_id=0, file_type="", chunk_method="paragraph",
                          chunk_size=None):
        calls.append({"title": title, "file_type": file_type, "file_name": file_name})
        return {"doc_id": 1}

    monkeypatch.setattr(knowledge.knowledge_service, "create_document", fake_create)

    client = TestClient(app)
    res = client.post("/api/v1/knowledge/bases/1/docs/upload-batch", json={
        "files": [
            {"file_name": "../../etc/evil.txt", "content": "正文"},
        ]
    }, headers=_admin_headers())

    assert res.status_code == 200
    data = res.json()
    assert data["results"][0]["ok"] is True
    assert calls[0]["file_name"] == "evil.txt"  # basename 后不含路径
    assert calls[0]["title"] == "evil"
    assert calls[0]["file_type"] == "txt"
