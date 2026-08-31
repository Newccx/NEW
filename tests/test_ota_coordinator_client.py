"""主服务 OTA 转发客户端测试：结果聚合、消息格式化、能力路由与 ota_node。

不依赖真实 ota-coordinator / httpx，全部 monkeypatch + fake 响应。
"""

import pytest

from app.orchestrator.capability_schema import CapabilityResult
from app.services.ota_coordinator_client import (
    OtaCoordinatorClient,
    _extract_items,
    _format_items,
    _format_message,
)


# ─────────────────────────── 结果聚合（_to_result） ───────────────────────────

class TestToResult:
    def test_completed_maps_to_ok(self):
        body = {
            "overall_status": "completed",
            "step_results": [],
            "plan": {"goal": "订机票"},
        }
        result = OtaCoordinatorClient._to_result(body, "book_flight", "trace-1")
        assert result.status == "ok"
        assert result.capability == "book_flight"
        assert result.trace_id == "trace-1"
        assert result.data["plan"] == {"goal": "订机票"}

    def test_partial_maps_to_ok(self):
        body = {"overall_status": "partial", "step_results": []}
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert result.status == "ok"

    def test_rejected_maps_to_not_found(self):
        body = {"overall_status": "rejected", "step_results": []}
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert result.status == "not_found"

    def test_failed_maps_to_error(self):
        body = {"overall_status": "failed", "step_results": []}
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert result.status == "error"

    def test_unknown_status_maps_to_error(self):
        body = {"overall_status": "weird", "step_results": []}
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert result.status == "error"

    def test_step_results_preserved_in_data(self):
        steps = [{"step_id": "s1", "status": "completed", "data": {"ok": True}}]
        result = OtaCoordinatorClient._to_result(
            {"overall_status": "completed", "step_results": steps}, "book_flight", None,
        )
        assert result.data["step_results"] == steps

    def test_to_result_prefers_body_message(self):
        """ota-coordinator 返回明确 message 时，优先使用它而非 step_results 聚合文本。"""
        body = {
            "overall_status": "rejected",
            "step_results": [],
            "message": "请补充：出发城市、目的地城市",
        }
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert result.status == "not_found"
        assert result.message == "请补充：出发城市、目的地城市"

    def test_to_result_passes_missing_fields_through(self):
        """ota-coordinator 返回的 missing_fields 必须透传到 data，前端可列表渲染。"""
        body = {
            "overall_status": "rejected",
            "step_results": [],
            "message": "请补充：出发城市",
            "missing_fields": [{"field": "from_city", "label": "出发城市", "current_value": "TODO"}],
        }
        result = OtaCoordinatorClient._to_result(body, "book_trip", None)
        assert result.data["missing_fields"] == [
            {"field": "from_city", "label": "出发城市", "current_value": "TODO"}
        ]

    def test_to_result_passes_extracted_params_through(self):
        """ota-coordinator 返回的 extracted_params 必须透传，前端可预填表单。"""
        body = {
            "overall_status": "rejected",
            "step_results": [],
            "message": "请补充：出发城市",
            "extracted_params": {"from_city": "TODO", "to_city": "SHA", "depart_date": "2026-08-29"},
        }
        result = OtaCoordinatorClient._to_result(body, "book_trip", None)
        assert result.data["extracted_params"] == {
            "from_city": "TODO", "to_city": "SHA", "depart_date": "2026-08-29"
        }

    def test_to_result_message_empty_string_still_prefers_body(self):
        """ota-coordinator 返回空字符串 message 时也原样透传（不触发『暂未识别』兜底）。"""
        body = {
            "overall_status": "rejected",
            "step_results": [],
            "message": "",
        }
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        # 空字符串原样透传，避免错误兜底覆盖真实数据
        assert result.message == ""

    def test_to_result_missing_message_falls_back_to_format(self):
        """ota-coordinator 完全没有 message 字段时走 _format_message 兜底（向后兼容）。"""
        body = {
            "overall_status": "rejected",
            "step_results": [],
        }
        result = OtaCoordinatorClient._to_result(body, "book_flight", None)
        assert "暂未识别" in result.message


# ─────────────────────────── items 提取（_extract_items） ───────────────────────────

class TestExtractItems:
    def test_nested_data_items(self):
        """worker 返回 {"ok": true, "data": {...}}，items 在内层 data.data.items"""
        step = {"data": {"ok": True, "data": {"items": [{"flight_no": "HO1"}]}}}
        assert _extract_items(step) == [{"flight_no": "HO1"}]

    def test_flat_data_items(self):
        step = {"data": {"items": [{"hotel_name": "X"}]}}
        assert _extract_items(step) == [{"hotel_name": "X"}]

    def test_no_data_returns_empty(self):
        assert _extract_items({}) == []


