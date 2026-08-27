# 知识库数据模型与检索链路增强 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为第三代多租户知识库补齐文件夹树、文档元数据、用户画像三套数据模型，改造检索链路加入 rerank 精排与溯源引用，并实现 FAQ 月度热点淘汰。

**Architecture:** 沿用"MySQL 事实源 + Milvus/Redis 可重建索引"分层。数据模型层新增 `knowledge_folders`、`user_profile` 表与文档元数据列；检索层在 `knowledge_service.search()` 内做 Milvus 粗召回 → rerank 精排 → 反查 MySQL 溯源；FAQ 淘汰复用现有 APScheduler `AsyncIOScheduler` 加月度 cron。

**Tech Stack:** FastAPI + SQLAlchemy(async) + Milvus(pymilvus) + Redis + httpx + APScheduler

## Global Constraints

- 所有 CRUD 的 SQL WHERE 必须同时携带 `tenant_id`（租户隔离），绝不允许只按主键 id 操作。
- `tenant_id` 一律取自 JWT（`user_info["tenant_id"]`），绝不接受请求体传入。
- Milvus / Redis / rerank 均 `try/except` 降级，绝不抛异常中断主链路；MySQL 是唯一事实源。
- 代码注释、日志、文档、测试断言信息全部中文；变量/函数名英文。
- 幂等 SQL 迁移脚本模式：`CREATE TABLE IF NOT EXISTS` + `information_schema.COLUMNS` 检查 + `ALTER ... ADD COLUMN`（参考 `scripts/init_config_center.sql`）。
- 单元测试沿用 `monkeypatch` 隔离 DB/Milvus/Redis 依赖，不连真实服务；async 函数测试用 `asyncio.run()` 包装（不引入 pytest-asyncio）。

---

### Task 1: 数据库迁移脚本（文件夹表 + 用户画像表 + 文档/FAQ 加列）

**Files:**
- Create: `scripts/init_knowledge_enhancement.sql`

**Interfaces:**
- Produces: MySQL 表 `knowledge_folders`、`user_profile`；`knowledge_documents` 新增列 `folder_id`/`file_type`/`chunk_size`/`chunk_method`/`file_path`/`updated_by`；`faq_pairs` 新增列 `folder_id`。后续 Task 2/4/5 依赖这些表与列存在。

- [ ] **Step 1: 写迁移脚本**

新建 `scripts/init_knowledge_enhancement.sql`，全部幂等：

```sql
-- ============================================================
-- 知识库增强 数据层迁移脚本
-- 设计文档 §7（数据模型与元数据）
-- 全部幂等：CREATE TABLE IF NOT EXISTS / information_schema 检查 + ALTER
-- ============================================================

-- (1) 文件夹树表
CREATE TABLE IF NOT EXISTS knowledge_folders (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id  BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    kb_id      BIGINT UNSIGNED NOT NULL COMMENT '知识库ID',
    parent_id  BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '父文件夹ID，0=根级',
    name       VARCHAR(100) NOT NULL COMMENT '文件夹名称',
    sort_order INT NOT NULL DEFAULT 0 COMMENT '排序权重',
    created_by BIGINT UNSIGNED NULL COMMENT '创建人ID',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_kb_parent_name (tenant_id, kb_id, parent_id, name),
    INDEX idx_tenant_kb_parent (tenant_id, kb_id, parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库文件夹树表';

-- (2) 用户画像表
CREATE TABLE IF NOT EXISTS user_profile (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id  BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    user_id    BIGINT UNSIGNED NOT NULL COMMENT '用户ID',
    department VARCHAR(100) DEFAULT '' COMMENT '部门',
    role_name  VARCHAR(100) DEFAULT '' COMMENT '角色名',
    interests  JSON COMMENT '关注业务领域，如 ["采购","库存"]',
    profile    JSON COMMENT '扩展画像（灵活字段）',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_user (tenant_id, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户画像表';

-- (3) knowledge_documents 幂等加列
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'folder_id');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN folder_id BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''所属文件夹'' AFTER category',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'file_type');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN file_type VARCHAR(20) DEFAULT '''' COMMENT ''文件类型：text/txt/md/docx/pdf/image'' AFTER source_type',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'chunk_size');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN chunk_size INT NOT NULL DEFAULT 0 COMMENT ''分块目标大小（字）'' AFTER file_type',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'chunk_method');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN chunk_method VARCHAR(20) NOT NULL DEFAULT ''paragraph'' COMMENT ''分块方式：paragraph'' AFTER chunk_size',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'file_path');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN file_path VARCHAR(500) DEFAULT '''' COMMENT ''原始文件系统相对路径'' AFTER file_name',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'updated_by');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN updated_by BIGINT UNSIGNED NULL COMMENT ''更新人ID'' AFTER created_by',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (4) faq_pairs 幂等加列
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'faq_pairs' AND COLUMN_NAME = 'folder_id');
SET @sql := IF(@col = 0,
    'ALTER TABLE faq_pairs ADD COLUMN folder_id BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''所属文件夹'' AFTER category',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
```

- [ ] **Step 2: 验证幂等（执行两次不报错）**

Run: 在目标 MySQL（`docker exec -i wms-mysql mysql -u wms -p... wms`）执行脚本两次
Expected: 第一次建表/加列成功，第二次因 `IF NOT EXISTS` / `@col=0` 判断跳过，无报错

- [ ] **Step 3: 验证表结构**

Run: `SHOW COLUMNS FROM knowledge_documents; SHOW COLUMNS FROM faq_pairs; SHOW TABLES LIKE 'knowledge_folders';`
Expected: `knowledge_documents` 含 `folder_id/file_type/chunk_size/chunk_method/file_path/updated_by`；`faq_pairs` 含 `folder_id`；`knowledge_folders`、`user_profile` 表存在

- [ ] **Step 4: Commit**

```bash
git add scripts/init_knowledge_enhancement.sql
git commit -m "feat: 新增知识库文件夹/用户画像表与文档元数据迁移脚本"
```

