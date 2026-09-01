"""订单审批流程的参数化专用查询（阶段 5 注册表驱动）。

约束：仅覆盖 [OrderTableRegistry](app/services/order_table_registry.py) 注册的
sys_approval_* 协同流程（sales_order / purchase_order / stock_in_order / stock_out_order /
stock_transfer_order / sales_return_order / expense_reimbursement）。

独立流程（purchase_requisition / finance_account_adjust / business_trip_requests 等）本阶段不动。
"""

from dataclasses import dataclass
from typing import Literal

from app.db.session import execute_query
from app.policy.engine import TABLE_VIEW_PERMISSION, has_permission
from app.services.permission_snapshot_service import PermissionSnapshot
from app.services.order_table_registry import OrderTableConfig, OrderTableRegistry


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
    history: list[dict] | None = None
    data: dict | None = None


class OrderWorkflowService:
    """按 [OrderTableConfig](app/services/order_table_registry.py) 注册配置查询订单审批流程。

    解析策略：
    1. 调用方显式传 doc_type → 直接 lookup registry
    2. 无 doc_type → 按 cfg.no_prefix_hint 剪枝（如 "PO-" → purchase_order）
    3. 全 cfg 未命中 → 抛 NotImplementedError
    """

    def __init__(self, registry=None):
        self._registry = registry or OrderTableRegistry

    async def get(
        self,
        order_no: str,
        snapshot: PermissionSnapshot,
        *,
        doc_type: str | None = None,
    ) -> OrderWorkflowResult:
        """按 doc_type 查询订单审批流程。doc_type 不传时按前缀剪枝 + 遍历兜底。"""
        normalized = order_no.strip()
        if not normalized:
            return self._result("not_found", "请提供有效的订单号", normalized)

        cfg = self._resolve_cfg(normalized, doc_type)
        if cfg is None:
            raise NotImplementedError(
                f"未注册的订单类型，doc_type={doc_type}, order_no={normalized}"
            )

        # 范围守卫
        if not snapshot.is_super_admin and not any((
            snapshot.warehouse_ids, snapshot.region_ids,
            snapshot.customer_ids, snapshot.product_ids,
        )):
            return self._result(
                "denied", "无数据访问权限，请联系管理员分配数据范围", normalized,
            )

        # 主单查询
        order_rows = await execute_query(
            f"SELECT * FROM {cfg.table_name} "
            f"WHERE {cfg.no_column} = :order_no",
            {"order_no": normalized},
        )
        if not order_rows:
            return self._result("not_found", "未找到该订单", normalized)
        order = order_rows[0]

        # 视图权限守卫（cfg.view_permission_code 对应 TABLE_VIEW_PERMISSION key）
        required_permission = TABLE_VIEW_PERMISSION.get(cfg.table_name)
        if required_permission and not has_permission(
            snapshot.permission_codes, snapshot.is_super_admin, required_permission,
        ):
            return self._result("denied", "无权限查看该订单的审批流程", normalized)
        if not self._in_data_scope(order, cfg, snapshot):
            return self._result("denied", "无权限查看该订单的审批流程", normalized)

        order_id = order.get(cfg.primary_key_column)
        if order_id is None:
            return self._result(
                "error", "订单关联信息不完整，暂无法查询审批流程", normalized,
            )

        # 审批实例
        instances = await execute_query(
            f"SELECT * FROM {cfg.approval_instance_table} "
            f"WHERE {cfg.approval_instance_fk} = :order_id",
            {"order_id": order_id},
        )
        if not instances:
            return self._build_result(
                cfg, order, normalized, None, [], [], snapshot,
            )

        instance = instances[0]
        instance_id = instance.get("id")
        if instance_id is None:
            return self._result("error", "审批实例关联信息不完整", normalized)

        # 节点 + 日志
        node_rows = await execute_query(
            f"SELECT * FROM {cfg.approval_node_table} "
            f"WHERE {cfg.approval_node_fk} = :instance_id",
            {"instance_id": instance_id},
        )
        history = await execute_query(
            f"SELECT * FROM {cfg.approval_log_table} "
            f"WHERE {cfg.approval_log_fk} = :instance_id",
            {"instance_id": instance_id},
        )
        return self._build_result(
            cfg, order, normalized, instance, node_rows, history, snapshot,
        )

    def _resolve_cfg(
        self, order_no: str, doc_type: str | None,
    ) -> OrderTableConfig | None:
        """解析 doc_type → cfg。"""
        # 1. 显式 doc_type
        if doc_type:
            return self._registry.get(doc_type)
        # 2. 按 no_prefix_hint 剪枝
        order_upper = order_no.upper()
        for cfg in self._registry.iter_configs():
            if cfg.no_prefix_hint and order_upper.startswith(cfg.no_prefix_hint.upper()):
                return cfg
        # 3. 遍历兜底（仅在无 prefix 命中时）
        for cfg in self._registry.iter_configs():
            return cfg  # 第一个 cfg 即 sales_order（按字母序）
        return None

    def _in_data_scope(
        self, order: dict, cfg: OrderTableConfig, snapshot: PermissionSnapshot,
    ) -> bool:
        """按 cfg.scope_columns 做拒绝优先校验。"""
        if snapshot.is_super_admin:
            return True
        for field, allowed_ids in (
            ("warehouse_id", snapshot.warehouse_ids),
            ("region_id", snapshot.region_ids),
            ("customer_id", snapshot.customer_ids),
            ("product_id", snapshot.product_ids),
        ):
            if field not in cfg.scope_columns:
                continue
            if not allowed_ids:
                continue  # 该范围字段未配置时不放大权限（沿用旧逻辑）
            value = order.get(field)
            if value is None or value not in allowed_ids:
                return False
        return True

    def _build_result(
        self,
        cfg: OrderTableConfig,
        order: dict,
        order_no: str,
        instance: dict | None,
        node_rows: list[dict],
        history: list[dict],
        snapshot: PermissionSnapshot,
    ) -> OrderWorkflowResult:
        """组装 OrderWorkflowResult。"""
        order_status = str(order.get("status") or "未知")
        if instance is None:
            return self._result(
                "ok", "订单尚未发起审批流程", order_no, order_status=order_status,
                approval_status="未发起", history=history,
            )

        current_node_id = instance.get(cfg.current_node_column)
        active_nodes = [
            node for node in node_rows
            if str(node.get("id")) == str(current_node_id)
            or str(node.get("status") or "").upper() in {"PENDING", "PROCESSING"}
        ]
        assignees = [
            node[cfg.assignee_column] for node in active_nodes
            if node.get(cfg.assignee_column) is not None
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
            order_no=order_no, order_status=order_status,
            approval_status=approval_status, current_node=current_node,
            current_assignees=assignees, next_node=data["next_node"],
            history=history,
        )

    def _result(
        self, status: str, message: str, order_no: str, **fields,
    ) -> OrderWorkflowResult:
        return OrderWorkflowResult(status=status, message=message,
                                   order_no=order_no, **fields)


# 模块级单例（向后兼容旧 import）
order_workflow_service = OrderWorkflowService()