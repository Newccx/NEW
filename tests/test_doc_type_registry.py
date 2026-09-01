"""DocTypeRegistry 注册表测试（阶段 5）。

覆盖：
- 默认注册条目齐全（5 写：sales_order/purchase_order/stock_in_order/stock_out_order/expense_reimbursement
  + 新增 stock_transfer_order/sales_return_order 共 7 条）
- OrderDocTypeConfig dataclass 字段完整
- register/get/get_by_capability/list_keys/reset API 行为
- 与 OrderTableRegistry 的 doc_type 一致性
"""

from __future__ import annotations

import pytest


# ─────────────────────────── 默认注册完整性 ───────────────────────────

REQUIRED_DOC_TYPES = (
    "sales_order",
    "purchase_order",
    "stock_in_order",
    "stock_out_order",
    "stock_transfer_order",
    "sales_return_order",
    "expense_reimbursement",
)


class TestDefaultRegistry:
    def test_all_default_doc_types_registered(self):
        from app.services.doc_type_registry import DocTypeRegistry

        keys = DocTypeRegistry.list_keys()
        for doc_type in REQUIRED_DOC_TYPES:
            assert doc_type in keys, f"缺少默认注册条目: {doc_type}"

    def test_get_returns_config_for_registered_doc_type(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("sales_order")
        assert cfg is not None
        assert cfg.table == "sales_order"
        assert cfg.no_field == "order_no"

    def test_get_returns_none_for_unknown_doc_type(self):
        from app.services.doc_type_registry import DocTypeRegistry

        assert DocTypeRegistry.get("xyz_unknown") is None


# ─────────────────────────── 字段完整性 ───────────────────────────

class TestDocTypeConfigFields:
    def test_sales_order_required_fields_have_customer_warehouse(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("sales_order")
        assert "customer_id" in cfg.required_fields
        assert "warehouse_id" in cfg.required_fields
        assert "order_date" in cfg.required_fields

    def test_purchase_order_required_fields_have_supplier_warehouse(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("purchase_order")
        assert "supplier_id" in cfg.required_fields
        assert "warehouse_id" in cfg.required_fields

    def test_stock_in_order_uses_in_type(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("stock_in_order")
        assert "in_type" in cfg.required_fields
        assert cfg.no_field == "in_no"

    def test_stock_out_order_uses_out_type(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("stock_out_order")
        assert "out_type" in cfg.required_fields
        assert cfg.no_field == "out_no"

    def test_stock_transfer_order_has_transfer_no(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("stock_transfer_order")
        assert cfg.no_field == "transfer_no"
        assert cfg.chinese_name  # 必须有中文名

    def test_sales_return_order_has_return_no(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("sales_return_order")
        assert cfg.no_field == "return_no"
        assert cfg.chinese_name

    def test_expense_reimbursement_uses_reimbursement_no(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get("expense_reimbursement")
        assert cfg.no_field == "reimbursement_no"

    def test_all_configs_have_chinese_name(self):
        from app.services.doc_type_registry import DocTypeRegistry

        for doc_type in REQUIRED_DOC_TYPES:
            cfg = DocTypeRegistry.get(doc_type)
            assert cfg.chinese_name, f"{doc_type} 缺少 chinese_name"

    def test_all_configs_have_add_permission_code(self):
        from app.services.doc_type_registry import DocTypeRegistry

        for doc_type in REQUIRED_DOC_TYPES:
            cfg = DocTypeRegistry.get(doc_type)
            assert cfg.add_permission_code, f"{doc_type} 缺少 add_permission_code"

    def test_all_configs_capability_name_matches_doc_type(self):
        """capability_name 默认等于 doc_type 名（capability_registry 同名）。"""
        from app.services.doc_type_registry import DocTypeRegistry

        for doc_type in REQUIRED_DOC_TYPES:
            cfg = DocTypeRegistry.get(doc_type)
            assert cfg.capability_name == doc_type


# ─────────────────────────── 注册表 API 行为 ───────────────────────────

class TestRegistryAPI:
    def test_get_by_capability_returns_matching_config(self):
        from app.services.doc_type_registry import DocTypeRegistry

        cfg = DocTypeRegistry.get_by_capability("sales_order")
        assert cfg is not None
        assert cfg.doc_type == "sales_order"

    def test_get_by_capability_returns_none_for_unknown(self):
        from app.services.doc_type_registry import DocTypeRegistry

        assert DocTypeRegistry.get_by_capability("xyz_unknown") is None

    def test_list_keys_returns_sorted_tuple(self):
        from app.services.doc_type_registry import DocTypeRegistry

        keys = DocTypeRegistry.list_keys()
        assert isinstance(keys, tuple)
        assert keys == tuple(sorted(keys))

    def test_register_overrides_existing(self):
        from app.services.doc_type_registry import DocTypeRegistry, OrderDocTypeConfig

        try:
            custom = OrderDocTypeConfig(
                doc_type="sales_order", table="sales_order", no_field="order_no",
                required_fields=("x",), chinese_name="销售单（覆盖）",
                add_permission_code="SALES_ORDER_ADD",
                view_permission_code="SALES_ORDER_VIEW",
                capability_name="sales_order",
            )
            DocTypeRegistry.register(custom)
            cfg = DocTypeRegistry.get("sales_order")
            assert cfg.chinese_name == "销售单（覆盖）"
        finally:
            DocTypeRegistry.reset()
            from app.services.doc_type_registry import _register_defaults
            _register_defaults()

    def test_reset_clears_registry(self):
        from app.services.doc_type_registry import DocTypeRegistry

        DocTypeRegistry.reset()
        assert DocTypeRegistry.list_keys() == ()
        from app.services.doc_type_registry import _register_defaults
        _register_defaults()


# ─────────────────────────── 与 OrderTableRegistry 一致性 ───────────────────────────

class TestCrossRegistryConsistency:
    """两个 registry 对同一 doc_type 必须都能查到（防三向不一致）。"""

    def test_overlapping_doc_types_match(self):
        from app.services.doc_type_registry import DocTypeRegistry
        from app.services.order_table_registry import OrderTableRegistry

        order_keys = set(OrderTableRegistry.list_keys())
        doc_keys = set(DocTypeRegistry.list_keys())
        # OrderTableRegistry 包含 7 个（sys_approval_* 协同）；
        # DocTypeRegistry 包含 7 个（含新增 stock_transfer_order / sales_return_order）
        # 交集非空（核心业务订单至少在两边都有）
        overlap = order_keys & doc_keys
        assert "sales_order" in overlap
        assert "purchase_order" in overlap
        assert "stock_in_order" in overlap
        assert "stock_out_order" in overlap
        assert "sales_return_order" in overlap
        assert "expense_reimbursement" in overlap