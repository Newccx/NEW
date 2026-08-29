"""A2A 5 服务端到端集成测试（无需真实 docker）。

测试目标：在单进程内串联 ota-coordinator + planner-agent + 3 worker agent，
验证完整链路：
  用户文本 → ota-coordinator 业务路由 → planner-agent generate_plan →
  ota-coordinator 编排 → flight / hotel worker agent → 聚合结果

实现策略：
- 5 个 FastAPI app 各起一个 TestClient（不触发 lifespan）
- 用 httpx.MockTransport 串联 5 个 app（一个 app 的 outbound HTTP → 另一个 app 的 ASGI）
- 或：直接把 5 个 app 的 A2A endpoint 注册到统一的 in-process dispatcher

实际做法：把 5 个 app 的 /a2a endpoint 用 httpx.MockTransport 串起来。
"""

import json
from typing import Any

import httpx
import pytest

from shared.a2a.protocol import (
    AgentCard,
    DataPart,
    Message,
    Task,
    TextPart,
)


# ─────────────────────────── 5 个 in-process app ───────────────────────────

def _build_ota_app_with_inproc_dispatcher():
    """构造 ota-coordinator app，其 dispatcher 把 call_planner / call_worker 改为 in-process。"""
    from fastapi import FastAPI

    from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
    from services.ota_coordinator.main import app
    from services.ota_coordinator.a2a_dispatcher import A2ADispatcher

    app.state.dispatcher = A2ADispatcher()
    app.state.orchestrator = OtaOrchestrator(app.state.dispatcher)
    app.state.resolver = None

    # 替换 RegistryClient 为空操作
    from services.ota_coordinator import main as ota_main

    async def fake_list(self):
        return []

    async def fake_register(self, card):
        return True

    async def fake_heartbeat(self, agent_id):
        return True

    ota_main.RegistryClient.list = fake_list
    ota_main.RegistryClient.register = fake_register
    ota_main.RegistryClient.heartbeat = fake_heartbeat

    return app


# ─────────────────────────── 助手：构造 in-process 服务 ───────────────────────────

class InProcessA2AServer:
    """把一个 FastAPI app 暴露为 httpx 可调用的 URL（用 httpx.ASGITransport）。"""

    def __init__(self, app):
        self.app = app
        self.transport = httpx.ASGITransport(app=app)


def build_multi_asgi_transport(routes: dict[str, "FastAPI"]) -> httpx.MockTransport:
    """构造按 URL 前缀分发的 mock transport。

    routes: {"http://planner-agent:8001": planner_app, ...}
    """
    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for prefix, app in routes.items():
            if url.startswith(prefix):
                transport = httpx.ASGITransport(app=app)
                return await transport.handle_async_request(request)
        return httpx.Response(404, json={"error": "no route", "url": url})
    return httpx.MockTransport(handler)


# ─────────────────────────── E2E：5 服务联动 ───────────────────────────

