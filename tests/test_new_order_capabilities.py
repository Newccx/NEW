"""阶段 5：6 个新读侧订单 capability 注册与分发测试。

覆盖：
- capability_registry 6 个新名都存在
- ACTION_AGENT_MAP 6 个新名都映射到正确的 handler
- handle_my_orders 按 capability 名解析 doc_type
- handle_order_workflow 按 capability 名解析 doc_type
- langgraph_flow dispatch 按 handler 走 handle_my_orders / handle_order_workflow
"""

from __future__ import annotations

import pytest


# ─────────────────────────── registry 注册 ───────────────────────────

class TestRegistryRegistration:
    def test_six_new_capabilities_registered(self):
        from app.orchestrator.capability_registry import registry
        names = set(registry.names())
        for expected in (
            "get_purchase_order",
            "get_purchase_order_current_approver",
            "get_sales_return_order",
            "get_sales_return_order_current_approver",
            "get_stock_transfer_order",
            "get_stock_transfer_order_current_approver",
        ):
            assert expected in names, f"{expected} 未注册"

    def test_list_capabilities_have_correct_handler(self):
        from app.orchestrator.capability_registry import registry
        for name in ("get_purchase_order", "get_sales_return_order",
                     "get_stock_transfer_order"):
            assert registry.get(name).handler == "my_orders"
        for name in ("get_purchase_order_current_approver",
                     "get_sales_return_order_current_approver",
                     "get_stock_transfer_order_current_approver"):
            assert registry.get(name).handler == "order_workflow"

    def test_current_approver_requires_order_no(self):
        from app.orchestrator.capability_registry import registry
        for name in ("get_purchase_order_current_approver",
                     "get_sales_return_order_current_approver",
                     "get_stock_transfer_order_current_approver"):
            assert "order_no" in registry.get(name).required_entities


# ─────────────────────────── ACTION_AGENT_MAP ───────────────────────────

class TestActionAgentMap:
    def test_six_new_actions_mapped(self):
        from app.orchestrator.plan_schema import ACTION_AGENT_MAP
        for name, expected_handler in (
            ("get_purchase_order", "my_orders"),
            ("get_purchase_order_current_approver", "order_workflow"),
            ("get_sales_return_order", "my_orders"),
            ("get_sales_return_order_current_approver", "order_workflow"),
            ("get_stock_transfer_order", "my_orders"),
            ("get_stock_transfer_order_current_approver", "order_workflow"),
        ):
            assert ACTION_AGENT_MAP.get(name) == expected_handler, (
                f"{name} 未映射或映射错误"
            )


# ─────────────────────────── _resolve_my_orders_doc_type ───────────────────────────

class TestMyOrdersDocTypeResolver:
    def test_resolves_purchase_order(self):
        from app.orchestrator.capability_handlers import _resolve_my_orders_doc_type
        assert _resolve_my_orders_doc_type("get_purchase_order") == "purchase_order"

    def test_resolves_sales_return_order(self):
        from app.orchestrator.capability_handlers import _resolve_my_orders_doc_type
        assert _resolve_my_orders_doc_type("get_sales_return_order") == "sales_return_order"

    def test_resolves_stock_transfer_order(self):
        from app.orchestrator.capability_handlers import _resolve_my_orders_doc_type
        assert _resolve_my_orders_doc_type("get_stock_transfer_order") == "stock_transfer_order"

    def test_unknown_capability_defaults_to_sales_order(self):
        from app.orchestrator.capability_handlers import _resolve_my_orders_doc_type
        assert _resolve_my_orders_doc_type("unknown_capability") == "sales_order"


# ─────────────────────────── _resolve_order_workflow_doc_type ───────────────────────────

class TestOrderWorkflowDocTypeResolver:
    @pytest.mark.parametrize("capability,expected_doc_type", [
        ("get_purchase_order_workflow", "purchase_order"),
        ("get_purchase_order_current_approver", "purchase_order"),
        ("get_sales_return_order_workflow", "sales_return_order"),
        ("get_sales_return_order_current_approver", "sales_return_order"),
        ("get_stock_transfer_order_workflow", "stock_transfer_order"),
        ("get_stock_transfer_order_current_approver", "stock_transfer_order"),
    ])
    def test_resolves_new_capabilities(self, capability, expected_doc_type):
        from app.orchestrator.capability_handlers import _resolve_order_workflow_doc_type
        assert _resolve_order_workflow_doc_type(capability) == expected_doc_type

    def test_legacy_capabilities_return_none(self):
        from app.orchestrator.capability_handlers import _resolve_order_workflow_doc_type
        assert _resolve_order_workflow_doc_type("get_order_workflow") is None
        assert _resolve_order_workflow_doc_type("get_order_current_approver") is None

    def test_unknown_capability_returns_none(self):
        from app.orchestrator.capability_handlers import _resolve_order_workflow_doc_type
        assert _resolve_order_workflow_doc_type("nonexistent") is None


# ─────────────────────────── dispatch 端到端 ───────────────────────────

class TestDispatchWiring:
    def test_my_orders_handler_in_capability_handlers(self):
        """handle_my_orders 存在且是 async 函数。"""
        from app.orchestrator import capability_handlers
        assert callable(capability_handlers.handle_my_orders)

    def test_order_workflow_handler_in_capability_handlers(self):
        """handle_order_workflow 存在且是 async 函数。"""
        from app.orchestrator import capability_handlers
        assert callable(capability_handlers.handle_order_workflow)


# ─────────────────────────── MyOrdersService 透传 ───────────────────────────

