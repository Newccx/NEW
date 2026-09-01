"""已登记业务能力的专用处理器。"""

from app.orchestrator.capability_schema import CapabilityRequest, CapabilityResult
from app.memory.user_memory import user_memory
from app.services.business_trip_service import business_trip_service
from app.services.my_orders_service import my_orders_service
from app.services.order_workflow_service import order_workflow_service
from app.services.permission_snapshot_service import PermissionSnapshot, permission_snapshot_service
from app.services.permission_presentation_service import permission_presentation_service
from app.services.scope_name_service import scope_name_service


class ProfileCapabilityHandler:
    """以实时权限快照为唯一事实来源的个人资料能力。"""

    async def get_my_profile(self, user_id: int, trace_id: str | None = None) -> CapabilityResult:
        """返回当前身份与已持久化称呼，绝不使用 JWT 声明补全字段。"""
        try:
            snapshot = await permission_snapshot_service.get(user_id)
            preferred_name = await user_memory.get_preferred_name(user_id)
        except Exception:
            return CapabilityResult(
                status="error", capability="get_my_profile",
                message="读取个人资料失败，请稍后再试", trace_id=trace_id,
            )
        data = {
            "username": snapshot.username,
            "real_name": snapshot.real_name,
            "preferred_name": preferred_name,
        }
        display_name = preferred_name or snapshot.real_name or snapshot.username
        return CapabilityResult(
            status="ok", capability="get_my_profile",
            message=f"你是{display_name}。如果你希望我用其他称呼，请告诉我。", data=data, trace_id=trace_id,
        )

    async def describe_assistant(self, trace_id: str | None = None) -> CapabilityResult:
        """介绍助手自身；不读取当前用户、权限或数据范围。"""
        return CapabilityResult(
            status="ok", capability="describe_assistant",
            message="我是企业 AI 助手，可以协助查询权限、订单与审批流程、业务知识，并发起内部差旅申请。",
            data=None, trace_id=trace_id,
        )

    async def set_preferred_name(self, user_id: int, preferred_name: str, trace_id: str | None = None) -> CapabilityResult:
        await user_memory.set_preferred_name(user_id, preferred_name)
        return CapabilityResult(status="ok", capability="set_preferred_name",
            message=f"好的，之后我叫你{preferred_name}。", data={"preferred_name": preferred_name}, trace_id=trace_id)

    async def get_my_permissions(self, user_id: int, trace_id: str | None = None) -> CapabilityResult:
        """每次调用实时加载权限与范围，并用确定性中文模板摘要。"""
        try:
            snapshot = await permission_snapshot_service.get(user_id)
        except Exception:
            return CapabilityResult(
                status="error", capability="get_my_permissions",
                message="读取实时权限失败，请稍后再试", trace_id=trace_id,
            )
        data = {
            "user_id": snapshot.user_id,
            "username": snapshot.username,
            "real_name": snapshot.real_name,
            "is_super_admin": snapshot.is_super_admin,
            "is_system_admin": "ROLE_ADMIN" in snapshot.roles,
            "roles": snapshot.roles,
            "permission_codes": snapshot.permission_codes,
            "warehouse_ids": snapshot.warehouse_ids,
            "region_ids": snapshot.region_ids,
            "customer_ids": snapshot.customer_ids,
            "product_ids": snapshot.product_ids,
        }
        try:
            scope_names = await scope_name_service.resolve(snapshot)
        except Exception:
            scope_names = {
                "warehouse_names": ["名称暂不可用"] * len(snapshot.warehouse_ids),
                "region_names": ["名称暂不可用"] * len(snapshot.region_ids),
                "customer_names": ["名称暂不可用"] * len(snapshot.customer_ids),
                "product_names": ["名称暂不可用"] * len(snapshot.product_ids),
            }
        data.update(scope_names)
        presentation = await permission_presentation_service.present(
            snapshot.permission_codes, snapshot.is_super_admin,
        )
        data["feature_groups"] = presentation.feature_groups
        return CapabilityResult(
            status="ok", capability="get_my_permissions",
            message=self._permissions_message(data, presentation.summary), data=data, trace_id=trace_id,
        )

    @staticmethod
    def _permissions_message(data: dict, feature_summary: str) -> str:
        """只根据 data 中的已验证真值生成确定性中文权限摘要。"""
        role_labels = {"ROLE_ADMIN": "系统管理员", "ROLE_ROOT": "超级管理员"}
        roles = "、".join(role_labels.get(role, "已授权角色") for role in data["roles"]) if data["roles"] else "无"
        admin_text = "是" if data["is_super_admin"] else "否"
        system_admin_text = "是" if data["is_system_admin"] else "否"
        prefix = (
            f"当前用户：{data['username']}（{data['real_name']}）。"
            f"超级管理员：{admin_text}。系统管理员：{system_admin_text}。角色：{roles}。"
            f"{feature_summary}"
        )
        if data["is_super_admin"]:
            return prefix + "仓库范围：不受限。区域范围：不受限。客户范围：不受限。商品范围：不受限。"
        return (
            prefix
            + f"仓库范围：{ProfileCapabilityHandler._scope_text(data['warehouse_names'])}。"
            + f"区域范围：{ProfileCapabilityHandler._scope_text(data['region_names'])}。"
            + f"客户范围：{ProfileCapabilityHandler._scope_text(data['customer_names'])}。"
            + f"商品范围：{ProfileCapabilityHandler._scope_text(data['product_names'])}。"
        )

    @staticmethod
    def _scope_text(values: list[str]) -> str:
        return "、".join(values) if values else "无"