---

### Task 2: 文件夹 service 层 CRUD

**Files:**
- Modify: `app/services/knowledge_service.py`（在"分类"section 之前新增"文件夹"section）
- Test: `tests/test_knowledge_folders.py`

**Interfaces:**
- Consumes: `_execute_read` / `_execute_write` / `_insert_get_id`（同文件已有）；表 `knowledge_folders`（Task 1）
- Produces: `list_folders(tenant_id, kb_id) -> list[dict]`、`create_folder(tenant_id, kb_id, name, parent_id=0, created_by=None) -> dict`、`update_folder(tenant_id, kb_id, folder_id, name=None) -> bool`、`delete_folder(tenant_id, kb_id, folder_id) -> dict`（`{"deleted": bool, "reason": str}`）。Task 3 的 router 依赖这些函数。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_knowledge_folders.py`：

```python
"""知识库文件夹 service 单元测试（monkeypatch 隔离 DB）"""

import asyncio
from app.services import knowledge_service


def test_list_folders_returns_rows(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 1, "parent_id": 0, "name": "采购"}]
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.list_folders(1, 1))
    assert result[0]["name"] == "采购"


def test_create_folder_rejects_empty_name():
    async def _run():
        return await knowledge_service.create_folder(1, 1, "  ")
    try:
        asyncio.run(_run())
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "文件夹名称不能为空" in str(e)


def test_create_folder_rejects_missing_parent(monkeypatch):
    async def fake_read(sql, params=None):
        return []  # 父文件夹不存在
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    async def _run():
        return await knowledge_service.create_folder(1, 1, "子目录", parent_id=99)
    try:
        asyncio.run(_run())
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "父文件夹不存在" in str(e)


def test_create_folder_inserts_and_returns_id(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 5}]  # 父文件夹存在
    async def fake_insert(sql, params):
        return 42
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)

    result = asyncio.run(knowledge_service.create_folder(1, 1, "采购", parent_id=5))
    assert result == {"folder_id": 42}


def test_delete_folder_blocks_with_children(monkeypatch):
    async def fake_read(sql, params=None):
        return [{"id": 1}]  # 有子文件夹
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "子文件夹" in result["reason"]


def test_delete_folder_blocks_with_docs(monkeypatch):
    calls = []

    async def fake_read(sql, params=None):
        calls.append(sql)
        if "knowledge_folders" in sql:
            return []  # 无子文件夹
        if "knowledge_documents" in sql:
            return [{"id": 1}]  # 有文档
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "文档" in result["reason"]


def test_delete_folder_succeeds_when_empty(monkeypatch):
    async def fake_read(sql, params=None):
        return []
    async def fake_write(sql, params=None):
        return 1
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_knowledge_folders.py -v`
Expected: FAIL，报 `AttributeError: module 'app.services.knowledge_service' has no attribute 'list_folders'`

- [ ] **Step 3: 实现文件夹 service**

在 `app/services/knowledge_service.py` 的 `# ─────────────────────── 分类 ───────────────────────` 之前插入：

```python
# ─────────────────────── 文件夹 ───────────────────────


async def list_folders(tenant_id: int, kb_id: int) -> list[dict]:
    """返回该知识库全部文件夹（平铺列表，前端据此组装树）。"""
    rows = await _execute_read(
        "SELECT id, parent_id, name, sort_order, created_at FROM knowledge_folders "
        "WHERE tenant_id = :tid AND kb_id = :kid ORDER BY parent_id, sort_order, id",
        {"tid": tenant_id, "kid": kb_id},
    )
    return rows


async def create_folder(tenant_id: int, kb_id: int, name: str, parent_id: int = 0, created_by=None) -> dict:
    """创建文件夹。name 不能为空；parent_id 非 0 时父文件夹必须存在且同属该知识库。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("文件夹名称不能为空")
    if parent_id:
        parent = await _execute_read(
            "SELECT id FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND id = :pid LIMIT 1",
            {"tid": tenant_id, "kid": kb_id, "pid": parent_id},
        )
        if not parent:
            raise ValueError("父文件夹不存在")
    folder_id = await _insert_get_id(
        "INSERT INTO knowledge_folders (tenant_id, kb_id, parent_id, name, created_by) "
        "VALUES (:tid, :kid, :pid, :name, :created_by)",
        {"tid": tenant_id, "kid": kb_id, "pid": parent_id, "name": name, "created_by": created_by},
    )
    return {"folder_id": folder_id}


async def update_folder(tenant_id: int, kb_id: int, folder_id: int, name=None) -> bool:
    """重命名文件夹。"""
    if not name or not name.strip():
        raise ValueError("文件夹名称不能为空")
    affected = await _execute_write(
        "UPDATE knowledge_folders SET name = :name WHERE tenant_id = :tid AND kb_id = :kid AND id = :fid",
        {"name": name.strip(), "tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    return affected > 0


async def delete_folder(tenant_id: int, kb_id: int, folder_id: int) -> dict:
    """删除文件夹：仅当无子文件夹且无文档/FAQ 时允许。返回 {deleted, reason}。"""
    children = await _execute_read(
        "SELECT id FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND parent_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if children:
        return {"deleted": False, "reason": "存在子文件夹，请先删除子文件夹"}
    doc = await _execute_read(
        "SELECT id FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if doc:
        return {"deleted": False, "reason": "文件夹下存在文档，请先移出"}
    faq = await _execute_read(
        "SELECT id FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if faq:
        return {"deleted": False, "reason": "文件夹下存在 FAQ，请先移出"}
    affected = await _execute_write(
        "DELETE FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND id = :fid",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    return {"deleted": affected > 0, "reason": ""}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_knowledge_folders.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/knowledge_service.py tests/test_knowledge_folders.py
git commit -m "feat: 新增知识库文件夹 service 层 CRUD"
```

---

### Task 3: 文件夹 router 端点

**Files:**
- Modify: `app/routers/knowledge.py`（新增请求模型 + 4 个端点）
- Test: `tests/test_knowledge_folders_api.py`

