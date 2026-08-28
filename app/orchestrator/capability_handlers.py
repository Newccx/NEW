"""已登记业务能力的专用处理器。"""

from app.orchestrator.capability_schema import CapabilityRequest, CapabilityResult
from app.memory.user_memory import user_memory
from app.services.business_trip_service import business_trip_service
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
    """执行订单流程或当前处理人专用查询，不进入通用 SQL 链路。"""
    result = await order_workflow_service.get(request.entities["order_no"], snapshot)
    data = result.data
    if request.capability == "get_order_current_approver" and data is not None:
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
