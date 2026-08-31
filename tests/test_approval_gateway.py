"""统一 Approval 协议层单测（纯函数，零外部依赖）

覆盖：WaitingType 枚举 / WaitingPayload dataclass /
build_waiting_payload 4 个 source 适配 / waiting_payload_to_interrupt_value /
resolve_waiting 从 LangGraph state 抽 payload。

测试对象：app/services/approval_gateway.py（新增）
"""

import pytest

from app.services.approval_gateway import (
    WaitingType,
    WaitingPayload,
    build_waiting_payload,
    waiting_payload_to_interrupt_value,
    resolve_waiting,
)


# ============================================================
# build_waiting_payload：4 个 source 的适配正确性
# ============================================================

def test_build_waiting_payload_policy():
    """source="policy" → WaitingType.POLICY_CONFIRM，error_code=REQUIRE_CONFIRMATION"""
    payload = build_waiting_payload(
        "policy", {"action": "update", "message": "update 需要确认"}, trace_id="t1",
    )
    assert payload.waiting_type == WaitingType.POLICY_CONFIRM
    assert payload.error_code == "REQUIRE_CONFIRMATION"
    assert payload.actions == ("confirm", "cancel")
    assert payload.context["action"] == "update"
    assert payload.approval_id  # 自动生成非空
    assert payload.trace_id == "t1"


def test_build_waiting_payload_approval():
    """source="approval" → WaitingType.ERP_APPROVAL，actions=(approve, reject)，含 doc_type/approval_level"""
    raw = {
        "approval_id": "A1",
        "doc_type": "purchase_order",
        "doc_no": "PO2026-001",
        "amount": 12000,
        "approval_level": 2,
        "message": "审批已提交，等待审批通过",
    }
    payload = build_waiting_payload("approval", raw)
    assert payload.waiting_type == WaitingType.ERP_APPROVAL
    assert payload.actions == ("approve", "reject")
    assert payload.error_code == "APPROVAL_PENDING"
    assert payload.context["approval_level"] == 2
    assert payload.context["doc_type"] == "purchase_order"
    assert payload.context["doc_no"] == "PO2026-001"
    assert payload.context["amount"] == 12000
    assert payload.approval_id == "A1"


def test_build_waiting_payload_ota_plan():
    """source="ota_plan" → WaitingType.OTA_CONFIRM，context 含 plan/options/leg_summaries/capability"""
    raw = {
        "request_id": "r-1",
        "plan": {"leg_id": "L1", "summary": "去程"},
        "options": [{"option_id": "O1"}],
        "leg_summaries": ["L1"],
        "capability": "book_trip",
        "message": "已生成行程方案，请选择后确认",
    }
    payload = build_waiting_payload("ota_plan", raw)
    assert payload.waiting_type == WaitingType.OTA_CONFIRM
    assert payload.actions == ("confirm", "cancel")
    assert payload.error_code == "OTA_CONFIRM_REQUIRED"
    assert payload.approval_id == "r-1"
    assert payload.context["plan"] == {"leg_id": "L1", "summary": "去程"}
    assert payload.context["options"] == [{"option_id": "O1"}]
    assert payload.context["capability"] == "book_trip"


def test_build_waiting_payload_business_trip():
    """source="business_trip_preview" → WaitingType.BUSINESS_TRIP_CONFIRM，context.preview 透传"""
    raw = {
        "request_id": "r-2",
        "preview": {"destination": "北京", "depart_date": "2026-09-01"},
        "message": "请确认是否提交内部差旅申请",
    }
    payload = build_waiting_payload("business_trip_preview", raw)
    assert payload.waiting_type == WaitingType.BUSINESS_TRIP_CONFIRM
    assert payload.actions == ("confirm", "cancel")
    assert payload.error_code == "BUSINESS_TRIP_CONFIRM_REQUIRED"
    assert payload.approval_id == "r-2"
    assert payload.context["preview"]["destination"] == "北京"
    assert payload.context["capability"] == "create_business_trip_request"


def test_build_waiting_payload_unknown_source_raises():
    """未知 source → raise ValueError"""
    with pytest.raises(ValueError):
        build_waiting_payload("bogus", {})


