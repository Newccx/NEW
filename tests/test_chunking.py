"""文档分割引擎单元测试（4 种分块方式 + 父子分块）

覆盖 chunk_text 的 paragraph / fixed / markdown 三种方式、
非法 method 抛错、空串边界，以及 chunk_parent_child 的父子映射。
"""

import pytest

from app.services.knowledge_service import chunk_text, chunk_parent_child


# ============================================================
# chunk_text：四种分块方式
# ============================================================

def test_paragraph_method_returns_list_of_str():
    """默认 paragraph 方式返回 list[str]"""
    result = chunk_text("第一段。\n\n第二段。")
    assert isinstance(result, list)
    assert all(isinstance(c, str) for c in result)


def test_fixed_method_chunks_within_size():
    """fixed 方式每块不超 chunk_size，且内容不丢失"""
    sentence = "这是用于测试固定长度切块逻辑的一个标准句子。"
    content = sentence * 30
    result = chunk_text(content, chunk_size=100, chunk_method="fixed")
    assert result
    for c in result:
        assert len(c) <= 100
    # 内容不丢失（所有句子都保留）
    assert "".join(result).count("标准句子") == 30


def test_fixed_method_does_not_merge_paragraphs():
    """fixed 方式不跨空行段落聚合，每个段落独立成块"""
    content = "第一段。\n\n第二段。\n\n第三段。"
    result = chunk_text(content, chunk_size=500, chunk_method="fixed")
    assert result == ["第一段。", "第二段。", "第三段。"]


def test_markdown_method_splits_by_heading():
    """markdown 方式按标题行切段，标题行保留为块首行"""
    content = "# 标题一\n正文内容A。\n\n## 标题二\n正文内容B。"
    result = chunk_text(content, chunk_size=500, chunk_method="markdown")
    assert len(result) == 2
    assert result[0].startswith("# 标题一")
    assert "正文内容A" in result[0]
    assert result[1].startswith("## 标题二")
    assert "正文内容B" in result[1]


def test_markdown_without_heading_falls_back_to_paragraph():
    """无标题的 markdown 文档退回 paragraph 逻辑"""
    content = "第一段。\n\n第二段。\n\n第三段。"
    result = chunk_text(content, chunk_size=500, chunk_method="markdown")
    assert len(result) == 1
    assert "第一段" in result[0] and "第三段" in result[0]


def test_invalid_method_raises_value_error():
    """非法 chunk_method（含 parent_child）抛 ValueError"""
    with pytest.raises(ValueError, match="不支持的分块方式"):
        chunk_text("内容", chunk_method="parent_child")
    with pytest.raises(ValueError, match="不支持的分块方式"):
        chunk_text("内容", chunk_method="unknown")


def test_empty_and_whitespace_content_all_methods():
    """空串/纯空白在所有方式下返回空列表"""
    for method in ("paragraph", "fixed", "markdown"):
        assert chunk_text("", chunk_method=method) == []
        assert chunk_text("   \n\n  ", chunk_method=method) == []


# ============================================================
# chunk_parent_child：父子分块
# ============================================================

def test_parent_child_structure_and_mapping():
    """父块与子块的 chunk_index / parent_chunk_index / to_index 正确"""
    sentence = "这是用于测试父子分块的一个标准句子。"
    content = sentence * 100  # 约 1800 字，父块 > child_size，产生多子块
    result = chunk_parent_child(content, parent_size=1000, child_size=300)

    parents = [c for c in result if c["to_index"] is False]
    children = [c for c in result if c["to_index"] is True]

    assert parents, "应至少有一个父块"
    assert children, "应至少有一个子块"

    # 父块 chunk_index 从 0 开始连续，parent_chunk_index=-1
    assert [p["chunk_index"] for p in parents] == list(range(len(parents)))
    for p in parents:
        assert p["parent_chunk_index"] == -1
        assert p["to_index"] is False

    # 子块 chunk_index 接在父块后全局递增
    assert [c["chunk_index"] for c in children] == list(
        range(len(parents), len(parents) + len(children))
    )

    # chunk_index 全局唯一
    assert len({c["chunk_index"] for c in result}) == len(result)

    # 每个子块的 parent_chunk_index 指向某个父块的 chunk_index
    for c in children:
        assert c["parent_chunk_index"] >= 0
        assert c["parent_chunk_index"] < len(parents)
        assert c["to_index"] is True


def test_parent_child_child_belongs_to_parent():
    """子块内容是其对应父块内容的子串"""
    sentence = "这是用于测试父子分块归属关系的一个标准句子。"
    content = sentence * 60
    result = chunk_parent_child(content, parent_size=1000, child_size=300)
    parents = [c for c in result if c["to_index"] is False]
    children = [c for c in result if c["to_index"] is True]
    for c in children:
        parent = parents[c["parent_chunk_index"]]
        assert c["content"] in parent["content"]


def test_parent_child_empty_returns_empty():
    """空内容返回空列表"""
    assert chunk_parent_child("") == []
    assert chunk_parent_child("   \n\n  ") == []
