"""MyOrdersService 注册表驱动测试（阶段 5）。

覆盖：
- 旧 get() 等价调 sales_order（向后兼容）
- get_orders_by_doc_type 走 purchase_order / stock_in_order 等其他 doc_type
- 范围守卫（cfg.scope_columns 校验）
- view_permission 拒绝
- list_default_limit 由 cfg 控制
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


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
    from app.services.permission_snapshot_service import PermissionSnapshot
    return PermissionSnapshot(**values)


# ─────────────────────────── 旧 get() 等价 ───────────────────────────

class TestLegacyGet:
    @pytest.mark.asyncio
    async def test_get_still_returns_sales_order_list(self, monkeypatch):
        """旧 get() 不传 doc_type → 仍按 sales_order 走。"""
        from app.services import my_orders_service as module

        async def fake_query(sql, params):
            assert "FROM sales_order" in sql
            return [
                {"id": 2, "order_no": "SO-OK", "customer_id": 9, "warehouse_id": 5,
                 "status": "SUBMITTED"},
            ]

        monkeypatch.setattr(module, "execute_query", fake_query)
        result = await module.MyOrdersService().get(make_snapshot())

        assert result.status == "ok"
        assert result.data["total"] == 1
        assert result.data["orders"][0]["order_no"] == "SO-OK"


# ─────────────────────────── get_orders_by_doc_type 多 doc_type ───────────────────────────

class TestGetOrdersByDocType:
    @pytest.mark.asyncio
    async def test_purchase_order_returns_warehouse_filtered_list(self, monkeypatch):
        """doc_type='purchase_order' → SQL 走 purchase_order + warehouse 范围过滤。"""
        from app.services import my_orders_service as module

        async def fake_query(sql, params):
            assert "FROM purchase_order" in sql
            return [
                {"id": 11, "order_no": "PO-OK", "warehouse_id": 5, "status": "DRAFT"},
                {"id": 12, "order_no": "PO-HIDDEN", "warehouse_id": 99, "status": "DRAFT"},
            ]

        monkeypatch.setattr(module, "execute_query", fake_query)
        snap = make_snapshot(permission_codes=["PURCHASE_ORDER_VIEW"])
        result = await module.MyOrdersService().get_orders_by_doc_type(
            snap, "purchase_order",
        )

        assert result.status == "ok"
        # warehouse_id=5 在 [5] 内可见；warehouse_id=99 不在 → 被过滤
        assert result.data["total"] == 1
        assert result.data["orders"][0]["order_no"] == "PO-OK"

    @pytest.mark.asyncio
    async def test_stock_in_order_uses_50_limit(self, monkeypatch):
        """stock_in_order.list_default_limit=50 → SQL 含 LIMIT 50。"""
        from app.services import my_orders_service as module

        captured_sql = []

        async def fake_query(sql, params):
            captured_sql.append(sql)
            return []

        monkeypatch.setattr(module, "execute_query", fake_query)
        snap = make_snapshot(permission_codes=["STOCK_IN_VIEW"])
        await module.MyOrdersService().get_orders_by_doc_type(snap, "stock_in_order")

        assert any("LIMIT 50" in s for s in captured_sql)

    @pytest.mark.asyncio
    async def test_unknown_doc_type_returns_error(self, monkeypatch):
        """未知 doc_type → CapabilityResult(status='error')，不抛异常。"""
        from app.services import my_orders_service as module

        async def unexpected_query(sql, params):
            raise AssertionError("未知 doc_type 时不应查询")

        monkeypatch.setattr(module, "execute_query", unexpected_query)
        result = await module.MyOrdersService().get_orders_by_doc_type(
            make_snapshot(), "nonexistent_doc_type",
        )

        assert result.status == "error"
        assert "未注册" in result.message


# ─────────────────────────── 权限守卫 ───────────────────────────

class TestPermissionGuard:
    @pytest.mark.asyncio
    async def test_denies_when_view_permission_missing(self, monkeypatch):
        """无 PURCHASE_ORDER_VIEW 时拒绝（即使有 SALES_ORDER_VIEW）。"""
        from app.services import my_orders_service as module

        async def unexpected_query(sql, params):
            raise AssertionError("无 view 权限时不应查询")

        monkeypatch.setattr(module, "execute_query", unexpected_query)
        snap = make_snapshot(permission_codes=["SALES_ORDER_VIEW"])  # 无 PURCHASE_ORDER_VIEW
        result = await module.MyOrdersService().get_orders_by_doc_type(
            snap, "purchase_order",
        )

        assert result.status == "denied"

    @pytest.mark.asyncio
    async def test_super_admin_bypasses_scope_check(self, monkeypatch):
        """超级管理员走范围守卫时不拒绝（scope_columns 校验不影响）。"""
        from app.services import my_orders_service as module

        async def fake_query(sql, params):
            return [
                {"id": 1, "order_no": "PO-1", "warehouse_id": 999, "status": "DRAFT"},
            ]

        monkeypatch.setattr(module, "execute_query", fake_query)
        snap = make_snapshot(is_super_admin=True, permission_codes=["PURCHASE_ORDER_VIEW"])
        result = await module.MyOrdersService().get_orders_by_doc_type(
            snap, "purchase_order",
        )

        assert result.status == "ok"
        assert result.data["total"] == 1


# ─────────────────────────── 范围守卫 ───────────────────────────

class TestScopeGuard:
    @pytest.mark.asyncio
    async def test_filters_orders_outside_warehouse_scope(self, monkeypatch):
        """warehouse_id 不在 snapshot.warehouse_ids → 过滤。"""
        from app.services import my_orders_service as module

        async def fake_query(sql, params):
            return [
                {"id": 1, "order_no": "PO-IN", "warehouse_id": 5, "status": "DRAFT"},
                {"id": 2, "order_no": "PO-OUT", "warehouse_id": 99, "status": "DRAFT"},
            ]

        monkeypatch.setattr(module, "execute_query", fake_query)
        snap = make_snapshot(permission_codes=["PURCHASE_ORDER_VIEW"])
        result = await module.MyOrdersService().get_orders_by_doc_type(
            snap, "purchase_order",
        )

        assert result.data["total"] == 1
        assert result.data["orders"][0]["order_no"] == "PO-IN"


# ─────────────────────────── limit 参数覆盖 ───────────────────────────

class TestLimitOverride:
    @pytest.mark.asyncio
    async def test_explicit_limit_overrides_cfg_default(self, monkeypatch):
        """显式 limit=5 → SQL 含 LIMIT 5（覆盖 cfg.list_default_limit）。"""
        from app.services import my_orders_service as module

        captured_sql = []

        async def fake_query(sql, params):
            captured_sql.append(sql)
            return []

        monkeypatch.setattr(module, "execute_query", fake_query)
        snap = make_snapshot(permission_codes=["SALES_ORDER_VIEW"])
        await module.MyOrdersService().get_orders_by_doc_type(
            snap, "sales_order", limit=5,
        )

        assert any("LIMIT 5" in s for s in captured_sql)