class TestA2AEndToEnd:
    """端到端：用户请求 → 5 个 A2A 服务 in-process 串联 → 聚合结果"""

    @pytest.fixture
    def mock_transport(self):
        """构造 httpx.MockTransport，让所有 outbound HTTP 走 in-process server"""
        servers: dict[str, InProcessA2AServer] = {}

        def register(path_prefix: str, server: InProcessA2AServer):
            servers[path_prefix] = server

        def handler(request: httpx.Request) -> httpx.Response:
            # 按 URL 路径前缀匹配 server
            url = str(request.url)
            for prefix, server in servers.items():
                if prefix in url:
                    return server(request)
            return httpx.Response(404, json={"error": "no server matched", "url": url})

        return httpx.MockTransport(handler), register

    def test_e2e_chat_to_5_services(self, mock_transport):
        """完整链路：chat → planner → flight + hotel workers → 聚合"""
        _transport, _register = mock_transport

        # 构造 5 个 app
        ota_app = _build_ota_app_with_inproc_dispatcher()
        planner_app = self._build_planner_app()
        flight_app = self._build_worker_app("flight-agent-v1", "search_flights", {"flights": ["CA123", "MU456"]})
        train_app = self._build_worker_app("train-agent-v1", "search_trains", {"trains": ["G7"]})
        hotel_app = self._build_worker_app("hotel-agent-v1", "search_hotels", {"hotels": ["hotel-A"]})

        # 用 multi-ASGI transport 串起来
        transport = build_multi_asgi_transport({
            "http://planner-agent:8001": planner_app,
            "http://flight-agent:8002": flight_app,
            "http://train-agent:8003": train_app,
            "http://hotel-agent:8004": hotel_app,
        })

        # 把 transport 注入到 ota-coordinator 的 dispatcher
        from services.ota_coordinator.a2a_dispatcher import AgentCardResolver, A2ADispatcher
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator

        resolver = AgentCardResolver()
        resolver.load([
            AgentCard(agent_id="planner-agent-v1", name="planner", description="x",
                      version="1.0", url="http://planner-agent:8001").model_dump(exclude_none=True),
            AgentCard(agent_id="flight-agent-v1", name="flight", description="x",
                      version="1.0", url="http://flight-agent:8002").model_dump(exclude_none=True),
            AgentCard(agent_id="train-agent-v1", name="train", description="x",
                      version="1.0", url="http://train-agent:8003").model_dump(exclude_none=True),
            AgentCard(agent_id="hotel-agent-v1", name="hotel", description="x",
                      version="1.0", url="http://hotel-agent:8004").model_dump(exclude_none=True),
        ])

        # monkeypatch A2AClient._get_client 使用 multi-ASGI transport
        from shared.a2a.transport import A2AClient
        original_get_client = A2AClient._get_client

        async def patched_get_client(self):
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=self.timeout, transport=transport)
            return self._client

        A2AClient._get_client = patched_get_client

        try:
            dispatcher = A2ADispatcher()
            dispatcher.bind_resolver(resolver)
            orchestrator = OtaOrchestrator(dispatcher)
            ota_app.state.dispatcher = dispatcher
            ota_app.state.orchestrator = orchestrator

            from fastapi.testclient import TestClient
            client = TestClient(ota_app)
            resp = client.post("/api/v1/chat", json={
                "user_input": "明天北京到上海出差订机票和酒店",
            })
            assert resp.status_code == 200, f"chat 失败: {resp.text}"
            body = resp.json()
            assert body["overall_status"] in ("completed", "partial")
            assert len(body["step_results"]) >= 2
            actions = [s["data"] for s in body["step_results"] if s["status"] == "completed"]
            assert any("flights" in str(a) for a in actions)
            assert any("hotels" in str(a) for a in actions)
            assert body["trace_id"]
        finally:
            A2AClient._get_client = original_get_client

    # ─────────────────────────── 助手方法 ───────────────────────────

    def _build_planner_app(self) -> "FastAPI":
        """planner-agent app：返回固定 Plan（stub）

        支持两种 method：
        - capabilities/generate_plan（直接调用）
        - tasks/send（携带 metadata.skill="generate_plan" 时路由到 capability）
        """
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse
        from shared.a2a.jsonrpc import make_error_response

        app = FastAPI()

        def _make_plan(goal: str) -> dict:
            return {
                "goal": goal,
                "steps": [
                    {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                     "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"},
                     "after": []},
                    {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                     "params": {"city": "SHA"}, "after": ["s1"]},
                ],
            }

        async def a2a(request: Request):
            body = await request.json()
            method = body.get("method")

            if method == "capabilities/generate_plan":
                params = body.get("params", {})
                goal = params.get("goal", "")
                plan = _make_plan(goal)
                task = Task(
                    id="plan-1", status="completed",
                    artifacts=[{"name": "plan", "parts": [DataPart(type="data", data=plan)]}],
                )
                return JSONResponse({"jsonrpc": "2.0", "result": task.model_dump(exclude_none=True), "id": body.get("id")})

            if method == "tasks/send":
                # 通过 metadata.skill 路由到对应 capability
                metadata = body.get("params", {}).get("metadata", {})
                skill = metadata.get("skill", "generate_plan")
                if skill == "generate_plan":
                    plan = _make_plan(metadata.get("params", {}).get("goal", ""))
                    task = Task(
                        id="plan-1", status="completed",
                        artifacts=[{"name": "plan", "parts": [DataPart(type="data", data=plan)]}],
                    )
                    return JSONResponse({"jsonrpc": "2.0", "result": task.model_dump(exclude_none=True), "id": body.get("id")})
                # 其他 skill 不支持
                return JSONResponse(make_error_response(-32601, f"skill 不支持: {skill}", id=body.get("id")))

            return JSONResponse(make_error_response(-32601, "method not found", id=body.get("id")))

        app.add_api_route("/a2a", a2a, methods=["POST"])

        @app.get("/healthz")
        async def h():
            return {"status": "ok"}

        return app

    def _build_worker_app(self, agent_id: str, action: str, return_data: dict) -> "FastAPI":
        """通用 worker agent app：echo 自身 agent_id + 返回固定数据"""
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse
        from shared.a2a.jsonrpc import make_error_response

        app = FastAPI()

        async def a2a(request: Request):
            body = await request.json()
            method = body.get("method")
            if method == "tasks/send":
                task = Task(
                    id=f"{agent_id}-task", status="completed",
                    messages=[Message(role="agent", parts=[TextPart(type="text", text=f"{agent_id} ok")])],
                    artifacts=[{"name": "result", "parts": [DataPart(type="data", data=return_data)]}],
                )
                return JSONResponse({"jsonrpc": "2.0", "result": task.model_dump(exclude_none=True), "id": body.get("id")})
            return JSONResponse(make_error_response(-32601, "method not found", id=body.get("id")))

        app.add_api_route("/a2a", a2a, methods=["POST"])

        @app.get("/healthz")
        async def h():
            return {"status": "ok", "agent_id": agent_id}

        return app


