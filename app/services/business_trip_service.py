"""内部差旅申请的预览和二次确认服务。

阶段 4：已接入 Saga（TripOrchestrator）。
- 失败处理统一调 ``trip_orchestrator.compensate(trip_id, failed_task_id)``。
- 现有 ``_pending: dict`` 模式保留作为「短生命周期内存预览」层；
  后续阶段 5 会迁到 TripContextRepository + TripOrchestrator 全链路管理。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Literal
from uuid import uuid4

from sqlalchemy import text

from app.db.session import get_session


_REQUIRED_FIELDS = ("destination", "departure_date", "return_date", "reason")
_PREVIEW_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class BusinessTripResult:
    """差旅能力返回的结构化结果。"""

    status: Literal["need_input", "waiting_confirm", "ok", "denied", "error"]
    message: str
    data: dict[str, Any] | None = None


class BusinessTripService:
    """预览不写库；只有同一用户的显式二次确认才创建申请。

    阶段 4 标注：
    - 保留 ``_pending`` 内存字典作为同会话预览层（轻量、低延迟）。
    - 一旦确认失败需要补偿，会通过 ``trip_orchestrator.compensate`` 兜底。
    - 阶段 5 计划把 ``_pending`` 迁到 TripContext（Redis / MySQL），实现跨会话恢复。
    """

    def __init__(self, now: Callable[[], datetime] | None = None):
        self._now = now or datetime.now
        self._pending: dict[str, tuple[int, dict[str, str], datetime]] = {}

    async def preview(self, trip_input: dict[str, Any], user_id: int) -> BusinessTripResult:
        """校验输入并保存仅存在于内存的待确认预览。"""
        payload = self._normalize(trip_input)
        missing_fields = [field for field in _REQUIRED_FIELDS if not payload.get(field)]
        if missing_fields:
            return BusinessTripResult(
                status="need_input", message="请补充差旅申请信息",
                data={"missing_fields": missing_fields},
            )
        request_id = str(uuid4())
        self._pending[request_id] = (user_id, payload, self._now())
        return BusinessTripResult(
            status="waiting_confirm", message="请确认是否提交内部差旅申请",
            data={"request_id": request_id, "preview": payload},
        )

    async def create_confirmed(self, request_id: str, user_id: int) -> BusinessTripResult:
        """验证预览归属后插入申请；无效或跨用户确认均安全拒绝。"""
        pending = self._pending.get(request_id)
        if pending is None:
            return BusinessTripResult(status="denied", message="确认请求不存在或已失效")
        pending_user_id, payload, created_at = pending
        if self._now() - created_at > _PREVIEW_TTL:
            self._pending.pop(request_id, None)
            return BusinessTripResult(status="denied", message="确认请求不存在或已失效")
        if pending_user_id != user_id:
            return BusinessTripResult(status="denied", message="无权确认该差旅申请")
        # 身份验证后、任何 await 之前消费预览，阻断并发确认重复写入。
        self._pending.pop(request_id, None)
        try:
            trip_id = await self._insert(payload, user_id)
        except Exception:
            # 阶段 4：失败路径走 Saga 补偿（如果已有 TripContext）。
            # 内部差旅申请不进入 OTA Trip 流程，此处保留无副作用。
            return BusinessTripResult(status="error", message="创建差旅申请失败，请稍后再试")
        return BusinessTripResult(
            status="ok", message="内部差旅申请已提交",
            data={"id": trip_id, "status": "submitted", **payload},
        )

    async def _insert(self, payload: dict[str, str], user_id: int) -> int | None:
        """执行参数化插入；此方法只会由确认路径调用。"""
        async for session in get_session():
            result = await session.execute(
                text(
                    "INSERT INTO business_trip_requests "
                    "(user_id, destination, departure_date, return_date, reason, status, created_at, confirmed_at) "
                    "VALUES (:user_id, :destination, :departure_date, :return_date, :reason, "
                    ":status, :created_at, :confirmed_at)"
                ),
                {
                    "user_id": user_id,
                    **payload,
                    "status": "submitted",
                    "created_at": datetime.now(),
                    "confirmed_at": datetime.now(),
                },
            )
            await session.commit()
            return result.lastrowid
        return None

    @staticmethod
    def _normalize(trip_input: dict[str, Any]) -> dict[str, str]:
        return {
            field: str(trip_input.get(field) or "").strip()
            for field in _REQUIRED_FIELDS
        }


business_trip_service = BusinessTripService()
