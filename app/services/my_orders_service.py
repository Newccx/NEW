"""当前用户可访问销售订单的专用查询。"""

from typing import Any

from app.db.session import execute_query
from app.orchestrator.capability_schema import CapabilityResult
from app.policy.engine import TABLE_VIEW_PERMISSION, has_permission
from app.services.permission_snapshot_service import PermissionSnapshot


class MyOrdersService:
    """在固定表与固定字段上执行订单列表查询，绝不使用 LLM 生成 SQL。"""

    async def get(self, snapshot: PermissionSnapshot, trace_id: str | None = None) -> CapabilityResult:
        if not has_permission(
            snapshot.permission_codes,
            snapshot.is_super_admin,
            TABLE_VIEW_PERMISSION["sales_order"],
        ):
            return CapabilityResult(
                status="denied", capability="get_my_orders",
                message="无权限查看销售订单", trace_id=trace_id,
            )
        if not snapshot.is_super_admin and not any((
            snapshot.warehouse_ids, snapshot.region_ids,
            snapshot.customer_ids, snapshot.product_ids,
        )):
            return CapabilityResult(
                status="denied", capability="get_my_orders",
                message="无数据访问权限，请联系管理员分配数据范围", trace_id=trace_id,
            )

        rows = await execute_query("SELECT * FROM sales_order ORDER BY id DESC LIMIT 20", {})
        orders = [self._public_order(row) for row in rows if self._in_data_scope(row, snapshot)]
        return CapabilityResult(
            status="ok", capability="get_my_orders",
            message=f"已查询到 {len(orders)} 条可访问的销售订单",
            data={"total": len(orders), "orders": orders}, trace_id=trace_id,
        )

    @staticmethod
    def _in_data_scope(order: dict[str, Any], snapshot: PermissionSnapshot) -> bool:
        """范围字段缺失时拒绝，避免列表查询扩大现有订单流程的访问边界。"""
        if snapshot.is_super_admin:
            return True
        for field, allowed_ids in (
            ("warehouse_id", snapshot.warehouse_ids),
            ("region_id", snapshot.region_ids),
            ("customer_id", snapshot.customer_ids),
            ("product_id", snapshot.product_ids),
        ):
            if allowed_ids and (order.get(field) is None or order[field] not in allowed_ids):
                return False
        return True

    @staticmethod
    def _public_order(order: dict[str, Any]) -> dict[str, Any]:
        """仅返回订单列表所需字段，避免把整行业务字段直接暴露给聊天层。"""
        return {
            "id": order.get("id"),
            "order_no": order.get("order_no"),
            "status": order.get("status"),
        }


my_orders_service = MyOrdersService()
