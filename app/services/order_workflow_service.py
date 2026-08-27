"""订单审批流程的参数化专用查询。"""

from dataclasses import dataclass
from typing import Any, Literal

from app.db.session import execute_query
from app.policy.engine import TABLE_VIEW_PERMISSION, has_permission
from app.services.permission_snapshot_service import PermissionSnapshot
from app.services.order_workflow_schema import OrderWorkflowTableMap


@dataclass(frozen=True)
class OrderWorkflowResult:
    """订单及其审批流程的结构化查询结果。"""

    status: Literal["ok", "denied", "not_found", "error"]
    message: str
    order_no: str
    order_status: str | None = None
    approval_status: str | None = None
    current_node: str | None = None
    current_assignees: list[int] | None = None
    next_node: str | None = None
    history: list[dict[str, Any]] | None = None
    data: dict[str, Any] | None = None


class OrderWorkflowService:
    """只查询 Task 1 固化映射中的订单审批关联表。"""

    def __init__(self, table_map: OrderWorkflowTableMap | None = None):
        self._map = table_map or OrderWorkflowTableMap.load()

    async def get(self, order_no: str, snapshot: PermissionSnapshot) -> OrderWorkflowResult:
        """按固定顺序查询订单、权限、范围和审批流程，绝不生成通用 SQL。"""
        normalized_order_no = order_no.strip()
        if not normalized_order_no:
            return self._result("not_found", "请提供有效的订单号", normalized_order_no)
        if not snapshot.is_super_admin and not any((
            snapshot.warehouse_ids, snapshot.region_ids,
            snapshot.customer_ids, snapshot.product_ids,
        )):
            return self._result("denied", "无数据访问权限，请联系管理员分配数据范围", normalized_order_no)

        order_rows = await execute_query(
            f"SELECT * FROM {self._map.order_table} "
            f"WHERE {self._map.order_no_column} = :order_no",
            {"order_no": normalized_order_no},
        )
        if not order_rows:
            return self._result("not_found", "未找到该订单", normalized_order_no)
        order = order_rows[0]

        required_permission = TABLE_VIEW_PERMISSION[self._map.order_table]
        if not has_permission(
            snapshot.permission_codes, snapshot.is_super_admin, required_permission,
        ):
            return self._result("denied", "无权限查看该订单的审批流程", normalized_order_no)
        if not self._in_data_scope(order, snapshot):
            return self._result("denied", "无权限查看该订单的审批流程", normalized_order_no)

        order_id = order.get(self._map.order_primary_key_column)
        if order_id is None:
            return self._result("error", "订单关联信息不完整，暂无法查询审批流程", normalized_order_no)
        instances = await execute_query(
            f"SELECT * FROM {self._map.approval_instance_table} "
            f"WHERE {self._map.instance_order_fk} = :order_id",
            {"order_id": order_id},
        )
        if not instances:
            return self._build_result(order, normalized_order_no, None, [], [])

        instance = instances[0]
        instance_id = instance.get("id")
        if instance_id is None:
            return self._result("error", "审批实例关联信息不完整", normalized_order_no)
        node_rows = await execute_query(
            f"SELECT * FROM {self._map.approval_node_table} "
            f"WHERE {self._map.node_instance_fk} = :instance_id",
            {"instance_id": instance_id},
        )
        history = await execute_query(
            f"SELECT * FROM {self._map.approval_log_table} "
            f"WHERE {self._map.log_instance_fk} = :instance_id",
            {"instance_id": instance_id},
        )
        return self._build_result(order, normalized_order_no, instance, node_rows, history)

    def _in_data_scope(self, order: dict[str, Any], snapshot: PermissionSnapshot) -> bool:
        """按订单已返回的范围值做拒绝优先校验，缺失范围字段时不放大权限。"""
        if snapshot.is_super_admin:
            return True
        scope_pairs = (
            ("warehouse_id", snapshot.warehouse_ids),
            ("region_id", snapshot.region_ids),
            ("customer_id", snapshot.customer_ids),
            ("product_id", snapshot.product_ids),
        )
        for field, allowed_ids in scope_pairs:
            if not allowed_ids:
                continue
            value = order.get(field)
            if value is None or value not in allowed_ids:
                return False
        return True

    def _build_result(
        self, order: dict[str, Any], order_no: str, instance: dict[str, Any] | None,
        node_rows: list[dict[str, Any]], history: list[dict[str, Any]],
    ) -> OrderWorkflowResult:
        order_status = str(order.get("status") or "未知")
        if instance is None:
            return self._result(
                "ok", "订单尚未发起审批流程", order_no, order_status=order_status,
                approval_status="未发起", history=history,
            )

        current_node_id = instance.get(self._map.current_node_column)
        active_nodes = [
            node for node in node_rows
            if str(node.get("id")) == str(current_node_id)
            or str(node.get("status") or "").upper() in {"PENDING", "PROCESSING"}
        ]
        assignees = [
            node[self._map.assignee_column] for node in active_nodes
            if node.get(self._map.assignee_column) is not None
        ]
        instance_status = str(instance.get("status") or "PENDING").upper()
        if instance_status in {"APPROVED", "COMPLETED"}:
            approval_status = "已审批"
        elif instance_status in {"REJECTED", "REJECT"}:
            approval_status = "已驳回"
        elif len(assignees) > 1:
            approval_status = "会签中"
        else:
            approval_status = "审批中"
        current_node = str(current_node_id) if current_node_id is not None else None
        next_node = instance.get("next_node_id")
        data = {
            "order_no": order_no,
            "order_status": order_status,
            "approval_status": approval_status,
            "current_node": current_node,
            "current_assignees": assignees,
            "next_node": str(next_node) if next_node is not None else None,
            "history": history,
        }
        return OrderWorkflowResult(
            status="ok", message="已查询订单审批流程", data=data,
            order_no=order_no, order_status=order_status, approval_status=approval_status,
            current_node=current_node, current_assignees=assignees,
            next_node=data["next_node"], history=history,
        )

    def _result(self, status: Literal["ok", "denied", "not_found", "error"], message: str,
                order_no: str, **fields: Any) -> OrderWorkflowResult:
        return OrderWorkflowResult(status=status, message=message, order_no=order_no, **fields)


order_workflow_service = OrderWorkflowService()
