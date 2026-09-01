"""订单列表查询专用服务（阶段 5 注册表驱动）。

替代原写死 sales_order 的硬编码；现在所有走 [OrderTableRegistry](app/services/order_table_registry.py)
的主单可注册复用同一套列表查询框架。

约束：仅覆盖 sys_approval_* 体系（与 OrderTableRegistry 同范围）。
"""

from typing import Any

from app.db.session import execute_query
from app.orchestrator.capability_schema import CapabilityResult
from app.policy.engine import TABLE_VIEW_PERMISSION, has_permission
from app.services.order_table_registry import OrderTableRegistry
from app.services.permission_snapshot_service import PermissionSnapshot


class MyOrdersService:
    """在固定表（由 OrderTableRegistry 配置）与固定字段上执行订单列表查询，
    绝不使用 LLM 生成 SQL。"""

    async def get(
        self,
        snapshot: PermissionSnapshot,
        trace_id: str | None = None,
    ) -> CapabilityResult:
        """向后兼容：旧 get_my_orders 固定走 sales_order。"""
        return await self.get_orders_by_doc_type(snapshot, "sales_order", trace_id)

    async def get_orders_by_doc_type(
        self,
        snapshot: PermissionSnapshot,
        doc_type: str,
        trace_id: str | None = None,
        limit: int | None = None,
    ) -> CapabilityResult:
        """按 doc_type 查订单列表。"""
        cfg = OrderTableRegistry.get(doc_type)
        if cfg is None:
            return CapabilityResult(
                status="error",
                capability=f"get_my_{doc_type}",
                message=f"未注册的 doc_type: {doc_type}",
                trace_id=trace_id,
            )

        # 视图权限守卫（cfg.view_permission_code 对应 TABLE_VIEW_PERMISSION key）
        required_permission = TABLE_VIEW_PERMISSION.get(cfg.table_name, cfg.view_permission_code)
        if not has_permission(
            snapshot.permission_codes,
            snapshot.is_super_admin,
            required_permission,
        ):
            return CapabilityResult(
                status="denied",
                capability=f"get_my_{doc_type}",
                message=f"无权限查看{doc_type}列表",
                trace_id=trace_id,
            )

        # 范围守卫
        if not snapshot.is_super_admin and not any((
            snapshot.warehouse_ids, snapshot.region_ids,
            snapshot.customer_ids, snapshot.product_ids,
        )):
            return CapabilityResult(
                status="denied",
                capability=f"get_my_{doc_type}",
                message="无数据访问权限，请联系管理员分配数据范围",
                trace_id=trace_id,
            )

        actual_limit = limit if limit is not None else cfg.list_default_limit
        rows = await execute_query(
            f"SELECT * FROM {cfg.table_name} "
            f"ORDER BY {cfg.primary_key_column} DESC LIMIT {actual_limit}",
            {},
        )
        orders = [self._public_order(row) for row in rows if self._in_data_scope(row, cfg, snapshot)]
        return CapabilityResult(
            status="ok",
            capability=f"get_my_{doc_type}",
            message=f"已查询到 {len(orders)} 条可访问的{doc_type}",
            data={"total": len(orders), "orders": orders},
            trace_id=trace_id,
        )

    @staticmethod
    def _in_data_scope(
        order: dict[str, Any], cfg, snapshot: PermissionSnapshot,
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
                continue  # 范围字段未配置时不放大权限
            value = order.get(field)
            if value is None or value not in allowed_ids:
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