# 知识库多模态图片检索 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为知识库新增图片向量化能力，支持文搜图（text-to-image）、图搜图（image-to-image）、图搜文（image-to-text）三种检索方向，图片向量与文本向量复用同一 Milvus 集合 `knowledge_base_v2`，以 `source_type='image'` 区分。

**Architecture:** 沿用多模态方案 A（复用现有集合，不改 schema）。图片文件落盘到文件系统（MySQL 存相对路径），`knowledge_images` 表记录元数据；图片经多模态 embedding（bge-m3 图文对齐 1024 维）向量化后 upsert 到 Milvus；检索时按 mode 决定"输入向量"与"source_type 过滤"。

**Tech Stack:** FastAPI + SQLAlchemy(async) + Milvus(pymilvus) + httpx（多模态 embedding）+ 标准库 base64/os/hashlib

## Global Constraints

- 所有 CRUD 的 SQL WHERE 必须同时携带 `tenant_id`；`tenant_id` 一律取自 JWT，绝不接受请求体传入。
- Milvus / embedding / 文件系统均 `try/except` 降级，绝不抛异常中断主链路；MySQL 是唯一事实源。
- 图片向量与文本向量同存 `knowledge_base_v2`，仅靠 `source_type` 字段区分，不改集合 schema。
- `get_embedding` 新参数（`image_base64`/`image_mime`）必须放在 `text`/`dim` 之后，保证既有位置参数调用（`get_embedding(text, dim)`）向后兼容。
- 代码注释、日志、测试断言信息全部中文；变量/函数名英文。
- 单元测试沿用 `monkeypatch` 隔离依赖，不连真实服务；async 函数测试用 `asyncio.run()` 包装。
- 前置依赖：Plan 1 已完成（`knowledge_folders`/`user_profile` 表、`search()` 溯源、`rerank` 函数、`_resolve_source_meta`、`_build_filter`）。

---

### Task 1: 图片表迁移脚本 + 上传目录配置

**Files:**
- Modify: `scripts/init_knowledge_enhancement.sql`（追加图片表）
- Modify: `app/config.py`（新增上传目录配置）

**Interfaces:**
- Produces: 表 `knowledge_images`；配置 `settings.knowledge_upload_dir`。Task 3 依赖两者。

- [ ] **Step 1: 追加图片表 DDL**

在 `scripts/init_knowledge_enhancement.sql` 末尾追加：

```sql
-- (5) 知识库图片表
CREATE TABLE IF NOT EXISTS knowledge_images (
    id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id   BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    kb_id       BIGINT UNSIGNED NOT NULL COMMENT '知识库ID',
    folder_id   BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '所属文件夹',
    doc_id      BIGINT UNSIGNED NULL COMMENT '从文档抽取时关联原文档；独立上传为 NULL',
    file_path   VARCHAR(500) NOT NULL COMMENT '图片文件系统相对路径',
    caption     VARCHAR(500) DEFAULT '' COMMENT '图片描述（检索锚点与展示）',
    image_hash  CHAR(64) NOT NULL COMMENT 'SHA256 去重',
    mime_type   VARCHAR(50) DEFAULT 'image/jpeg' COMMENT 'MIME 类型',
    origin      VARCHAR(20) NOT NULL DEFAULT 'upload' COMMENT '来源：upload/doc_extract',
    index_status VARCHAR(20) NOT NULL DEFAULT 'pending' COMMENT 'pending/indexed/failed',
    index_error VARCHAR(500) DEFAULT '' COMMENT '索引错误信息',
    created_by  BIGINT UNSIGNED NULL COMMENT '创建人ID',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_kb_hash (tenant_id, kb_id, image_hash),
    INDEX idx_tenant_kb_folder (tenant_id, kb_id, folder_id),
    INDEX idx_doc (doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库图片表';
```

- [ ] **Step 2: 新增上传目录配置**

在 `app/config.py` 的 Milvus/知识库配置区新增：

```python
    # 知识库文件存储（原文件与图片落盘目录，MySQL 存相对路径）
    knowledge_upload_dir: str = "./uploads/knowledge"  # 来源：env KNOWLEDGE_UPLOAD_DIR
```

- [ ] **Step 3: 验证幂等**

