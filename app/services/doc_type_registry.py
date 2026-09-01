"""写侧业务单据 doc_type 注册表（阶段 5）。

替代 [create_document_tool.DOCUMENT_TYPES](app/tools/create_document_tool.py) 与
[erp_api_tool.DOCUMENT_TYPES](app/tools/erp_api_tool.py) 两份硬编码字典，让所有写单据 doc_type 可注册复用。

约束：本注册表**仅覆盖 sys_approval_* 体系**（与 OrderTableRegistry 同范围）。
- purchase_requisition / finance_account_adjust / business_trip_requests 等独立流程不在本阶段。

新增 doc_type 时三处必登：
- 本 registry（OrderDocTypeConfig + register）
- [app/services/order_table_registry.py](app/services/order_table_registry.py)（读侧 OrderTableConfig）
- [app/orchestrator/capability_registry.py](app/orchestrator/capability_registry.py)（capability 名）
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class OrderDocTypeConfig:
    """一份写单据的配置：表结构 + 必填/可选字段 + 权限码 + 中文名。"""

    doc_type: str
    table: str
    no_field: str
    required_fields: tuple[str, ...]
    optional_fields: tuple[str, ...] = ()
    status_field: str = "status"
    default_status: str = "DRAFT"
    add_permission_code: str | None = None
    view_permission_code: str | None = None
    chinese_name: str = ""
    capability_name: str = ""  # 默认等于 doc_type


class DocTypeRegistry:
    """进程级注册中心；按 doc_type / capability_name 查找写侧配置。"""

    _configs: dict[str, OrderDocTypeConfig] = {}

    @classmethod
    def register(cls, cfg: OrderDocTypeConfig) -> None:
        cls._configs[cfg.doc_type] = cfg

    @classmethod
    def get(cls, doc_type: str) -> OrderDocTypeConfig | None:
        return cls._configs.get(doc_type)

    @classmethod
    def get_by_capability(cls, capability_name: str) -> OrderDocTypeConfig | None:
        """按 capability 名查找（capability 名默认等于 doc_type）。"""
        if not capability_name:
            return None
        for cfg in cls._configs.values():
            if cfg.capability_name == capability_name:
                return cfg
        return None

    @classmethod
    def list_keys(cls) -> tuple[str, ...]:
        return tuple(sorted(cls._configs))

    @classmethod
    def reset(cls) -> None:
        cls._configs.clear()


def _register_defaults() -> None:
    """一次性写入本阶段 7 类写单据的默认 cfg（覆盖现有 5 写 + 新增 2）。"""
    defaults = [
        OrderDocTypeConfig(
            doc_type="sales_order", table="sales_order", no_field="order_no",
            required_fields=("customer_id", "warehouse_id", "order_date"),
            optional_fields=("total_amount", "discount_amount", "pay_amount",
                            "delivery_date", "remark"),
            add_permission_code="SALES_ORDER_ADD",
            view_permission_code="SALES_ORDER_VIEW",
            chinese_name="销售订单",
            capability_name="sales_order",
        ),
        OrderDocTypeConfig(
            doc_type="purchase_order", table="purchase_order", no_field="order_no",
            required_fields=("supplier_id", "warehouse_id", "order_date"),
            optional_fields=("total_amount", "discount_amount", "pay_amount",
                            "delivery_date", "remark"),
            add_permission_code="PURCHASE_ORDER_ADD",
            view_permission_code="PURCHASE_ORDER_VIEW",
            chinese_name="采购订单",
            capability_name="purchase_order",
        ),
        OrderDocTypeConfig(
            doc_type="stock_in_order", table="stock_in_order", no_field="in_no",
            required_fields=("warehouse_id", "in_type"),
            optional_fields=("source_type", "source_no", "total_amount",
                            "total_quantity", "remark"),
            add_permission_code="STOCK_IN_ADD",
            view_permission_code="STOCK_IN_VIEW",
            chinese_name="入库单",
            capability_name="stock_in_order",
        ),
        OrderDocTypeConfig(
            doc_type="stock_out_order", table="stock_out_order", no_field="out_no",
            required_fields=("warehouse_id", "out_type"),
            optional_fields=("source_type", "source_no", "total_amount",
                            "total_quantity", "remark"),
            add_permission_code="STOCK_OUT_ADD",
            view_permission_code="STOCK_OUT_VIEW",
            chinese_name="出库单",
            capability_name="stock_out_order",
        ),
        OrderDocTypeConfig(
            doc_type="stock_transfer_order", table="stock_transfer_order",
            no_field="transfer_no",
            required_fields=("from_warehouse_id", "to_warehouse_id"),
            optional_fields=("remark",),
            add_permission_code="STOCK_TRANSFER_ADD",
            view_permission_code="STOCK_TRANSFER_VIEW",
            chinese_name="调拨单",
            capability_name="stock_transfer_order",
        ),
        OrderDocTypeConfig(
            doc_type="sales_return_order", table="sales_return_order",
            no_field="return_no",
            required_fields=("customer_id", "warehouse_id"),
            optional_fields=("remark",),
            add_permission_code="SALES_RETURN_ADD",
            view_permission_code="SALES_ORDER_VIEW",
            chinese_name="销售退货单",
            capability_name="sales_return_order",
        ),
        OrderDocTypeConfig(
            doc_type="expense_reimbursement", table="expense_reimbursement",
            no_field="reimbursement_no",
            required_fields=("expense_type", "amount", "expense_date"),
            optional_fields=("description", "attachment"),
            add_permission_code="EXPENSE_ADD",
            view_permission_code="EXPENSE_VIEW",
            chinese_name="报销单",
            capability_name="expense_reimbursement",
        ),
    ]
    for cfg in defaults:
        DocTypeRegistry.register(cfg)


_register_defaults()