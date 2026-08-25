"""用户身份与长期称呼记忆测试。"""

import importlib

import pytest

from app.memory.user_memory import user_memory
from app.orchestrator.planner import planner

planner_module = importlib.import_module("app.orchestrator.planner")
flow_module = importlib.import_module("app.orchestrator.langgraph_flow")


@pytest.mark.asyncio
async def test_intent_classifier_uses_llm_for_keyword_queries(monkeypatch):
    """即使输入包含关键词，意图也必须由 LLM 结合上下文判断。"""
    prompts = []

    async def fake_chat(prompt):
        prompts.append(prompt)
        return "query"

    monkeypatch.setattr(planner_module.llm_client, "chat", fake_chat)

    assert await planner.classify_intent("查询我的订单") == "query"
    assert len(prompts) == 1


@pytest.mark.asyncio
async def test_intent_classifier_accepts_profile_from_llm(monkeypatch):
    """LLM 可将身份、权限与称呼相关问题路由到用户身份处理节点。"""

    async def fake_chat(prompt):
        return "profile"

    monkeypatch.setattr(planner_module.llm_client, "chat", fake_chat)

    assert await planner.classify_intent("我是谁？") == "profile"


@pytest.mark.asyncio
async def test_user_memory_persists_preferred_name(monkeypatch):
    """用户指定称呼后，应保存在该用户的长期偏好中。"""
    saved = {}

    async def fake_get_preferences(user_id):
        assert user_id == 7
        return {"recent_queries": []}

    async def fake_update_preferences(user_id, preferences):
        saved["user_id"] = user_id
        saved["preferences"] = preferences
        return True

    monkeypatch.setattr(user_memory, "get_user_preferences", fake_get_preferences)
    monkeypatch.setattr(user_memory, "update_user_preferences", fake_update_preferences)

    assert await user_memory.set_preferred_name(7, "小王") is True
    assert saved == {
        "user_id": 7,
        "preferences": {"recent_queries": [], "preferred_name": "小王"},
    }


@pytest.mark.asyncio
async def test_profile_node_persists_name_and_returns_llm_reply(monkeypatch):
    """身份节点应将 LLM 提取出的新称呼持久保存，并返回其自然回复。"""
    saved = {}

    async def fake_chat(prompt, stream_callback):
        return '{"action":"set_preferred_name","preferred_name":"小王","reply":"好的，小王。"}'

    class FakeUserMemory:
        async def get_preferred_name(self, user_id):
            return ""

        async def set_preferred_name(self, user_id, name):
            saved["value"] = (user_id, name)
            return True

    monkeypatch.setattr(flow_module, "chat_with_stream", fake_chat)
    monkeypatch.setattr(flow_module, "user_memory", FakeUserMemory())

    result = await flow_module.profile_node({
        "user_input": "以后叫我小王",
        "user_id": 7,
        "user_info": {"username": "wang", "real_name": "王先生"},
        "user_permissions": {"warehouse_ids": [1], "perm_codes": ["SALES_ORDER_VIEW"]},
        "stream_callback": None,
    })

    assert saved["value"] == (7, "小王")
    assert result["result"]["message"] == "好的，小王。"
