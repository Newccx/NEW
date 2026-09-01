"""订单审批查询使用的固定生产表结构映射（兼容壳）。

阶段 5：[OrderTableRegistry](app/services/order_table_registry.py) 是单一事实来源；
本 dataclass 仅保留旧 import 兼容，内部从 registry 转构造。

旧用法（仍可用）：
```python
m = OrderWorkflowTableMap.load()  # 返回 sales_order 的映射
```

新用法（推荐）：
```python
from app.services.order_table_registry import OrderTableRegistry
cfg = OrderTableRegistry.get("purchase_order")
```
"""

from dataclasses import dataclass

from app.services.order_table_registry import OrderTableRegistry


@dataclass(frozen=True)
class OrderWorkflowTableMap:
    """经生产库只读勘察确认的订单审批关联契约。

    字段名沿用旧版（order_primary_key_column / instance_order_fk / node_instance_fk 等），
    保证 `OrderWorkflowService` 旧代码继续运行。
    """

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
    def load(cls, doc_type: str = "sales_order") -> "OrderWorkflowTableMap":
        """返回不可变的、已核对的运行时表映射。

        默认 doc_type="sales_order" 保持向后兼容；新代码应直接用
        [OrderTableRegistry.get](app/services/order_table_registry.py) 并传 doc_type。
        """
        cfg = OrderTableRegistry.get(doc_type)
        if cfg is None:
            raise KeyError(f"OrderTableRegistry 未注册 doc_type={doc_type}")
        return cls(
            order_table=cfg.table_name,
            order_primary_key_column=cfg.primary_key_column,
            order_no_column=cfg.no_column,
            approval_instance_table=cfg.approval_instance_table,
            instance_order_fk=cfg.approval_instance_fk,
            current_node_column=cfg.current_node_column,
            approval_node_table=cfg.approval_node_table,
            node_instance_fk=cfg.approval_node_fk,
            assignee_column=cfg.assignee_column,
            approval_log_table=cfg.approval_log_table,
            log_instance_fk=cfg.approval_log_fk,
            log_action_column=cfg.log_action_column,
        )