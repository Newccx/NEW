"""OrderTableRegistry 注册表测试（阶段 5）。

覆盖：
- 默认注册条目齐全（sales_order / purchase_order / stock_in_order / stock_out_order /
  stock_transfer_order / sales_return_order / expense_reimbursement 共 7 条）
- OrderTableConfig dataclass 字段完整
- register/get/get_by_table/list_keys/reset API 行为
- 测试隔离：reset 清空不影响其他测试（依赖默认初始化）
"""

from __future__ import annotations

import pytest


# ─────────────────────────── 默认注册完整性 ───────────────────────────

class TestDefaultRegistry:
    """模块导入时一次性注册 7 条默认 cfg；任何测试改动后通过 reset + 重新加载恢复。"""

    REQUIRED_DOC_TYPES = (
        "sales_order",
        "purchase_order",
        "stock_in_order",
        "stock_out_order",
        "stock_transfer_order",
        "sales_return_order",
        "expense_reimbursement",
    )

    def test_all_default_doc_types_registered(self):
        from app.services.order_table_registry import OrderTableRegistry

        keys = OrderTableRegistry.list_keys()
        for doc_type in self.REQUIRED_DOC_TYPES:
            assert doc_type in keys, f"缺少默认注册条目: {doc_type}"

    def test_get_returns_config_for_registered_doc_type(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("sales_order")
        assert cfg is not None
        assert cfg.table_name == "sales_order"
        assert cfg.primary_key_column == "id"
        assert cfg.no_column == "order_no"

    def test_get_returns_none_for_unknown_doc_type(self):
        from app.services.order_table_registry import OrderTableRegistry

        assert OrderTableRegistry.get("xyz_unknown") is None


# ─────────────────────────── OrderTableConfig 字段完整性 ───────────────────────────

class TestOrderTableConfigFields:
    """每条 cfg 的 sys_approval_* 关联字段都应指向正确的生产表。"""

    def test_sales_order_config_has_sys_approval_links(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("sales_order")
        assert cfg.approval_instance_table == "sys_approval_instance"
        assert cfg.approval_instance_fk == "biz_id"
        assert cfg.approval_node_table == "sys_approval_node_instance"
        assert cfg.approval_node_fk == "instance_id"
        assert cfg.assignee_column == "approver_id"
        assert cfg.approval_log_table == "sys_approval_record"
        assert cfg.approval_log_fk == "instance_id"
        assert cfg.log_action_column == "action"

    def test_purchase_order_config_uses_warehouse_scope(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("purchase_order")
        assert "warehouse_id" in cfg.scope_columns

    def test_stock_in_order_config_has_in_no_column(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("stock_in_order")
        assert cfg.no_column == "in_no"
        assert cfg.no_prefix_hint.startswith("IN")

    def test_stock_out_order_config_has_out_no_column(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("stock_out_order")
        assert cfg.no_column == "out_no"
        assert cfg.no_prefix_hint.startswith("OUT")

    def test_stock_transfer_order_config_has_transfer_no(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("stock_transfer_order")
        assert cfg.no_column == "transfer_no"
        assert cfg.no_prefix_hint.startswith("STO")

    def test_sales_return_order_config_has_return_no(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("sales_return_order")
        assert cfg.no_column == "return_no"
        assert cfg.no_prefix_hint.startswith("SR")

    def test_expense_reimbursement_config_has_reimbursement_no(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get("expense_reimbursement")
        assert cfg.no_column == "reimbursement_no"
        assert cfg.no_prefix_hint.startswith("EX")

    def test_all_configs_have_view_permission_code(self):
        from app.services.order_table_registry import OrderTableRegistry

        for doc_type in TestDefaultRegistry.REQUIRED_DOC_TYPES:
            cfg = OrderTableRegistry.get(doc_type)
            assert cfg.view_permission_code, f"{doc_type} 缺少 view_permission_code"


# ─────────────────────────── 注册表 API 行为 ───────────────────────────

class TestRegistryAPI:
    """register/get_by_table/list_keys/reset 行为验证。"""

    def test_get_by_table_returns_config_for_known_table(self):
        from app.services.order_table_registry import OrderTableRegistry

        cfg = OrderTableRegistry.get_by_table("purchase_order")
        assert cfg is not None
        assert cfg.doc_type == "purchase_order"

    def test_get_by_table_returns_none_for_unknown_table(self):
        from app.services.order_table_registry import OrderTableRegistry

        assert OrderTableRegistry.get_by_table("nonexistent_table") is None

    def test_list_keys_returns_sorted_tuple(self):
        from app.services.order_table_registry import OrderTableRegistry

        keys = OrderTableRegistry.list_keys()
        assert isinstance(keys, tuple)
        assert keys == tuple(sorted(keys))

    def test_register_with_new_key(self):
        from app.services.order_table_registry import (
            OrderTableConfig, OrderTableRegistry,
        )

        try:
            cfg = OrderTableConfig(
                table_name="custom_table",
                primary_key_column="id",
                no_column="custom_no",
                scope_columns=(),
                approval_instance_table="sys_approval_instance",
                approval_instance_fk="biz_id",
                current_node_column="current_node_id",
                approval_node_table="sys_approval_node_instance",
                approval_node_fk="instance_id",
                assignee_column="approver_id",
                approval_log_table="sys_approval_record",
                approval_log_fk="instance_id",
                log_action_column="action",
                view_permission_code="CUSTOM_VIEW",
                doc_type="custom_order",
                list_default_limit=10,
                no_prefix_hint="CUS-",
            )
            OrderTableRegistry.register(cfg)
            fetched = OrderTableRegistry.get("custom_order")
            assert fetched is cfg
        finally:
            OrderTableRegistry.reset()
            # 恢复默认注册
            from app.services.order_table_registry import _register_defaults
            _register_defaults()

    def test_reset_clears_registry(self):
        from app.services.order_table_registry import OrderTableRegistry

        OrderTableRegistry.reset()
        assert OrderTableRegistry.list_keys() == ()
        # 恢复默认注册
        from app.services.order_table_registry import _register_defaults
        _register_defaults()


# ─────────────────────────── 旧 schema 兼容壳 ───────────────────────────

class TestLegacySchemaCompat:
    """OrderWorkflowTableMap.load() 应能继续工作（通过 registry 反查 sales_order）。"""

    def test_legacy_load_returns_sales_order_workflow_map(self):
        from app.services.order_workflow_schema import OrderWorkflowTableMap

        m = OrderWorkflowTableMap.load()
        assert m.order_table == "sales_order"
        assert m.approval_instance_table == "sys_approval_instance"
        assert m.instance_order_fk == "biz_id"

    def test_legacy_load_returns_dataclass_with_expected_fields(self):
        from app.services.order_workflow_schema import OrderWorkflowTableMap

        m = OrderWorkflowTableMap.load()
        # 旧字段名都在
        assert hasattr(m, "order_primary_key_column")
        assert hasattr(m, "order_no_column")
        assert hasattr(m, "approval_node_table")
        assert hasattr(m, "node_instance_fk")
        assert hasattr(m, "assignee_column")
        assert hasattr(m, "approval_log_table")
        assert hasattr(m, "log_instance_fk")
        assert hasattr(m, "log_action_column")