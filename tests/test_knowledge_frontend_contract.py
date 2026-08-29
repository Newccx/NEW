"""知识库管理页前端契约测试（源码字符串断言）

读取 knowledge_page 返回的 HTML 源码，锁定 Task 7 要求的功能元素：
文件夹树 / 图片 Tab / 批量上传+LLM 推荐 / 元数据列 / 预览按钮。
"""

import asyncio
import re


def _page_src() -> str:
    """调用 knowledge_page 拿到 HTML 源码字符串。"""
    from app.routers.knowledge import knowledge_page
    return asyncio.run(knowledge_page())


def _function_src(src: str, name: str, next_name: str) -> str:
    """截取相邻顶层函数，避免不相关源码标记让契约误通过。"""
    match = re.search(
        rf"function {re.escape(name)}\([^)]*\) \{{(?P<body>.*?)\n    (?:async )?function {re.escape(next_name)}\(",
        src,
        re.S,
    )
    assert match, f"无法定位函数 {name}"
    return match.group("body")


def test_folder_tree_present():
    src = _page_src()
    assert "loadFolders" in src
    assert "folderTree" in src


def test_image_tab_present():
    src = _page_src()
    assert 'data-tab="images"' in src
    assert "previewImage" in src


def test_batch_upload_present():
    src = _page_src()
    assert "upload-batch" in src
    assert "chunk-recommend" in src


def test_metadata_columns_present():
    src = _page_src()
    assert "chunk_count" in src
    assert "updated_by_name" in src


def test_preview_button_present():
    src = _page_src()
    assert "previewDoc" in src
    assert "previewImage" in src


# ── 边界断言：文件夹树 / 批量上传卡片 / 图片预览 / 图片上传删除 ──


def test_folder_tree_has_actions():
    src = _page_src()
    assert 'id="folderTree"' in src
    assert "openFolderModal" in src
    assert "deleteFolder" in src


def test_batch_upload_card_fields():
    src = _page_src()
    assert "confirmBatch" in src
    assert "chunkMethodOptions" in src
    assert "batchFileList" in src


def test_image_upload_and_delete_present():
    src = _page_src()
    assert "uploadImage" in src
    assert "deleteImage" in src


def test_four_tabs_present():
    src = _page_src()
    for tab in ("docs", "faqs", "images", "settings"):
        assert 'data-tab="' + tab + '"' in src


def test_edit_state_chunk_method_disabled():
    """编辑态禁用分块方式下拉，并展示「创建时确定」提示"""
    src = _page_src()
    assert "docChunkMethod').disabled" in src, "编辑态应禁用分块方式下拉"
    assert "创建时确定" in src, "应有「创建时确定」提示文案"


# ── 知识库管理 CRUD 与文档启停（恢复完整管理） ──


def test_base_crud_functions_present():
    """5 个管理函数名均存在于 HTML 源码"""
    src = _page_src()
    for fn in ("openBaseModal", "saveBase", "toggleBase", "deleteBase", "toggleDoc"):
        assert fn in src, f"缺少函数 {fn}"


def test_create_base_entry_present():
    """header 存在「新建知识库」入口"""
    src = _page_src()
    assert "新建知识库" in src, "缺少「新建知识库」入口"


def test_base_edit_entry_present():
    """设置页「基本信息」卡片头存在编辑入口"""
    src = _page_src()
    assert "openBaseModal(kbId)" in src, "缺少设置页编辑知识库入口"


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


def test_console_visual_tokens_present():
    src = _page_src()
    for token in ("--navy:", "--brand:", "--surface:", ".console-toolbar", ".status-chip", ".table-shell"):
        assert token in src


def test_document_console_controls_present():
    src = _page_src()
    assert "docs-filter-group" in src
    for text in ("分块方式", "分块数", "索引状态", "更新时间"):
        assert text in src
    for operation in ("openDocModal(0)", "openBatchUpload()", "reindexDoc", "toggleDoc", "deleteDoc"):
        assert operation in src


def test_secondary_console_sections_present():
    src = _page_src()
    for marker in ("faq-answer-summary", "image-grid", "settings-section", "previewImage", "deleteImage"):
        assert marker in src
    assert "检索分析" not in src


def test_console_state_and_responsive_markers_present():
    src = _page_src()
    for marker in ("loading-state", "empty-state", "error-state", "@media (max-width: 900px)"):
        assert marker in src


def test_faq_table_renders_complete_management_fields():
    """FAQ 表头与行必须成对保留已有管理字段，不能靠页面其他文案误通过。"""
    body = _function_src(_page_src(), "renderFaqs", "openFaqModal")
    header = re.search(r"<thead><tr>(.*?)</tr></thead>", body, re.S)
    assert header
    for title in ("问题", "答案摘要", "文件夹", "分类", "别名数", "命中数", "状态", "更新时间", "操作"):
        assert f">{title}<" in header.group(1)
    for expression in ("folderName(f.folder_id)", "f.category", "f.alias_count", "f.hit_count", "statusTag(f.status)"):
        assert expression in body
    for operation in ("openFaqModal(", "toggleFaq(", "deleteFaq("):
        assert operation in body


def test_narrow_folder_tree_keeps_expanded_children_accessible():
    src = _page_src()
    media = re.search(r"@media \(max-width: 900px\) \{(?P<body>.*?)\n    \}", src, re.S)
    assert media
    body = media.group("body")
    assert not re.search(r"\.tree-children\s*\{[^}]*display\s*:\s*none\s*!important", body, re.S)
    assert re.search(r"\.tree-children\.show\s*\{[^}]*display\s*:\s*block", body, re.S)


def test_narrow_tables_use_page_specific_semantic_columns():
    src = _page_src()
    docs = _function_src(src, "renderDocs", "previewDoc")
    faqs = _function_src(src, "renderFaqs", "openFaqModal")
    assert '<table class="docs-table">' in docs
    assert '<table class="faq-table">' in faqs
    media = re.search(r"@media \(max-width: 900px\) \{(?P<body>.*?)\n    \}", src, re.S)
    assert media
    body = media.group("body")
    assert ".docs-table .col-doc-secondary" in body
    assert ".faq-table .col-faq-secondary" in body
    assert "nth-child" not in body
    for table_body in (docs, faqs):
        for column in ("col-title", "col-status", "col-actions"):
            assert column in table_body


def test_batch_mixed_results_remain_visible_and_retryable():
    src = _page_src()
    render = _function_src(src, "renderBatchFiles", "updateBatchConfirm")
    confirm = _function_src(src, "confirmBatch", "loadSettings")
    assert "f.status === 'failed'" in render
    assert "esc(f.error" in render
    assert "retryBatchFailures()" in render
    assert "function retryBatchFailures()" in src
    assert "batchFiles" in confirm and "results" in confirm
    assert "f.status = result.ok ? 'success' : 'failed'" in confirm
    assert "batchFiles.some(f => f.status === 'failed')" in confirm
    assert re.search(r"if \(!fail\)\s*\{[^}]*batchFiles = \[\][^}]*closeModal\('batchMask'\)", confirm, re.S)


def test_enterprise_console_uses_the_approved_screen_composition():
    """防止把完整控制台重设计退化成旧页面的轻量换色。"""
    src = _page_src()
    for marker in (
        "console-topbar",
        "console-nav",
        "workspace-shell",
        "directory-rail",
        "data-canvas",
        "command-bar",
        "data-grid-shell",
    ):
        assert re.search(rf'class="[^"\\n]*\\b{marker}\\b', src)
