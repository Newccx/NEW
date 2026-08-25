"""业务能力请求协议与注册表测试。"""

from unittest.mock import AsyncMock, patch

import pytest

from app.orchestrator.capability_registry import registry
from app.orchestrator.capability_schema import CapabilityRequest
from app.orchestrator.planner import planner


def test_order_workflow_request_requires_order_number():
    """订单流程查询缺少订单号时必须安全地要求补充。"""
    request = CapabilityRequest(capability="get_order_workflow", entities={})
    assert request.missing_fields == ["order_no"]


def test_registry_rejects_unregistered_capability():
    """未注册能力不能进入后续执行链路。"""
    assert registry.get("drop_all_tables") is None


def test_registry_contains_all_first_phase_capabilities():
    """第一期业务能力必须完整登记在唯一白名单中。"""
    assert set(registry.names()) == {
        "get_my_profile", "get_my_permissions", "get_my_orders",
        "get_order_workflow", "get_order_current_approver", "get_travel_policy",
        "create_task", "create_business_trip_request", "query_business_data",
        "query_knowledge",
    }


@pytest.mark.asyncio
async def test_malformed_capability_output_returns_need_input():
    """LLM 输出异常时不得退化为通用 SQL 查询。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value="查询所有表")):
        request = await planner.classify_capability("帮我看看数据")
    assert request.capability == "need_input"
    assert request.missing_fields == []


@pytest.mark.asyncio
async def test_unregistered_capability_output_returns_need_input():
    """LLM 声称的未登记能力必须被安全拒绝。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value='{"capability":"drop_all_tables","entities":{}}')):
        request = await planner.classify_capability("删除所有表")
    assert request.capability == "need_input"
