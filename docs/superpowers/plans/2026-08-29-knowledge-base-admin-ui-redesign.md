# 知识库管理界面重设计 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (\`- [ ]\`) syntax for tracking.

**Goal:** 在不增加页面、页签、接口或业务能力的前提下，把现有知识库管理员页重设计为企业级数据控制台。

**Architecture:** 保持 \`knowledge_page()\` 返回单页内嵌 HTML 的方式，所有 API 调用、函数名和四个现有页签不变。界面通过重组现有 DOM、CSS token、表格/卡片渲染和加载状态实现视觉升级；后端路由与服务层不修改。

**Tech Stack:** FastAPI、Python、内嵌 HTML/CSS/原生 JavaScript、pytest、FastAPI TestClient。

**Spec:** \`docs/superpowers/specs/2026-08-29-knowledge-base-admin-ui-redesign.md\`

## Global Constraints

- 管理入口保持 \`/admin/knowledge\`，仅修改 \`app/routers/knowledge.py\` 中 \`knowledge_page()\` 的前端源码。
- 保留顶栏、知识库切换、文件夹树以及 \`docs\`、\`faqs\`、\`images\`、\`settings\` 四个页签。
- 不增加检索分析、回收站、独立页面、页签、接口、数据表或后端业务能力。
- 保持既有 API 路径、请求体、权限、数据模型和 JavaScript 函数调用语义。
- 深海军蓝导航、品牌蓝主操作、白色内容区；状态色统一为绿/蓝/灰/橙红。
- 新建和编辑继续复用现有弹窗能力；删除与停用继续二次确认。
- 不触碰工作区中与知识库界面无关的既有修改。

---

## 文件结构

- 修改：\`app/routers/knowledge.py:500-1527\` — 知识库管理页的 HTML、CSS 与原生 JavaScript。
- 修改：\`tests/test_knowledge_frontend_contract.py\` — 以源码契约锁定四页签、既有能力与新的控制台结构标记。

### Task 1: 建立重设计边界的前端契约测试

**Files:**
- Modify: \`tests/test_knowledge_frontend_contract.py\`
- Modify: \`app/routers/knowledge.py:500-1527\`

**Interfaces:**
- Consumes: \`async def knowledge_page() -> str\`
- Produces: 页面源码中的 \`kb-console\`、\`docsToolbar\`、\`faqToolbar\`、\`imagesToolbar\`、\`settingsPanel\` 标记；后续任务依赖这些稳定 DOM 锚点。

- [ ] **Step 1: 写入失败的源码契约测试**

\`\`\`python
def test_console_shell_and_existing_tabs_only():
    src = _page_src()
    assert 'class="kb-console"' in src
    assert 'id="folderTree"' in src
    assert all('data-tab="' + tab + '"' in src for tab in ("docs", "faqs", "images", "settings"))
    assert 'data-tab="analytics"' not in src
    assert 'data-tab="recycle"' not in src

def test_console_toolbar_anchors_present():
    src = _page_src()
    for anchor in ("docsToolbar", "faqToolbar", "imagesToolbar", "settingsPanel"):
        assert f'id="{anchor}"' in src
\`\`\`

- [ ] **Step 2: 运行测试并确认失败**

Run: \`pytest tests/test_knowledge_frontend_contract.py::test_console_shell_and_existing_tabs_only tests/test_knowledge_frontend_contract.py::test_console_toolbar_anchors_present -v\`

Expected: FAIL，缺少新的控制台 DOM 标记。

- [ ] **Step 3: 最小化实现控制台外壳和锚点**

在 \`knowledge_page()\` 中为现有页面根容器添加 \`kb-console\` 类；为文档、FAQ、图片的现有工具栏添加 \`docsToolbar\`、\`faqToolbar\`、\`imagesToolbar\` 标识。保留原有按钮 ID、\`onclick\` 和四个 \`data-tab\` 值，不增加页签。

\`\`\`html
<div class="kb-console">
  <div class="layout">…既有左侧文件夹树与主区域…</div>
</div>
\`\`\`

- [ ] **Step 4: 运行契约测试确认通过**

Run: \`pytest tests/test_knowledge_frontend_contract.py -v\`

Expected: PASS。

- [ ] **Step 5: 提交本任务**

\`\`\`bash
git add tests/test_knowledge_frontend_contract.py app/routers/knowledge.py
git commit -m "test: 锁定知识库控制台界面边界"
\`\`\`

### Task 2: 重构控制台骨架与视觉 token

**Files:**
- Modify: \`app/routers/knowledge.py:508-694\`
- Modify: \`tests/test_knowledge_frontend_contract.py\`

**Interfaces:**
- Consumes: Task 1 的 \`kb-console\`、四页签和 DOM 锚点。
- Produces: \`--navy\`、\`--brand\`、\`--surface\`、\`.console-toolbar\`、\`.status-chip\`、\`.table-shell\` 样式；后续页签均使用这些类。

- [ ] **Step 1: 写入失败的视觉系统契约测试**

\`\`\`python
def test_enterprise_console_visual_tokens_present():
    src = _page_src()
    for token in ("--navy:", "--brand:", "--surface:", ".console-toolbar", ".status-chip", ".table-shell"):
        assert token in src
\`\`\`

- [ ] **Step 2: 运行测试并确认失败**

Run: \`pytest tests/test_knowledge_frontend_contract.py::test_enterprise_console_visual_tokens_present -v\`

Expected: FAIL，新的 token 或类尚不存在。

- [ ] **Step 3: 实现基础布局与视觉 token**

替换现有页面 CSS 的视觉定义，但保留所有 API 和 JavaScript 函数。实现固定顶栏、236px 文件夹左栏、可滚动主区域、紧凑工具栏与有粘性表头的表格容器。

\`\`\`css
:root { --navy:#0b1e3d; --brand:#1677ff; --surface:#fff; --line:#e5e7eb; }
.console-toolbar { display:flex; justify-content:space-between; gap:12px; padding:12px 16px; }
.table-shell { overflow:auto; border:1px solid var(--line); border-radius:8px; background:var(--surface); }
.status-chip { display:inline-flex; align-items:center; min-height:24px; padding:0 8px; border-radius:4px; font-size:12px; }
\`\`\`

- [ ] **Step 4: 运行测试确认通过**

Run: \`pytest tests/test_knowledge_frontend_contract.py -v\`

Expected: PASS。

- [ ] **Step 5: 提交本任务**

\`\`\`bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "feat: 重构知识库管理控制台骨架"
\`\`\`

### Task 3: 重设计文档管理页签

**Files:**
- Modify: \`app/routers/knowledge.py:726-835,1167-1240\`
- Modify: \`tests/test_knowledge_frontend_contract.py\`

**Interfaces:**
- Consumes: 既有 \`loadDocs()\`、\`renderDocs()\`、\`openDocModal()\`、\`openBatchUpload()\`、\`reindexDoc()\`、\`toggleDoc()\`、\`deleteDoc()\`。
- Produces: 保持同名函数与 API 调用不变的文档工具栏、筛选区、表格壳与编辑入口。

- [ ] **Step 1: 写入失败的文档页契约测试**

\`\`\`python
def test_document_console_keeps_existing_operations():
    src = _page_src()
    for text in ("docs-filter-group", "openDocModal(0)", "openBatchUpload()", "reindexDoc", "toggleDoc", "deleteDoc"):
        assert text in src
    for column in ("分块方式", "分块数", "索引状态", "更新时间"):
        assert column in src
\`\`\`

- [ ] **Step 2: 运行测试并确认失败**

Run: \`pytest tests/test_knowledge_frontend_contract.py::test_document_console_keeps_existing_operations -v\`

Expected: FAIL，\`docs-filter-group\` 尚未在文档筛选区落位。

- [ ] **Step 3: 实现文档工具栏、表格与状态层级**

将已有筛选项归入 \`docsToolbar\` 内的 \`docs-filter-group\`，左侧排列文件夹、分块方式、索引状态和关键词，右侧保留“批量上传”“新增文档”。用 \`.table-shell\` 包裹既有表格，保留标题、文件夹、分块方式、分块数、索引状态、更新时间和已有操作；低频元数据继续保留在既有编辑/预览弹窗中。

\`\`\`javascript
panel.innerHTML = '<div class="table-shell"><table class="data-table">' +
  '<thead><tr><th>文档名称</th><th>所属文件夹</th><th>分块方式</th><th>分块数</th><th>索引状态</th><th>更新时间</th><th>操作</th></tr></thead>' +
  '<tbody>' + rows + '</tbody></table></div>';
\`\`\`

- [ ] **Step 4: 运行文档与全量前端契约测试**

Run: \`pytest tests/test_knowledge_frontend_contract.py -v\`

Expected: PASS。

- [ ] **Step 5: 提交本任务**

\`\`\`bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "feat: 优化知识库文档管理表格"
\`\`\`

### Task 4: 重设计 FAQ、图片与设置页签

**Files:**
- Modify: \`app/routers/knowledge.py:737-914,1241-1363,1498-1512\`
- Modify: \`tests/test_knowledge_frontend_contract.py\`

**Interfaces:**
- Consumes: 既有 \`loadFaqs()\`、\`renderFaqs()\`、\`openFaqModal()\`、\`toggleFaq()\`、\`deleteFaq()\`、\`loadImages()\`、\`renderImages()\`、\`previewImage()\`、\`uploadImage()\`、\`deleteImage()\`、\`loadSettings()\`。
- Produces: FAQ 表格、图片紧凑网格、三段式设置区；不新增 API 和页签。

- [ ] **Step 1: 写入失败的三个页签契约测试**

\`\`\`python
def test_existing_tabs_use_the_redesigned_content_patterns():
    src = _page_src()
    for marker in ("faq-answer-summary", "image-grid", "settings-section", "previewImage", "deleteImage"):
        assert marker in src
    assert "检索分析" not in src
\`\`\`

- [ ] **Step 2: 运行测试并确认失败**

Run: \`pytest tests/test_knowledge_frontend_contract.py::test_existing_tabs_use_the_redesigned_content_patterns -v\`

Expected: FAIL，FAQ 摘要、图片网格或设置分区标记尚不存在。

- [ ] **Step 3: 实现 FAQ 数据密度与摘要样式**

在 \`renderFaqs()\` 的标准问列中加入答案摘要容器，保留文件夹、分类、别名、命中、状态与操作；继续使用 \`openFaqModal()\` 与既有保存逻辑。

\`\`\`javascript
const questionCell = '<div class="faq-question">' + escapeHtml(f.question) + '</div>' +
  '<div class="faq-answer-summary">' + escapeHtml((f.answer || '').slice(0, 72)) + '</div>';
\`\`\`

- [ ] **Step 4: 实现图片紧凑网格与既有预览**

在 \`renderImages()\` 输出 \`.image-grid\` 和 \`.image-card\`，每张卡片保留缩略图、描述、文件夹、索引状态、预览和删除操作，继续调用 \`previewImage(id)\` 与 \`deleteImage(id)\`。

\`\`\`javascript
panel.innerHTML = '<div class="image-grid">' + items.map(i =>
  '<article class="image-card" onclick="previewImage(' + i.id + ')">…</article>'
).join('') + '</div>';
\`\`\`

- [ ] **Step 5: 实现知识库设置三段式布局**

在 \`loadSettings()\` 中将现有内容包入 \`settings-section\`，依次渲染“基本信息”“运行状态”“危险操作”；继续调用 \`openBaseModal(kbId)\`、\`toggleBase()\` 与 \`deleteBase()\`。

\`\`\`javascript
panel.innerHTML = '<section class="settings-section">…基本信息…</section>' +
  '<section class="settings-section">…运行状态…</section>' +
  '<section class="settings-section danger-zone">…危险操作…</section>';
\`\`\`

- [ ] **Step 6: 运行测试确认通过**

Run: \`pytest tests/test_knowledge_frontend_contract.py -v\`

Expected: PASS。

- [ ] **Step 7: 提交本任务**

\`\`\`bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "feat: 重设计知识库 FAQ 图片与设置页"
\`\`\`

### Task 5: 补齐加载、空态、失败态与窄屏布局

**Files:**
- Modify: \`app/routers/knowledge.py:508-1527\`
- Modify: \`tests/test_knowledge_frontend_contract.py\`

**Interfaces:**
- Consumes: Task 2-4 的 \`.console-toolbar\`、\`.table-shell\`、\`.image-grid\`、\`.settings-section\` 与既有 \`toast()\`、\`api()\`。
- Produces: 统一 \`.loading-state\`、\`.empty-state\`、\`.error-state\`、窄屏媒体查询，且不改变既有 CRUD 函数签名。

- [ ] **Step 1: 写入失败的状态与响应式契约测试**

\`\`\`python
def test_console_has_state_and_narrow_screen_patterns():
    src = _page_src()
    for marker in ("loading-state", "empty-state", "error-state", "@media (max-width: 900px)"):
        assert marker in src
\`\`\`

- [ ] **Step 2: 运行测试并确认失败**

Run: \`pytest tests/test_knowledge_frontend_contract.py::test_console_has_state_and_narrow_screen_patterns -v\`

Expected: FAIL，统一状态类或窄屏规则尚不存在。

- [ ] **Step 3: 最小化实现状态与错误反馈**

在 \`loadDocs()\`、\`loadFaqs()\`、\`loadImages()\` 的请求前写入 \`.loading-state\`，空数据使用 \`.empty-state\`，请求捕获失败使用 \`.error-state\` 并调用已有 \`toast()\`。为 900px 以下隐藏次要列、收起左栏，并让工具栏换行。

\`\`\`javascript
panel.innerHTML = '<div class="loading-state">正在加载…</div>';
try { const data = await api(path); } catch (err) {
  panel.innerHTML = '<div class="error-state">加载失败，请重试</div>';
  toast('加载失败：' + err.message);
}
\`\`\`

- [ ] **Step 4: 运行全部知识库前端契约测试**

Run: \`pytest tests/test_knowledge_frontend_contract.py -v\`

Expected: PASS。

- [ ] **Step 5: 提交本任务**

\`\`\`bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "feat: 完善知识库控制台状态反馈"
\`\`\`

### Task 6: 浏览器视觉验收与回归验证

**Files:**
- Modify: \`app/routers/knowledge.py\`（仅在视觉验收发现明确缺陷时）
- Modify: \`tests/test_knowledge_frontend_contract.py\`（仅在补充稳定的已实现 DOM 契约时）

**Interfaces:**
- Consumes: Task 1-5 的完整页面和契约测试。
- Produces: 通过测试、可用的现有四页签管理界面；不产生新的路由或页签。

- [ ] **Step 1: 启动本地服务并打开管理页面**

Run: \`uvicorn app.main:app --host 127.0.0.1 --port 8000\`

Expected: 服务启动，\`/admin/knowledge\` 可访问。

- [ ] **Step 2: 在浏览器逐项验收既有骨架**

验证四个既有页签、知识库切换、文件夹选择、文档新增/批量上传入口、FAQ 编辑入口、图片预览入口、设置页启停与删除确认。以 1440px 和 768px 宽度检查导航、工具栏、表格横向滚动与图片网格；不得出现第五个页签或独立页面。

- [ ] **Step 3: 针对发现的明确布局缺陷进行最小修复**

只调整 \`knowledge_page()\` 的 CSS/HTML。例如工具栏拥挤时使用：

\`\`\`css
@media (max-width: 900px) {
  .sidebar { width: 56px; overflow: hidden; }
  .console-toolbar { flex-wrap: wrap; }
  .data-table th:nth-child(4), .data-table td:nth-child(4) { display: none; }
}
\`\`\`

- [ ] **Step 4: 运行回归测试**

Run: \`pytest tests/test_knowledge_frontend_contract.py tests/test_knowledge_folders_api.py tests/test_knowledge_permission.py -v\`

Expected: PASS。

- [ ] **Step 5: 提交验收修复**

\`\`\`bash
git add app/routers/knowledge.py tests/test_knowledge_frontend_contract.py
git commit -m "fix: 校正知识库控制台视觉验收问题"
\`\`\`

## 自检结果

- 规格覆盖：六项任务覆盖现有骨架、四个既有页签、文件夹、状态与异常、窄屏、测试验收；不涉及任何后端或新页面能力。
- 占位检查：计划不含待定事项；每个任务均包含明确文件、接口、测试命令、预期结果和实现要点。
- 一致性检查：所有前端函数沿用当前 \`knowledge_page()\` 中已有名称；新 DOM 标记只由本计划新增，并由对应任务的源码契约测试锁定。
