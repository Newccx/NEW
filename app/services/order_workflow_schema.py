"""订单审批查询使用的固定生产表结构映射。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class OrderWorkflowTableMap:
    """经生产库只读勘察确认的订单审批关联契约。"""

    order_table: str
    order_primary_key_column: str
    order_no_column: str
    approval_instance_table: str
    instance_order_fk: str
    current_node_column: str
    approval_node_table: str
    node_instance_fk: str
    assignee_column: str
    approval_log_table: str
    log_instance_fk: str
    log_action_column: str

    @classmethod
    def load(cls) -> "OrderWorkflowTableMap":
        """返回不可变的、已核对的运行时表映射。"""
        return cls(
            order_table="sales_order",
            order_primary_key_column="id",
            order_no_column="order_no",
            approval_instance_table="sys_approval_instance",
            instance_order_fk="biz_id",
            current_node_column="current_node_id",
            approval_node_table="sys_approval_node_instance",
            node_instance_fk="instance_id",
            assignee_column="approver_id",
            approval_log_table="sys_approval_record",
            log_instance_fk="instance_id",
            log_action_column="action",
        )
