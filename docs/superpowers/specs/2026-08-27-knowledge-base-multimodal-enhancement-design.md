# 知识库多模态检索与管理增强设计文档

- 日期：2026-08-27
- 状态：设计已确认，待评审
- 范围：第三代多租户知识库（`knowledge_base_v2`）的检索链路增强、数据模型补全、多模态图片、FAQ 热点淘汰、ERP 嵌入与前端改造

## 1. 背景与目标

在清理第一代（MySQL 单表 + 关键词匹配）、第二代（Milvus 混合检索）实现后，当前仅保留第三代多租户知识库。本次在现有基础上补齐 9 条需求，覆盖检索增强、多模态、用户画像、管理元数据、ERP 集成、前端六个子系统。

数据分层规则（贯穿全文，不可违背）：
- **MySQL = 事实源（source of truth）**，一切可重建索引的原始数据落 MySQL。
- **Milvus / Redis = 可重建索引**，丢失后可依据 MySQL 重建。
- 所有非事实源依赖一律 `try/except` 降级，绝不因缓存/向量/模型服务不可用而中断主链路。

## 2. 需求清单与阶段映射

| # | 需求 | 阶段 |
|---|---|---|
| 1 | Redis 高频 FAQ 对带 TTL；月访问 <10 次淘汰，由其他高频对替代 | P4 |
| 2 | MySQL 存储用户画像与用户偏好 | P2 |
| 3 | 图片向量化，支持文搜图/图搜图/图搜文 | P3 |
| 4 | rerank 重排序精排返回数据 | P1 |
| 5 | 返回引用来源 | P1 |
| 6 | 知识库 CRUD：部分更新、创建人/时间、分块大小/方式、embedding 模型、文件类型、原文件预览、分块预览；更新记录更新人/时间/分块大小 | P2 |
| 7 | 对接现有 ERP 系统 | P5 |
| 8 | 前端页面设计（先预览 UI 再修改） | P5 |
| 9 | 文件夹/分类统一管理；溯源返回置信度与具体分块 | P2 + P1 |

## 3. 总体架构分层

```
前端（内嵌 HTML 单页 / ERP iframe）
        │
  路由层（app/routers/knowledge.py）
        │
  服务层（app/services/knowledge_service.py + faq_cache.py + user_profile 服务）
        │
  ┌─────┼─────────────────┬──────────────┐
 MySQL         Milvus        Redis        文件系统
(事实源)     (向量/可重建)  (热点/可重建)  (原文件+图片)
```

## 4. 分阶段规划

- **P1 检索链路增强**：rerank 精排、引用来源、置信度与分块溯源（需求 4/5/9）。
- **P2 数据模型与元数据**：文档元数据补全、文件夹树、用户画像（需求 6/9/2）。
- **P3 多模态图片**：图片向量化与三种检索（需求 3）。
- **P4 FAQ 热点淘汰**：月度命中阈值淘汰（需求 1）。
- **P5 ERP 嵌入 + 前端**：iframe/SSO 集成与前端页面（需求 7/8）。

## 5. 关键架构决策

1. **多模态向量存储方案 A（已确认）**：图片向量与文本向量复用同一集合 `knowledge_base_v2`，用 `source_type='image'` 区分，不改集合 schema。理由：bge-m3 图文统一输出 1024 维。方案 C（独立图片集合）无法实现图搜图，方案 B（独立向量空间）过度设计。
2. **模型来源**：复用现有 Embedding API（bge-m3 图文）；rerank 另配独立模型 API，均走远程 HTTP。
3. **FAQ 淘汰**：仅降级出 Redis 热点缓存，MySQL 记录保留。
4. **ERP 对接**：页面嵌入（iframe/SSO）。
5. **图片来源**：文档内图片抽取 + 独立上传两者都支持。
6. **分类结构**：树形嵌套文件夹（parent_id）。
7. **原文件存储**：文件系统 + 路径引用（MySQL 存相对路径）。

---

## 6. P1 检索链路增强

### 6.1 检索管道

```
用户 query
  ├─ ① FAQ 三级精确召回（Redis 热点 → 标准问 → 别名）     ← 不变
  ├─ ② Milvus 粗召回：top_k 放大到 search_top_k × 2（默认 5 → 10）  ← 由 5 放大
  ├─ ③ rerank 精排：候选列表 → rerank 模型 → 相关性分数     ← 新增
  └─ ④ 溯源组装：chunk 反查 MySQL 补齐引用信息              ← 新增
```

### 6.2 rerank 配置与降级

`app/config.py` 新增：

```python
rerank_api_url: str = ""   # rerank 模型 API，来源 env RERANK_API_URL
rerank_api_key: str = ""   # 来源 env RERANK_API_KEY（可复用 embedding key）
rerank_model: str = ""     # 如 BAAI/bge-reranker-v2-m3
```

