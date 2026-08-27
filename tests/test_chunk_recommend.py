"""LLM 分割方式推荐单元测试（monkeypatch 隔离 LLM 客户端）

覆盖：合法 JSON 解析、反引号/前后缀包裹容错、垃圾文本降级、
LLM 抛异常降级、method 非法降级、chunk_size 非法降级。
"""
import json

import pytest

from app.agent.llm_client import llm_client
from app.config import settings
from app.services import knowledge_service

VALID_METHODS = {"paragraph", "fixed", "markdown", "parent_child"}


@pytest.mark.asyncio
async def test_valid_json_parses_method_reason_chunk_size(monkeypatch):
    """LLM 返回合法 JSON → 正确解析 method / reason / chunk_size。"""
    async def fake_chat(prompt):
        return '{"method": "markdown", "reason": "文档含多级标题，适合按标题切分", "chunk_size": 400}'

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("# 标题\n正文内容")

    assert result["method"] == "markdown"
    assert "标题" in result["reason"]
    assert result["chunk_size"] == 400


@pytest.mark.asyncio
async def test_json_wrapped_in_backticks_still_parses(monkeypatch):
    """LLM 返回带 ``` 反引号包裹的 JSON → 仍正确解析。"""
    async def fake_chat(prompt):
        return '```json\n{"method": "fixed", "reason": "连续文本无清晰段落", "chunk_size": 300}\n```'

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("连续文本")

    assert result["method"] == "fixed"
    assert result["chunk_size"] == 300


@pytest.mark.asyncio
async def test_json_with_prefix_suffix_text_still_parses(monkeypatch):
    """LLM 在 JSON 前后附加大段文字 → 仍提取出 JSON。"""
    async def fake_chat(prompt):
        return '根据分析，推荐如下：{"method": "parent_child", "reason": "长文档需要大上下文", "chunk_size": 600}。以上。'

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("长文档")

    assert result["method"] == "parent_child"
    assert result["chunk_size"] == 600


@pytest.mark.asyncio
async def test_garbage_text_degrades_to_paragraph(monkeypatch):
    """LLM 返回无 JSON 的垃圾文本 → 降级 paragraph。"""
    async def fake_chat(prompt):
        return "抱歉，我无法分析这段文档。"

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("任意内容")

    assert result["method"] == "paragraph"
    assert result["reason"] == ""
    assert result["chunk_size"] == settings.knowledge_chunk_size


@pytest.mark.asyncio
async def test_chat_exception_degrades_to_paragraph(monkeypatch):
    """LLM chat 抛异常 → 降级 paragraph，绝不抛异常。"""
    async def fake_chat(prompt):
        raise RuntimeError("网络超时")

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("任意内容")

    assert result["method"] == "paragraph"
    assert result["reason"] == ""
    assert result["chunk_size"] == settings.knowledge_chunk_size


@pytest.mark.asyncio
async def test_invalid_method_degrades_to_paragraph(monkeypatch):
    """method 非法（如 "foo"）→ 降级 paragraph。"""
    async def fake_chat(prompt):
        return '{"method": "foo", "reason": "非法", "chunk_size": 300}'

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    result = await knowledge_service.recommend_chunk_method("任意内容")

    assert result["method"] == "paragraph"
    assert result["reason"] == ""
    assert result["chunk_size"] == settings.knowledge_chunk_size


@pytest.mark.asyncio
async def test_non_positive_chunk_size_degrades_to_paragraph(monkeypatch):
    """chunk_size 非正整数（0 / -1 / "abc"）→ 降级 paragraph。"""
    for bad in (0, -1, "abc"):
        async def fake_chat(prompt, bad=bad):
            return '{"method": "fixed", "reason": "r", "chunk_size": %s}' % (
                json.dumps(bad) if not isinstance(bad, str) else f'"{bad}"'
            )

        monkeypatch.setattr(llm_client, "chat", fake_chat)
        result = await knowledge_service.recommend_chunk_method("任意内容")
        assert result["method"] == "paragraph", f"chunk_size={bad} 应降级"
        assert result["chunk_size"] == settings.knowledge_chunk_size
