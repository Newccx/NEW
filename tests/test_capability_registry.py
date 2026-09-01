"""业务能力请求协议与注册表测试。"""

from unittest.mock import AsyncMock, patch

import pytest

from app.orchestrator.capability_registry import registry
from app.orchestrator.capability_schema import CapabilityRequest, CapabilityResult
from app.orchestrator.langgraph_flow import classify_intent, route_by_intent
from app.orchestrator.planner import planner


def test_order_workflow_request_requires_order_number():
    """订单流程查询缺少订单号时必须安全地要求补充。"""
    request = CapabilityRequest(capability="get_order_workflow", entities={})
    assert request.missing_fields == ["order_no"]


@pytest.mark.parametrize("value", [None, "", "   ", 0, [], {}])
def test_required_entity_blank_or_non_text_counts_as_missing(value):
    """订单号为空白或非文本时必须要求补充。"""
    request = CapabilityRequest(capability="get_order_workflow", entities={"order_no": value})
    assert request.missing_fields == ["order_no"]


def test_capability_result_supports_not_found():
    """业务对象不存在时返回明确状态。"""
    assert CapabilityResult(status="not_found", capability="get_order_workflow", message="订单不存在").status == "not_found"


def test_registry_rejects_unregistered_capability():
    """未注册能力不能进入后续执行链路。"""
    assert registry.get("drop_all_tables") is None


def test_registry_contains_all_first_phase_capabilities():
    """第一期业务能力 + Phase 2 新增 5 个写单据 + 阶段 5 新增 6 个读侧订单 capability
    必须完整登记在唯一白名单中。"""
    assert set(registry.names()) == {
        "chat", "describe_assistant",
        "get_my_profile", "set_preferred_name", "get_my_permissions", "get_my_orders",
        "get_order_workflow", "get_order_current_approver", "get_travel_policy",
        "create_task", "create_business_trip_request", "query_business_data",
        "query_knowledge",
        "get_current_time", "query_weather",
        "book_flight", "book_train", "book_hotel", "book_trip",
        # Phase 2：5 个 ERP 写单据 capability 从 WriteAgent.DOC_TYPE_FIELDS 迁入 registry
        "purchase_order", "sales_order",
        "stock_in_order", "stock_out_order",
        "expense_reimbursement",
        # 阶段 5：6 个读侧订单 capability，按 OrderTableRegistry 覆盖范围展开
        "get_purchase_order", "get_purchase_order_current_approver",
        "get_sales_return_order", "get_sales_return_order_current_approver",
        "get_stock_transfer_order", "get_stock_transfer_order_current_approver",
    }


def test_registry_contains_time_and_weather_capabilities():
    """时间和天气作为一等业务能力必须登记，否则 LLM 无法把这两类用户意图映射到正确的工具节点。"""
    time_def = registry.get("get_current_time")
    weather_def = registry.get("query_weather")
    assert time_def is not None, "get_current_time 必须登记，否则「现在几点」会被打回 need_input"
    assert time_def.handler == "time"
    assert time_def.required_entities == ()
    assert weather_def is not None, "query_weather 必须登记，否则「北京天气怎么样」会被打回 need_input"
    assert weather_def.handler == "weather"
    assert weather_def.required_entities == ()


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


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [None, 123, []])
async def test_non_text_capability_output_returns_need_input(reply):
    """LLM 未返回文本时必须安全要求补充，不能抛出属性错误。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value=reply)):
        request = await planner.classify_capability("查询订单")
    assert request.capability == "need_input"


@pytest.mark.asyncio
async def test_production_classification_malformed_output_never_routes_to_data_node():
    """生产分类链路遇到异常输出只能进入补参节点，不能生成通用 SQL。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value="非 JSON 输出")):
        update = await classify_intent({"user_input": "查询数据", "messages": [], "context": {}})
    assert update["intent"] == "need_input"
    assert route_by_intent(update) == "need_input_node"


@pytest.mark.asyncio
async def test_chat_capability_routes_to_conversation_not_assistant_intro():
    """问候和质疑由 LLM 选择 chat，不能固定自我介绍。"""
    with patch("app.orchestrator.planner.llm_client.chat", AsyncMock(return_value='{"capability":"chat","entities":{}}')):
        update = await classify_intent({"user_input": "你好", "messages": [], "context": {}})
    from app.orchestrator.langgraph_flow import route_after_capability_understanding
    assert update["capability_request"]["capability"] == "chat"
    assert route_after_capability_understanding(update) == "conversation_node"
    from app.orchestrator.langgraph_flow import route_after_capability_permission
    assert route_after_capability_permission(update) == "conversation_node"


@pytest.mark.asyncio
async def test_name_preference_capability_routes_to_profile_handler():
    """明确设置称呼必须进入可持久化的资料能力，而非闲聊节点。"""
    with patch(
        "app.orchestrator.planner.llm_client.chat",
        AsyncMock(return_value='{"capability":"set_preferred_name","entities":{"preferred_name":"洪哥"}}'),
    ):
        update = await classify_intent({"user_input": "以后叫我洪哥", "messages": [], "context": {}})

    from app.orchestrator.langgraph_flow import route_after_capability_understanding
    assert update["capability_request"]["capability"] == "set_preferred_name"
    assert update["capability_request"]["entities"] == {"preferred_name": "洪哥"}
    assert route_after_capability_understanding(update) == "profile_capability_node"
