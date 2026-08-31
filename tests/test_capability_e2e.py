"""业务能力编排的端到端协议验收。"""

from unittest.mock import AsyncMock, patch

import pytest

from app.orchestrator.langgraph_flow import classify_intent, route_after_capability_understanding


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "llm_reply", "expected_capability", "expected_route"),
    [
        (
            "查询我的权限",
            '{"capability":"get_my_permissions","entities":{}}',
            "get_my_permissions",
            "profile_capability_node",
        ),
        (
            "查询DFSDF4444的审批流程，当前流程是谁？",
            '{"capability":"get_order_workflow","entities":{"order_no":"DFSDF4444"}}',
            "get_order_workflow",
            "order_workflow_node",
        ),
        (
            # 新设计：OTA 关键词兜底优先于 LLM 分类——「出差」直接路由 book_trip，
            # 即使 LLM 想分类为 create_business_trip_request 也被关键词兜底覆盖。
            # Phase 2：book_trip 已声明 required_fields，缺字段时路由 need_input_node
            # 走通用补参流程（与 OTA 链路一致），而非直接进 ota_node 抽取。
            "我要到北京出差",
            '{"capability":"create_business_trip_request","entities":{"destination":"北京"}}',
            "book_trip",
            "need_input_node",
        ),
    ],
)
async def test_business_questions_return_validated_capability_route(
    question, llm_reply, expected_capability, expected_route,
):
    """核心业务问题必须由白名单能力承接，不得退回通用 SQL。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value=llm_reply)):
        update = await classify_intent({"user_input": question, "messages": [], "context": {}})

    assert update["capability_request"]["capability"] == expected_capability
    assert route_after_capability_understanding(update) == expected_route


@pytest.mark.asyncio
async def test_orchestrator_error_keeps_sse_result_contract(monkeypatch):
    """编排异常仍须返回可关联的能力和追踪号。"""
    from app.orchestrator import orchestrator as orchestrator_module

    class ExplodingGraph:
        async def ainvoke(self, state):
            raise RuntimeError("模拟编排故障")

    async def empty_messages(session_id):
        return []

    async def empty_context(session_id):
        return {}

    monkeypatch.setattr(orchestrator_module, "get_graph", lambda: ExplodingGraph())
    monkeypatch.setattr("app.memory.session_memory.get_messages", empty_messages)
    monkeypatch.setattr("app.memory.session_memory.get_context", empty_context)
    result = await orchestrator_module.Orchestrator().process(
        user_input="查询我的权限", session_id="test", user_id=12, tenant_id=1,
    )

    assert result["status"] == "error"
    assert result["capability"] == "unknown"
    assert result["trace_id"]
