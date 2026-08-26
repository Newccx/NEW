"""已登记业务能力的专用处理器。"""

from app.orchestrator.capability_schema import CapabilityRequest, CapabilityResult
from app.services.order_workflow_service import order_workflow_service
from app.services.permission_snapshot_service import PermissionSnapshot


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