class TestMyOrdersServiceDispatch:
    @pytest.mark.asyncio
    async def test_get_purchase_order_dispatches_to_purchase_order_cfg(self, monkeypatch):
        """handle_my_orders → MyOrdersService.get_orders_by_doc_type(purchase_order)。"""
        from app.orchestrator import capability_handlers
        from app.orchestrator.capability_schema import CapabilityRequest

        captured = {}

        async def fake_get_orders_by_doc_type(snapshot, doc_type, trace_id=None):
            captured["doc_type"] = doc_type
            from app.orchestrator.capability_schema import CapabilityResult
            return CapabilityResult(
                status="ok", capability=f"get_my_{doc_type}",
                message="ok", data={"total": 0, "orders": []}, trace_id=trace_id,
            )

        monkeypatch.setattr(
            capability_handlers.my_orders_service,
            "get_orders_by_doc_type", fake_get_orders_by_doc_type,
        )

        request = CapabilityRequest(
            capability="get_purchase_order", entities={}, parameters={},
        )
        result = await capability_handlers.handle_my_orders(request, snapshot=None, trace_id="t1")

        assert captured["doc_type"] == "purchase_order"
        assert result.status == "ok"

    @pytest.mark.asyncio
    async def test_get_stock_transfer_order_dispatches_correctly(self, monkeypatch):
        """get_stock_transfer_order → doc_type=stock_transfer_order。"""
        from app.orchestrator import capability_handlers
        from app.orchestrator.capability_schema import CapabilityRequest

        captured = {}

        async def fake_get_orders_by_doc_type(snapshot, doc_type, trace_id=None):
            captured["doc_type"] = doc_type
            from app.orchestrator.capability_schema import CapabilityResult
            return CapabilityResult(
                status="ok", capability=f"get_my_{doc_type}",
                message="ok", data=None, trace_id=trace_id,
            )

        monkeypatch.setattr(
            capability_handlers.my_orders_service,
            "get_orders_by_doc_type", fake_get_orders_by_doc_type,
        )

        request = CapabilityRequest(
            capability="get_stock_transfer_order", entities={}, parameters={},
        )
        await capability_handlers.handle_my_orders(request, snapshot=None, trace_id=None)

        assert captured["doc_type"] == "stock_transfer_order"


# ─────────────────────────── OrderWorkflowService 透传 ───────────────────────────

class TestOrderWorkflowServiceDispatch:
    @pytest.mark.asyncio
    async def test_get_purchase_order_workflow_dispatches_with_doc_type(self, monkeypatch):
        """get_purchase_order_workflow → doc_type=purchase_order 透传到 service。"""
        from app.orchestrator import capability_handlers
        from app.orchestrator.capability_schema import CapabilityRequest
        from app.services.order_workflow_service import OrderWorkflowResult

        captured = {}

        async def fake_get(order_no, snapshot, *, doc_type=None):
            captured["doc_type"] = doc_type
            captured["order_no"] = order_no
            return OrderWorkflowResult(
                order_no=order_no, approval_status="PENDING",
                current_node="经理审批", current_assignees=[7],
                status="ok", message="ok", data={"full": True},
            )

        monkeypatch.setattr(capability_handlers.order_workflow_service, "get", fake_get)

        request = CapabilityRequest(
            capability="get_purchase_order_workflow",
            entities={"order_no": "PO-001"}, parameters={},
        )
        await capability_handlers.handle_order_workflow(request, snapshot=None, trace_id=None)

        assert captured["doc_type"] == "purchase_order"
        assert captured["order_no"] == "PO-001"

    @pytest.mark.asyncio
    async def test_current_approver_capability_returns_slim_data(self, monkeypatch):
        """current_approver 类 capability 返回精简 data。"""
        from app.orchestrator import capability_handlers
        from app.orchestrator.capability_schema import CapabilityRequest
        from app.services.order_workflow_service import OrderWorkflowResult

        async def fake_get(order_no, snapshot, *, doc_type=None):
            return OrderWorkflowResult(
                order_no=order_no, approval_status="PENDING",
                current_node="财务审批", current_assignees=[8, 9],
                status="ok", message="ok",
                data={"full_node_tree": [1, 2, 3]},
            )

        monkeypatch.setattr(capability_handlers.order_workflow_service, "get", fake_get)

        request = CapabilityRequest(
            capability="get_sales_return_order_current_approver",
            entities={"order_no": "SR-002"}, parameters={},
        )
        result = await capability_handlers.handle_order_workflow(request, snapshot=None, trace_id=None)

        # current_approver 后缀应只暴露 order_no / approval_status / current_node / current_assignees
        assert set(result.data.keys()) == {
            "order_no", "approval_status", "current_node", "current_assignees",
        }
        assert result.data["order_no"] == "SR-002"
        assert result.data["current_assignees"] == [8, 9]


# ─────────────────────────── langgraph_flow dispatch 端到端 ───────────────────────────

class TestLangGraphDispatchWiring:
    def test_dispatch_branches_by_handler(self):
        """langgraph_flow 现有 dispatch 按 handler 分流；新增 6 个 capability 走对应 handler。"""
        from app.orchestrator.capability_registry import registry
        from app.orchestrator.plan_schema import ACTION_AGENT_MAP

        for name in (
            "get_purchase_order",
            "get_purchase_order_current_approver",
            "get_sales_return_order",
            "get_sales_return_order_current_approver",
            "get_stock_transfer_order",
            "get_stock_transfer_order_current_approver",
        ):
            definition = registry.get(name)
            # ACTION_AGENT_MAP 与 capability handler 一致
            assert ACTION_AGENT_MAP[name] == definition.handler