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
            "我要到北京出差",
            '{"capability":"create_business_trip_request","entities":{"destination":"北京"}}',
            "create_business_trip_request",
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
