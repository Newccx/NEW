"""统一 Approval 协议层（Phase 3）

把 4 套「等待用户动作」机制（Policy / approval_tool / OTA plan / 业务差旅 preview）
的对外协议收敛到统一的 WaitingPayload 形态，并提供到 LangGraph interrupt() 的序列化。

设计原则：
- 纯函数 + dataclass，无 LangGraph 类型依赖 → 便于纯单测
- 底层实现不动（approval_tool.py / policy/engine.py / BusinessTripService._pending）
- 序列化结果保持 status="waiting_confirm" → 兼容既有前端契约
"""

import logging
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class WaitingType(str, Enum):
    """统一等待类型枚举。前端按 data.waiting_type 二次分发卡片。"""
    OTA_CONFIRM = "ota_confirm"
    BUSINESS_TRIP_CONFIRM = "business_trip_confirm"
    POLICY_CONFIRM = "policy_confirm"
    ERP_APPROVAL = "erp_approval"


@dataclass(frozen=True)
class WaitingPayload:
    """统一等待 payload。

    Attributes:
        waiting_type: 等待类型枚举
        prompt_message: 透传给前端的提示文案（中文）
        approval_id: 透传到前端 data.request_id 的标识
            （OTA request_id / approval_tool 审批实例 ID / 业务差旅 request_id）
        context: 等待方特定上下文（plan/options/entities/doc_type/amount 等）
        actions: 用户可执行动作元组
        error_code: 错误码（透传到前端 result.error_code）
        trace_id: 调用链追踪 ID
    """
    waiting_type: WaitingType
    prompt_message: str
    approval_id: str
    context: dict[str, Any]
    actions: tuple[str, ...]
    error_code: str
    trace_id: str | None = None


# source → (waiting_type, default_actions, error_code, capability)
_SOURCE_META = {
    "policy": (WaitingType.POLICY_CONFIRM, ("confirm", "cancel"), "REQUIRE_CONFIRMATION", None),
    "approval": (WaitingType.ERP_APPROVAL, ("approve", "reject"), "APPROVAL_PENDING", None),
    "ota_plan": (WaitingType.OTA_CONFIRM, ("confirm", "cancel"), "OTA_CONFIRM_REQUIRED", None),
    "business_trip_preview": (
        WaitingType.BUSINESS_TRIP_CONFIRM,
        ("confirm", "cancel"),
        "BUSINESS_TRIP_CONFIRM_REQUIRED",
        "create_business_trip_request",
    ),
}


def build_waiting_payload(
    source: str, raw: dict, trace_id: str | None = None,
) -> WaitingPayload:
    """按 source 把不同源的原始 dict 适配到 WaitingPayload。

    Args:
        source: 来源标识 ∈ {"policy", "approval", "ota_plan", "business_trip_preview"}
        raw: 各源原始 payload
        trace_id: 链路追踪 ID

    Returns:
        WaitingPayload

    Raises:
        ValueError: source 不识别
    """
    if source not in _SOURCE_META:
        raise ValueError(f"unknown waiting source: {source!r}")

    waiting_type, default_actions, default_error_code, default_capability = _SOURCE_META[source]

    if source == "policy":
        action = raw.get("action", "")
        return WaitingPayload(
            waiting_type=waiting_type,
            prompt_message=raw.get("message") or f"{action} 操作需要人工确认后执行",
            approval_id=f"policy-{action}-{uuid.uuid4().hex[:8]}",
            context={"action": action},
            actions=default_actions,
            error_code=default_error_code,
            trace_id=trace_id,
        )

    if source == "approval":
        approval_id = str(raw.get("approval_id") or raw.get("doc_id") or "")
        return WaitingPayload(
            waiting_type=waiting_type,
            prompt_message=raw.get("message", "审批流程已创建，等待审批通过"),
            approval_id=approval_id or f"approval-{uuid.uuid4().hex[:8]}",
            context={
                "doc_type": raw.get("doc_type"),
                "doc_no": raw.get("doc_no"),
                "amount": raw.get("amount", 0),
                "approval_level": raw.get("approval_level"),
            },
            actions=default_actions,
            error_code=default_error_code,
            trace_id=trace_id,
        )

    if source == "ota_plan":
        return WaitingPayload(
            waiting_type=waiting_type,
            prompt_message=raw.get("message", "已生成行程方案，请选择后确认"),
            approval_id=str(raw.get("request_id", "")),
            context={
                "plan": raw.get("plan"),
                "options": raw.get("options"),
                "leg_summaries": raw.get("leg_summaries"),
                "capability": raw.get("capability"),
            },
            actions=default_actions,
            error_code=default_error_code,
            trace_id=trace_id,
        )

    # source == "business_trip_preview"
    return WaitingPayload(
        waiting_type=waiting_type,
        prompt_message=raw.get("message", "请确认是否提交内部差旅申请"),
        approval_id=str(raw.get("request_id", "")),
        context={
            "preview": raw.get("preview"),
            "capability": default_capability,
        },
        actions=default_actions,
        error_code=default_error_code,
        trace_id=trace_id,
    )


def waiting_payload_to_interrupt_value(payload: WaitingPayload) -> dict:
    """WaitingPayload → interrupt() 接受的 dict（保持 status=waiting_confirm 兼容契约）。

    context 内的字段平铺进 data，便于前端直接读取 data.plan / data.doc_type 等。
    """
    data = {"request_id": payload.approval_id, "actions": list(payload.actions),
            "waiting_type": payload.waiting_type.value, **payload.context}
    return {
        "status": "waiting_confirm",
        "waiting_type": payload.waiting_type.value,
        "message": payload.prompt_message,
        "capability": payload.context.get("capability"),
        "error_code": payload.error_code,
        "data": data,
        "trace_id": payload.trace_id,
    }


def resolve_waiting(state: dict) -> WaitingPayload | None:
    """从 LangGraph final_state 抽 WaitingPayload。

    优先 __interrupt__（LangGraph 原生挂起契约）；其次 state.result.data.waiting_type 反向构造。
    返回 None 表示当前无等待态。
    """
    interrupts = state.get("__interrupt__")
    if interrupts:
        value = getattr(interrupts[0], "value", None)
        if isinstance(value, dict) and value.get("waiting_type"):
            return _payload_from_interrupt_value(value)

    result = state.get("result") or {}
    data = result.get("data") or {}
    if result.get("status") == "waiting_confirm" and data.get("waiting_type"):
        return _payload_from_interrupt_value({
            "waiting_type": data["waiting_type"],
            "message": result.get("message", ""),
            "capability": result.get("capability"),
            "error_code": result.get("error_code", "WAITING_CONFIRM"),
            "trace_id": result.get("trace_id"),
            "data": data,
        })
    return None


def _payload_from_interrupt_value(value: dict) -> WaitingPayload:
    """从 interrupt value dict 反向构造 WaitingPayload。"""
    data = value.get("data") or {}
    return WaitingPayload(
        waiting_type=WaitingType(value["waiting_type"]),
        prompt_message=value.get("message", ""),
        approval_id=str(data.get("request_id", "")),
        context={k: v for k, v in data.items()
                 if k not in ("request_id", "actions", "waiting_type")},
        actions=tuple(data.get("actions", ("confirm", "cancel"))),
        error_code=value.get("error_code", "WAITING_CONFIRM"),
        trace_id=value.get("trace_id"),
    )