**Interfaces:**
- Consumes: Task 2 的 `list_folders/create_folder/update_folder/delete_folder`
- Produces: `GET /api/v1/knowledge/bases/{kb_id}/folders`、`POST /api/v1/knowledge/bases/{kb_id}/folders`、`PUT /api/v1/knowledge/bases/{kb_id}/folders/{folder_id}`、`DELETE /api/v1/knowledge/bases/{kb_id}/folders/{folder_id}`

- [ ] **Step 1: 写失败测试**

新建 `tests/test_knowledge_folders_api.py`：

```python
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
    assert res.status_code == 200
    body = res.json()
    assert body["deleted"] is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_knowledge_folders_api.py -v`
Expected: FAIL，`GET /folders` 返回 404（路由不存在）

- [ ] **Step 3: 实现文件夹 router**

在 `app/routers/knowledge.py` 的请求模型区新增：

```python
class FolderCreate(BaseModel):
    name: str
    parent_id: int = 0


class FolderUpdate(BaseModel):
    name: str
```

在 `# ─────────────────────── 分类 / 检索 ───────────────────────` 之前新增：

```python
# ─────────────────────── 文件夹 ───────────────────────


@router.get("/bases/{kb_id}/folders")
async def list_folders(kb_id: int, user_info: dict = Depends(require_knowledge_admin)):
    folders = await knowledge_service.list_folders(user_info["tenant_id"], kb_id)
    return {"status": "ok", "folders": folders}


@router.post("/bases/{kb_id}/folders")
async def create_folder(kb_id: int, body: FolderCreate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        result = await knowledge_service.create_folder(
            user_info["tenant_id"], kb_id, body.name, body.parent_id, created_by=user_info.get("user_id")
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/bases/{kb_id}/folders/{folder_id}")
async def update_folder(kb_id: int, folder_id: int, body: FolderUpdate,
                        user_info: dict = Depends(require_knowledge_admin)):
    try:
        ok = await knowledge_service.update_folder(user_info["tenant_id"], kb_id, folder_id, body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return {"status": "ok", "message": "文件夹已更新"}


@router.delete("/bases/{kb_id}/folders/{folder_id}")
async def delete_folder(kb_id: int, folder_id: int, user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.delete_folder(user_info["tenant_id"], kb_id, folder_id)
    if not result["deleted"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return {"status": "ok", "message": "文件夹已删除"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_knowledge_folders_api.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/routers/knowledge.py tests/test_knowledge_folders_api.py
git commit -m "feat: 新增知识库文件夹管理接口"
```

---

### Task 4: 文档元数据（folder_id/file_type/chunk_size/chunk_method/updated_by）

**Files:**
- Modify: `app/services/knowledge_service.py`（`create_document` / `update_document` 扩展）
- Modify: `app/routers/knowledge.py`（`DocCreate` / `DocUpdate` 模型 + `create_document`/`update_document` 调用点 + `upload_document` 传 file_type）
- Test: `tests/test_document_metadata.py`

**Interfaces:**
- Consumes: 表 `knowledge_documents` 新列（Task 1）
- Produces: `create_document(..., folder_id=0, file_type="", chunk_method="paragraph")` 与 `update_document(..., folder_id=None, file_type=None, updated_by=None)` 新签名；`knowledge_documents` 行写入 chunk_size/chunk_method/updated_by。Task 8 溯源依赖这些列。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_document_metadata.py`：

```python
"""文档元数据单元测试（monkeypatch 隔离 DB，验证 INSERT/UPDATE 携带新列）"""

import asyncio
from app.services import knowledge_service


def test_create_document_inserts_metadata(monkeypatch):
    captured = {}

    async def fake_insert(sql, params):
        captured["sql"] = sql
        captured["params"] = params
        return 1  # doc_id
    async def fake_write(sql, params=None):
        return 1
    async def fake_index(*args, **kwargs):
        return None

    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_index_doc_chunks", fake_index)

    asyncio.run(knowledge_service.create_document(
        1, 1, "退货流程", "正文内容", category="采购",
        source_type="upload", file_name="退货.docx", created_by=9,
        folder_id=3, file_type="docx",
    ))
    assert "chunk_size" in captured["params"]
    assert "chunk_method" in captured["params"]
    assert captured["params"]["folder_id"] == 3
    assert captured["params"]["file_type"] == "docx"
    assert captured["params"]["created_by"] == 9