# ─────────────────────────── 消息格式化（_format_message / _format_items） ───────────────────────────

class TestFormatMessage:
    def test_format_flight_items(self):
        step_results = [{
            "step_id": "s1", "status": "completed",
            "data": {"ok": True, "data": {"items": [{
                "flight_no": "HO5984", "airline_name": "吉祥航空",
                "departure_airport": "PEK", "arrival_airport": "SHA",
                "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T10:37:00",
                "min_price": 2327.0,
            }]}},
        }]
        msg = _format_message(step_results, "completed")
        assert "HO5984" in msg
        assert "吉祥航空" in msg
        assert "PEK→SHA" in msg
        assert "08:00-10:37" in msg
        assert "¥2327" in msg

    def test_format_train_items(self):
        step_results = [{
            "step_id": "s1", "status": "completed",
            "data": {"data": {"items": [{
                "train_no": "G101", "departure_station": "北京南", "arrival_station": "上海虹桥",
                "departure_time": "2026-09-01T07:00:00", "arrival_time": "2026-09-01T11:28:00",
                "min_price": 553.0,
            }]}},
        }]
        msg = _format_message(step_results, "completed")
        assert "G101" in msg
        assert "北京南→上海虹桥" in msg
        assert "¥553" in msg

    def test_format_hotel_items(self):
        step_results = [{
            "step_id": "s1", "status": "completed",
            "data": {"data": {"items": [{
                "hotel_name": "锦江之星", "brand_name": "锦江",
                "star_rating": "三", "min_price": 268.0, "rating_score": 4.6,
            }]}},
        }]
        msg = _format_message(step_results, "completed")
        assert "锦江之星" in msg
        assert "¥268" in msg

    def test_input_required_step(self):
        step_results = [{"step_id": "s1", "status": "input_required", "error": "需要补充出发日期"}]
        msg = _format_message(step_results, "partial")
        assert "需要补充出发日期" in msg

    def test_failed_step(self):
        step_results = [{"step_id": "s1", "status": "failed", "error": "TripSim 500"}]
        msg = _format_message(step_results, "failed")
        assert "TripSim 500" in msg

    def test_rejected_no_steps(self):
        msg = _format_message([], "rejected")
        assert "订票" in msg

    def test_completed_empty_items(self):
        step_results = [{"step_id": "s1", "status": "completed", "data": {"data": {"items": []}}}]
        msg = _format_message(step_results, "completed")
        assert "未找到" in msg


# ─────────────────────────── chat 转发与异常（mock httpx） ───────────────────────────