profile_capability_handler = ProfileCapabilityHandler()


async def handle_order_workflow(
    request: CapabilityRequest, snapshot: PermissionSnapshot, trace_id: str | None,
) -> CapabilityResult:
    """执行订单流程或当前处理人专用查询，不进入通用 SQL 链路。

    阶段 5：根据 request.capability 解析 doc_type，透传到 OrderWorkflowService。
    - `get_order_workflow` / `get_order_current_approver`：doc_type=None（向后兼容 sales_order）
    - `get_purchase_order_workflow` / `_current_approver`：doc_type="purchase_order"
    - `get_sales_return_order_workflow` / `_current_approver`：doc_type="sales_return_order"
    - `get_stock_transfer_order_workflow` / `_current_approver`：doc_type="stock_transfer_order"
    """
    order_no = request.entities["order_no"]
    doc_type = _resolve_order_workflow_doc_type(request.capability)
    result = await order_workflow_service.get(order_no, snapshot, doc_type=doc_type)
    data = result.data
    if request.capability.endswith("_current_approver") and data is not None:
        data = {
            "order_no": result.order_no,
            "approval_status": result.approval_status,
            "current_node": result.current_node,
            "current_assignees": result.current_assignees or [],
        }
    return CapabilityResult(
        status=result.status, capability=request.capability, message=result.message,
        data=data, trace_id=trace_id,
    )


def _resolve_order_workflow_doc_type(capability: str) -> str | None:
    """按 capability 名推 doc_type；旧 capability 返回 None（向后兼容）。"""
    # 旧 capability：保留 sales_order 兜底
    if capability in {"get_order_workflow", "get_order_current_approver"}:
        return None
    # 新 capability：剥前缀
    prefix_map = {
        "get_purchase_order_workflow": "purchase_order",
        "get_purchase_order_current_approver": "purchase_order",
        "get_sales_return_order_workflow": "sales_return_order",
        "get_sales_return_order_current_approver": "sales_return_order",
        "get_stock_transfer_order_workflow": "stock_transfer_order",
        "get_stock_transfer_order_current_approver": "stock_transfer_order",
    }
    return prefix_map.get(capability)


async def handle_my_orders(
    request: CapabilityRequest, snapshot: PermissionSnapshot, trace_id: str | None,
) -> CapabilityResult:
    """订单列表查询通用入口。

    阶段 5：根据 request.capability 推 doc_type，透传到 MyOrdersService。
    - `get_my_orders` → sales_order
    - `get_purchase_order` → purchase_order
    - `get_sales_return_order` → sales_return_order
    - `get_stock_transfer_order` → stock_transfer_order
    """
    doc_type = _resolve_my_orders_doc_type(request.capability)
    return await my_orders_service.get_orders_by_doc_type(snapshot, doc_type, trace_id)


def _resolve_my_orders_doc_type(capability: str) -> str:
    """按 capability 名推 doc_type。"""
    # 直接映射
    mapping = {
        "get_my_orders": "sales_order",
        "get_purchase_order": "purchase_order",
        "get_sales_return_order": "sales_return_order",
        "get_stock_transfer_order": "stock_transfer_order",
    }
    return mapping.get(capability, "sales_order")


async def handle_business_trip(
    request: CapabilityRequest, user_id: int, trace_id: str | None,
    confirm: bool = False, request_id: str = "",
) -> CapabilityResult:
    """预览差旅申请；仅确认标记和同用户请求 ID 同时存在时才创建。"""
    if confirm:
        result = await business_trip_service.create_confirmed(request_id, user_id)
    else:
        result = await business_trip_service.preview(request.entities, user_id)
    return CapabilityResult(
        status=result.status, capability=request.capability, message=result.message,
        data=result.data, trace_id=trace_id,
    )