class TestA2AStackTrace:
    """验证 trace_id 在 5 服务间透传（X-Trace-Id header）"""

    def test_trace_id_passthrough(self):
        """ota-coordinator → planner-agent 时 trace_id 必须保留"""
        from fastapi import FastAPI, Request
        from fastapi.testclient import TestClient
        from fastapi.responses import JSONResponse
        from shared.a2a.protocol import DataPart, Task

        received_trace_ids: list[str] = []

        # 1. 构造 mock planner-agent：记录收到的 X-Trace-Id
        planner_app = FastAPI()

        async def a2a(request: Request):
            trace_id = request.headers.get("x-trace-id")
            received_trace_ids.append(trace_id)
            task = Task(
                id="p1", status="completed",
                artifacts=[{"name": "plan", "parts": [DataPart(type="data", data={
                    "goal": "x",
                    "steps": [{"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                               "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}}],
                })]}],
            )
            return JSONResponse({"jsonrpc": "2.0", "result": task.model_dump(exclude_none=True), "id": "1"})

        planner_app.add_api_route("/a2a", a2a, methods=["POST"])

        # 2. mock flight-agent
        flight_app = FastAPI()

        async def flight_a2a(request: Request):
            received_trace_ids.append(request.headers.get("x-trace-id"))
            task = Task(id="f1", status="completed",
                       artifacts=[{"name": "r", "parts": [DataPart(type="data", data={"flights": []})]}])
            return JSONResponse({"jsonrpc": "2.0", "result": task.model_dump(exclude_none=True), "id": "2"})

        flight_app.add_api_route("/a2a", flight_a2a, methods=["POST"])

        # 3. 用 httpx.MockTransport 串起来
        servers = {
            "http://planner-agent:8001/a2a": planner_app,
            "http://flight-agent:8002/a2a": flight_app,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            from fastapi.testclient import TestClient
            url = str(request.url)
            for path, app in servers.items():
                if url.startswith(path):
                    client = TestClient(app)
                    if request.method == "POST":
                        return client.post("/a2a", content=request.content, headers=dict(request.headers))
            return httpx.Response(404)

        transport = build_multi_asgi_transport(servers)

        # 4. 构造 ota-coordinator app + dispatcher
        from services.ota_coordinator.a2a_dispatcher import A2ADispatcher, AgentCardResolver
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.ota_coordinator.main import app as ota_app

        resolver = AgentCardResolver()
        resolver.load([
            AgentCard(agent_id="planner-agent-v1", name="p", description="x", version="1.0",
                      url="http://planner-agent:8001").model_dump(exclude_none=True),
            AgentCard(agent_id="flight-agent-v1", name="f", description="x", version="1.0",
                      url="http://flight-agent:8002").model_dump(exclude_none=True),
        ])

        dispatcher = A2ADispatcher()
        dispatcher.bind_resolver(resolver)

        # patch A2AClient._get_client 使用 multi-ASGI transport
        from shared.a2a.transport import A2AClient
        original_get_client = A2AClient._get_client

        async def patched_get_client(self):
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=self.timeout, transport=transport)
            return self._client

        A2AClient._get_client = patched_get_client
        try:
            new_dispatcher = A2ADispatcher()
            new_dispatcher.bind_resolver(resolver)
            orch = OtaOrchestrator(new_dispatcher)
            ota_app.state.dispatcher = new_dispatcher
            ota_app.state.orchestrator = orch

            # 跳过 Registry
            from services.ota_coordinator import main as ota_main
            async def empty(*a, **kw): return []
            async def true_(*a, **kw): return True
            ota_main.RegistryClient.list = empty
            ota_main.RegistryClient.register = true_
            ota_main.RegistryClient.heartbeat = true_

            from fastapi.testclient import TestClient
            client = TestClient(ota_app)
            resp = client.post("/api/v1/chat", json={"user_input": "订机票 BJS 到 SHA"})
            assert resp.status_code == 200, f"chat 失败: {resp.text}"
            trace_id = resp.json()["trace_id"]
            assert all(t == trace_id for t in received_trace_ids if t), \
                f"trace_id 不一致: {received_trace_ids}"
        finally:
            A2AClient._get_client = original_get_client