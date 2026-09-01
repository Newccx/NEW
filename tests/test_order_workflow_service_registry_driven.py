"""OrderWorkflowService 注册表驱动测试（阶段 5）。

覆盖：
- 显式 doc_type 命中 cfg
- 无 doc_type 时按 no_prefix_hint 剪枝（如 "PO-" → purchase_order）
- 无 doc_type 时遍历 cfg 命中（向后兼容旧 sales_order 路径）
- 全 cfg 未命中 → NotImplementedError
- 7 类 cfg 各自走完 get 流程
- 旧 get(order_no, snapshot) 二参签名保持兼容
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


# ─────────────────────────── 显式 doc_type 命中 ───────────────────────────

class TestExplicitDocType:
    """调用方显式传 doc_type → 直接走 OrderTableRegistry.get(doc_type)。"""

    @pytest.mark.asyncio
    async def test_explicit_doc_type_purchase_order_uses_registry_cfg(
        self, monkeypatch,
    ):
        """doc_type="purchase_order" → SQL 走 purchase_order 表 + PURCHASE_ORDER_VIEW 守卫。"""
        from app.services.order_workflow_service import OrderWorkflowService
        from app.services.order_table_registry import OrderTableRegistry

        captured = {"sql": [], "params": []}

        async def fake_execute_query(sql, params=None):
            captured["sql"].append(sql)
            captured["params"].append(params)
            # 第一条查主单：返回一行
            if "FROM purchase_order" in sql:
                return [{"id": 1, "order_no": "PO-001", "warehouse_id": 10}]
            # 第二条查审批实例：返回 None（无审批流）
            if "FROM sys_approval_instance" in sql:
                return []
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["PURCHASE_ORDER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )

        svc = OrderWorkflowService()
        result = await svc.get("PO-001", snapshot, doc_type="purchase_order")

        # 主表查询用 purchase_order
        assert any("FROM purchase_order" in s for s in captured["sql"])
        assert any("FROM sys_approval_instance" in s for s in captured["sql"])
        assert result.status == "ok"
        assert result.order_no == "PO-001"


# ─────────────────────────── 无 doc_type 解析（剪枝 + 遍历） ───────────────────────────

class TestImplicitDocTypeResolution:
    """无 doc_type 参数 → 按 no_prefix_hint 剪枝 → 全未命中遍历 cfg → 全未命中 NotImplementedError。"""

    @pytest.mark.asyncio
    async def test_no_prefix_hint_prunes_to_purchase_order(self, monkeypatch):
        """order_no='PO-001' 以 PO- 开头 → 只查 purchase_order 表，不查 sales_order。"""
        from app.services.order_workflow_service import OrderWorkflowService

        queried_tables = []

        async def fake_execute_query(sql, params=None):
            # 记录访问的主表名
            for table in (
                "sales_order", "purchase_order", "stock_in_order", "stock_out_order",
                "stock_transfer_order", "sales_return_order", "expense_reimbursement",
            ):
                if f"FROM {table}" in sql:
                    queried_tables.append(table)
            if "FROM purchase_order" in sql:
                return [{"id": 1, "order_no": "PO-001", "warehouse_id": 10}]
            if "FROM sys_approval_instance" in sql:
                return []
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["PURCHASE_ORDER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )
        svc = OrderWorkflowService()
        result = await svc.get("PO-001", snapshot)

        # PO- 剪枝后只查 purchase_order，不查 sales_order
        assert "purchase_order" in queried_tables
        assert "sales_order" not in queried_tables
        assert result.order_no == "PO-001"

    @pytest.mark.asyncio
    async def test_prefix_STO_prunes_to_stock_transfer_order(self, monkeypatch):
        from app.services.order_workflow_service import OrderWorkflowService

        queried_tables = []

        async def fake_execute_query(sql, params=None):
            for table in (
                "sales_order", "purchase_order", "stock_in_order", "stock_out_order",
                "stock_transfer_order", "sales_return_order", "expense_reimbursement",
            ):
                if f"FROM {table}" in sql:
                    queried_tables.append(table)
            if "FROM stock_transfer_order" in sql:
                return [{"id": 1, "transfer_no": "STO-007", "warehouse_id": 10}]
            if "FROM sys_approval_instance" in sql:
                return []
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["STOCK_TRANSFER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )
        svc = OrderWorkflowService()
        result = await svc.get("STO-007", snapshot)

        assert "stock_transfer_order" in queried_tables
        assert result.order_no == "STO-007"

    @pytest.mark.asyncio
    async def test_prefix_SR_prunes_to_sales_return_order(self, monkeypatch):
        from app.services.order_workflow_service import OrderWorkflowService

        queried_tables = []

        async def fake_execute_query(sql, params=None):
            for table in (
                "sales_order", "purchase_order", "stock_in_order", "stock_out_order",
                "stock_transfer_order", "sales_return_order", "expense_reimbursement",
            ):
                if f"FROM {table}" in sql:
                    queried_tables.append(table)
            if "FROM sales_return_order" in sql:
                return [{"id": 1, "return_no": "SR-001", "warehouse_id": 10}]
            if "FROM sys_approval_instance" in sql:
                return []
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["SALES_ORDER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )
        svc = OrderWorkflowService()
        result = await svc.get("SR-001", snapshot)

        assert "sales_return_order" in queried_tables
        assert result.order_no == "SR-001"


# ─────────────────────────── 全 cfg 未命中 ───────────────────────────

class TestNoCfgMatch:
    """显式传 doc_type 但 registry 不存在 → NotImplementedError。"""

    @pytest.mark.asyncio
    async def test_explicit_unknown_doc_type_raises_not_implemented(self, monkeypatch):
        from app.services.order_workflow_service import OrderWorkflowService

        async def fake_execute_query(sql, params=None):
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["SALES_ORDER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )
        svc = OrderWorkflowService()
        with pytest.raises(NotImplementedError) as exc_info:
            await svc.get("any_order", snapshot, doc_type="nonexistent_type")
        assert "未注册" in str(exc_info.value)


# ─────────────────────────── 旧 get(order_no, snapshot) 兼容 ───────────────────────────

class TestLegacySignature:
    """旧 get(order_no, snapshot) 二参签名仍可用，无 doc_type 时向后兼容 sales_order 路径。"""

    @pytest.mark.asyncio
    async def test_legacy_two_arg_signature_still_works(self, monkeypatch):
        """不传 doc_type → order_no 无 prefix 时遍历 cfg 命中 sales_order（向后兼容）。"""
        from app.services.order_workflow_service import OrderWorkflowService

        queried_tables = []

        async def fake_execute_query(sql, params=None):
            for table in (
                "sales_order", "purchase_order", "stock_in_order", "stock_out_order",
                "stock_transfer_order", "sales_return_order", "expense_reimbursement",
            ):
                if f"FROM {table}" in sql:
                    queried_tables.append(table)
            # 第一个 cfg 命中 sales_order 返回行，其他返回空
            if "FROM sales_order" in sql:
                return [{"id": 1, "order_no": "ORD-001", "warehouse_id": 10}]
            if "FROM sys_approval_instance" in sql:
                return []
            return []

        monkeypatch.setattr(
            "app.services.order_workflow_service.execute_query",
            fake_execute_query,
        )

        snapshot = SimpleNamespace(
            is_super_admin=False,
            permission_codes=["SALES_ORDER_VIEW"],
            warehouse_ids=[10], region_ids=[], customer_ids=[], product_ids=[],
        )
        svc = OrderWorkflowService()
        # 旧调用：get(order_no, snapshot) —— 二参
        result = await svc.get("ORD-001", snapshot)

        assert result.status == "ok"
        assert result.order_no == "ORD-001"


# ─────────────────────────── 7 类 cfg 各自走完 ───────────────────────────

@pytest.mark.parametrize("doc_type,prefix,table_name", [
    ("sales_order", "SO-", "sales_order"),
    ("purchase_order", "PO-", "purchase_order"),
    ("stock_in_order", "IN-", "stock_in_order"),
    ("stock_out_order", "OUT-", "stock_out_order"),
    ("stock_transfer_order", "STO-", "stock_transfer_order"),
    ("sales_return_order", "SR-", "sales_return_order"),
    ("expense_reimbursement", "EX-", "expense_reimbursement"),
])
@pytest.mark.asyncio
async def test_each_doc_type_completes_get_flow(
    doc_type, prefix, table_name, monkeypatch,
):
    """7 类 cfg 各自走完 get 流程：主表查询 + 审批流查询 + 返回结构化结果。"""
    from app.services.order_workflow_service import OrderWorkflowService

    queried_tables = []

    async def fake_execute_query(sql, params=None):
        for t in (
            "sales_order", "purchase_order", "stock_in_order", "stock_out_order",
            "stock_transfer_order", "sales_return_order", "expense_reimbursement",
        ):
            if f"FROM {t}" in sql:
                queried_tables.append(t)
        if f"FROM {table_name}" in sql:
            # 返回带 no_column 名的主单
            cfg_col = {
                "sales_order": "order_no", "purchase_order": "order_no",
                "stock_in_order": "in_no", "stock_out_order": "out_no",
                "stock_transfer_order": "transfer_no",
                "sales_return_order": "return_no",
                "expense_reimbursement": "reimbursement_no",
            }[table_name]
            return [{"id": 1, cfg_col: f"{prefix}001", "warehouse_id": 10}]
        if "FROM sys_approval_instance" in sql:
            return []
        return []

    monkeypatch.setattr(
        "app.services.order_workflow_service.execute_query",
        fake_execute_query,
    )

    # 通用权限（任何 VIEW 都能通过 has_permission 守卫）
    snapshot = SimpleNamespace(
        is_super_admin=True,  # 超级管理员跳过权限检查
        permission_codes=[], warehouse_ids=[], region_ids=[], customer_ids=[],
        product_ids=[],
    )
    svc = OrderWorkflowService()
    order_no = f"{prefix}001"
    result = await svc.get(order_no, snapshot, doc_type=doc_type)

    # 走完且仅访问目标主表
    assert table_name in queried_tables, f"{doc_type} 没访问 {table_name}"
    assert result.status == "ok"
    assert result.order_no == order_no