async def handle_ota_trip(
    request: CapabilityRequest,
    user_id: int,
    trace_id: str | None,
    confirm: bool = False,
    request_id: str = "",
    selected_option_ids: list[str] | None = None,
    selected_options: dict[str, str] | None = None,
    leg: str | None = None,  # 阶段 4：per-leg plan 时指定 leg（departure/hotel/return）
    progress_callback=None,
) -> CapabilityResult:
    """OTA 行程两阶段处理：plan 生成方案 → confirm 用户确认后真下单。

    仿 handle_business_trip 的两阶段模式：
    - confirm=False + 无 request_id → 第一阶段：调 ota_coordinator_client.plan()
      返回 waiting_confirm 结果（前端据此渲染 option 卡片）
    - confirm=True + 有 request_id → 第二阶段：调 ota_coordinator_client.confirm()
      把 selected_options（按 leg 分组）一起回传，ota-coordinator 真正出票/预订

    Args:
        request: 能力请求（含 capability 字段，标识 book_flight/book_train/book_hotel/book_trip）
        user_id: 当前用户 ID（用于 confirm 阶段身份校验）
        trace_id: 链路追踪 ID（X-Trace-Id header）
        confirm: 是否为第二阶段确认调用
        request_id: 第一阶段返回的待确认 ID（confirm=True 时必传）
        selected_option_ids: 用户在前端选中的 option_id 列表（旧路径，向后兼容）
        selected_options: 用户在前端按 leg 分组选中的 option dict（新路径，per-leg）
        leg: 阶段 4 新增——per-leg plan 时只搜该 leg；None 时按旧路径搜全部 leg
        progress_callback: 可选 SSE 进度回调；第一阶段会推送 need_confirm 事件
    """
    # 第二阶段：用户已在前端选定方案，确认下单
    if confirm:
        if not request_id:
            return CapabilityResult(
                status="denied", capability=request.capability,
                message="缺少确认请求 ID，请重新发起行程方案",
                data={"error_code": "MISSING_REQUEST_ID"},
                trace_id=trace_id,
            )
        from app.services.ota_coordinator_client import ota_coordinator_client
        result = await ota_coordinator_client.confirm(
            request_id=request_id,
            user_id=user_id,
            trace_id=trace_id,
            selected_option_ids=selected_option_ids or [],
            selected_options=selected_options or {},
            progress_callback=progress_callback,
        )
        # ── 阶段 4：Saga 集成 ──
        # 第一阶段 reserve 完成或部分失败时同步 TripContext / 订单记录。
        # 成功订单落库（KEEP_SUCCESS）；失败订单保留 status=FAILED，不自动撤销。
        try:
            await _sync_trip_after_confirm(
                result, request, user_id, request_id, trace_id,
                selected_options=selected_options,
            )
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning(
                "handle_ota_trip: Saga 同步失败（非致命） request_id=%s err=%s",
                request_id, exc,
            )
        return CapabilityResult(
            status=result.status, capability=request.capability,
            message=result.message, data=result.data, trace_id=trace_id,
        )

    # 第一阶段：生成行程方案
    # user_input 由 langgraph_flow 的 ota_node 注入到 state；此处从 entities 兜底拿
    user_input = request.entities.get("_user_input") if isinstance(request.entities, dict) else ""
    if not user_input:
        return CapabilityResult(
            status="error", capability=request.capability,
            message="行程方案生成缺少用户输入",
            data={"error_code": "MISSING_USER_INPUT"},
            trace_id=trace_id,
        )
    from app.services.ota_coordinator_client import ota_coordinator_client
    result = await ota_coordinator_client.plan(
        user_input=user_input,
        capability_id=request.capability,
        user_id=user_id,
        trace_id=trace_id,
        leg=leg,  # 阶段 4：透传到 ota-coordinator
        progress_callback=progress_callback,
    )
    return CapabilityResult(
        status=result.status, capability=request.capability,
        message=result.message, data=result.data, trace_id=trace_id,
    )


# ─────────────────────────── 阶段 4：Saga 同步辅助 ───────────────────────────