Run: 目标 MySQL 执行 `scripts/init_knowledge_enhancement.sql` 两次
Expected: 第二次 `IF NOT EXISTS` 跳过，无报错；`SHOW TABLES LIKE 'knowledge_images'` 存在

- [ ] **Step 4: Commit**

```bash
git add scripts/init_knowledge_enhancement.sql app/config.py
git commit -m "feat: 新增知识库图片表与上传目录配置"
```

---

### Task 2: embedding 图片输入扩展（向后兼容）

**Files:**
- Modify: `app/tools/embedding.py`（`get_embedding` 加 `image_base64`/`image_mime` 参数）
- Test: `tests/test_embedding_image.py`

**Interfaces:**
- Consumes: `settings.embedding_api_url` / `embedding_api_key` / `embedding_model`（已有）
- Produces: `get_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg") -> list[float]`。新参数放末尾，既有 `get_embedding(text, dim)` 位置调用不受影响。Task 3 依赖它做图片向量化。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_embedding_image.py`：

```python
"""embedding 图片输入扩展单元测试（monkeypatch httpx 捕获请求）"""

import asyncio
from app.tools import embedding


def test_text_input_backward_compatible(monkeypatch):
    """既有文本调用方式仍可用，payload 含 input 文本"""
    monkeypatch.setattr(embedding.settings, "embedding_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "embedding_api_key", "sk")
    captured = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": [{"embedding": [0.1, 0.2]}]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, **kwargs):
            captured["json"] = kwargs["json"]
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())
    result = asyncio.run(embedding.get_embedding("采购流程", 1024))
    assert captured["json"]["input"] == "采购流程"
    assert result == [0.1, 0.2]


