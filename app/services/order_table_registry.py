"""订单/ERP/WMS 主表注册表（阶段 5）。

替代 [OrderWorkflowTableMap](app/services/order_workflow_schema.py) 的硬编码 sales_order 映射，
让所有走 sys_approval_* 协同流程的主单可注册复用。

约束：本注册表**仅覆盖 sys_approval_* 体系**。
- purchase_requisition（独立 approval_status 字段）、finance_account_adjust（独立 status）、
  business_trip_requests（Agent 自建，不走 sys_approval_*）本阶段不动。

新增 doc_type 时三处必登：
- 本 registry（OrderTableConfig + register）
- [app/services/doc_type_registry.py](app/services/doc_type_registry.py) （写侧 OrderDocTypeConfig）
- [app/orchestrator/capability_registry.py](app/orchestrator/capability_registry.py) （capability 名）
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class OrderTableConfig:
    """一张主单的配置：表结构 + sys_approval_* 关联 + 范围字段 + 权限码。"""

    table_name: str
    primary_key_column: str
    no_column: str
    scope_columns: tuple[str, ...]
    approval_instance_table: str
    approval_instance_fk: str
    current_node_column: str
    approval_node_table: str
    approval_node_fk: str
    assignee_column: str
    approval_log_table: str
    approval_log_fk: str
    log_action_column: str
    view_permission_code: str
    doc_type: str
    list_default_limit: int = 20
    no_prefix_hint: str = ""


class OrderTableRegistry:
    """进程级注册中心；按 doc_type 查找主单配置。"""

    _configs: dict[str, OrderTableConfig] = {}

    @classmethod
    def register(cls, cfg: OrderTableConfig) -> None:
        """登记配置；同名覆盖以便测试。"""
        cls._configs[cfg.doc_type] = cfg

    @classmethod
    def get(cls, doc_type: str) -> OrderTableConfig | None:
        return cls._configs.get(doc_type)

    @classmethod
    def get_by_table(cls, table_name: str) -> OrderTableConfig | None:
        for cfg in cls._configs.values():
            if cfg.table_name == table_name:
                return cfg
        return None

    @classmethod
    def list_keys(cls) -> tuple[str, ...]:
        return tuple(sorted(cls._configs))

    @classmethod
    def reset(cls) -> None:
        """清空注册表（仅测试使用）。"""
        cls._configs.clear()

    @classmethod
    def iter_configs(cls):
        """按注册顺序迭代所有 cfg（用于遍历查询兜底）。

        遍历兜底场景下，无 prefix 命中时返回首个 cfg（约定为 sales_order，
        保持旧 get(order_no, snapshot) 二参签名向后兼容）。list_keys() 仅用于
        展示按字母序；此处必须保插入序，避免按字母序把 expense_reimbursement
        排到首位。
        """
        for cfg in cls._configs.values():
            yield cfg


def _register_defaults() -> None:
    """一次性写入本阶段 7 类主单的默认 cfg。模块导入时自动调用。"""
    # 公共字段（sys_approval_* 协同共用）
    _instance = (
        "sys_approval_instance", "biz_id", "current_node_id",
        "sys_approval_node_instance", "instance_id", "approver_id",
        "sys_approval_record", "instance_id", "action",
    )

    defaults = [
        OrderTableConfig(
            table_name="sales_order", primary_key_column="id", no_column="order_no",
            scope_columns=("customer_id", "warehouse_id"),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="SALES_ORDER_VIEW",
            doc_type="sales_order", list_default_limit=20, no_prefix_hint="SO-",
        ),
        OrderTableConfig(
            table_name="purchase_order", primary_key_column="id", no_column="order_no",
            scope_columns=("warehouse_id",),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="PURCHASE_ORDER_VIEW",
            doc_type="purchase_order", list_default_limit=20, no_prefix_hint="PO-",
        ),
        OrderTableConfig(
            table_name="stock_in_order", primary_key_column="id", no_column="in_no",
            scope_columns=("warehouse_id",),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="STOCK_IN_VIEW",
            doc_type="stock_in_order", list_default_limit=50, no_prefix_hint="IN-",
        ),
        OrderTableConfig(
            table_name="stock_out_order", primary_key_column="id", no_column="out_no",
            scope_columns=("warehouse_id", "customer_id"),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="STOCK_OUT_VIEW",
            doc_type="stock_out_order", list_default_limit=50, no_prefix_hint="OUT-",
        ),
        OrderTableConfig(
            table_name="stock_transfer_order", primary_key_column="id", no_column="transfer_no",
            scope_columns=("warehouse_id",),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="STOCK_TRANSFER_VIEW",
            doc_type="stock_transfer_order", list_default_limit=50, no_prefix_hint="STO-",
        ),
        OrderTableConfig(
            table_name="sales_return_order", primary_key_column="id", no_column="return_no",
            scope_columns=("warehouse_id", "customer_id"),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="SALES_ORDER_VIEW",
            doc_type="sales_return_order", list_default_limit=20, no_prefix_hint="SR-",
        ),
        OrderTableConfig(
            table_name="expense_reimbursement", primary_key_column="id", no_column="reimbursement_no",
            scope_columns=("customer_id",),
            approval_instance_table=_instance[0], approval_instance_fk=_instance[1],
            current_node_column=_instance[2],
            approval_node_table=_instance[3], approval_node_fk=_instance[4],
            assignee_column=_instance[5],
            approval_log_table=_instance[6], approval_log_fk=_instance[7],
            log_action_column=_instance[8],
            view_permission_code="EXPENSE_VIEW",
            doc_type="expense_reimbursement", list_default_limit=20, no_prefix_hint="EX-",
        ),
    ]
    for cfg in defaults:
        OrderTableRegistry.register(cfg)


_register_defaults()