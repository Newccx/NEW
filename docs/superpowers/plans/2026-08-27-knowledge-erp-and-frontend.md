# 知识库 ERP 画像同步与前端增强 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 打通 ERP 登录 → 用户画像同步链路，并把知识库管理页改造成带文件夹树、图片管理与元数据展示的界面。

**Architecture:** 画像同步在登录端点组装 `user_info` 后触发，复用 Plan 1 的 `upsert_profile`；前端沿用 `knowledge.py` 内嵌单页 HTML 模式，改造为「左栏文件夹树 + 文档/FAQ/图片三 Tab + 元数据列」。前端样式需先经 frontend-design 预览确认（用户明确要求）。

**Tech Stack:** FastAPI + SQLAlchemy(async) + 内嵌 HTML/JS 单页前端

## Global Constraints

- `tenant_id` 一律取自 JWT，绝不接受请求体传入；所有 SQL WHERE 携带 `tenant_id`。
- 画像同步失败必须 `try/except` 静默降级，绝不中断登录主链路。
- 前端沿用现有 `knowledge.py` 内嵌 HTML 风格（`var(--brand)` 主题变量、`btn`/`card`/`tab`/`modal` 样式、`api()` 封装、`authHeaders` 注入 token）。
- 前端实现前必须先经 frontend-design 预览确认 UI 样式（用户明确要求），确认后再落成 HTML。
- 代码注释、日志、测试断言信息全部中文。
- 单元测试沿用 `monkeypatch` 隔离依赖；async 函数测试用 `asyncio.run()` 包装。
- 前置依赖：Plan 1 已完成（`user_profile_service.upsert_profile`、文件夹 CRUD 端点）；Plan 2 已完成（图片上传/检索端点）。

---

### Task 1: ERP 登录画像同步

**Files:**
- Modify: `app/services/user_profile_service.py`（新增 `sync_from_login`）
- Modify: `app/routers/auth.py`（`login` 端点调用同步）
- Test: `tests/test_profile_sync.py`

**Interfaces:**
- Consumes: `upsert_profile`（Plan 1）、`auth_service.authenticate`（返回含 `dept_id`）、`auth_service.get_user_roles`（返回 `role_code` 列表）
- Produces: `sync_from_login(tenant_id, user_id, dept_id=None, roles=None) -> None`；`POST /auth/login` 登录成功后自动写入 `user_profile`（department/role_name）。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_profile_sync.py`：

```python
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_profile_sync.py -v`
Expected: FAIL，`AttributeError: module 'app.services.user_profile_service' has no attribute 'sync_from_login'`

- [ ] **Step 3: 实现 sync_from_login**

在 `app/services/user_profile_service.py` 末尾新增：

```python
async def sync_from_login(tenant_id: int, user_id: int, dept_id=None,
                          roles: list[str] | None = None) -> None:
    """ERP 登录时同步用户画像：部门（dept_id → 名称）+ 角色（roles[0]）。

    失败静默降级，绝不中断登录主链路。department 查 sys_dept 失败时退回 dept_id 字符串。
    """
    try:
        department = ""
        if dept_id:
            try:
                rows = await _execute_read(
                    "SELECT name FROM sys_dept WHERE id = :did LIMIT 1", {"did": dept_id},
                )
                department = rows[0]["name"] if rows else str(dept_id)
            except Exception:
                department = str(dept_id)
        role_name = (roles or [""])[0] or ""
        if department or role_name:
            await upsert_profile(tenant_id, user_id, department=department, role_name=role_name)
    except Exception as e:
        logger.warning(f"用户画像同步失败（user={user_id}）: {e}")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_profile_sync.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 修改 login 端点**

在 `app/routers/auth.py` 的 `login` 函数中，组装 `user_info` 之后、签发 JWT 之前新增：

```python
    # 同步用户画像（ERP 登录带出部门/角色；失败静默降级，不影响登录）
    try:
        from app.services import user_profile_service
        await user_profile_service.sync_from_login(
            user_info["tenant_id"], user_id,
            dept_id=user.get("dept_id"), roles=roles,
        )
    except Exception:
        pass
```

- [ ] **Step 6: 写 login 集成测试**

在 `tests/test_profile_sync.py` 末尾追加：

```python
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
```

- [ ] **Step 7: 运行测试确认通过**

Run: `pytest tests/test_profile_sync.py -v`
Expected: 全部 PASS

- [ ] **Step 8: 运行回归**

Run: `pytest tests/test_auth.py tests/test_user_profile_service.py -v`
Expected: 全部 PASS

- [ ] **Step 9: Commit**

```bash
git add app/services/user_profile_service.py app/routers/auth.py tests/test_profile_sync.py
git commit -m "feat: ERP 登录时同步用户画像（部门/角色）"
```

---

### Task 2: 知识库管理页前端增强（文件夹树 + 图片 Tab + 元数据展示）

**Files:**
- Modify: `app/routers/knowledge.py`（`knowledge_page` 的 HTML 改造）
- Test: `tests/test_knowledge_frontend_contract.py`