def test_image_input_sends_data_url(monkeypatch):
    """图片输入时 payload 传多模态 data URL"""
    monkeypatch.setattr(embedding.settings, "embedding_api_url", "http://x")
    monkeypatch.setattr(embedding.settings, "embedding_api_key", "sk")
    captured = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": [{"embedding": [0.3, 0.4]}]}

    class FakeClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, **kwargs):
            captured["json"] = kwargs["json"]
            return FakeResponse()

    monkeypatch.setattr(embedding.httpx, "AsyncClient", lambda: FakeClient())
    result = asyncio.run(embedding.get_embedding(dim=1024, image_base64="aGVsbG8=", image_mime="image/png"))
    assert captured["json"]["input"]["image_url"]["url"] == "data:image/png;base64,aGVsbG8="
    assert result == [0.3, 0.4]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_embedding_image.py -v`
Expected: FAIL，`TypeError: get_embedding() got an unexpected keyword argument 'image_base64'`

- [ ] **Step 3: 扩展 get_embedding**

将 `app/tools/embedding.py` 的 `get_embedding` 改为：

```python
async def get_embedding(text: str = "", dim: int = 1024, image_base64: str = "",
                        image_mime: str = "image/jpeg") -> list[float]:
    """调用 Embedding API 将文本或图片转为向量（模块级，供知识库服务复用）

    Args:
        text: 待向量化文本
        dim: 返回向量维度（未配置/失败时返回该维度零向量）
        image_base64: 图片 base64（非空时走多模态图片向量化，忽略 text）
        image_mime: 图片 MIME 类型（如 image/png）

    Returns:
        list[float]: 向量
    """
    api_url = settings.embedding_api_url
    api_key = settings.embedding_api_key
    model = settings.embedding_model

    if not api_url or not api_key:
        logger.warning("Embedding API 未配置，使用零向量占位")
        return [0.0] * dim

    # 组装输入：图片走多模态 data URL，否则用文本
    if image_base64:
        input_payload = {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_base64}"}}
    else:
        input_payload = text

    try:
        import httpx
        async with httpx.AsyncClient() as client:
            response = await client.post(
                api_url,
                json={"model": model, "input": input_payload, "encoding_format": "float"},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
            if response.status_code == 200:
                data = response.json()
                embedding = data.get("data", [{}])[0].get("embedding", [])
                if embedding:
                    return embedding
            logger.warning(f"Embedding API 返回异常: {response.status_code}")
    except Exception as e:
        logger.warning(f"Embedding API 调用失败: {e}")

    return [0.0] * dim
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_embedding_image.py -v`
Expected: 全部 PASS

- [ ] **Step 5: 运行回归（确认既有调用不破坏）**

Run: `pytest tests/test_search_rerank.py -v`
Expected: PASS（`get_embedding(text, dim)` 位置调用兼容）

- [ ] **Step 6: Commit**

```bash
git add app/tools/embedding.py tests/test_embedding_image.py
git commit -m "feat: embedding 支持图片输入（多模态 data URL）"
```

---

### Task 3: 图片 service（上传入库 + 向量化）

**Files:**
- Modify: `app/services/knowledge_service.py`（新增"图片"section）
- Test: `tests/test_image_service.py`

**Interfaces:**
- Consumes: `_execute_read`/`_execute_write`/`_insert_get_id`、`_ensure_collection`/`_get_milvus`、`get_embedding`（Task 2）、`settings.knowledge_upload_dir`（Task 1）、表 `knowledge_images`（Task 1）
- Produces: `_mime_ext(mime_type) -> str`、`_save_image_file(tenant_id, kb_id, image_hash, ext, data) -> str`、`create_image(tenant_id, kb_id, data, mime_type="image/jpeg", caption="", folder_id=0, doc_id=None, origin="upload", created_by=None) -> dict`（`{"image_id", "duplicated"}`）、`_index_image(...)`。Task 4/5 依赖 `create_image`。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_image_service.py`：

```python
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

    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_insert_get_id", fake_insert)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_save_image_file", fake_save)
    monkeypatch.setattr(knowledge_service, "_index_image", fake_index)

    result = asyncio.run(knowledge_service.create_image(
        1, 1, b"imgdata", mime_type="image/png", caption="采购单截图", folder_id=3,
    ))
    assert result == {"image_id": 7, "duplicated": False}
    assert captured["insert_params"]["folder_id"] == 3
    assert captured["insert_params"]["caption"] == "采购单截图"
    assert captured["indexed"] == 7
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_image_service.py -v`
Expected: FAIL，`AttributeError: module 'app.services.knowledge_service' has no attribute '_mime_ext'`

- [ ] **Step 3: 实现图片 service**

在 `app/services/knowledge_service.py` 的 FAQ section 之后新增：

```python
# ─────────────────────── 图片 ───────────────────────

_IMAGE_EXT_MAP = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def _mime_ext(mime_type: str) -> str:
    """MIME 类型 → 文件扩展名（未知类型兜底 .jpg）。"""
    return _IMAGE_EXT_MAP.get(mime_type or "", ".jpg")


async def _save_image_file(tenant_id: int, kb_id: int, image_hash: str, ext: str, data: bytes) -> str:
    """保存图片到文件系统，返回相对路径（如 1/2/abc.jpg，正斜杠）。失败抛异常由调用方兜底。"""
    import os
    rel_dir = os.path.join(str(tenant_id), str(kb_id))
    abs_dir = os.path.join(settings.knowledge_upload_dir, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)
    rel_path = os.path.join(rel_dir, f"{image_hash}{ext}")
    abs_path = os.path.join(settings.knowledge_upload_dir, rel_path)
    with open(abs_path, "wb") as f:
        f.write(data)
    return rel_path.replace("\\", "/")


async def _index_image(tenant_id: int, kb_id: int, image_id: int, data: bytes,
                       mime_type: str, caption: str) -> None:
    """图片向量化 + upsert Milvus（source_type='image'）。失败标记 failed 不中断。"""
    import base64
    vector_id = f"image:{tenant_id}:{image_id}"
    try:
        vector = await get_embedding(dim=settings.milvus_dim, image_base64=base64.b64encode(data).decode(),
                                     image_mime=mime_type)
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        client.upsert(
            collection_name=settings.knowledge_milvus_collection,
            data=[{
                "pk": vector_id,
                "tenant_id": tenant_id,
                "kb_id": kb_id,
                "source_type": "image",
                "source_id": image_id,
                "chunk_index": 0,
                "vector": vector,
                "title": _safe(caption, 512),
                "content": _safe(caption, 8192),
                "answer": "",
                "category": "",
                "is_active": True,
            }],
        )
        await _execute_write(
            "UPDATE knowledge_images SET index_status = 'indexed', index_error = '' WHERE id = :iid AND tenant_id = :tid",
            {"iid": image_id, "tid": tenant_id},
        )
    except Exception as e:
        logger.warning(f"图片向量化失败（image={image_id}）: {e}")
        await _execute_write(
            "UPDATE knowledge_images SET index_status = 'failed', index_error = :err WHERE id = :iid AND tenant_id = :tid",
            {"err": str(e)[:500], "iid": image_id, "tid": tenant_id},
        )


async def create_image(tenant_id: int, kb_id: int, data: bytes, mime_type: str = "image/jpeg",
                       caption: str = "", folder_id: int = 0, doc_id: int | None = None,
                       origin: str = "upload", created_by=None) -> dict:
    """图片入库 + 向量化。SHA256 去重；caption 缺省用文件名。"""
    image_hash = hashlib.sha256(data).hexdigest()
    exists = await _execute_read(
        "SELECT id FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND image_hash = :h LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "h": image_hash},
    )
    if exists:
        return {"image_id": exists[0]["id"], "duplicated": True}

    ext = _mime_ext(mime_type)
    rel_path = await _save_image_file(tenant_id, kb_id, image_hash, ext, data)
    caption = (caption or "").strip() or f"{image_hash}{ext}"

    image_id = await _insert_get_id(
        """
        INSERT INTO knowledge_images (tenant_id, kb_id, folder_id, doc_id, file_path, caption,
            image_hash, mime_type, origin, index_status, created_by)
        VALUES (:tid, :kid, :folder_id, :doc_id, :fp, :caption, :h, :mime, :origin, 'pending', :created_by)
        """,
        {"tid": tenant_id, "kid": kb_id, "folder_id": folder_id, "doc_id": doc_id,
         "fp": rel_path, "caption": caption, "h": image_hash, "mime": mime_type,
         "origin": origin, "created_by": created_by},
    )
    await _index_image(tenant_id, kb_id, image_id, data, mime_type, caption)
    return {"image_id": image_id, "duplicated": False}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_image_service.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/knowledge_service.py tests/test_image_service.py
git commit -m "feat: 新增图片入库与向量化 service"
```

---

### Task 4: search_images 检索（三种方向）

**Files:**
- Modify: `app/services/knowledge_service.py`（扩展 `_build_filter` 支持 source_types 列表 + 新增 `search_images`）
- Test: `tests/test_search_images.py`

**Interfaces:**
- Consumes: `_build_filter`（本 task 扩展）、`_resolve_kb_ids`、`_resolve_source_meta`、`get_embedding`、`_ensure_collection`/`_get_milvus`
- Produces: `_build_filter(tenant_id, kb_ids, source_type=None, source_types=None)`（新增可选 source_types 列表）；`search_images(tenant_id, kb_ids=None, query="", image_base64="", image_mime="image/jpeg", mode="text_to_image", top_k=5) -> dict`（返回 `{"status", "chunks"}`，image chunk 的 `source` 含 `file_path`）。Task 5 依赖 `search_images`。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_search_images.py`：

```python
"""图片检索单元测试（monkeypatch Milvus/embedding/溯源）"""

import asyncio
from app.services import knowledge_service


def test_build_filter_source_types():
    expr = knowledge_service._build_filter(1, [2, 3], source_types=["doc", "faq"])
    assert "source_type in [\"doc\", \"faq\"]" in expr


def test_search_images_text_to_image(monkeypatch):
    """文搜图：文本向量 → 搜 image"""
    async def fake_resolve(tid, kb_ids):
        return [1]
    async def fake_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg"):
        return [0.1] * dim
    async def fake_meta(tid, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, e):
            self._e = e
        def get(self, k, d=None):
            return {"entity": self._e}.get(k, d)
    class FakeResults:
        def __getitem__(self, i):
            return [FakeHit({"source_type": "image", "source_id": 5, "kb_id": 1,
                             "chunk_index": 0, "title": "图", "content": "采购单",
                             "answer": "", "category": "", "score": 0.9})]
    class FakeClient:
        def __init__(self):
            self.kwargs = None
        def search(self, **kwargs):
            self.kwargs = kwargs
            return FakeResults()

    async def fake_img_read(sql, params=None):
        return [{"file_path": "1/1/abc.jpg", "caption": "采购单"}]

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    fake_client = FakeClient()
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: fake_client)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_img_read)

    result = asyncio.run(knowledge_service.search_images(1, query="采购单", mode="text_to_image"))
    assert "source_type in [\"image\"]" in fake_client.kwargs["filter"]
    assert result["chunks"][0]["source"]["file_path"] == "1/1/abc.jpg"


