"""内部差旅申请预览与确认测试。"""

import pytest
import asyncio
from datetime import datetime, timedelta

from app.services.business_trip_service import BusinessTripService


TRIP_INPUT = {
    "destination": "北京",
    "departure_date": "2026-09-01",
    "return_date": "2026-09-03",
    "reason": "客户拜访",
}


@pytest.mark.asyncio
async def test_trip_to_beijing_without_dates_requests_missing_fields():
    """只提供目的地时必须明确要求补充其余必填字段。"""
    result = await BusinessTripService().preview({"destination": "北京"}, user_id=12)

    assert result.status == "need_input"
    assert result.data["missing_fields"] == ["departure_date", "return_date", "reason"]


@pytest.mark.asyncio
async def test_complete_trip_returns_confirmation_before_insert(monkeypatch):
    """完整差旅信息先返回确认预览，不能在预览阶段写库。"""
    service = BusinessTripService()

    async def unexpected_insert(*args, **kwargs):
        raise AssertionError("预览阶段不得插入差旅申请")

    monkeypatch.setattr(service, "_insert", unexpected_insert)
    result = await service.preview(TRIP_INPUT, user_id=12)

    assert result.status == "waiting_confirm"
    assert result.data["request_id"]
    assert result.data["preview"]["destination"] == "北京"


@pytest.mark.asyncio
async def test_confirmation_inserts_only_for_same_user(monkeypatch):
    """确认必须使用预览请求 ID 且由原用户发起，随后才会插入。"""
    service = BusinessTripService()
    preview = await service.preview(TRIP_INPUT, user_id=12)
    inserted = {}

    async def fake_insert(payload, user_id):
        inserted["payload"] = payload
        inserted["user_id"] = user_id
        return 51

    monkeypatch.setattr(service, "_insert", fake_insert)
    denied = await service.create_confirmed(preview.data["request_id"], user_id=13)
    confirmed = await service.create_confirmed(preview.data["request_id"], user_id=12)

    assert denied.status == "denied"
    assert confirmed.status == "ok"
    assert confirmed.data["id"] == 51
    assert inserted["user_id"] == 12


@pytest.mark.asyncio
async def test_concurrent_confirmation_consumes_preview_only_once(monkeypatch):
    """同一预览被并发确认时，只能有一个请求进入插入路径。"""
    service = BusinessTripService()
    preview = await service.preview(TRIP_INPUT, user_id=12)
    started = asyncio.Event()
    release = asyncio.Event()
    inserts = 0

    async def slow_insert(payload, user_id):
        nonlocal inserts
        inserts += 1
        started.set()
        await release.wait()
        return 52

    monkeypatch.setattr(service, "_insert", slow_insert)
    first = asyncio.create_task(service.create_confirmed(preview.data["request_id"], user_id=12))
    await started.wait()
    second = await service.create_confirmed(preview.data["request_id"], user_id=12)
    release.set()
    first_result = await first

    assert first_result.status == "ok"
    assert second.status == "denied"
    assert inserts == 1


@pytest.mark.asyncio
async def test_expired_preview_cannot_be_confirmed(monkeypatch):
    """超过确认时限的预览必须失效，不能再创建差旅申请。"""
    now = datetime(2026, 9, 1, 9, 0, 0)
    service = BusinessTripService(now=lambda: now)
    preview = await service.preview(TRIP_INPUT, user_id=12)
    monkeypatch.setattr(service, "_now", lambda: now + timedelta(minutes=16))

    result = await service.create_confirmed(preview.data["request_id"], user_id=12)

    assert result.status == "denied"
    assert result.message == "确认请求不存在或已失效"


@pytest.mark.asyncio
async def test_raw_confirmation_request_bypasses_llm_and_routes_to_trip_node(monkeypatch):
    """SSE 原始确认请求必须自行构造差旅能力，不能依赖 LLM 分类。"""
    from app.orchestrator import langgraph_flow

    async def unexpected_classification(*args, **kwargs):
        raise AssertionError("确认请求不得调用 LLM 能力分类")

    monkeypatch.setattr(langgraph_flow.planner, "classify_capability", unexpected_classification)
    state = {
        "user_input": "确认提交",
        "messages": [],
        "context": {},
        "confirm": True,
        "confirmation_request_id": "preview-1",
    }
    update = await langgraph_flow.classify_intent(state)
    state.update(update)

    assert state["capability_request"] == {
        "capability": "create_business_trip_request", "entities": {}, "capabilities": [],
    }
    assert langgraph_flow.route_after_capability_understanding(state) == "business_trip_node"
