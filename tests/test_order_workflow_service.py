"""订单审批流程专用查询测试。"""

import pytest

from app.services.permission_snapshot_service import PermissionSnapshot


def make_snapshot(**overrides):
    values = {
        "user_id": 12,
        "username": "admin5",
        "real_name": "管理员五",
        "is_super_admin": False,
        "roles": ["ROLE_ADMIN"],
        "permission_codes": ["SALES_ORDER_VIEW"],
        "warehouse_ids": [5],
        "region_ids": [],
        "customer_ids": [9],
        "product_ids": [],
    }
    values.update(overrides)
    return PermissionSnapshot(**values)


@pytest.mark.asyncio
async def test_returns_current_assignee_for_accessible_order(monkeypatch):
    """有功能权限且在数据范围内的订单应返回当前待办处理人。"""
    from app.services import order_workflow_service as module

    calls = []

    async def fake_query(sql, params):
        calls.append((sql, params))
        if "sales_order" in sql:
            return [{"id": 41, "order_no": "DFSDF4444", "customer_id": 9, "warehouse_id": 5, "status": "SUBMITTED"}]
        if "sys_approval_instance" in sql:
            return [{"id": 81, "biz_id": 41, "current_node_id": 91, "status": "PENDING"}]
        if "sys_approval_node_instance" in sql:
            return [{"id": 91, "instance_id": 81, "approver_id": 21, "status": "PENDING"}]
        return [{"instance_id": 81, "action": "SUBMIT", "created_at": "2026-08-25"}]

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get("DFSDF4444", make_snapshot())

    assert result.status == "ok"
    assert result.current_node == "91"
    assert result.current_assignees == [21]
    assert result.approval_status == "审批中"
    assert calls[0][1] == {"order_no": "DFSDF4444"}
    assert all("DFSDF4444" not in sql for sql, _ in calls)


@pytest.mark.asyncio
async def test_denies_order_without_function_permission(monkeypatch):
    """订单存在但没有销售订单查看权限时不得泄露审批信息。"""
    from app.services import order_workflow_service as module

    async def fake_query(sql, params):
        return [{"id": 41, "order_no": "DFSDF4444", "customer_id": 9, "warehouse_id": 5}]

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get(
        "DFSDF4444", make_snapshot(permission_codes=[]),
    )

    assert result.status == "denied"
    assert result.data is None


@pytest.mark.asyncio
async def test_denies_user_with_no_data_scopes_before_order_lookup(monkeypatch):
    """非超级管理员没有任何数据范围时，不能先读取订单信息。"""
    from app.services import order_workflow_service as module

    async def unexpected_query(sql, params):
        raise AssertionError("空范围用户不得查询订单或审批数据")

    monkeypatch.setattr(module, "execute_query", unexpected_query)
    result = await module.OrderWorkflowService().get(
        "DFSDF4444",
        make_snapshot(warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[]),
    )

    assert result.status == "denied"
    assert result.data is None


@pytest.mark.asyncio
async def test_hides_order_outside_scope(monkeypatch):
    """订单不在客户或仓库范围内时应以拒绝结果隐藏。"""
    from app.services import order_workflow_service as module

    async def fake_query(sql, params):
        return [{"id": 41, "order_no": "OUTSIDE-SCOPE-ORDER", "customer_id": 99, "warehouse_id": 7}]

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get("OUTSIDE-SCOPE-ORDER", make_snapshot())

    assert result.status == "denied"
    assert result.data is None


@pytest.mark.asyncio
async def test_returns_not_found_without_disclosing_other_orders(monkeypatch):
    """不存在的订单返回明确结果，且不继续查询审批表。"""
    from app.services import order_workflow_service as module

    async def fake_query(sql, params):
        return []

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get("NOT-FOUND", make_snapshot())

    assert result.status == "not_found"
    assert result.data is None


@pytest.mark.asyncio
async def test_countersign_returns_all_active_assignees(monkeypatch):
    """同一审批节点存在多个待办时应明确返回会签状态。"""
    from app.services import order_workflow_service as module

    async def fake_query(sql, params):
        if "sales_order" in sql:
            return [{"id": 41, "order_no": "DFSDF4444", "customer_id": 9, "warehouse_id": 5, "status": "SUBMITTED"}]
        if "sys_approval_instance" in sql:
            return [{"id": 81, "biz_id": 41, "current_node_id": 91, "status": "PENDING"}]
        if "sys_approval_node_instance" in sql:
            return [
                {"id": 91, "instance_id": 81, "approver_id": 21, "status": "PENDING"},
                {"id": 92, "instance_id": 81, "approver_id": 22, "status": "PENDING"},
            ]
        return []

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get("DFSDF4444", make_snapshot())

    assert result.approval_status == "会签中"
    assert result.current_assignees == [21, 22]


@pytest.mark.asyncio
@pytest.mark.parametrize("instance_status, expected", [("APPROVED", "已审批"), ("REJECTED", "已驳回")])
async def test_returns_final_approval_outcomes(monkeypatch, instance_status, expected):
    """已审批和已驳回状态必须按真实审批实例返回。"""
    from app.services import order_workflow_service as module

    async def fake_query(sql, params):
        if "sales_order" in sql:
            return [{"id": 41, "order_no": "DFSDF4444", "customer_id": 9, "warehouse_id": 5, "status": "SUBMITTED"}]
        if "sys_approval_instance" in sql:
            return [{"id": 81, "biz_id": 41, "current_node_id": None, "status": instance_status}]
        return []

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.OrderWorkflowService().get("DFSDF4444", make_snapshot())

    assert result.status == "ok"
    assert result.approval_status == expected