def test_search_images_image_to_text(monkeypatch):
    """图搜文：图片向量 → 搜 doc/faq"""
    async def fake_resolve(tid, kb_ids):
        return [1]
    async def fake_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg"):
        return [0.2] * dim
    async def fake_meta(tid, chunk):
        return {"file_type": "docx", "file_name": "a.docx", "folder_path": "采购"}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, e):
            self._e = e
        def get(self, k, d=None):
            return {"entity": self._e}.get(k, d)
    class FakeResults:
        def __getitem__(self, i):
            return [FakeHit({"source_type": "doc", "source_id": 3, "kb_id": 1,
                             "chunk_index": 2, "title": "t", "content": "退货流程",
                             "answer": "", "category": "", "score": 0.7})]
    class FakeClient:
        def __init__(self):
            self.kwargs = None
        def search(self, **kwargs):
            self.kwargs = kwargs
            return FakeResults()

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    fake_client = FakeClient()
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: fake_client)

    result = asyncio.run(knowledge_service.search_images(1, image_base64="xx", mode="image_to_text"))
    assert "source_type in [\"doc\", \"faq\"]" in fake_client.kwargs["filter"]
    assert result["chunks"][0]["source"]["file_type"] == "docx"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_search_images.py -v`
Expected: FAIL，`_build_filter()` got an unexpected keyword argument 'source_types' 或 `search_images` 不存在

- [ ] **Step 3: 扩展 _build_filter**

将 `_build_filter` 改为：

```python
def _build_filter(tenant_id: int, kb_ids: list[int] | None, source_type: str | None = None,
                  source_types: list[str] | None = None) -> str:
    """构造 Milvus filter 表达式（仅内部调用，绝不让调用方传原始 filter）。"""
    parts = [f"tenant_id == {tenant_id}", "is_active == true"]
    if kb_ids:
        ids_str = ", ".join(str(k) for k in kb_ids)
        parts.append(f"kb_id in [{ids_str}]")
    if source_types:
        types_str = ", ".join(f'"{t}"' for t in source_types)
        parts.append(f"source_type in [{types_str}]")
    elif source_type:
        parts.append(f'source_type == "{source_type}"')
    return " and ".join(parts)
