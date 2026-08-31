"""TripOrchestrator Saga 状态机（阶段 4：差旅编排改造）。

设计目的：
- 把 TripContext.workflow_state 的推进 / 失败补偿统一收敛到一处。
- 失败时执行 KEEP_SUCCESS 策略：保留已成功订单，不自动撤销；失败订单标 FAILED。
- 与 TripContextRepository 协作：状态变更先写库，再返回前端可消费的 WorkflowDecision。

事件协议（advance 方法的 event 字段）：
- ``{"type": "step_completed", "task_id": ..., "leg": ..., "result": ...}``
- ``{"type": "step_failed",    "task_id": ..., "leg": ..., "error":  ...}``
- ``{"type": "user_confirmed", "task_id": ..., "leg": ...}``
- ``{"type": "all_done"}`` —— 全流程顺利完成，关闭 Trip。

推进规则（与 trip_context.py 的 21 个 WorkflowState 对齐）：
START → UNDERSTAND_REQUEST → CHECK_REQUIRED_INFO → PLAN_TRIP →
SEARCH_OUTBOUND → SEARCH_HOTEL → SEARCH_RETURN → COMPARE_OPTIONS →
WAIT_USER_CONFIRM → RESERVE_OUTBOUND → RESERVE_HOTEL → RESERVE_RETURN →
CONFIRM_BOOKINGS → VERIFY_ORDERS → COMPLETED

异常分支：任何 RESERVE_* 失败 → PARTIAL_FAILURE；
PARTIAL_FAILURE → REPLAN_REQUIRED（重试）/ WAIT_USER_INPUT（人工决策）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.orchestrator.trip_context import (
    TripContext,
    TripOrder,
    WorkflowState,
)
# 注意：trip_context_repository.py 暴露的是模块级函数，
# 没有 TripContextRepository 类。本文件用 Protocol 兼容。


logger = logging.getLogger(__name__)

_CST = timezone(timedelta(hours=8))

# ─────────────────────────── 合法状态转移表 ───────────────────────────
# 键：当前状态；值：允许的下一状态集合（事件驱动）。
# 不在此表内的转移一律拒绝并记录日志，防止 Saga 误跳。
# 阶段 4：per-leg WAIT 状态机细化
# - WAIT_USER_CONFIRM_DEPARTURE/HOTEL/RETURN 出边单一确定（状态机自描述）
# - RESERVE_OUTBOUND/HOTEL 完成后必须先经对应 WAIT_USER_CONFIRM_* 才进下一个 RESERVE_*
# - 旧 WAIT_USER_CONFIRM 仍存在但不出边（向后兼容已有快照/DB 行）
_VALID_TRANSITIONS: dict[str, set[str]] = {
    "START":                {"UNDERSTAND_REQUEST"},
    "UNDERSTAND_REQUEST":   {"CHECK_REQUIRED_INFO", "PLAN_TRIP"},
    "CHECK_REQUIRED_INFO":  {"PLAN_TRIP", "WAIT_USER_INPUT"},
    "PLAN_TRIP":            {"SEARCH_OUTBOUND"},
    "SEARCH_OUTBOUND":      {"SEARCH_HOTEL"},
    "SEARCH_HOTEL":         {"SEARCH_RETURN"},
    "SEARCH_RETURN":        {"COMPARE_OPTIONS"},
    "COMPARE_OPTIONS":      {"WAIT_USER_CONFIRM_DEPARTURE"},  # 阶段 4：直接进 departure WAIT
    # 旧 WAIT_USER_CONFIRM 仍保留出边（向后兼容已有快照/DB 行）
    "WAIT_USER_CONFIRM":    {"RESERVE_OUTBOUND"},
    # 阶段 4：per-leg WAIT 状态出边（单一且确定）
    "WAIT_USER_CONFIRM_DEPARTURE": {"RESERVE_OUTBOUND"},
    "WAIT_USER_CONFIRM_HOTEL":     {"RESERVE_HOTEL"},
    "WAIT_USER_CONFIRM_RETURN":    {"RESERVE_RETURN"},
    # 阶段 4：预订完成后必须先经下一 leg 的 WAIT 状态
    "RESERVE_OUTBOUND":     {"WAIT_USER_CONFIRM_HOTEL", "PARTIAL_FAILURE"},
    "RESERVE_HOTEL":        {"WAIT_USER_CONFIRM_RETURN", "PARTIAL_FAILURE"},
    "RESERVE_RETURN":       {"CONFIRM_BOOKINGS", "PARTIAL_FAILURE"},
    "CONFIRM_BOOKINGS":     {"VERIFY_ORDERS", "PARTIAL_FAILURE"},
    "VERIFY_ORDERS":        {"COMPLETED"},
    "PARTIAL_FAILURE":      {"REPLAN_REQUIRED", "WAIT_USER_INPUT", "COMPLETED"},
    "WAIT_USER_INPUT":      {"PLAN_TRIP", "RESERVE_OUTBOUND", "REPLAN_REQUIRED"},
    "REPLAN_REQUIRED":      {"PLAN_TRIP", "RESERVE_OUTBOUND"},
    "RETRYING":             {"RESERVE_OUTBOUND", "RESERVE_HOTEL", "RESERVE_RETURN"},
    # 终态：COMPLETED / FAILED / CANCELLED 不再转移
    "COMPLETED":            set(),
    "FAILED":               set(),
    "CANCELLED":            set(),
}

# 正常态顺序（用于前端 13 步 checklist 渲染）。
NORMAL_FLOW_ORDER: tuple[str, ...] = (
    "START",
    "UNDERSTAND_REQUEST",
    "CHECK_REQUIRED_INFO",
    "PLAN_TRIP",
    "SEARCH_OUTBOUND",
    "SEARCH_HOTEL",
    "SEARCH_RETURN",
    "COMPARE_OPTIONS",
    "WAIT_USER_CONFIRM",
    "RESERVE_OUTBOUND",
    "RESERVE_HOTEL",
    "RESERVE_RETURN",
    "CONFIRM_BOOKINGS",
    "VERIFY_ORDERS",
    "COMPLETED",
)

# 事件 type → 下一状态 / action 的映射（正常推进）。
_EVENT_TO_NEXT: dict[str, str] = {
    # 阶段 1-3 的语义事件，OTA / business_trip 节点按 Saga 协议发送。
    "step_completed": "",  # 由 _resolve_step_completed_next 动态判定
    "step_failed":    "PARTIAL_FAILURE",
    "user_confirmed": "",  # 由 _resolve_user_confirmed_next 动态判定
    "all_done":       "COMPLETED",
}

# 用于 leg → 下一状态的查找表。
# 阶段 4：预订完成后必须先经下一 leg 的 WAIT 状态才能进下一个 RESERVE_*；
# 状态机显式：RESERVE_OUTBOUND → WAIT_USER_CONFIRM_HOTEL → RESERVE_HOTEL。
_LEG_TO_NEXT_NORMAL: dict[str, str] = {
    "departure": "WAIT_USER_CONFIRM_HOTEL",   # 改：原 "RESERVE_HOTEL"
    "hotel":     "WAIT_USER_CONFIRM_RETURN",  # 改：原 "RESERVE_RETURN"
    "return":    "CONFIRM_BOOKINGS",          # 不变
}

_LEG_TO_NEXT_FROM_WAIT_USER: dict[str, str] = {
    "departure": "RESERVE_OUTBOUND",
    "hotel":     "RESERVE_HOTEL",
    "return":    "RESERVE_RETURN",
}


# ─────────────────────────── 数据模型 ───────────────────────────

class WorkflowDecision(BaseModel):
    """Saga 推进结果（前端 + 调用方都能消费的标准化结构）。"""

    action: Literal["advance", "wait_user", "replan", "fail", "complete"]
    next_state: WorkflowState | None = None
    reason: str | None = None
    options: list[dict[str, Any]] | None = None


class CompensateAction(BaseModel):
    """失败补偿动作（KEEP_SUCCESS 策略下的产物）。"""

    strategy: Literal["KEEP_SUCCESS", "REPLAN_FAILED_TASK", "ASK_USER"]
    failed_task_id: str
    keep_orders: list[str] = Field(default_factory=list)
    ask_user_options: list[dict[str, Any]] | None = None


# ─────────────────────────── 仓储协议（便于 mock） ───────────────────────────

class TripContextRepositoryProtocol:
    """TripContextRepository 的最小协议；测试里可以用 mock 替换实现。"""

    async def load_trip_context(self, trip_id: str) -> TripContext | None: ...
    async def update_workflow_state(
        self, trip_id: str, new_state: WorkflowState,
    ) -> bool: ...
    async def mark_task_done(
        self, trip_id: str, task_id: str,
        status: Literal["completed", "failed"],
        result_data: dict | None = None,
    ) -> bool: ...
    async def record_order(
        self, trip_id: str, order: TripOrder, detail: dict | None = None,
    ) -> None: ...
    async def update_trip_context(self, trip_id: str, ctx: TripContext) -> bool: ...


# ─────────────────────────── Saga 主体 ───────────────────────────

class TripOrchestrator:
    """Trip Saga 状态机。

    - ``advance``：根据 event 把 workflow_state 推进到下一合法态；
      返回 ``WorkflowDecision`` 供 LangGraph 节点 / 前端消费。
    - ``compensate``：失败时执行 KEEP_SUCCESS，返回 ``CompensateAction``。
    - ``transition_to``：原子推进 + 写 audit log。
    """

    def __init__(self, repo: TripContextRepositoryProtocol):
        self.repo = repo

    # ── 推进 ──

    async def advance(
        self, trip_id: str, event: dict[str, Any],
    ) -> WorkflowDecision:
        """根据 event 推进 workflow_state；返回 WorkflowDecision。

        事件类型：
        - ``step_completed``：按 leg 推进下一阶段；WAIT_USER_CONFIRM 完成则进入 RESERVE_OUTBOUND。
        - ``step_failed``：进入 PARTIAL_FAILURE。
        - ``user_confirmed``：WAIT_USER_CONFIRM → RESERVE_*（按 leg）。
        - ``all_done``：VERIFY_ORDERS → COMPLETED。
        """
        ctx = await self.repo.load_trip_context(trip_id)
        if ctx is None:
            logger.warning("advance: trip_id=%s TripContext 不存在", trip_id)
            return WorkflowDecision(
                action="fail", reason="TripContext 不存在，无法推进状态",
            )

        current = ctx.workflow_state
        event_type = str(event.get("type") or "").strip()
        task_id = event.get("task_id")
        leg = event.get("leg")

        # 终态直接拒绝推进（防止后续事件误推进）。
        if current in {"COMPLETED", "FAILED", "CANCELLED"}:
            return WorkflowDecision(
                action="complete" if current == "COMPLETED" else "fail",
                reason=f"已是终态 {current}，忽略事件 {event_type}",
            )

        # 解析下一状态。
        if event_type == "step_completed":
            next_state = self._resolve_step_completed_next(current, leg, ctx)
            if next_state is None:
                return WorkflowDecision(
                    action="wait_user",
                    reason=f"当前状态 {current} 不需要再推进",
                )
        elif event_type == "step_failed":
            next_state = "PARTIAL_FAILURE"
        elif event_type == "user_confirmed":
            next_state = self._resolve_user_confirmed_next(current, leg)
            if next_state is None:
                return WorkflowDecision(
                    action="wait_user",
                    reason="当前状态不接受 user_confirmed 事件",
                )
        elif event_type == "all_done":
            next_state = "COMPLETED"
        else:
            logger.warning(
                "advance: 未知事件类型 event_type=%r current=%s",
                event_type, current,
            )
            return WorkflowDecision(
                action="wait_user",
                reason=f"未知事件类型 {event_type!r}",
            )

        # 校验转移合法性。
        if not self._is_valid_transition(current, next_state):
            logger.warning(
                "advance: 非法转移 trip_id=%s %s → %s (event=%s)",
                trip_id, current, next_state, event_type,
            )
            return WorkflowDecision(
                action="fail",
                reason=f"非法状态转移 {current} → {next_state}",
            )

        # 标记任务状态（completed / failed）。
        if task_id and event_type in {"step_completed", "step_failed"}:
            try:
                await self.repo.mark_task_done(
                    trip_id, str(task_id),
                    "completed" if event_type == "step_completed" else "failed",
                    event.get("result"),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("advance: mark_task_done 失败 task=%s err=%s", task_id, exc)

        # 阶段 4：user_confirmed 时同步 pending_leg + selected_options
        # 中断重连时从 ota_draft_memory 读取 pending_leg，标识精确的「选择返程」等挂起点。
        if event_type == "user_confirmed" and leg in {"departure", "hotel", "return"}:
            ctx.pending_leg = leg  # type: ignore[assignment]
            option_id = event.get("option_id")
            if option_id:
                ctx.selected_options[str(leg)] = str(option_id)
            try:
                await self.repo.update_trip_context(trip_id, ctx)
            except Exception as exc:  # noqa: BLE001
                logger.warning("advance: pending_leg 同步失败（非致命） trip=%s leg=%s err=%s",
                               trip_id, leg, exc)

        # 写库 + 审计日志。
        await self.transition_to(trip_id, next_state, note=event_type)

        # 返回决策。
        if next_state == "COMPLETED":
            return WorkflowDecision(
                action="complete", next_state=next_state,
                reason="全部订单已完成",
            )
        if next_state == "PARTIAL_FAILURE":
            failed_task_id = str(task_id or "")
            return WorkflowDecision(
                action="replan", next_state=next_state,
                reason=f"任务 {failed_task_id or '未知'} 失败，进入 PARTIAL_FAILURE",
                options=[
                    {"label": "重试失败任务", "action": "retry",
                     "task_id": failed_task_id},
                    {"label": "重新选方案", "action": "replan", "leg": leg},
                    {"label": "接受当前结果", "action": "accept_partial"},
                ] if failed_task_id else None,
            )
        return WorkflowDecision(
            action="advance", next_state=next_state,
            reason=f"事件 {event_type} 触发推进",
        )

    # ── 补偿 ──

    async def compensate(
        self, trip_id: str, failed_task_id: str,
    ) -> CompensateAction:
        """失败补偿：KEEP_SUCCESS 策略。

        - 已成功的订单（status in {RESERVED, CONFIRMED}）保留，不自动撤销。
        - 失败订单（status == FAILED）保持 FAILED，等待用户决策。
        - 给出三种用户选项：重试失败任务 / 重新选方案 / 接受当前结果。
        """
        ctx = await self.repo.load_trip_context(trip_id)
        if ctx is None:
            logger.warning("compensate: trip_id=%s TripContext 不存在", trip_id)
            return CompensateAction(
                strategy="ASK_USER",
                failed_task_id=failed_task_id,
                keep_orders=[],
                ask_user_options=[],
            )

        # 找到失败任务以推断对应 leg（用于「重新选方案」选项）。
        failed_task = next(
            (t for t in ctx.failed_tasks if t.task_id == failed_task_id),
            None,
        )
        leg = failed_task.leg if failed_task else None

        # KEEP_SUCCESS：保留已成功 / 已预订的订单；失败订单保持 FAILED。
        keep_orders = [
            o.order_id for o in ctx.orders
            if o.status in {"RESERVED", "CONFIRMED", "ISSUED"}
        ]
        logger.info(
            "compensate: trip_id=%s failed_task=%s leg=%s keep=%d",
            trip_id, failed_task_id, leg, len(keep_orders),
        )

        # 推进到 PARTIAL_FAILURE + 写库（幂等）。
        if ctx.workflow_state != "PARTIAL_FAILURE":
            try:
                await self.transition_to(
                    trip_id, "PARTIAL_FAILURE", note=f"补偿失败任务 {failed_task_id}",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("compensate: 推进 PARTIAL_FAILURE 失败: %s", exc)

        return CompensateAction(
            strategy="KEEP_SUCCESS",
            failed_task_id=failed_task_id,
            keep_orders=keep_orders,
            ask_user_options=[
                {"label": "重试失败任务", "action": "retry",
                 "task_id": failed_task_id},
                {"label": "重新选方案", "action": "replan", "leg": leg},
                {"label": "接受当前结果", "action": "accept_partial"},
            ],
        )

    # ── 原子推进 ──

    async def transition_to(
        self, trip_id: str, new_state: WorkflowState, note: str = "",
    ) -> bool:
        """推进 workflow_state 并写 audit log；返回是否成功。"""
        try:
            ok = await self.repo.update_workflow_state(trip_id, new_state)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "transition_to: 更新状态失败 trip_id=%s state=%s err=%s",
                trip_id, new_state, exc,
            )
            raise

        logger.info(
            "Saga transition: trip_id=%s → %s note=%s ok=%s at=%s",
            trip_id, new_state, note or "-", ok,
            datetime.now(_CST).isoformat(timespec="seconds"),
        )
        return ok

    # ── 内部工具 ──

    @staticmethod
    def _is_valid_transition(current: str, nxt: str) -> bool:
        allowed = _VALID_TRANSITIONS.get(current, set())
        return nxt in allowed

    @staticmethod
    def _resolve_step_completed_next(
        current: str, leg: Any, ctx: TripContext,
    ) -> str | None:
        """根据当前状态 + leg 决定 step_completed 后下一状态。"""
        if current == "UNDERSTAND_REQUEST":
            return "CHECK_REQUIRED_INFO"
        if current == "CHECK_REQUIRED_INFO":
            return "PLAN_TRIP"
        if current == "PLAN_TRIP":
            return "SEARCH_OUTBOUND"
        if current == "SEARCH_OUTBOUND":
            return "SEARCH_HOTEL"
        if current == "SEARCH_HOTEL":
            return "SEARCH_RETURN"
        if current == "SEARCH_RETURN":
            return "COMPARE_OPTIONS"
        if current == "COMPARE_OPTIONS":
            return "WAIT_USER_CONFIRM"
        # 预订阶段：根据 leg 推下一阶段。
        if current in {"RESERVE_OUTBOUND", "RESERVE_HOTEL", "RESERVE_RETURN"}:
            return _LEG_TO_NEXT_NORMAL.get(str(leg or ""))
        if current == "CONFIRM_BOOKINGS":
            return "VERIFY_ORDERS"
        if current == "VERIFY_ORDERS":
            return "COMPLETED"
        return None

    @staticmethod
    def _resolve_user_confirmed_next(current: str, leg: Any) -> str | None:
        """根据当前状态 + leg 决定 user_confirmed 后下一状态。

        阶段 4：per-leg WAIT 状态下，user_confirmed 后的下一态由当前 state 唯一确定，
        不再依赖 event.leg 字段（状态机自描述）。event.leg 仅用于校验 + 写 selected_options。
        """
        # 阶段 4：3 个 per-leg WAIT 状态 → 各自对应预订阶段
        if current == "WAIT_USER_CONFIRM_DEPARTURE":
            return "RESERVE_OUTBOUND"
        if current == "WAIT_USER_CONFIRM_HOTEL":
            return "RESERVE_HOTEL"
        if current == "WAIT_USER_CONFIRM_RETURN":
            return "RESERVE_RETURN"
        # 兼容旧态：WAIT_USER_CONFIRM / PARTIAL_FAILURE / WAIT_USER_INPUT 仍按 leg 查表
        if current == "WAIT_USER_CONFIRM":
            return _LEG_TO_NEXT_FROM_WAIT_USER.get(str(leg or "departure"))
        if current == "PARTIAL_FAILURE":
            # 失败后用户重新确认可以重进入预订流程（按 leg）。
            return _LEG_TO_NEXT_FROM_WAIT_USER.get(str(leg or "departure"))
        if current == "WAIT_USER_INPUT":
            return _LEG_TO_NEXT_FROM_WAIT_USER.get(str(leg or "departure"))
        return None


__all__ = [
    "TripOrchestrator",
    "WorkflowDecision",
    "CompensateAction",
    "TripContextRepositoryProtocol",
    "NORMAL_FLOW_ORDER",
]