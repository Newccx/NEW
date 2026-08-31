"""ota_node per-leg WAIT 状态机测试（阶段 4）。

覆盖：
- 每次 invoke 处理一个 leg：读 draft.selected_options → 计算 next_leg → 搜 → interrupt 挂起
- resume 后写回 selected_options + 推 Saga user_confirmed(leg)
- 3 leg 全部选完后切换到 confirm 阶段（is_confirm=True）
- 中途断线重连：从 draft 恢复 next_leg 正确

复用 Phase 1-3 的 InterruptSpy + monkeypatch 模式（test_generic_slot_filling.py）。
不依赖真实 Redis/MySQL/Saga。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


# ─────────────────────────── interrupt spy ───────────────────────────

class InterruptSpy:
    """拦截 LangGraph interrupt() 调用，记录入参并返回可控值。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.next_returns: list = []

    def __call__(self, value):
        self.calls.append(value)
        if self.next_returns:
            return self.next_returns.pop(0)
        return "default-choice"


def _capability_result(status, data=None, capability=None, message=""):
    """构造模拟 CapabilityResult。"""
    obj = SimpleNamespace(status=status, data=data or {}, capability=capability,
                          message=message)
    obj.model_dump = lambda: {"status": status, "data": data or {},
                              "capability": capability, "message": message}
    return obj


async def _no_emit(*args, **kwargs):
    """_emit_progress 替身：异步无操作。"""
    return None


# ─────────────────────────── 基础设施 mock ───────────────────────────

class _FakeSessionMemory:
    async def add_message(self, *args, **kwargs): pass
    async def get_messages(self, *args, **kwargs): return []
    async def get_context(self, *args, **kwargs): return {}
    async def update_context(self, *args, **kwargs): pass


class _FakeOtaDraftMemory:
    """ota_draft_memory 替身：内存草稿存储。"""

    def __init__(self):
        self.drafts: dict[str, dict] = {}

    async def save_draft(self, session_id, capability, entities, missing_fields, **kwargs):
        existing = self.drafts.get(session_id, {})
        existing.update({
            "capability": capability, "entities": entities,
            "missing_fields": missing_fields,
        })
        existing.update(kwargs)
        self.drafts[session_id] = existing

    async def load_draft(self, session_id):
        return self.drafts.get(session_id)

    async def clear_draft(self, session_id):
        self.drafts.pop(session_id, None)


@pytest.fixture
def mock_infra(monkeypatch):
    """monkeypatch 基础设施：session_memory / ota_draft_memory / audit。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod
    import app.security.audit as audit_mod

    fake_session = _FakeSessionMemory()
    fake_drafts = _FakeOtaDraftMemory()
    monkeypatch.setattr(flow, "session_memory", fake_session)
    monkeypatch.setattr(flow, "ota_draft_memory", fake_drafts)
    monkeypatch.setattr(flow, "_emit_progress", _no_emit)
    async def _noop_async(*args, **kwargs): return None
    monkeypatch.setattr(audit_mod.audit_logger, "log", _noop_async)
    monkeypatch.setattr(flow, "audit_logger", audit_mod.audit_logger)
    return {"session_memory": fake_session, "drafts": fake_drafts}


# ─────────────────────────── 第一次 invoke：搜 departure ───────────────────────────

@pytest.mark.asyncio
async def test_first_invoke_searches_departure_leg(mock_infra, monkeypatch):
    """首次 invoke（draft 无 selected_options）→ 搜 departure leg，interrupt 挂起。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod
    import app.orchestrator.capability_handlers as handlers_mod

    plan_calls: list[dict] = []

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        plan_calls.append({"capability": request.capability, "leg": kwargs.get("leg")})
        return _capability_result(
            "waiting_confirm",
            data={
                "request_id": "req-1",
                "options": [{"option_id": "departure:flight:FL1", "leg": "departure"}],
                "leg_summaries": [{"leg": "departure", "summary": "去程"}],
            },
            capability=request.capability,
            message="请选择去程",
        )

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "user_input": "订下周北京到上海出差",
        "capability_request": {"capability": "book_trip", "entities": {
            "from_city": "北京", "to_city": "上海",
            "depart_date": "2026-09-01", "return_date": "2026-09-05",
        }},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": False,
    }
    out = await flow.ota_node(state)

    # 调 handle_ota_trip 时 leg=departure
    assert len(plan_calls) == 1
    assert plan_calls[0]["leg"] == "departure"
    # interrupt 挂起
    assert len(spy.calls) == 1
    payload = spy.calls[0]
    assert payload["status"] == "waiting_confirm"
    assert payload["waiting_type"] == "ota_confirm"
    assert payload["data"]["request_id"] == "req-1"
    # 返回含 pending_leg=departure
    assert out.get("pending_leg") == "departure"