```

- [ ] **Step 4: 实现 search_images**

在 `app/services/knowledge_service.py` 的 `search()` 之后新增：

```python
async def search_images(tenant_id: int, kb_ids: list[int] | None = None, query: str = "",
                        image_base64: str = "", image_mime: str = "image/jpeg",
                        mode: str = "text_to_image", top_k: int = 5) -> dict:
    """图片检索（三种方向，图片与文本向量同集合对齐检索）。

    mode:
        text_to_image   文本向量 → 搜 source_type=image（文搜图）
        image_to_image  图片向量 → 搜 source_type=image（图搜图）
        image_to_text   图片向量 → 搜 source_type in (doc, faq)（图搜文）
    """
    if not tenant_id:
        return {"status": "error", "chunks": [], "message": "缺少租户上下文"}

    kb_ids = await _resolve_kb_ids(tenant_id, kb_ids)
    if not kb_ids:
        return {"status": "ok", "chunks": []}

    # 确定输入向量与 source_type 过滤
    if mode == "image_to_text":
        source_types = ["doc", "faq"]
        vector = await get_embedding(dim=settings.milvus_dim, image_base64=image_base64, image_mime=image_mime)
    else:
        source_types = ["image"]
        if image_base64:
            vector = await get_embedding(dim=settings.milvus_dim, image_base64=image_base64, image_mime=image_mime)
        else:
            vector = await get_embedding(query, settings.milvus_dim)

    chunks = []
    try:
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        filter_expr = _build_filter(tenant_id, kb_ids, source_types=source_types)
        results = client.search(
            collection_name=settings.knowledge_milvus_collection,
            data=[vector],
            limit=top_k,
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

        for c in raw_chunks:
            meta = await _resolve_source_meta(tenant_id, c)
            if c["source_type"] == "image":
                rows = await _execute_read(
                    "SELECT file_path FROM knowledge_images WHERE tenant_id = :tid AND id = :sid LIMIT 1",
                    {"tid": tenant_id, "sid": c["source_id"]},
                )
                meta["file_path"] = rows[0]["file_path"] if rows else ""
            c["source"] = meta
        chunks = raw_chunks
    except Exception as e:
        logger.warning(f"图片检索失败: {e}")
        chunks = []

    return {"status": "ok", "chunks": chunks}
```

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/test_search_images.py -v`
Expected: 全部 PASS

- [ ] **Step 6: 运行回归**

Run: `pytest tests/test_search_rerank.py tests/test_source_traceability.py -v`
Expected: 全部 PASS（`_build_filter` 单值调用向后兼容）

- [ ] **Step 7: Commit**

```bash
git add app/services/knowledge_service.py tests/test_search_images.py
git commit -m "feat: 新增文搜图/图搜图/图搜文三种图片检索"
```

---

### Task 5: 图片 router 端点（上传 + 检索）

**Files:**
- Modify: `app/routers/knowledge.py`（新增上传与检索端点）
- Test: `tests/test_image_api.py`

**Interfaces:**
- Consumes: `create_image`（Task 3）、`search_images`（Task 4）
- Produces: `POST /api/v1/knowledge/bases/{kb_id}/images`（multipart 上传）、`POST /api/v1/knowledge/images/search`（multipart 检索：mode/query/image/kb_ids/top_k）

- [ ] **Step 1: 写失败测试**

新建 `tests/test_image_api.py`：

```python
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_image_api.py -v`
Expected: FAIL，`POST /images` 返回 404（路由不存在）

- [ ] **Step 3: 实现图片 router**

在 `app/routers/knowledge.py` 的分类/检索 section 之前新增：

```python
# ─────────────────────── 图片 ───────────────────────

_IMAGE_MIME_WHITELIST = {"image/jpeg", "image/png", "image/webp", "image/gif"}


@router.post("/bases/{kb_id}/images")
async def upload_image(kb_id: int, file: UploadFile = File(...), caption: str = Form(""),
                       folder_id: int = Form(0), user_info: dict = Depends(require_knowledge_admin)):
    if (file.content_type or "") not in _IMAGE_MIME_WHITELIST:
        raise HTTPException(status_code=400, detail="仅支持 jpg/png/webp/gif 图片")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="图片内容为空")
    max_bytes = settings.knowledge_max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(status_code=400, detail=f"图片大小超过 {settings.knowledge_max_upload_mb}MB 上限")
    result = await knowledge_service.create_image(
        user_info["tenant_id"], kb_id, data, mime_type=file.content_type,
        caption=caption, folder_id=folder_id, created_by=user_info.get("user_id"),
    )
    return {"status": "ok", **result}


@router.post("/images/search")
async def search_images(mode: str = Form("text_to_image"), query: str = Form(""),
                        image: UploadFile = File(None), kb_ids: str = Form(""),
                        top_k: int = Form(5), user_info: dict = Depends(require_knowledge_admin)):
    import base64
    image_base64 = ""
    image_mime = "image/jpeg"
    if image is not None:
        image_mime = image.content_type or "image/jpeg"
        image_base64 = base64.b64encode(await image.read()).decode()
    kb_id_list = [int(x) for x in kb_ids.split(",") if x.strip().isdigit()] or None
    result = await knowledge_service.search_images(
        user_info["tenant_id"], kb_id_list, query=query,
        image_base64=image_base64, image_mime=image_mime, mode=mode, top_k=top_k,
    )
    return result
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_image_api.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add app/routers/knowledge.py tests/test_image_api.py
git commit -m "feat: 新增图片上传与检索接口"
```

---

### Task 6: 删除级联清理图片

**Files:**
- Modify: `app/services/knowledge_service.py`（`delete_folder`/`delete_document`/`delete_base` 清理图片）
- Test: `tests/test_image_cleanup.py`

**Interfaces:**
- Consumes: `_execute_read`/`_execute_write`、`_delete_milvus_by_filter`、`os`（删文件）
- Produces: `delete_folder` 增加图片占用校验；`delete_document`/`delete_base` 删除关联图片（MySQL 记录 + Milvus 向量 + 文件系统）。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_image_cleanup.py`：

```python
"""图片删除级联单元测试（monkeypatch 隔离 DB/Milvus）"""

import asyncio
from app.services import knowledge_service


def test_delete_folder_blocks_with_images(monkeypatch):
    async def fake_read(sql, params=None):
        if "knowledge_images" in sql:
            return [{"id": 1}]
        return []
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    result = asyncio.run(knowledge_service.delete_folder(1, 1, 1))
    assert result["deleted"] is False
    assert "图片" in result["reason"]


def test_delete_document_cleans_images(monkeypatch):
    captured = {}
    async def fake_read(sql, params=None):
        if "SELECT id, file_path FROM knowledge_images" in sql:
            return [{"id": 5, "file_path": "1/1/abc.jpg"}]
        return []
    async def fake_write(sql, params=None):
        captured["write_sql"] = sql
        return 1
    async def fake_delete_milvus(filter_expr):
        captured["milvus_filter"] = filter_expr
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)
    monkeypatch.setattr(knowledge_service, "_execute_write", fake_write)
    monkeypatch.setattr(knowledge_service, "_delete_milvus_by_filter", fake_delete_milvus)
    monkeypatch.setattr(knowledge_service.os, "path", __import__("posixpath"))

    asyncio.run(knowledge_service.delete_document(1, 1, 1))
    assert "knowledge_images" in captured["write_sql"]
    assert "source_type == 'image'" in captured["milvus_filter"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_image_cleanup.py -v`
Expected: FAIL，`delete_folder` 不检查图片（返回 `deleted=True`）或 `delete_document` 不清理图片

- [ ] **Step 3: 扩展 delete_folder 图片校验**

在 `delete_folder` 的 FAQ 校验之后新增：

```python
    img = await _execute_read(
        "SELECT id FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if img:
        return {"deleted": False, "reason": "文件夹下存在图片，请先移出"}
```

- [ ] **Step 4: 扩展 delete_document 清理图片**

在 `delete_document` 开头新增（删图片向量 + 图片记录 + 文件）：

```python
    # 删除关联图片（向量 + 记录 + 文件）
    img_rows = await _execute_read(
        "SELECT id, file_path FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id",
        {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
    )
    for img in img_rows:
        await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'image' and source_id == {img['id']}")
    if img_rows:
        await _execute_write(
            "DELETE FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id",
            {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
        )
    import os
    for img in img_rows:
        try:
            os.remove(os.path.join(settings.knowledge_upload_dir, img["file_path"]))
        except OSError:
            pass  # 文件缺失忽略
```

- [ ] **Step 5: 扩展 delete_base 清理图片**

在 `delete_base` 的 `knowledge_documents` 删除之后新增：

```python
    await _execute_write("DELETE FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
```

（图片向量已在 `delete_base` 开头的 `_delete_milvus_by_filter("tenant_id == ... and kb_id == ...")` 中一并删除。）

- [ ] **Step 6: 运行测试确认通过**

Run: `pytest tests/test_image_cleanup.py -v`
Expected: 全部 PASS

- [ ] **Step 7: 运行回归**

Run: `pytest tests/test_knowledge_folders.py tests/test_image_service.py tests/test_search_images.py -v`
Expected: 全部 PASS

- [ ] **Step 8: Commit**

```bash
git add app/services/knowledge_service.py tests/test_image_cleanup.py
git commit -m "feat: 删除文件夹/文档/知识库时级联清理图片"
```

---

## 完成验收

全部 6 个 Task 完成后，运行全量回归：

```bash
pytest tests/test_embedding_image.py tests/test_image_service.py tests/test_search_images.py tests/test_image_api.py tests/test_image_cleanup.py tests/test_knowledge_folders.py tests/test_search_rerank.py -v
```

预期：全部 PASS。其中 `get_embedding` 既有文本调用（`test_search_rerank.py`）与 `_build_filter` 单值调用（`test_search_rerank.py`）均不破坏。

## 后续说明

- 文档内图片抽取（docx/pdf 内嵌图 → `origin='doc_extract'`）与视觉/OCR caption 生成依赖文档解析库与视觉模型 API，不在本 Plan 范围，留待后续按需扩展（`create_image` 已预留 `doc_id`/`origin`/`caption` 入参）。
