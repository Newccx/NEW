"""业务能力路由测试。"""

import pytest
from types import SimpleNamespace

from app.orchestrator import langgraph_flow


def test_single_order_workflow_capability_skips_planning():
    """指定订单审批流程属于单一能力，不能因为“审批”进入规划。"""
    state = {
        "capability_request": {
            "capability": "get_order_workflow",
            "entities": {"order_no": "DFSDF4444"},
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "order_workflow_node"


def test_my_orders_capability_routes_to_dedicated_orders_node():
    """“查询我的订单”必须执行已授权的订单查询，不能落入未接入兜底。"""
    state = {
        "capability_request": {
            "capability": "get_my_orders",
            "entities": {},
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "my_orders_node"


def test_get_current_time_capability_routes_to_time_node():
    """LLM 识别为 get_current_time 后必须路由到 time_node，不能落到 unavailable 兜底。"""
    state = {
        "capability_request": {
            "capability": "get_current_time",
            "entities": {},
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "time_node"


def test_query_weather_capability_routes_to_weather_node():
    """LLM 识别为 query_weather 后必须路由到 weather_node，不能落到 unavailable 兜底。"""
    state = {
        "capability_request": {
            "capability": "query_weather",
            "entities": {},
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "weather_node"


def test_trip_request_with_missing_fields_requests_input():
    """差旅能力缺少必填字段时必须直接补参。"""
    state = {
        "capability_request": {
            "capability": "create_business_trip_request",
            "entities": {"destination": "北京"},
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "need_input_node"


def test_multiple_capabilities_enter_planning_only_when_explicitly_present():
    """只有协议明确给出多个能力时才构造任务计划。"""
    state = {
        "capability_request": {
            "capability": "get_order_workflow",
            "entities": {"order_no": "DFSDF4444"},
            "capabilities": [
                {"capability": "get_order_workflow", "entities": {"order_no": "DFSDF4444"}},
                {"capability": "get_order_current_approver", "entities": {"order_no": "DFSDF4444"}},
            ],
        }
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "plan_capabilities"


def test_approval_word_is_not_a_write_complexity_signal():
    """查询审批流程不是写操作，也不应由关键词触发规划。"""
    from app.orchestrator.query_understanding import _WRITE_SIGNALS

    assert "审批" not in _WRITE_SIGNALS


@pytest.mark.asyncio
async def test_order_handler_without_snapshot_returns_structured_need_input():
    """已接入的订单流程处理器缺少权限快照时必须安全拒绝。"""
    result = await langgraph_flow.order_workflow_node({
        "capability_request": {
            "capability": "get_order_workflow",
            "entities": {"order_no": "DFSDF4444"},
        },
        "trace_id": "trace-4",
    })

    assert result["result"] == {
        "status": "need_input",
        "capability": "get_order_workflow",
        "message": "订单审批流程权限信息不完整，请稍后再试",
        "data": {"missing_fields": []},
        "trace_id": "trace-4",
    }


@pytest.mark.asyncio
async def test_capability_permission_uses_realtime_snapshot(monkeypatch):
    """单能力执行前应使用实时权限快照，而不是 JWT 中的旧权限。"""
    async def get_snapshot(user_id):
        assert user_id == 12
        return SimpleNamespace(
            user_id=12, username="admin5", real_name="管理员五",
            is_super_admin=False, roles=["ROLE_ADMIN"], permission_codes=["order:read"],
            warehouse_ids=[5, 6], region_ids=[], customer_ids=[], product_ids=[],
        )

    monkeypatch.setattr(langgraph_flow.permission_snapshot_service, "get", get_snapshot)
    result = await langgraph_flow.capability_permission_node({
        "user_id": 12,
        "capability_request": {
            "capability": "get_order_workflow",
            "entities": {"order_no": "DFSDF4444"},
        },
    })

    assert result["user_permissions"]["warehouse_ids"] == [5, 6]
    assert result["user_info"]["roles"] == ["ROLE_ADMIN"]


@pytest.mark.asyncio
async def test_multiple_capabilities_use_validated_requests_not_legacy_planner(monkeypatch):
    """多能力请求只能由协议中已校验的能力分发，不能重交 LLM 规划。"""
    async def unexpected_plan(*args, **kwargs):
        raise AssertionError("多能力路由不得调用 planner.plan_task")

    monkeypatch.setattr(langgraph_flow.planner, "plan_task", unexpected_plan)
    result = await langgraph_flow.plan_capabilities_node({
        "capability_request": {
            "capability": "get_order_workflow",
            "entities": {"order_no": "DFSDF4444"},
            "capabilities": [
                {"capability": "get_order_workflow", "entities": {"order_no": "DFSDF4444"}},
                {"capability": "create_business_trip_request", "entities": {"destination": "北京"}},
            ],
        },
        "trace_id": "trace-plan",
    })

    assert result["result"]["status"] == "need_input"
    assert result["result"]["capability"] == "get_order_workflow"
    assert result["result"]["trace_id"] == "trace-plan"
    assert [item["capability"] for item in result["result"]["data"]["results"]] == [
        "get_order_workflow", "create_business_trip_request",
    ]