class FakeResponse:
    def __init__(self, status_code: int, json_data, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        if self._json is Exception:
            raise ValueError("not json")
        return self._json


class _FakeAsyncClient:
    """替身 httpx.AsyncClient：记录 post 调用，返回预设响应。"""

    response = FakeResponse(200, {"overall_status": "completed", "step_results": []})
    last_call: dict | None = None

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        type(self).last_call = {"url": url, "json": json, "headers": headers}
        return _FakeAsyncClient.response


class TestChat:
    @pytest.mark.asyncio
    async def test_chat_forwards_payload_and_aggregates(self, monkeypatch):
        import app.services.ota_coordinator_client as mod

        _FakeAsyncClient.response = FakeResponse(200, {
            "plan": {"goal": "订机票"},
            "options": [{"option_id": "o1"}],
            "leg_summaries": [],
            "message": "已生成行程方案",
        })
        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)

        client = OtaCoordinatorClient(base_url="http://test")
        result = await client.chat("北京到上海经济舱", capability_id="book_flight",
                                   session_id="sess-1", trace_id="trace-1")

        assert isinstance(result, CapabilityResult)
        # chat() 是向后兼容薄包装，转调 plan()：第一阶段返回 waiting_confirm
        assert result.status == "waiting_confirm"
        assert result.data["plan"] == {"goal": "订机票"}
        assert result.data["options"] == [{"option_id": "o1"}]
        assert result.data["request_id"]
        # 转发 payload 应包含能力 ID 与 user_id（chat 薄包装用 user_id=0）
        call = _FakeAsyncClient.last_call
        assert call["json"] == {"user_input": "北京到上海经济舱", "user_id": 0,
                                "capability_id": "book_flight", "session_id": "sess-1"}
        assert call["headers"]["X-Trace-Id"] == "trace-1"
        assert call["url"] == "http://test/api/v1/plan"

    @pytest.mark.asyncio
    async def test_chat_http_error_returns_error(self, monkeypatch):
        import app.services.ota_coordinator_client as mod
        import httpx

        class RaisingClient(_FakeAsyncClient):
            async def post(self, url, json=None, headers=None):
                raise httpx.HTTPError("connection refused")

        monkeypatch.setattr(mod.httpx, "AsyncClient", RaisingClient)
        result = await OtaCoordinatorClient(base_url="http://test").chat("订机票", "book_flight")
        assert result.status == "error"
        assert "暂不可用" in result.message

    @pytest.mark.asyncio
    async def test_chat_timeout_returns_error(self, monkeypatch):
        import app.services.ota_coordinator_client as mod
        import httpx

        class TimeoutClient(_FakeAsyncClient):
            async def post(self, url, json=None, headers=None):
                raise httpx.TimeoutException("timeout")

        monkeypatch.setattr(mod.httpx, "AsyncClient", TimeoutClient)
        result = await OtaCoordinatorClient(base_url="http://test").chat("订机票", "book_flight")
        assert result.status == "error"
        assert "超时" in result.message

    @pytest.mark.asyncio
    async def test_chat_non_200_returns_error(self, monkeypatch):
        import app.services.ota_coordinator_client as mod

        _FakeAsyncClient.response = FakeResponse(500, {"detail": "boom"})
        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
        result = await OtaCoordinatorClient(base_url="http://test").chat("订机票", "book_flight")
        assert result.status == "error"

    @pytest.mark.asyncio
    async def test_chat_non_json_returns_error(self, monkeypatch):
        import app.services.ota_coordinator_client as mod

        _FakeAsyncClient.response = FakeResponse(200, Exception)
        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
        result = await OtaCoordinatorClient(base_url="http://test").chat("订机票", "book_flight")
        assert result.status == "error"


# ─────────────────────────── 能力注册与路由 ───────────────────────────

class TestOtaCapabilityRouting:
    def test_ota_capabilities_registered_with_ota_handler(self):
        from app.orchestrator.capability_registry import registry
        for name in ("book_flight", "book_train", "book_hotel", "book_trip"):
            definition = registry.get(name)
            assert definition is not None
            assert definition.handler == "ota"
            # Phase 2 通用 Slot Filling：OTA 4 能力也声明 required_entities + field_labels，
            # 供 need_input_node 挂起补参时渲染「请补充：XX」中文提示。
            assert len(definition.required_entities) >= 2
            assert definition.field_labels
            assert set(definition.required_entities).issubset(set(definition.field_labels.keys()))

    def test_route_ota_handler_to_ota_node(self):
        from app.orchestrator.langgraph_flow import route_after_capability_understanding
        # Phase 2：OTA 能力声明 required_entities，entities 必须填齐才能进入 ota_node。
        # 缺字段时路由到 need_input_node（由 test_generic_slot_filling 覆盖）。
        state = {"capability_request": {
            "capability": "book_flight",
            "entities": {"from_city": "北京", "to_city": "上海", "date": "2026-09-01"},
            "capabilities": [],
        }}
        assert route_after_capability_understanding(state) == "ota_node"

    def test_route_train_handler_to_ota_node(self):
        from app.orchestrator.langgraph_flow import route_after_capability_understanding
        state = {"capability_request": {
            "capability": "book_train",
            "entities": {"from_station": "北京南", "to_station": "上海虹桥", "date": "2026-09-01"},
            "capabilities": [],
        }}
        assert route_after_capability_understanding(state) == "ota_node"


# ─────────────────────────── ota_node ───────────────────────────

