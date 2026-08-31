"""TripContext Pydantic 模型测试。

不依赖数据库，纯模型序列化 / 反序列化 / 字段验证。
"""

import pytest
from pydantic import ValidationError

from app.orchestrator.trip_context import (
    HotelLeg,
    LEG_STATES,
    OptionRef,
    PresentedOption,
    TripContext,
    TripLeg,
    TripOrder,
    TripTask,
    WORKFLOW_STATES,
    make_trip_id,
)


# ─────────────────────────── 基础字段 ───────────────────────────

class TestBasicFields:
    def test_minimal_context(self):
        ctx = TripContext(trip_id="TRIP001", user_id=42)
        assert ctx.trip_id == "TRIP001"
        assert ctx.user_id == 42
        assert ctx.user_intent == ""
        assert ctx.trip_type == "business_trip"
        assert ctx.workflow_state == "START"
        assert ctx.origin is None
        assert ctx.destination is None

    def test_trip_id_unique(self):
        a = make_trip_id()
        b = make_trip_id()
        assert a != b
        assert len(a) == 32  # uuid4 hex

    def test_default_legs(self):
        ctx = TripContext(trip_id="T1", user_id=1)
        assert ctx.departure.status == "PENDING"
        assert ctx.hotel.status == "PENDING"
        assert ctx.return_.status == "PENDING"
        assert ctx.departure.selected_option is None
        assert ctx.hotel.check_in is None

    def test_workflow_state_must_be_enum(self):
        with pytest.raises(ValidationError):
            TripContext(trip_id="T1", user_id=1, workflow_state="INVALID_STATE")

    def test_leg_status_must_be_enum(self):
        with pytest.raises(ValidationError):
            TripLeg(date="2026-09-01", status="INVALID")


# ─────────────────────────── return 别名（return 是 Python 关键字） ───────────────────────────

class TestReturnAlias:
    def test_dump_uses_alias(self):
        """dump(by_alias=True) 时 'return' 字段名要正确输出（不能是 'return_'）。"""
        ctx = TripContext(
            trip_id="T1", user_id=1,
            return_=TripLeg(date="2026-09-03"),  # type: ignore[arg-type]
        )
        payload = ctx.model_dump(by_alias=True)
        assert "return" in payload
        assert payload["return"]["date"] == "2026-09-03"
        assert "return_" not in payload

    def test_validate_from_alias(self):
        """从外部 dict（带 'return' 键）能正确构造。"""
        payload = {
            "trip_id": "T1", "user_id": 1,
            "return": {"date": "2026-09-03", "status": "PENDING"},
        }
        ctx = TripContext.model_validate(payload)
        assert ctx.return_.date == "2026-09-03"

    def test_validate_from_python_attr_name(self):
        """Python 端用 return_ 字段名构造。"""
        ctx = TripContext(
            trip_id="T1", user_id=1,
            return_=TripLeg(date="2026-09-03"),  # type: ignore[arg-type]
        )
        assert ctx.return_.date == "2026-09-03"

    def test_round_trip_json(self):
        """dump(by_alias=True) → JSON → validate 应当无损。"""
        original = TripContext(
            trip_id="TRIP-X", user_id=7,
            user_intent="去北京出差", origin="SHA", destination="BJS",
            departure=TripLeg(date="2026-09-01", time_preference="上午"),
            hotel=HotelLeg(check_in="2026-09-01", check_out="2026-09-03", area="市中心"),
            return_=TripLeg(date="2026-09-03", time_preference="晚上"),  # type: ignore[arg-type]
            workflow_state="WAIT_USER_CONFIRM",
        )
        import json
        text = json.dumps(original.model_dump(by_alias=True), ensure_ascii=False)
        restored = TripContext.model_validate(json.loads(text))
        assert restored.trip_id == "TRIP-X"
        assert restored.departure.date == "2026-09-01"
        assert restored.hotel.area == "市中心"
        assert restored.return_.date == "2026-09-03"
        assert restored.workflow_state == "WAIT_USER_CONFIRM"