**Interfaces:**
- Consumes: 文件夹端点（Plan 1）、图片上传/检索端点（Plan 2）、文档元数据字段（Plan 1）
- Produces: `/admin/knowledge` 页面渲染文件夹树（左栏）、图片管理 Tab、文档/FAQ 列表展示元数据列（文件类型/分块大小/分块方式）。

**UI 目标（供 frontend-design 预览）：**
1. 左栏「文件夹树」：根级文件夹 + 可展开子文件夹，点击选中过滤右侧列表；「新建文件夹」按钮。
2. 主栏 Tab 由 3 个增至 4 个：文档管理 / FAQ 管理 / **图片管理** / 知识库设置。
3. 图片 Tab：图片缩略图网格 + 「上传图片」按钮 + 点击大图预览。
4. 文档/FAQ 列表新增「文件夹」「文件类型」「分块」列，展示 `folder_id`/`file_type`/`chunk_size`/`chunk_method` 元数据。

- [ ] **Step 1: 用 frontend-design 预览 UI 并等待确认**

使用 frontend-design skill（或 pen.dev）基于上述「UI 目标」生成知识库管理页的 UI 预览，交由用户确认样式与交互。**用户确认前不落成 HTML**（用户明确要求先预览再修改）。

- [ ] **Step 2: 写契约测试（落成 HTML 前，先失败）**

新建 `tests/test_knowledge_frontend_contract.py`：

```python
"""知识库管理页前端契约测试（源码字符串断言，锁定关键功能元素）"""

from pathlib import Path

KNOWLEDGE_ROUTER = Path("app/routers/knowledge.py").read_text(encoding="utf-8")


def test_folder_tree_present():
    """文件夹树：加载函数 + 树渲染容器"""
    assert "loadFolders" in KNOWLEDGE_ROUTER
    assert "folderTree" in KNOWLEDGE_ROUTER
    assert "data-folder-id" in KNOWLEDGE_ROUTER


def test_image_tab_present():
    """图片 Tab + 上传 + 预览"""
    assert "data-tab=\"images\"" in KNOWLEDGE_ROUTER
    assert "openImageUploadModal" in KNOWLEDGE_ROUTER
    assert "uploadImage" in KNOWLEDGE_ROUTER


def test_doc_metadata_columns_present():
    """文档列表展示文件类型/分块元数据"""
    assert "chunk_size" in KNOWLEDGE_ROUTER
    assert "file_type" in KNOWLEDGE_ROUTER
    assert "folder" in KNOWLEDGE_ROUTER
```

- [ ] **Step 3: 运行契约测试确认失败**

Run: `pytest tests/test_knowledge_frontend_contract.py -v`
Expected: FAIL（`loadFolders` 等标记不存在）

- [ ] **Step 4: 按确认样式落成 HTML**

按用户确认的 UI 样式，改造 `knowledge_page` 返回的 HTML：加入左栏文件夹树、图片 Tab（含上传/预览/网格）、文档/FAQ 列表元数据列。遵循现有 `api()`/`authHeaders()`/`escapeHtml()`/`statusTag()` 封装与 `var(--brand)` 主题。前端逻辑伪代码骨架：

```javascript
// 文件夹树（左栏）
async function loadFolders() {
    const data = await api('/bases/' + kbId + '/folders');
    renderFolderTree(data.folders || []);
}
function renderFolderTree(folders) {
    // 平铺列表按 parent_id 组装树，递归渲染 <div data-folder-id>
    // 根级 parent_id === 0 为顶层节点
}

// 图片 Tab
async function loadImages() {
    const data = await api('/bases/' + kbId + '/images');
    // 网格渲染缩略图 + caption
}
async function uploadImage() {
    // FormData 上传 file + caption + folder_id
    // POST /bases/{kbId}/images
}
```

（具体样式以用户确认的 frontend-design 预览为准，此处仅锁定功能元素与接口调用。）

- [ ] **Step 5: 运行契约测试确认通过**

Run: `pytest tests/test_knowledge_frontend_contract.py -v`
Expected: 全部 PASS

- [ ] **Step 6: 运行回归**

Run: `pytest tests/test_knowledge_folders_api.py tests/test_image_api.py -v`
Expected: 全部 PASS

- [ ] **Step 7: Commit**

```bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "feat: 知识库管理页新增文件夹树/图片管理/元数据展示"
```

---

## 完成验收

全部 2 个 Task 完成后：

```bash
pytest tests/test_profile_sync.py tests/test_knowledge_frontend_contract.py tests/test_auth.py tests/test_user_profile_service.py -v
```

预期：全部 PASS。

## 后续说明

- 文档内图片抽取（docx/pdf 内嵌图）与视觉/OCR caption 生成不在本 Plan 范围（见 Plan 2 后续说明）。
- 聊天前端的「引用溯源展示」（检索回答旁展示来源文档/分块/置信度）在 `app/routers/frontend.py`，属另一处前端；如需可单独拆一个前端增强 plan，同样先经 frontend-design 预览。
