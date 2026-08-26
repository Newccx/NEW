"""内部差旅申请预览与确认测试。"""

import pytest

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