def test_update_document_records_updated_by(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        return [{"id": 1, "kb_id": 1, "title": "t", "content": "c",
                 "category": "", "tags": "", "status": "active"}]
    async def fake_write(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return 1

    monkeypatch.setattr(knowledge_service, "get_document", lambda tid, kid, did: asyncio.Future())
    async def fake_get(tid, kid, did):
        return {"id": 1, "kb_id": 1, "title": "t", "content": "c", "category": "", "tags": ""}
    monkeypatch.setattr(knowledge_service, "get_document", fake_get)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)

    asyncio.run(knowledge_service.update_document(
        1, 1, 1, folder_id=5, file_type="md", updated_by=12,
    ))
    assert "updated_by" in captured["params"]
    assert captured["params"]["updated_by"] == 12
    assert captured["params"]["folder_id"] == 5
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_document_metadata.py -v`
Expected: FAIL，`create_document` 不接受 `folder_id` 关键字参数（`TypeError`）

- [ ] **Step 3: 实现 create_document 扩展**

将 `create_document` 签名与 INSERT 改为（保留原有行为，新增元数据参数）：

```python
async def create_document(tenant_id: int, kb_id: int, title: str, content: str, category: str = "",
                          tags: str = "", source_type: str = "text", file_name: str = "", created_by=None,
                          folder_id: int = 0, file_type: str = "", chunk_method: str = "paragraph") -> dict:
    title = (title or "").strip()
    if not title or not content:
        raise ValueError("文档标题与正文不能为空")
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    doc_id = await _insert_get_id(
        """
        INSERT INTO knowledge_documents (tenant_id, kb_id, folder_id, title, source_type, file_type,
            file_name, content, content_hash, category, tags, chunk_size, chunk_method, status, index_status, created_by)
        VALUES (:tid, :kid, :folder_id, :title, :st, :ft, :fn, :content, :chash, :category, :tags,
            :chunk_size, :chunk_method, 'active', 'pending', :created_by)
        """,
        {"tid": tenant_id, "kid": kb_id, "folder_id": folder_id, "title": title, "st": source_type,
         "ft": file_type, "fn": file_name, "content": content, "chash": content_hash,
         "category": category or "", "tags": tags or "", "chunk_size": settings.knowledge_chunk_size,
         "chunk_method": chunk_method, "created_by": created_by},
    )

    chunks = chunk_text(content, settings.knowledge_chunk_size)
    for i, chunk in enumerate(chunks):
        await _insert_get_id(
            """
            INSERT INTO knowledge_chunks (tenant_id, kb_id, doc_id, chunk_index, content, content_hash, index_status)
            VALUES (:tid, :kid, :doc_id, :ci, :content, :chash, 'pending')
            """,
            {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id, "ci": i,
             "content": chunk, "chash": hashlib.sha256(chunk.encode("utf-8")).hexdigest()},
        )

    await _execute_write(
        "UPDATE knowledge_documents SET index_status = 'indexing' WHERE id = :doc_id AND tenant_id = :tid",
        {"doc_id": doc_id, "tid": tenant_id},
    )
    await _index_doc_chunks(tenant_id, kb_id, doc_id, title, category, chunks)
    return {"doc_id": doc_id}
```

- [ ] **Step 4: 实现 update_document 扩展**

将 `update_document` 签名与 UPDATE 改为：

```python
async def update_document(tenant_id: int, kb_id: int, doc_id: int, title=None, content=None, category=None,
                          tags=None, folder_id=None, file_type=None, updated_by=None) -> dict | None:
    doc = await get_document(tenant_id, kb_id, doc_id)
    if doc is None:
        return None
    sets, params = [], {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id}
    if title is not None and title.strip():
        sets.append("title = :title")
        params["title"] = title.strip()
    if category is not None:
        sets.append("category = :category")
        params["category"] = category
    if tags is not None:
        sets.append("tags = :tags")
        params["tags"] = tags
    if folder_id is not None:
        sets.append("folder_id = :folder_id")
        params["folder_id"] = folder_id
    if file_type is not None:
        sets.append("file_type = :file_type")
        params["file_type"] = file_type
    if updated_by is not None:
        sets.append("updated_by = :updated_by")
        params["updated_by"] = updated_by
    if content is not None:
        sets.append("content = :content")
        params["content"] = content
        sets.append("content_hash = :chash")
        params["chash"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
        sets.append("index_status = 'pending'")
    if sets:
        await _execute_write(
            f"UPDATE knowledge_documents SET {', '.join(sets)} WHERE tenant_id = :tid AND kb_id = :kid AND id = :doc_id",
            params,
        )

    if content is not None:
        # 原文变更 → 删旧切片 + 向量，重切块重索引
        await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'doc' and source_id == {doc_id}")
        await _execute_write("DELETE FROM knowledge_chunks WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id", params)
        chunks = chunk_text(content, settings.knowledge_chunk_size)
        for i, chunk in enumerate(chunks):
            await _insert_get_id(
                """
                INSERT INTO knowledge_chunks (tenant_id, kb_id, doc_id, chunk_index, content, content_hash, index_status)
                VALUES (:tid, :kid, :doc_id, :ci, :content, :chash, 'pending')
                """,
                {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id, "ci": i,
                 "content": chunk, "chash": hashlib.sha256(chunk.encode("utf-8")).hexdigest()},
            )
        await _execute_write(
            "UPDATE knowledge_documents SET index_status = 'indexing' WHERE id = :doc_id AND tenant_id = :tid",
            {"doc_id": doc_id, "tid": tenant_id},
        )
        await _index_doc_chunks(tenant_id, kb_id, doc_id, doc.get("title", ""), doc.get("category", ""), chunks)

    return await get_document(tenant_id, kb_id, doc_id)
```

- [ ] **Step 5: 更新 router 模型与调用点**

在 `app/routers/knowledge.py` 修改 `DocCreate` / `DocUpdate`：

```python
class DocCreate(BaseModel):
    title: str
    content: str
    category: str = ""
    tags: str = ""
    folder_id: int = 0
    file_type: str = ""
    chunk_method: str = "paragraph"


class DocUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[str] = None
    folder_id: Optional[int] = None
    file_type: Optional[str] = None
```

`create_document` 端点调用改为：

```python
        result = await knowledge_service.create_document(
            user_info["tenant_id"], kb_id, body.title, body.content,
            body.category, body.tags, source_type="text", created_by=user_info.get("user_id"),
            folder_id=body.folder_id, file_type=body.file_type, chunk_method=body.chunk_method,
        )
```

`upload_document` 端点调用改为（传递 file_type 为去点后缀）：

```python
        result = await knowledge_service.create_document(
            user_info["tenant_id"], kb_id, title, content,
            category, "", source_type="upload", file_name=filename, created_by=user_info.get("user_id"),
            file_type=ext.lstrip("."),
        )
```

`update_document` 端点调用改为：

```python
    doc = await knowledge_service.update_document(
        user_info["tenant_id"], kb_id, doc_id, body.title, body.content, body.category, body.tags,
        body.folder_id, body.file_type, user_info.get("user_id"),
    )
```

- [ ] **Step 6: 运行测试确认通过**

Run: `pytest tests/test_document_metadata.py -v`
Expected: 全部 PASS

- [ ] **Step 7: 运行回归（确保既有知识库测试不破坏）**

Run: `pytest tests/test_knowledge_service.py tests/test_knowledge_folders_api.py -v`
Expected: 全部 PASS

- [ ] **Step 8: Commit**

```bash
git add app/services/knowledge_service.py app/routers/knowledge.py tests/test_document_metadata.py
git commit -m "feat: 文档支持文件夹/文件类型/分块方式元数据与更新人记录"
```

---

### Task 5: 用户画像 service

**Files:**
- Create: `app/services/user_profile_service.py`
- Test: `tests/test_user_profile_service.py`

**Interfaces:**
- Consumes: 表 `user_profile`（Task 1）；复用 `knowledge_service._execute_read` / `_execute_write`（模块级 DB 辅助）
- Produces: `get_profile(tenant_id, user_id) -> dict | None`、`upsert_profile(tenant_id, user_id, department=None, role_name=None, interests=None, profile=None) -> dict`。Plan 3（ERP 登录同步）依赖 `upsert_profile`。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_user_profile_service.py`：

```python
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_user_profile_service.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'app.services.user_profile_service'`

- [ ] **Step 3: 实现用户画像 service**

新建 `app/services/user_profile_service.py`：

```python
"""用户画像服务

用户画像（结构化事实：部门/角色/关注领域）与 user_preferences（行为偏好）区分，
本模块只负责 user_profile 表的读写。复用 knowledge_service 的通用 DB 辅助函数，
避免重复实现连接管理。
"""

import json
import logging

from app.services.knowledge_service import _execute_read, _execute_write

logger = logging.getLogger(__name__)


async def get_profile(tenant_id: int, user_id: int) -> dict | None:
    """读取用户画像；不存在返回 None。"""
    rows = await _execute_read(
        "SELECT tenant_id, user_id, department, role_name, interests, profile "
        "FROM user_profile WHERE tenant_id = :tid AND user_id = :uid LIMIT 1",
        {"tid": tenant_id, "uid": user_id},
    )
    if not rows:
        return None
    row = rows[0]
    # JSON 字段反序列化，失败时返回空结构
    for key in ("interests", "profile"):
        raw = row.get(key)
        if raw and isinstance(raw, str):
            try:
                row[key] = json.loads(raw)
            except json.JSONDecodeError:
                row[key] = [] if key == "interests" else {}
    return row


async def upsert_profile(tenant_id: int, user_id: int, department: str | None = None,
                         role_name: str | None = None, interests: list | None = None,
                         profile: dict | None = None) -> dict:
    """写入/更新用户画像（部分更新，仅更新传入字段）。"""
    sets, params = [], {"tid": tenant_id, "uid": user_id}
    if department is not None:
        sets.append("department = :department")
        params["department"] = department
    if role_name is not None:
        sets.append("role_name = :role_name")
        params["role_name"] = role_name
    if interests is not None:
        sets.append("interests = :interests")
        params["interests"] = json.dumps(interests, ensure_ascii=False)
    if profile is not None:
        sets.append("profile = :profile")
        params["profile"] = json.dumps(profile, ensure_ascii=False)
    if not sets:
        return {"status": "noop"}

    # 先尝试更新，无影响行则插入（避免依赖 MySQL ON DUPLICATE KEY 的具体行为）
    affected = await _execute_write(
        f"UPDATE user_profile SET {', '.join(sets)} WHERE tenant_id = :tid AND user_id = :uid",
        params,
    )
    if affected == 0:
        cols = ["tenant_id", "user_id"] + [s.split(" =")[0] for s in sets]
        vals = [f":{c}" for c in cols]
        insert_params = {"tid": tenant_id, "uid": user_id}
        for s in sets:
            key = s.split(" =")[0]
            insert_params[key] = params[key]
        await _execute_write(
            f"INSERT INTO user_profile ({', '.join(cols)}) VALUES ({', '.join(vals)})",
            insert_params,
        )
    return {"status": "ok"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_user_profile_service.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/user_profile_service.py tests/test_user_profile_service.py
git commit -m "feat: 新增用户画像 service 读写"
```

---

### Task 6: rerank 配置 + rerank 函数

**Files:**
- Modify: `app/config.py`（新增 rerank 配置项）
- Modify: `app/tools/embedding.py`（新增 `rerank` 函数）
- Test: `tests/test_rerank.py`

**Interfaces:**
- Consumes: `settings.rerank_api_url` / `settings.rerank_api_key` / `settings.rerank_model`（本 task 新增）
- Produces: `rerank(query: str, documents: list[str]) -> list[float] | None`（返回与 documents 等长分数列表；未配置/失败返回 None 表示降级）。Task 8 的 `search()` 依赖它。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_rerank.py`：

```python
"""rerank 精排函数单元测试（monkeypatch settings / httpx）"""

import asyncio
from app.tools import embedding


def test_rerank_returns_none_when_unconfigured(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "")
    result = asyncio.run(embedding.rerank("查询", ["候选1", "候选2"]))
    assert result is None


def test_rerank_returns_none_when_no_key(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "rerank_api_key", "")
    result = asyncio.run(embedding.rerank("查询", ["候选1"]))
    assert result is None


def test_rerank_parses_scores(monkeypatch):
    monkeypatch.setattr(embedding.settings, "rerank_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "rerank_api_key", "sk")
    monkeypatch.setattr(embedding.settings, "rerank_model", "bge-reranker")

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"results": [
                {"index": 0, "relevance_score": 0.9},
                {"index": 1, "relevance_score": 0.3},
            ]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())

    result = asyncio.run(embedding.rerank("查询", ["候选1", "候选2"]))
    assert result == [0.9, 0.3]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_rerank.py -v`
Expected: FAIL，`AttributeError: module 'app.tools.embedding' has no attribute 'rerank'`

- [ ] **Step 3: 新增 rerank 配置**

在 `app/config.py` 的 Embedding 配置之后新增：

```python
    # Rerank 精排配置（从环境变量读取；未配置时检索自动降级为 Milvus 距离排序）
    rerank_api_url: str = ""  # rerank 模型 API，来源：env RERANK_API_URL
    rerank_api_key: str = ""  # rerank API 密钥，来源：env RERANK_API_KEY（可复用 embedding key）
    rerank_model: str = ""    # rerank 模型名，如 BAAI/bge-reranker-v2-m3
```

- [ ] **Step 4: 实现 rerank 函数**

在 `app/tools/embedding.py` 的 `get_embedding` 之后新增：

```python
async def rerank(query: str, documents: list[str]) -> list[float] | None:
    """调用 Rerank API 对候选文档精排，返回相关性分数（0~1）。

    Args:
        query: 查询文本
        documents: 候选文本列表

    Returns:
        与 documents 等长的分数列表；未配置/调用失败返回 None（调用方据此降级为 Milvus 距离排序）。
    """
    api_url = settings.rerank_api_url
    api_key = settings.rerank_api_key
    model = settings.rerank_model

    if not api_url or not api_key or not documents:
        return None

    try:
        import httpx
        async with httpx.AsyncClient() as client:
            response = await client.post(
                api_url,
                json={"model": model, "query": query, "documents": documents},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
            if response.status_code == 200:
                data = response.json()
                results = sorted(data.get("results", []), key=lambda x: x.get("index", 0))
                scores = [float(item.get("relevance_score", 0.0)) for item in results]
                if len(scores) == len(documents):
                    return scores
            logger.warning(f"Rerank API 返回异常: {response.status_code}")
    except Exception as e:
        logger.warning(f"Rerank API 调用失败: {e}")

    return None
```

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/test_rerank.py -v`
Expected: 全部 PASS

- [ ] **Step 6: Commit**

```bash
git add app/config.py app/tools/embedding.py tests/test_rerank.py
git commit -m "feat: 新增 rerank 精排配置与调用函数"
```

---

### Task 7: 溯源辅助函数（_folder_path + _resolve_source_meta）

**Files:**
- Modify: `app/services/knowledge_service.py`（新增两个内部函数）
- Test: `tests/test_source_traceability.py`

**Interfaces:**
- Consumes: `_execute_read`；表 `knowledge_folders`/`knowledge_documents`/`faq_pairs`（Task 1）
- Produces: `_folder_path(tenant_id, folder_id) -> str`（递归拼接，如 `采购/退货`，根级返回 `""`）、`_resolve_source_meta(tenant_id, chunk) -> dict`（返回 `{"file_type": str, "file_name": str, "folder_path": str}`，原样返回 `chunk` 并挂 `chunk["source"]`）。Task 8 的 `search()` 依赖它们。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_source_traceability.py`：

```python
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_source_traceability.py -v`
Expected: FAIL，`AttributeError: module 'app.services.knowledge_service' has no attribute '_folder_path'`

- [ ] **Step 3: 实现溯源辅助函数**

在 `app/services/knowledge_service.py` 的 `_build_filter` 之前新增：

```python
async def _folder_path(tenant_id: int, folder_id: int) -> str:
    """递归拼接文件夹路径（如 采购/退货）。folder_id=0 返回空字符串。"""
    if not folder_id:
        return ""
    path = []
    fid = folder_id
    seen = set()
    while fid and fid not in seen:
        seen.add(fid)
        rows = await _execute_read(
            "SELECT parent_id, name FROM knowledge_folders WHERE tenant_id = :tid AND id = :fid LIMIT 1",
            {"tid": tenant_id, "fid": fid},
        )
        if not rows:
            break
        path.append(rows[0]["name"])
        fid = rows[0]["parent_id"]
    return "/".join(reversed(path))


async def _resolve_source_meta(tenant_id: int, chunk: dict) -> dict:
    """根据 source_type/source_id 反查 MySQL，补齐引用来源元信息。"""
    source_type = chunk.get("source_type")
    source_id = chunk.get("source_id")
    meta = {"file_type": "", "file_name": "", "folder_path": ""}
    if source_type == "doc":
        rows = await _execute_read(
            "SELECT file_type, file_name, folder_id FROM knowledge_documents WHERE tenant_id = :tid AND id = :sid LIMIT 1",
            {"tid": tenant_id, "sid": source_id},
        )
        if rows:
            meta["file_type"] = rows[0].get("file_type", "")
            meta["file_name"] = rows[0].get("file_name", "")
            meta["folder_path"] = await _folder_path(tenant_id, rows[0].get("folder_id", 0))
    elif source_type == "faq":
        rows = await _execute_read(
            "SELECT folder_id FROM faq_pairs WHERE tenant_id = :tid AND id = :sid LIMIT 1",
            {"tid": tenant_id, "sid": source_id},
        )
        if rows:
            meta["folder_path"] = await _folder_path(tenant_id, rows[0].get("folder_id", 0))
    return meta
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_source_traceability.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/knowledge_service.py tests/test_source_traceability.py
git commit -m "feat: 新增检索溯源辅助函数（文件夹路径拼接与来源元信息反查）"
```

---

### Task 8: search() 改造（粗召回 + rerank 精排 + 溯源）

**Files:**
- Modify: `app/services/knowledge_service.py`（重构 `search()` 的向量召回分支）
- Test: `tests/test_search_rerank.py`

**Interfaces:**
- Consumes: `rerank`（Task 6）、`_resolve_source_meta`（Task 7）、`_build_filter`/`_resolve_kb_ids`（已有）
- Produces: `search()` 返回的 `chunks` 元素新增 `chunk_index`、`source`（引用来源）；`score` 语义在 rerank 可用时为归一化相关性分数，降级时为 Milvus COSINE 距离。`knowledge_agent.py` 只读 `title/content/answer`，兼容不破坏。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_search_rerank.py`：

```python
"""search 检索链路改造单元测试（monkeypatch Milvus/rerank/溯源）"""

import asyncio
from app.services import knowledge_service


def _chunk(src_type, src_id, content, score):
    return {"source_type": src_type, "source_id": src_id, "kb_id": 1,
            "chunk_index": 0, "title": "t", "content": content, "answer": "",
            "category": "", "score": score}


def test_search_uses_rerank_scores_when_available(monkeypatch):
    """rerank 可用时，chunk 按 rerank 分数重排且带 chunk_index/source"""
    async def fake_resolve_kb(tid, kb_ids):
        return [1]
    async def fake_exact(tid, kid, norm):
        return None
    async def fake_embedding(text, dim=1024):
        return [0.1] * dim
    async def fake_rerank(query, docs):
        return [0.9, 0.2]
    async def fake_meta(tid, chunk):
        return {"file_type": "docx", "file_name": "a.docx", "folder_path": "采购"}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, c):
            self._c = c
        def get(self, key, default=None):
            return {"entity": self._c}.get(key, default)

    class FakeResults:
        def __init__(self, chunks):
            self.chunks = chunks
        def __getitem__(self, i):
            return self.chunks

    class FakeClient:
        def search(self, **kwargs):
            raw = [_chunk("doc", 1, "候选A", 0.5), _chunk("doc", 2, "候选B", 0.8)]
            return FakeResults([FakeHit(c) for c in raw])

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve_kb)
    monkeypatch.setattr(knowledge_service, "_faq_exact_recall", fake_exact)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=2))
    chunks = result["chunks"]
    assert len(chunks) == 2
    # rerank 分数 [0.9, 0.2] 对应 [候选A, 候选B]，排序后候选A在前
    assert chunks[0]["content"] == "候选A"
    assert chunks[0]["score"] == 0.9
    assert "chunk_index" in chunks[0]
    assert chunks[0]["source"]["folder_path"] == "采购"


def test_search_falls_back_to_milvus_distance(monkeypatch):
    """rerank 返回 None 时，保持 Milvus 距离排序不报错"""
    async def fake_resolve_kb(tid, kb_ids):
        return [1]
    async def fake_exact(tid, kid, norm):
        return None
    async def fake_embedding(text, dim=1024):
        return [0.1] * dim
    async def fake_rerank(query, docs):
        return None
    async def fake_meta(tid, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, c):
            self._c = c
        def get(self, key, default=None):
            return {"entity": self._c}.get(key, default)

    class FakeResults:
        def __init__(self, chunks):
            self.chunks = chunks
        def __getitem__(self, i):
            return self.chunks

    class FakeClient:
        def search(self, **kwargs):
            raw = [_chunk("doc", 1, "候选A", 0.5), _chunk("doc", 2, "候选B", 0.8)]
            return FakeResults([FakeHit(c) for c in raw])

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve_kb)
    monkeypatch.setattr(knowledge_service, "_faq_exact_recall", fake_exact)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "rerank", fake_rerank)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: FakeClient())

    result = asyncio.run(knowledge_service.search("查询", 1, top_k=2))
    chunks = result["chunks"]
    assert len(chunks) == 2
    # 降级时按 Milvus distance 降序，候选B(0.8)在前
    assert chunks[0]["content"] == "候选B"
    assert chunks[0]["score"] == 0.8
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_search_rerank.py -v`
Expected: FAIL，chunk 缺少 `chunk_index` 与 `source` 字段（断言失败）

- [ ] **Step 3: 重构 search() 向量召回分支**

先将文件顶部 import 由 `from app.tools.embedding import get_embedding` 改为（使 `rerank` 成为模块级名字，测试可 monkeypatch）：

```python
from app.tools.embedding import get_embedding, rerank
```

再将 `search()` 中 `# 2. Milvus 向量召回` 分支替换为（直接使用模块级 `rerank`，不在函数内二次 import）：

```python
    # 2. Milvus 向量粗召回（扩大到 top_k * 2，供 rerank 精排）
    chunks = []
    try:
        vector = await get_embedding(query, settings.milvus_dim)
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        filter_expr = _build_filter(tenant_id, kb_ids, source_type)
        recall_k = max(top_k * 2, top_k)
        results = client.search(
            collection_name=settings.knowledge_milvus_collection,
            data=[vector],
            limit=recall_k,
            filter=filter_expr,
            output_fields=["source_type", "source_id", "kb_id", "chunk_index", "title", "content", "answer", "category"],
        )
        raw_chunks = []
        for hit in results[0]:
            entity = hit.get("entity", {})
            raw_chunks.append({
                "source_type": entity.get("source_type"),
                "source_id": entity.get("source_id"),
                "kb_id": entity.get("kb_id"),
                "chunk_index": entity.get("chunk_index"),
                "title": entity.get("title", ""),
                "content": entity.get("content", ""),
                "answer": entity.get("answer", ""),
                "category": entity.get("category", ""),
                "score": float(hit.get("distance", 0)),
            })

        # 3. rerank 精排（不可用则保留 Milvus 距离排序）
        rerank_scores = await rerank(query, [c["content"] for c in raw_chunks])
        if rerank_scores is not None and len(rerank_scores) == len(raw_chunks):
            for c, s in zip(raw_chunks, rerank_scores):
                c["score"] = s
            raw_chunks.sort(key=lambda c: c["score"], reverse=True)

        # 4. 溯源组装 + 取前 top_k
        top = raw_chunks[:top_k]
        for c in top:
            c["source"] = await _resolve_source_meta(tenant_id, c)
        chunks = top
    except Exception as e:
        logger.warning(f"向量检索失败: {e}")
        chunks = []
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_search_rerank.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 运行回归**

Run: `pytest tests/test_knowledge_service.py tests/test_source_traceability.py tests/test_rerank.py -v`
Expected: 全部 PASS

- [ ] **Step 6: Commit**

```bash
git add app/services/knowledge_service.py tests/test_search_rerank.py
git commit -m "feat: 检索链路加入 rerank 精排与引用来源溯源"
```

---

### Task 9: FAQ 月度热点淘汰

**Files:**
- Modify: `app/services/faq_cache.py`（新增 `previous_month`）
- Modify: `app/services/knowledge_service.py`（新增 `evict_cold_faqs`）
- Modify: `app/tasks/scheduler.py`（`start()` 注册月度 cron + 新增 `_run_faq_eviction`）
- Test: `tests/test_faq_eviction.py`

**Interfaces:**
- Consumes: `faq_cache.get_monthly_hit` / `faq_cache.invalidate_faq`（已有）、`settings.knowledge_faq_hot_threshold`（已有）、`_execute_read`（已有）
- Produces: `faq_cache.previous_month() -> str`（上月 yyyyMM）、`knowledge_service.evict_cold_faqs() -> dict`（`{"evicted": int, "checked": int, "month": str}`）。调度在每月 1 日 03:00 触发。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_faq_eviction.py`：

```python
"""FAQ 月度热点淘汰单元测试（monkeypatch 隔离 DB/Redis）"""

import asyncio
from app.services import knowledge_service
from app.services import faq_cache


def test_previous_month_january(monkeypatch):
    """1 月时上一月为去年 12 月"""
    import datetime as dt
    class FakeDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 15)
    monkeypatch.setattr(faq_cache, "datetime", FakeDateTime)
    assert faq_cache.previous_month() == "202512"


def test_previous_month_normal(monkeypatch):
    """普通月份返回上个月份 yyyyMM"""
    import datetime as dt
    class FakeDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 8, 15)
    monkeypatch.setattr(faq_cache, "datetime", FakeDateTime)
    assert faq_cache.previous_month() == "202607"


def test_evict_cold_faqs_evicts_below_threshold(monkeypatch):
    async def fake_read(sql, params=None):
        return [
            {"tenant_id": 1, "kb_id": 1, "id": 10},
            {"tenant_id": 1, "kb_id": 1, "id": 20},
        ]
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    hits = {10: 3, 20: 50}  # 10 低于阈值(10)，20 高于
    async def fake_get_hit(tid, kid, fid, month=None):
        return hits.get(fid, 0)
    invalidated = []
    async def fake_invalidate(tid, kid, fid):
        invalidated.append(fid)
    monkeypatch.setattr(faq_cache, "get_monthly_hit", fake_get_hit)
    monkeypatch.setattr(faq_cache, "invalidate_faq", fake_invalidate)

    result = asyncio.run(knowledge_service.evict_cold_faqs())
    assert result["evicted"] == 1
    assert invalidated == [10]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_faq_eviction.py -v`
Expected: FAIL，`AttributeError: module 'app.services.knowledge_service' has no attribute 'evict_cold_faqs'`

- [ ] **Step 3: 实现 previous_month**

在 `app/services/faq_cache.py` 的 `current_month` 之后新增：

```python
def previous_month() -> str:
    """返回上个月份字符串 yyyyMM（用于淘汰任务读取上月命中统计）"""
    now = datetime.now()
    if now.month == 1:
        return f"{now.year - 1}12"
    return f"{now.year}{now.month - 1:02d}"
```

- [ ] **Step 4: 实现 evict_cold_faqs**

在 `app/services/knowledge_service.py` 的 `search()` 之后新增：

```python
async def evict_cold_faqs() -> dict:
    """月度 FAQ 热点淘汰：上月命中 < 阈值的 FAQ 降级出热点缓存（MySQL 记录保留）。

    数据分层：只动 Redis 热点缓存，绝不动 MySQL 事实源。
    """
    from app.services import faq_cache
    last_month = faq_cache.previous_month()
    rows = await _execute_read(
        "SELECT tenant_id, kb_id, id FROM faq_pairs WHERE status = 'active'",
    )
    evicted = 0
    for r in rows:
        hits = await faq_cache.get_monthly_hit(r["tenant_id"], r["kb_id"], r["id"], last_month)
        if hits < settings.knowledge_faq_hot_threshold:
            await faq_cache.invalidate_faq(r["tenant_id"], r["kb_id"], r["id"])
            evicted += 1
    logger.info(f"FAQ 热点淘汰完成：检查 {len(rows)} 个，淘汰 {evicted} 个（{last_month}）")
    return {"evicted": evicted, "checked": len(rows), "month": last_month}
```

- [ ] **Step 5: 注册月度 cron**

在 `app/tasks/scheduler.py` 的 `start()` 方法末尾（`logger.info` 加载定时任务之后）新增：

```python
        # 注册知识库 FAQ 月度热点淘汰（每月 1 日 03:00）
        self._scheduler.add_job(
            self._run_faq_eviction, "cron", day=1, hour=3, minute=0,
            id="faq_eviction", replace_existing=True,
        )
```

并在 `TaskScheduler` 类内新增方法：

```python
    async def _run_faq_eviction(self):
        """知识库 FAQ 月度热点淘汰：上月命中低于阈值的 FAQ 降级出热点缓存。"""
        try:
            from app.services import knowledge_service
            result = await knowledge_service.evict_cold_faqs()
            logger.info(f"FAQ 热点淘汰完成: {result}")
        except Exception as e:
            logger.error(f"FAQ 热点淘汰失败: {e}", exc_info=True)
```

- [ ] **Step 6: 运行测试确认通过**

Run: `pytest tests/test_faq_eviction.py -v`
Expected: 全部 PASS

- [ ] **Step 7: 运行回归**

Run: `pytest tests/test_knowledge_folders.py tests/test_task_scheduler.py -v`
Expected: 全部 PASS

- [ ] **Step 8: Commit**

```bash
git add app/services/faq_cache.py app/services/knowledge_service.py app/tasks/scheduler.py tests/test_faq_eviction.py
git commit -m "feat: 新增 FAQ 月度热点淘汰定时任务"
```

---

## 完成验收

全部 9 个 Task 完成后，运行全量回归：

```bash
pytest tests/test_knowledge_service.py tests/test_knowledge_folders.py tests/test_knowledge_folders_api.py tests/test_document_metadata.py tests/test_user_profile_service.py tests/test_rerank.py tests/test_source_traceability.py tests/test_search_rerank.py tests/test_faq_eviction.py tests/test_task_scheduler.py -v
```

预期：全部 PASS，无破坏既有 `test_knowledge_service.py` / `test_knowledge_permission.py`。
