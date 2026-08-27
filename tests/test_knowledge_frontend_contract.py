"""知识库管理页前端契约测试（源码字符串断言）

读取 knowledge_page 返回的 HTML 源码，锁定 Task 7 要求的功能元素：
文件夹树 / 图片 Tab / 批量上传+LLM 推荐 / 元数据列 / 预览按钮。
"""

import asyncio


def _page_src() -> str:
    """调用 knowledge_page 拿到 HTML 源码字符串。"""
    from app.routers.knowledge import knowledge_page
    return asyncio.run(knowledge_page())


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