async def _sync_trip_after_confirm(
    result, request: CapabilityRequest, user_id: int,
    request_id: str, trace_id: str | None,
    selected_options: dict[str, str] | None = None,
) -> None:
    """在 confirm 之后同步 TripContext / TripOrder / Saga 状态。

    协议：
    - result.data 含 ``trip_id`` 时按 trip_id 同步；否则用 request_id 作为代理。
    - result.data 含 ``orders`` 列表（每项含 order_id / task_id / capability /
      leg / status / provider_order_id / amount）时逐条 record_order。
    - result.status == "partial_failure" 时触发 compensate；保留已成功订单。
    - 阶段 4：selected_options（per-leg dict）写回 TripContext.departure/hotel/return_。
    """
    from app.orchestrator.trip_orchestrator import TripOrchestrator
    from app.orchestrator.trip_context import TripOrder
    from app.services.trip_context_repository import (
        load_trip_context,
        record_order,
        update_trip_context,
        update_workflow_state,
    )

    data = getattr(result, "data", None) or {}
    if not isinstance(data, dict):
        return

    trip_id = str(data.get("trip_id") or request_id or "").strip()
    if not trip_id:
        return  # 没有 trip_id 则跳过（OTA 单点订票不会触发 Saga）

    # 记录所有订单（包括成功的 RESERVED 和失败的 FAILED，KEEP_SUCCESS 原则）。
    orders_raw = data.get("orders") or []
    for item in orders_raw:
        if not isinstance(item, dict):
            continue
        try:
            order = TripOrder(
                order_id=str(item.get("order_id") or item.get("provider_order_id") or ""),
                task_id=str(item.get("task_id") or ""),
                capability=str(item.get("capability") or request.capability),
                leg=item.get("leg"),
                status=str(item.get("status") or "RESERVED"),
                provider_order_id=item.get("provider_order_id"),
                amount=item.get("amount"),
            )
        except Exception:
            continue
        if not order.order_id:
            continue
        try:
            await record_order(trip_id, order, detail=item)
        except Exception:
            # 订单记录失败不影响主流程，吞掉
            continue

    # Saga 推进 / 补偿。
    orchestrator = TripOrchestrator(_RepoAdapter())
    ctx = await load_trip_context(trip_id)
    if ctx is None:
        return

    # 阶段 4：selected_options 写回 TripContext.departure/hotel/return_.selected_option
    if selected_options:
        try:
            from app.orchestrator.trip_context import OptionRef
            leg_status_map = {
                "departure": ("departure", ctx.departure),
                "hotel": ("hotel", ctx.hotel),
                "return": ("return", ctx.return_),
            }
            dirty = False
            for leg, option_id in selected_options.items():
                if leg not in leg_status_map:
                    continue
                _leg_name, leg_obj = leg_status_map[leg]
                # 解析 option_id 为 leg_name + item_type + item_id（_flight_item_to_option 格式）
                # selected_options 只存 option_id 字符串；summary 用 order 信息兜底
                leg_obj.selected_option = OptionRef(
                    option_id=str(option_id), display_index=None, summary=None,
                )
                leg_obj.status = "CONFIRMED"
                ctx.selected_options[leg] = str(option_id)
                dirty = True
            if dirty:
                try:
                    await update_trip_context(trip_id, ctx)
                except Exception as exc:  # noqa: BLE001
                    import logging
                    logging.getLogger(__name__).warning(
                        "_sync_trip_after_confirm: TripContext selected_options 写回失败 trip=%s err=%s",
                        trip_id, exc,
                    )
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning(
                "_sync_trip_after_confirm: selected_options 同步异常 trip=%s err=%s",
                trip_id, exc,
            )

    if getattr(result, "status", "") == "partial_failure":
        failed_task_id = str(data.get("failed_task_id") or "")
        if failed_task_id:
            await orchestrator.compensate(trip_id, failed_task_id)
    else:
        # 全部成功：把 workflow_state 推到下一阶段（VERIFIED 或 COMPLETED 由调用方决定）。
        if ctx.workflow_state in {"VERIFY_ORDERS"}:
            await orchestrator.transition_to(trip_id, "COMPLETED", note="all_orders_confirmed")


class _RepoAdapter:
    """TripOrchestrator 期待的仓储协议适配器。

    当前只暴露 confirm 路径需要的最小方法（load / update_workflow_state /
    mark_task_done / record_order / update_trip_context）。
    """

    async def load_trip_context(self, trip_id: str):
        from app.services.trip_context_repository import load_trip_context
        return await load_trip_context(trip_id)

    async def update_workflow_state(self, trip_id: str, new_state: str) -> bool:
        from app.services.trip_context_repository import update_workflow_state
        return await update_workflow_state(trip_id, new_state)

    async def mark_task_done(self, trip_id: str, task_id: str,
                             status: str, result_data=None) -> bool:
        from app.services.trip_context_repository import mark_task_done
        return await mark_task_done(trip_id, task_id, status, result_data)

    async def record_order(self, trip_id: str, order, detail=None) -> None:
        from app.services.trip_context_repository import record_order
        await record_order(trip_id, order, detail)

    async def update_trip_context(self, trip_id: str, ctx) -> bool:
        from app.services.trip_context_repository import update_trip_context
        return await update_trip_context(trip_id, ctx)
