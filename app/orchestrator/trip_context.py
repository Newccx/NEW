"""TripContext 数据模型（差旅 / 行程核心业务对象）。

设计目的：
- 一次完整差旅 = 一个 Trip（去程 + 酒店 + 返程），禁止拆成多个独立会话。
- TripContext 是会话内持久化的「业务事实源」，所有 Agent 的返回都必须更新它。
- 不依赖自然语言聊天记录保存关键业务状态（避免「上一轮说了什么」歧义）。

Workflow 状态枚举（13 + 7 异常态）：
- 正常态：START / UNDERSTAND_REQUEST / CHECK_REQUIRED_INFO / PLAN_TRIP /
  SEARCH_OUTBOUND / SEARCH_HOTEL / SEARCH_RETURN / COMPARE_OPTIONS /
  WAIT_USER_CONFIRM / RESERVE_OUTBOUND / RESERVE_HOTEL / RESERVE_RETURN /
  CONFIRM_BOOKINGS / VERIFY_ORDERS / COMPLETED
- 异常态：PARTIAL_FAILURE / WAIT_USER_INPUT / RETRYING /
  REPLAN_REQUIRED / FAILED / CANCELLED
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


# ─────────────────────────── 工作流状态枚举 ───────────────────────────

WORKFLOW_STATES = (
    # 正常态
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
    # 异常态
    "PARTIAL_FAILURE",
    "WAIT_USER_INPUT",
    "RETRYING",
    "REPLAN_REQUIRED",
    "FAILED",
    "CANCELLED",
    # 阶段 4：per-leg WAIT 状态机细化
    "WAIT_USER_CONFIRM_DEPARTURE",
    "WAIT_USER_CONFIRM_HOTEL",
    "WAIT_USER_CONFIRM_RETURN",
)

LEG_STATES = (
    "PENDING",
    "SEARCHED",
    "SELECTED",
    "RESERVED",
    "CONFIRMED",
    "FAILED",
)

WorkflowState = Literal[
    "START", "UNDERSTAND_REQUEST", "CHECK_REQUIRED_INFO", "PLAN_TRIP",
    "SEARCH_OUTBOUND", "SEARCH_HOTEL", "SEARCH_RETURN", "COMPARE_OPTIONS",
    "WAIT_USER_CONFIRM", "RESERVE_OUTBOUND", "RESERVE_HOTEL", "RESERVE_RETURN",
    "CONFIRM_BOOKINGS", "VERIFY_ORDERS", "COMPLETED",
    "PARTIAL_FAILURE", "WAIT_USER_INPUT", "RETRYING", "REPLAN_REQUIRED",
    "FAILED", "CANCELLED",
    # 阶段 4：per-leg WAIT 状态机细化（24 个状态）
    # 替代旧的单态 WAIT_USER_CONFIRM；中断后可精确恢复到对应 leg 的选择点。
    "WAIT_USER_CONFIRM_DEPARTURE",  # 等待用户选择去程
    "WAIT_USER_CONFIRM_HOTEL",      # 等待用户选择酒店
    "WAIT_USER_CONFIRM_RETURN",     # 等待用户选择返程
]

LegStatus = Literal[
    "PENDING", "SEARCHED", "SELECTED", "RESERVED", "CONFIRMED", "FAILED",
]


# ─────────────────────────── 选项引用 ───────────────────────────

class OptionRef(BaseModel):
    """单个 leg 选中的具体选项引用（如航班号 + 舱位）。"""

    option_id: str                # 业务侧唯一 ID（如 FLIGHT_1001 / HOTEL_501）
    display_index: int | None = None  # 给用户看的序号（1-based；UI 可不展示）
    summary: str | None = None    # 一行摘要（如 "HO5984 08:00-10:37 ¥2327"）


class PresentedOption(BaseModel):
    """最近一次呈现给用户看的候选项（用于上下文引用解析，如「第二个」）。"""

    display_index: int              # 1-based
    option_id: str
    leg: Literal["departure", "hotel", "return"]
    summary: str | None = None


# ─────────────────────────── Trip Leg（去程 / 返程） ───────────────────────────

class TripLeg(BaseModel):
    """一段交通 leg（去程或返程）的用户偏好 + 状态。"""

    date: str | None = None                  # YYYY-MM-DD
    time_preference: str | None = None       # 「上午 / 下午 / 晚上」
    transport_preference: str | None = None  # 「flight / train」
    selected_option: OptionRef | None = None
    status: LegStatus = "PENDING"


class HotelLeg(BaseModel):
    """酒店 leg 的用户偏好 + 状态。"""

    check_in: str | None = None
    check_out: str | None = None
    area: str | None = None                 # 「市中心 / 机场附近」
    price_preference: str | None = None     # 「<500 / 500-1000」
    selected_option: OptionRef | None = None
    status: LegStatus = "PENDING"


# ─────────────────────────── 任务 / 订单 ───────────────────────────

class TripTask(BaseModel):
    """Trip 内一个原子任务（来自 planner-agent 的 PlanStep）。"""

    task_id: str
    agent_id: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    after: list[str] = Field(default_factory=list)  # 依赖的前置 task_id
    mode: Literal["read", "write"] = "read"
    requires_confirmation: bool = False
    leg: Literal["departure", "hotel", "return"] | None = None
    idempotency_key: str | None = None


class TripOrder(BaseModel):
    """Trip 关联的一个订单（机票 / 酒店 / 火车）。"""

    order_id: str
    task_id: str
    capability: str                  # booking.reserve / booking.confirm 等
    leg: Literal["departure", "hotel", "return"] | None = None
    status: Literal["CREATED", "RESERVED", "CONFIRMED", "ISSUED", "CANCELLED", "FAILED"]
    provider_order_id: str | None = None
    amount: float | None = None
    created_at: str | None = None    # ISO8601


# ─────────────────────────── TripContext 主体 ───────────────────────────

class TripContext(BaseModel):
    """一次完整差旅的业务上下文（事实源）。"""

    # populate_by_name：允许用 Python 字段名 return_ 构造（return 是关键字，
    # 无法作为关键字参数），同时保留 alias="return" 的序列化输出。
    model_config = ConfigDict(populate_by_name=True)

    trip_id: str
    user_id: int
    user_intent: str = ""                       # 用户原始诉求
    trip_type: Literal["business_trip", "leisure_trip", "single_booking"] = "business_trip"

    origin: str | None = None                   # 出发地（三字码 / 城市名）
    destination: str | None = None              # 目的地

    departure: TripLeg = Field(default_factory=TripLeg)
    hotel: HotelLeg = Field(default_factory=HotelLeg)
    return_: TripLeg = Field(default_factory=TripLeg, alias="return")

    workflow_state: WorkflowState = "START"

    pending_tasks: list[TripTask] = Field(default_factory=list)
    completed_tasks: list[TripTask] = Field(default_factory=list)
    failed_tasks: list[TripTask] = Field(default_factory=list)

    orders: list[TripOrder] = Field(default_factory=list)
    selected_options: dict[str, str] = Field(default_factory=dict)  # leg_name -> option_id
    last_presented_options: list[PresentedOption] = Field(default_factory=list)

    # 阶段 4：当前等待用户选择的 leg（仅在 WAIT_USER_CONFIRM_* 状态下有意义）。
    # 中断重连时从 ota_draft_memory 恢复，标识精确的「选择返程」等挂起点。
    pending_leg: Literal["departure", "hotel", "return"] | None = None

    session_id: str | None = None   # 最近绑定的 OTA 会话（多轮草稿关联用）
    created_at: str | None = None
    updated_at: str | None = None

    def leg_status(self, leg: str) -> LegStatus:
        """便捷：返回 leg 的当前状态字符串。"""
        if leg == "departure":
            return self.departure.status
        if leg == "hotel":
            return self.hotel.status
        if leg == "return":
            return self.return_.status
        return "PENDING"

    def set_leg_status(self, leg: str, status: LegStatus) -> None:
        """便捷：就地更新 leg 状态。"""
        if leg == "departure":
            self.departure.status = status
        elif leg == "hotel":
            self.hotel.status = status
        elif leg == "return":
            self.return_.status = status


def make_trip_id() -> str:
    """生成新 trip_id（UUID4 hex）。"""
    return uuid4().hex


__all__ = [
    "WORKFLOW_STATES",
    "LEG_STATES",
    "WorkflowState",
    "LegStatus",
    "OptionRef",
    "PresentedOption",
    "TripLeg",
    "HotelLeg",
    "TripTask",
    "TripOrder",
    "TripContext",
    "make_trip_id",
]