# ─────────────────────────── Leg 操作工具方法 ───────────────────────────

class TestLegHelpers:
    def test_leg_status(self):
        ctx = TripContext(
            trip_id="T1", user_id=1,
            departure=TripLeg(date="2026-09-01", status="SELECTED"),
            return_=TripLeg(date="2026-09-03", status="RESERVED"),  # type: ignore[arg-type]
            hotel=HotelLeg(check_in="2026-09-01", status="CONFIRMED"),
        )
        assert ctx.leg_status("departure") == "SELECTED"
        assert ctx.leg_status("hotel") == "CONFIRMED"
        assert ctx.leg_status("return") == "RESERVED"
        assert ctx.leg_status("unknown") == "PENDING"

    def test_set_leg_status(self):
        ctx = TripContext(trip_id="T1", user_id=1)
        ctx.set_leg_status("departure", "SEARCHED")
        ctx.set_leg_status("hotel", "RESERVED")
        ctx.set_leg_status("return", "FAILED")
        assert ctx.leg_status("departure") == "SEARCHED"
        assert ctx.leg_status("hotel") == "RESERVED"
        assert ctx.leg_status("return") == "FAILED"
        # 不存在的 leg 应静默忽略
        ctx.set_leg_status("unknown", "FAILED")
        assert ctx.leg_status("departure") == "SEARCHED"


# ─────────────────────────── TripTask / TripOrder ───────────────────────────

class TestTasksAndOrders:
    def test_trip_task_required(self):
        task = TripTask(task_id="T1", agent_id="flight-agent-v1", action="search_flights")
        assert task.task_id == "T1"
        assert task.mode == "read"  # default
        assert task.requires_confirmation is False
        assert task.after == []
        assert task.params == {}

    def test_trip_task_write_mode(self):
        task = TripTask(
            task_id="T6", agent_id="booking-service-v1",
            action="booking.reserve", mode="write",
            requires_confirmation=True, leg="departure",
            idempotency_key="TRIP001:T6:booking.reserve",
        )
        assert task.mode == "write"
        assert task.leg == "departure"

    def test_trip_order_full(self):
        order = TripOrder(
            order_id="ORD001", task_id="T6",
            capability="booking.reserve", leg="departure",
            status="RESERVED", provider_order_id="TRIPSIM-XYZ",
            amount=1234.5, created_at="2026-09-01T10:00:00",
        )
        assert order.status == "RESERVED"
        assert order.amount == 1234.5


# ─────────────────────────── OptionRef / PresentedOption ───────────────────────────

class TestOptions:
    def test_option_ref(self):
        opt = OptionRef(option_id="FLIGHT_1001", display_index=1, summary="HO5984 08:00 ¥2327")
        assert opt.option_id == "FLIGHT_1001"
        assert opt.display_index == 1

    def test_presented_option(self):
        po = PresentedOption(display_index=2, option_id="HOTEL_501", leg="hotel", summary="北京汉庭 ¥618")
        assert po.leg == "hotel"


# ─────────────────────────── 枚举完整性 ───────────────────────────

class TestEnums:
    def test_workflow_states_includes_24(self):
        """规格要求 24 个状态（阶段 4 新增 3 个 per-leg WAIT 态）。"""
        assert "START" in WORKFLOW_STATES
        assert "COMPLETED" in WORKFLOW_STATES
        assert "FAILED" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_DEPARTURE" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_HOTEL" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_RETURN" in WORKFLOW_STATES
        assert "PARTIAL_FAILURE" in WORKFLOW_STATES
        assert "CANCELLED" in WORKFLOW_STATES
        assert len(WORKFLOW_STATES) == 24

    def test_leg_states_includes_6(self):
        assert "PENDING" in LEG_STATES
        assert "CONFIRMED" in LEG_STATES
        assert "FAILED" in LEG_STATES
        assert len(LEG_STATES) == 6