- 可用时：Milvus 粗召回 → rerank 精排，返回相关性分数（0~1）。
- 不可用/未配置：`try/except` 降级为 Milvus COSINE 距离排序。rerank 是可选的增强层，非强依赖。

### 6.3 检索返回结构

`search()` 每个 chunk 扩展为：

```json
{
  "source_type": "doc",
  "source_id": 12,
  "kb_id": 3,
  "folder_id": 7,
  "title": "采购退货流程",
  "content": "……分块正文……",
  "answer": "",
  "chunk_index": 4,
  "score": 0.83,
  "source": { "file_type": "docx", "file_name": "采购退货.docx", "folder_path": "采购/退货" }
}
```

- 置信度 = `score`（rerank 归一化分数，降级时用 COSINE 距离）。
- 分块溯源 = `chunk_index` + `content` + `title` + `folder_path`。
- 引用来源 = `source.file_type` / `file_name` / `folder_path`。
- 兼容性：`content`/`answer`/`title` 字段保持，`knowledge_agent.py` 消费逻辑不破坏。

---

## 7. P2 数据模型与元数据

### 7.1 新增表：文件夹树 `knowledge_folders`

```sql
CREATE TABLE knowledge_folders (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tenant_id  BIGINT UNSIGNED NOT NULL,
    kb_id      BIGINT UNSIGNED NOT NULL,
    parent_id  BIGINT UNSIGNED NOT NULL DEFAULT 0,   -- 0 = 根级
    name       VARCHAR(100) NOT NULL,
    sort_order INT NOT NULL DEFAULT 0,
    created_by BIGINT UNSIGNED NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_tenant_kb_parent_name (tenant_id, kb_id, parent_id, name),
    INDEX idx_tenant_kb_parent (tenant_id, kb_id, parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

- `knowledge_documents` / `faq_pairs` / `knowledge_images` 各加 `folder_id BIGINT DEFAULT 0`。
- 删除文件夹：仅当无子文件夹且无文档/FAQ/图片时允许删除（确定性校验，非级联删）。

### 7.2 文档元数据补全（`knowledge_documents` 加列）

现有表已含 `created_by/created_at/updated_at/file_name/mime_type`，新增：

| 字段 | 说明 |
|---|---|
| `folder_id` | 所属文件夹 |
| `file_type` | 文件类型：txt / md / docx / pdf / image |
| `chunk_size` | 实际切块大小（字） |
| `chunk_method` | 切块方式：paragraph / sentence / fixed |
| `file_path` | 原始文件系统相对路径 |
| `updated_by` | 更新人 ID |

- 需求 6 的创建人/时间已有 `created_by/created_at`；更新人补 `updated_by`（`updated_at` 已有）；原文件预览由 `file_path` 提供，分块预览由 `knowledge_chunks` 提供。
- 部分更新（PATCH）沿用现有 update 端点语义，只更新传入字段，同时记录 `updated_by`。

### 7.3 新增表：用户画像 `user_profile`

```sql
CREATE TABLE user_profile (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tenant_id  BIGINT UNSIGNED NOT NULL,
    user_id    BIGINT UNSIGNED NOT NULL,
    department VARCHAR(100) DEFAULT '',
    role_name  VARCHAR(100) DEFAULT '',
    interests  JSON,
    profile    JSON,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_tenant_user (tenant_id, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

- 与现有 `user_preferences`（行为偏好 JSON）区分：画像存结构化事实（部门/角色/关注领域），偏好存行为倾向。
- 写入来源：① ERP 登录同步部门/角色；② 对话中抽取兴趣/事实。
- 消费方：检索时作为个性化信号（优先命中关注领域知识片段）。

---

## 8. P3 多模态图片

### 8.1 Embedding 层扩展

`app/tools/embedding.py` 扩展：

```python
async def get_embedding(text: str = "", image_base64: str = "", dim: int = 1024) -> list[float]
```

- 复用同一远程 API（bge-m3 图文统一 1024 维），图片走多模态接口。
- 文搜图：文本向量 → 过滤 `source_type='image'`。
- 图搜图：图片向量 → 过滤 `source_type='image'`。
- 图搜文：图片向量 → 过滤 `source_type IN ('doc','faq')`。
- 不改集合 schema，仅靠 `source_type` 区分。

### 8.2 新增表：`knowledge_images`

```sql
CREATE TABLE knowledge_images (
    id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tenant_id   BIGINT UNSIGNED NOT NULL,
    kb_id       BIGINT UNSIGNED NOT NULL,
    folder_id   BIGINT UNSIGNED NOT NULL DEFAULT 0,
    doc_id      BIGINT UNSIGNED NULL,
    file_path   VARCHAR(500) NOT NULL,
    caption     TEXT,
    image_hash  CHAR(64) NOT NULL,
    mime_type   VARCHAR(50),
    origin      VARCHAR(20) NOT NULL DEFAULT 'upload',  -- doc_extract / upload
    index_status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_by  BIGINT UNSIGNED NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_tenant_kb_hash (tenant_id, kb_id, image_hash),
    INDEX idx_tenant_kb_folder (tenant_id, kb_id, folder_id),
    INDEX idx_doc (doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

- 图片来源：① 文档内图片抽取（docx/pdf 解析，`origin='doc_extract'`，关联 `doc_id`）；② 独立上传（`origin='upload'`）。
- caption：优先视觉/OCR 模型生成描述文本作为检索锚点，失败用文件名兜底；`image_hash`（SHA256）去重。

### 8.3 检索接口扩展

`search()` 的 `source_type` 语义扩展：

| 场景 | source_type 过滤 | 输入向量 |
|---|---|---|
| 文搜文（现状） | doc/faq | 文本 |
| 文搜图 | image | 文本 |
| 图搜图 | image | 图片 |
| 图搜文 | doc/faq | 图片 |

新增 `/knowledge/search-image` 端点（接收图片），返回结构同 §6.3，`source` 带图片路径供前端渲染。

---

## 9. P4 FAQ 热点淘汰

在 `app/services/faq_cache.py` 现有 ZSET 月度命中统计基础上，新增月度淘汰任务（后台定时）：

```
每月 1 日 03:00（本地）遍历热点缓存中的 FAQ：
  ├─ 读上月月度命中 ZSET 得分（ZSCORE）
  ├─ 命中数 < knowledge_faq_hot_threshold(10) → DEL 热点 key，降级出缓存
  │    （MySQL faq_pairs 保留，仅不再走 Redis 热点快路径）
  └─ 命中数 ≥ 10 → 保留，刷新 TTL
```

- 确定性判断：纯代码依据 ZSET 得分 + 阈值，无 LLM 参与。
- 数据分层：只动 Redis 热点缓存，不动 MySQL 事实源。
- 淘汰后 FAQ 仍可被标准问/别名精确召回命中，仅降级为 MySQL 查询路径。

---

## 10. P5 ERP 嵌入 + 前端

### 10.1 ERP 对接

- 沿用现有 RBAC 权限码体系，采用页面嵌入（iframe/SSO）。
- 知识库管理页新增 ERP 集成 Tab：配置 ERP 地址、SSO 令牌，前端 iframe 嵌入。
- 用户画像同步：ERP 登录带出 `department`/`role_name` 写入 `user_profile`（呼应需求 2）。
- 权限沿用 `require_knowledge_admin`（`is_super_admin` 或 `AI_KB` 权限码），不新建权限体系。

### 10.2 前端页面（需求 8）

用户明确要求前端页面先预览 UI 再修改，故拆为独立交付：

- 知识库管理页新增/改造：文件夹树（左栏）、文档/FAQ/图片列表 + 元数据表单、图片上传与预览、引用溯源展示。
- 交付方式：设计定稿后先用 frontend-design / pen.dev 生成 UI 预览确认，确认后落成 `app/routers/knowledge.py` 内嵌 HTML（沿用单页前端模式）。

---

## 11. 错误处理与降级

统一遵循数据分层规则：

| 依赖 | 不可用时行为 |
|---|---|
| rerank API | 降级 Milvus COSINE 距离排序 |
| Embedding API | 返回零向量占位（现有行为），检索仍返回但可能不相关 |
| Milvus | 降级为 FAQ 精确召回 + MySQL 兜底 |
| Redis | 跳过热点缓存，走 MySQL 精确召回 |
| 文件系统 | 上传/预览报错并回滚 DB 记录 |

所有降级路径不抛异常、不中断主链路，仅记录日志。

## 12. 测试策略

- **单元测试**：`chunk_text`、FAQ 淘汰判定（ZSET 得分 < 阈值）、rerank 降级分支、`get_embedding` 图片入参。
- **集成测试**：检索返回溯源字段（score/chunk_index/source）；图片上传 + 三种检索。
- 沿用现有 `monkeypatch` 隔离 DB/Milvus/Redis 依赖的模式（参考 `tests/test_admin_config_api.py`）。

## 13. 风险与依赖

1. **rerank 模型依赖**：需要部署 rerank 模型或接入远程 rerank API；未配置则自动降级，不影响功能正确性。
2. **多模态 embedding**：依赖 bge-m3 的图片输入能力；若当前 Embedding API 不支持图片，P3 需单独接入视觉模型。
3. **文档解析**：docx/pdf 图片抽取依赖解析库，需在 requirements 中新增（如 python-docx、pypdf）。
4. **文件系统存储**：需约定上传目录与相对路径规范，避免跨环境路径漂移。