class TestOtaNode:
    @pytest.mark.asyncio
    async def test_ota_node_forwards_and_returns_result(self, monkeypatch):
        import app.orchestrator.capability_handlers as handlers
        import app.orchestrator.langgraph_flow as flow

        captured = {}

        async def fake_handle_ota_trip(request, user_id, trace_id, confirm=False,
                                       request_id="", selected_option_ids=None,
                                       selected_options=None, leg=None,
                                       progress_callback=None):
            captured["capability"] = request.capability
            captured["user_input"] = request.entities.get("_user_input")
            captured["user_id"] = user_id
            captured["confirm"] = confirm
            captured["leg"] = leg
            captured["has_progress_callback"] = progress_callback is not None
            return CapabilityResult(
                status="waiting_confirm", capability=request.capability,
                message="请选择航班方案", data={"request_id": "req-1"}, trace_id=trace_id,
            )

        async def fake_emit(state, **kwargs):
            captured["emit"] = kwargs

        monkeypatch.setattr(handlers, "handle_ota_trip", fake_handle_ota_trip)
        monkeypatch.setattr(flow, "_emit_progress", fake_emit)

        async def progress_cb(event):
            captured.setdefault("progress_events", []).append(event)

        state = {
            "capability_request": {"capability": "book_flight", "entities": {}, "capabilities": []},
            "user_input": "北京到上海经济舱",
            "session_id": "sess-1",
            "trace_id": "trace-1",
        }
        # 回调经 ContextVar 传递（state 需可序列化以支持 checkpointer）
        flow.set_callbacks(progress_callback=progress_cb)
        try:
            result = await flow.ota_node(state)
        finally:
            flow.set_callbacks(progress_callback=None, stream_callback=None)

        assert result["agent_name"] == "ota"
        assert result["result"]["status"] == "waiting_confirm"
        # 能力 ID 与用户原文透传给 handle_ota_trip（第一阶段 plan 分支）
        assert captured["capability"] == "book_flight"
        assert captured["user_input"] == "北京到上海经济舱"
        assert captured["user_id"] == 0
        assert captured["confirm"] is False
        # progress_callback 必须透传给 handle_ota_trip，让前端 SSE 收到 need_confirm trace
        assert captured["has_progress_callback"] is True

    @pytest.mark.asyncio
    async def test_ota_node_invalid_request_returns_fallback(self, monkeypatch):
        import app.orchestrator.langgraph_flow as flow

        async def fake_emit(state, **kwargs):
            return None

        monkeypatch.setattr(flow, "_emit_progress", fake_emit)

        # 无 capability_request → 回退到未实现能力
        result = await flow.ota_node({"user_input": "随便说点什么"})
        assert result["agent_name"] == "capability_router"
        assert result["result"]["status"] == "need_input"


# ─────────────────────────── confirm：待确认行程存储迁移（Redis） ───────────────────────────

class _MemoryPendingStore:
    """内存 pending 存储替身，模拟 Redis 往返，记录消费动作。"""

    def __init__(self):
        self.data: dict[str, dict] = {}
        self.consumed: list[str] = []

    async def save(self, request_id, user_id, plan_payload):
        self.data[request_id] = {"user_id": user_id, "plan_payload": plan_payload}

    async def load(self, request_id):
        return self.data.get(request_id)

    async def consume(self, request_id):
        self.consumed.append(request_id)
        self.data.pop(request_id, None)


@pytest.fixture
def pending_store(monkeypatch):
    import app.services.ota_coordinator_client as mod

    store = _MemoryPendingStore()
    monkeypatch.setattr(mod, "save_pending_plan", store.save)
    monkeypatch.setattr(mod, "load_pending_plan", store.load)
    monkeypatch.setattr(mod, "consume_pending_plan", store.consume)
    return store


class TestConfirm:
    @pytest.mark.asyncio
    async def test_confirm_consumes_pending_and_returns_result(self, monkeypatch, pending_store):
        import app.services.ota_coordinator_client as mod

        _FakeAsyncClient.response = FakeResponse(200, {"overall_status": "completed", "step_results": []})
        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)

        client = OtaCoordinatorClient(base_url="http://test")
        await pending_store.save("req-1", 7, {"plan": {"goal": "订机票"}, "options": []})

        result = await client.confirm(request_id="req-1", user_id=7, trace_id="t-1")
        assert result.status == "ok"
        # 校验通过后消费 pending，阻断重复确认
        assert "req-1" in pending_store.consumed
        assert await pending_store.load("req-1") is None

    @pytest.mark.asyncio
    async def test_confirm_unknown_request_denied(self, monkeypatch, pending_store):
        import app.services.ota_coordinator_client as mod

        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
        client = OtaCoordinatorClient(base_url="http://test")

        result = await client.confirm(request_id="req-missing", user_id=7)
        assert result.status == "denied"
        assert result.data["error_code"] == "PENDING_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_confirm_cross_user_denied_without_consume(self, monkeypatch, pending_store):
        import app.services.ota_coordinator_client as mod

        monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
        client = OtaCoordinatorClient(base_url="http://test")
        await pending_store.save("req-1", 7, {"plan": {}})

        result = await client.confirm(request_id="req-1", user_id=999)
        assert result.status == "denied"
        assert result.data["error_code"] == "PENDING_USER_MISMATCH"
        # 跨用户拒绝不消费 pending，正确用户后续仍可确认
        assert "req-1" not in pending_store.consumed
        assert await pending_store.load("req-1") is not None