# ─────────────────────────── resume 后写回 + 推 Saga ───────────────────────────

@pytest.mark.asyncio
async def test_resume_writes_selected_options_and_pushes_saga(mock_infra, monkeypatch):
    """resume 选 FL1 → 写回 draft.selected_options["departure"]="FL1" + 推 Saga user_confirmed(leg=departure)。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod
    import app.orchestrator.capability_handlers as handlers_mod

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        return _capability_result(
            "waiting_confirm",
            data={
                "request_id": "req-1",
                "options": [{"option_id": "departure:flight:FL1", "leg": "departure"}],
                "leg_summaries": [{"leg": "departure", "summary": "去程"}],
                "extracted_params": {"from_city": "北京"},
                "trip_id": "trip-1",
            },
            capability=request.capability,
            message="请选择去程",
        )

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)

    spy = InterruptSpy()
    spy.next_returns = ["departure:flight:FL1"]  # 用户选 FL1
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    saga_events: list[dict] = []

    async def fake_emit_saga(trip_id, event):
        saga_events.append({"trip_id": trip_id, "event": event})

    monkeypatch.setattr(flow, "_emit_trip_saga_event", fake_emit_saga)

    state = {
        "user_input": "CA1234",
        "capability_request": {"capability": "book_trip", "entities": {
            "from_city": "北京", "to_city": "上海",
            "depart_date": "2026-09-01", "return_date": "2026-09-05",
        }},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": False,
    }
    await flow.ota_node(state)

    # draft 写回
    drafts = mock_infra["drafts"].drafts
    assert drafts["sess-1"]["selected_options"] == {"departure": "departure:flight:FL1"}
    # Saga 推进
    assert len(saga_events) == 1
    assert saga_events[0]["trip_id"] == "trip-1"
    assert saga_events[0]["event"]["type"] == "user_confirmed"
    assert saga_events[0]["event"]["leg"] == "departure"
    assert saga_events[0]["event"]["option_id"] == "departure:flight:FL1"


# ─────────────────────────── 第二次 invoke：搜 hotel ───────────────────────────

@pytest.mark.asyncio
async def test_second_invoke_searches_hotel_after_departure_done(mock_infra, monkeypatch):
    """draft.selected_options={"departure":"FL1"} 时再次 invoke → 搜 hotel leg。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod

    # 预置草稿（第一次 invoke 写回的）
    mock_infra["drafts"].drafts["sess-1"] = {
        "capability": "book_trip",
        "entities": {"from_city": "北京"},
        "missing_fields": [],
        "selected_options": {"departure": "departure:flight:FL1"},
    }

    plan_calls: list[dict] = []

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        plan_calls.append({"leg": kwargs.get("leg")})
        leg = kwargs.get("leg")
        return _capability_result(
            "waiting_confirm",
            data={
                "request_id": f"req-{leg}",
                "options": [{"option_id": f"{leg}:hotel:H1", "leg": leg}],
                "leg_summaries": [{"leg": leg, "summary": "酒店" if leg == "hotel" else leg}],
                "trip_id": "trip-1",
            },
            capability=request.capability,
            message="请选择酒店",
        )

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "user_input": "锦江之星",
        "capability_request": {"capability": "book_trip", "entities": {
            "from_city": "北京", "to_city": "上海",
            "depart_date": "2026-09-01", "return_date": "2026-09-05",
        }},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": False,
    }
    await flow.ota_node(state)

    # 调 handle_ota_trip 时 leg=hotel（跳过已选的 departure）
    assert len(plan_calls) == 1
    assert plan_calls[0]["leg"] == "hotel"


# ─────────────────────────── 全部 leg 已选：进入 confirm 阶段标记 ───────────────────────────

