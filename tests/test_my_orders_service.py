"""“查询我的订单”专用能力测试。"""

import pytest

from app.services.permission_snapshot_service import PermissionSnapshot


def make_snapshot(**overrides):
    values = {
        "user_id": 12,
        "username": "admin5",
        "real_name": "王横",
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
async def test_returns_only_orders_inside_current_data_scope(monkeypatch):
    """订单列表在功能权限和数据范围内时才返回可见订单。"""
    from app.services import my_orders_service as module

    async def fake_query(sql, params):
        assert "LIMIT 20" in sql
        assert params == {}
        return [
            {"id": 2, "order_no": "SO-OK", "customer_id": 9, "warehouse_id": 5, "status": "SUBMITTED"},
            {"id": 3, "order_no": "SO-HIDDEN", "customer_id": 99, "warehouse_id": 5, "status": "DRAFT"},
        ]

    monkeypatch.setattr(module, "execute_query", fake_query)
    result = await module.MyOrdersService().get(make_snapshot())

    assert result.status == "ok"
    assert result.data["total"] == 1
    assert result.data["orders"] == [{"id": 2, "order_no": "SO-OK", "status": "SUBMITTED"}]


@pytest.mark.asyncio
async def test_denies_my_orders_without_sales_order_view_permission(monkeypatch):
    """无销售订单查看权限时不得读取或泄露订单列表。"""
    from app.services import my_orders_service as module

    async def unexpected_query(sql, params):
        raise AssertionError("无功能权限时不得查询订单")

    monkeypatch.setattr(module, "execute_query", unexpected_query)
    result = await module.MyOrdersService().get(make_snapshot(permission_codes=[]))

    assert result.status == "denied"
    assert result.data is None
