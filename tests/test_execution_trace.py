"""execution_trace_event 与前端明细渲染测试。

覆盖：
1. execution_trace_event 默认字段（type/node/action/detail/status）
2. input/output/target/duration_ms/error 字段透传规则
3. ota_coordinator_client.chat 详细 trace（成功 / 失败 / 502 / 非 JSON）
"""

import pytest

from app.orchestrator.execution_trace import execution_trace_event
from app.orchestrator.capability_schema import CapabilityResult
from app.services.ota_coordinator_client import OtaCoordinatorClient


# ─────────────────────────── execution_trace_event ───────────────────────────

class TestExecutionTraceEvent:
    def test_minimal_event(self):
        evt = execution_trace_event(node="n1", action="a1", detail="d1")
        assert evt["type"] == "progress"
        assert evt["node"] == "n1"
        assert evt["action"] == "a1"
        assert evt["detail"] == "d1"
        assert evt["status"] == "completed"
        # 透传字段未传时不输出
        assert "input" not in evt
        assert "output" not in evt
        assert "target" not in evt
        assert "duration_ms" not in evt
        assert "error" not in evt

    def test_full_event(self):
        evt = execution_trace_event(
            node="ota_node", action="调用 worker", detail="调 flight-agent",
            status="failed", input={"city": "SHA"}, output={"items": []},
            target="http://flight-agent:8002/a2a", duration_ms=145,
            error={"type": "HTTPError", "message": "boom", "hint": "看 flight-agent 日志"},
        )
        assert evt["input"] == {"city": "SHA"}
        assert evt["output"] == {"items": []}
        assert evt["target"] == "http://flight-agent:8002/a2a"
        assert evt["duration_ms"] == 145
        assert evt["error"]["type"] == "HTTPError"

    def test_empty_input_omitted(self):
        """input=None / 空 dict 都不应出现在事件中（避免 SSE 体积膨胀）。"""
        evt = execution_trace_event(node="n", action="a", input=None, output={})
        assert "input" not in evt
        assert "output" not in evt  # 空 dict 被当作 falsy 过滤
        # 显式非空 dict 才透传
        evt2 = execution_trace_event(node="n", action="a", input={}, output={"k": "v"})
        assert "input" not in evt2  # 空 dict 仍不输出
        assert evt2["output"] == {"k": "v"}


# ─────────────────────────── ota_coordinator_client 详细 trace ───────────────────────────

class TestChatProgressEvents:
    """验证 chat() 在 success / error 路径下都通过 progress_callback 推送 detail 事件。"""

    @pytest.mark.asyncio
    async def test_success_pushes_input_and_output(self, monkeypatch):
        events: list[dict] = []
        import app.services.ota_coordinator_client as mod

        class _Resp:
            status_code = 200
            text = ""
            def json(self):
                return {
                    "plan": {"goal": "去上海"},
                    "options": [{"option_id": "o1", "leg": "departure"}],
                    "leg_summaries": [],
                    "message": "请选择航班方案",
                }

        class _Client:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None, headers=None):
                return _Resp()

        monkeypatch.setattr(mod.httpx, "AsyncClient", _Client)
        client = OtaCoordinatorClient(base_url="http://test")
        result = await client.chat("去上海", capability_id="book_flight",
                                   progress_callback=events.append)
        # chat() 薄包装转调 plan()：第一阶段返回 waiting_confirm（非 ok）
        assert result.status == "waiting_confirm"
        assert result.data["request_id"]
        assert result.data["plan"] == {"goal": "去上海"}
        # 至少 2 个事件：开始转发 + need_confirm（等待用户确认）
        assert len(events) >= 2
        start = events[0]
        assert start["node"] == "ota_coordinator_client"
        assert start["action"] == "调用 ota-coordinator 生成行程方案"
        assert start["input"]["user_input"] == "去上海"
        assert start["target"] == "http://test"
        # need_confirm 事件：前端据此渲染确认 UI
        need_confirm = [e for e in events if e.get("type") == "need_confirm"]
        assert need_confirm, "应有 need_confirm 事件"
        nc = need_confirm[0]
        assert nc["request_id"] == result.data["request_id"]
        assert nc["capability"] == "book_flight"
        assert nc["options"] == [{"option_id": "o1", "leg": "departure"}]

    @pytest.mark.asyncio
    async def test_http_error_pushes_error_event(self, monkeypatch):
        import app.services.ota_coordinator_client as mod
        events: list[dict] = []

        class _Resp:
            status_code = 502
            text = "Bad Gateway from planner-agent"
            def json(self):
                raise ValueError("not json")

        class _Client:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None, headers=None):
                return _Resp()

        monkeypatch.setattr(mod.httpx, "AsyncClient", _Client)
        client = OtaCoordinatorClient(base_url="http://test")
        result = await client.chat("x", capability_id="book_flight",
                                   progress_callback=events.append)
        assert result.status == "error"
        # 必有失败事件，含 error / duration_ms
        failed = [e for e in events if e.get("status") == "failed"]
        assert failed, "应有 failed trace 事件"
        err_evt = failed[-1]
        assert err_evt["error"]["type"] == "HTTPStatusError"
        assert err_evt["output"]["http_status"] == 502
        assert "ota-coordinator" in err_evt["error"]["hint"]

    @pytest.mark.asyncio
    async def test_timeout_pushes_error_event(self, monkeypatch):
        import app.services.ota_coordinator_client as mod
        import httpx
        events: list[dict] = []

        class _Client:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None, headers=None):
                raise httpx.TimeoutException("boom")

        monkeypatch.setattr(mod.httpx, "AsyncClient", _Client)
        client = OtaCoordinatorClient(base_url="http://test", timeout=0.5)
        result = await client.chat("x", progress_callback=events.append)
        assert result.status == "error"
        failed = [e for e in events if e.get("status") == "failed"]
        assert failed and failed[-1]["error"]["type"] == "TimeoutException"

    @pytest.mark.asyncio
    async def test_no_callback_does_not_break(self, monkeypatch):
        """progress_callback=None 时 chat() 必须仍正常返回（不抛）。"""
        import app.services.ota_coordinator_client as mod

        class _Resp:
            status_code = 200
            text = ""
            def json(self):
                return {"overall_status": "completed", "step_results": []}

        class _Client:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None, headers=None):
                return _Resp()

        monkeypatch.setattr(mod.httpx, "AsyncClient", _Client)
        result = await OtaCoordinatorClient(base_url="http://test").chat(
            "去上海", progress_callback=None,
        )
        assert result.status == "waiting_confirm"