@pytest.mark.asyncio
async def test_all_legs_selected_returns_confirm_ready_marker(mock_infra, monkeypatch):
    """draft.selected_options 含全部 3 leg → 节点返回 all_legs_confirmed=True（不再 interrupt）。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod

    mock_infra["drafts"].drafts["sess-1"] = {
        "capability": "book_trip",
        "entities": {"from_city": "北京"},
        "missing_fields": [],
        "selected_options": {
            "departure": "departure:flight:FL1",
            "hotel": "hotel:hotel:H1",
            "return": "return:train:T1",
        },
    }

    plan_calls: list[dict] = []

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        plan_calls.append({"leg": kwargs.get("leg")})
        return _capability_result("ok", data={}, capability=request.capability, message="ok")

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "user_input": "全部确认",
        "capability_request": {"capability": "book_trip", "entities": {}},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": False,
    }
    out = await flow.ota_node(state)

    # 没有调 handle_ota_trip（无需再搜）
    assert len(plan_calls) == 0
    # 没有 interrupt
    assert len(spy.calls) == 0
    # 标记全部完成
    assert out.get("all_legs_confirmed") is True


# ─────────────────────────── confirm 阶段：传 per-leg selected_options ───────────────────────────

@pytest.mark.asyncio
async def test_confirm_phase_passes_per_leg_selected_options_to_handler(mock_infra, monkeypatch):
    """confirm=True → 调 handle_ota_trip 时 selected_options 来自 draft（含全部 3 leg）。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod

    mock_infra["drafts"].drafts["sess-1"] = {
        "capability": "book_trip",
        "entities": {},
        "missing_fields": [],
        "selected_options": {
            "departure": "departure:flight:FL1",
            "hotel": "hotel:hotel:H1",
            "return": "return:train:T1",
        },
    }

    confirm_calls: list[dict] = []

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        confirm_calls.append({
            "confirm": kwargs.get("confirm"),
            "request_id": kwargs.get("request_id"),
            "selected_options": kwargs.get("selected_options"),
        })
        return _capability_result(
            "ok",
            data={"step_results": [], "orders": [
                {"order_id": "o1", "leg": "departure", "status": "RESERVED"},
                {"order_id": "o2", "leg": "hotel", "status": "RESERVED"},
                {"order_id": "o3", "leg": "return", "status": "RESERVED"},
            ]},
            capability=request.capability,
            message="订票成功",
        )

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "user_input": "全部确认",
        "capability_request": {"capability": "book_trip", "entities": {}},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": True,
        "confirmation_request_id": "req-1",
    }
    await flow.ota_node(state)

    assert len(confirm_calls) == 1
    assert confirm_calls[0]["confirm"] is True
    assert confirm_calls[0]["selected_options"] == {
        "departure": "departure:flight:FL1",
        "hotel": "hotel:hotel:H1",
        "return": "return:train:T1",
    }


# ─────────────────────────── 中途断线重连：从 draft 恢复正确 leg ───────────────────────────

@pytest.mark.asyncio
async def test_resume_restart_picks_correct_next_leg_from_draft(mock_infra, monkeypatch):
    """模拟中途断线：draft 含 departure 已选 → 重启后 invoke 直接搜 hotel。"""
    import app.orchestrator.langgraph_flow as flow
    import app.orchestrator.capability_handlers as handlers_mod

    # 模拟断线场景：draft 有 departure 但没 hotel/return
    mock_infra["drafts"].drafts["sess-1"] = {
        "capability": "book_trip",
        "entities": {},
        "missing_fields": [],
        "selected_options": {"departure": "departure:flight:FL1"},
    }

    plan_calls: list[dict] = []

    async def fake_handle_ota_trip(request, user_id, trace_id, **kwargs):
        plan_calls.append({"leg": kwargs.get("leg")})
        return _capability_result(
            "waiting_confirm",
            data={
                "request_id": "req-2",
                "options": [{"option_id": "hotel:hotel:H1", "leg": "hotel"}],
                "trip_id": "trip-1",
            },
            capability=request.capability,
            message="请选择酒店",
        )

    monkeypatch.setattr(handlers_mod, "handle_ota_trip", fake_handle_ota_trip)
    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "user_input": "锦江之星",
        "capability_request": {"capability": "book_trip", "entities": {}},
        "session_id": "sess-1",
        "trace_id": "trace-1",
        "user_id": 1,
        "confirm": False,
    }
    out = await flow.ota_node(state)

    # 精确恢复到 hotel（跳过 departure）
    assert len(plan_calls) == 1
    assert plan_calls[0]["leg"] == "hotel"
    assert out.get("pending_leg") == "hotel"