# ============================================================
# waiting_payload_to_interrupt_value：与前端契约的序列化
# ============================================================

def test_waiting_payload_to_interrupt_value_serialization():
    """WaitingPayload → dict：status="waiting_confirm" 保持兼容，data.waiting_type 透传"""
    payload = WaitingPayload(
        waiting_type=WaitingType.OTA_CONFIRM,
        prompt_message="已生成行程方案，请选择后确认",
        approval_id="r-1",
        context={"plan": {"k": "v"}, "options": [{"id": "O1"}], "capability": "book_trip"},
        actions=("confirm", "cancel"),
        error_code="OTA_CONFIRM_REQUIRED",
        trace_id="t1",
    )
    value = waiting_payload_to_interrupt_value(payload)
    assert value["status"] == "waiting_confirm"
    assert value["waiting_type"] == "ota_confirm"
    assert value["message"] == "已生成行程方案，请选择后确认"
    assert value["capability"] == "book_trip"
    assert value["error_code"] == "OTA_CONFIRM_REQUIRED"
    assert value["trace_id"] == "t1"
    assert value["data"]["request_id"] == "r-1"
    assert value["data"]["actions"] == ["confirm", "cancel"]
    assert value["data"]["waiting_type"] == "ota_confirm"
    # context 内的字段平铺进 data
    assert value["data"]["plan"] == {"k": "v"}
    assert value["data"]["options"] == [{"id": "O1"}]


def test_waiting_payload_roundtrip():
    """WaitingPayload → dict → WaitingPayload：字段完整保留"""
    original = WaitingPayload(
        waiting_type=WaitingType.ERP_APPROVAL,
        prompt_message="审批中",
        approval_id="A1",
        context={"doc_type": "purchase_order", "approval_level": 2},
        actions=("approve", "reject"),
        error_code="APPROVAL_PENDING",
        trace_id="t1",
    )
    value = waiting_payload_to_interrupt_value(original)
    restored = WaitingPayload(
        waiting_type=WaitingType(value["waiting_type"]),
        prompt_message=value["message"],
        approval_id=value["data"]["request_id"],
        context={k: v for k, v in value["data"].items()
                 if k not in ("request_id", "actions", "waiting_type")},
        actions=tuple(value["data"]["actions"]),
        error_code=value["error_code"],
        trace_id=value.get("trace_id"),
    )
    assert restored == original


# ============================================================
# resolve_waiting：从 LangGraph final_state 抽 payload
# ============================================================

def test_resolve_waiting_from_interrupt():
    """state.__interrupt__ 存在时优先抽 interrupt value（langgraph 原生挂起契约）"""
    fake_interrupt = type("I", (), {"value": {
        "status": "waiting_confirm",
        "waiting_type": "ota_confirm",
        "message": "已生成行程方案",
        "capability": "book_trip",
        "error_code": "OTA_CONFIRM_REQUIRED",
        "data": {"request_id": "r-1", "actions": ["confirm", "cancel"], "waiting_type": "ota_confirm"},
    }})()
    state = {"__interrupt__": [fake_interrupt]}
    payload = resolve_waiting(state)
    assert payload is not None
    assert payload.waiting_type == WaitingType.OTA_CONFIRM
    assert payload.approval_id == "r-1"


def test_resolve_waiting_from_result():
    """state.__interrupt__ 不存在时，从 state.result.data.waiting_type 反向构造"""
    state = {
        "result": {
            "status": "waiting_confirm",
            "message": "需要确认",
            "data": {"waiting_type": "policy_confirm", "request_id": "x", "actions": ["confirm", "cancel"]},
            "error_code": "REQUIRE_CONFIRMATION",
        }
    }
    payload = resolve_waiting(state)
    assert payload is not None
    assert payload.waiting_type == WaitingType.POLICY_CONFIRM
    assert payload.error_code == "REQUIRE_CONFIRMATION"
    assert payload.approval_id == "x"


def test_resolve_waiting_returns_none_when_no_waiting():
    """无 waiting（status=ok 或无 interrupt）→ 返回 None"""
    assert resolve_waiting({"result": {"status": "ok"}}) is None
    assert resolve_waiting({}) is None
    assert resolve_waiting({"result": {"status": "error"}}) is None