"""ota-coordinator /plan 端点 per-leg 过滤测试（阶段 4）。

覆盖：
- PlanRequest 接受 leg 字段（departure/hotel/return/None）
- /plan 端点 leg=departure 时只跑该 leg 的 read step，其他 leg 的 read step 被过滤
- /plan 端点 leg=None 时按旧路径跑全部 read step（向后兼容）
- write step 全部保留（mode_filter="read" 内部会跳过，但过滤不应删除）

复用 _build_test_app 模式（test_ota_coordinator.py）。
"""

from __future__ import annotations

import pytest


# ─────────────────────────── 测试设施 ───────────────────────────

def _build_test_app():
    """跳过 lifespan（避免真实 httpx 调用 Registry），手动构建 app.state。

    注意：fixture 先跑会设置 orchestrator / plan_store；这里不再覆盖它们，
    否则测试侧的 FakeOrchestrator / FakePlanStore 会被清空。
    """
    from fastapi.testclient import TestClient

    from services.ota_coordinator import main as ota_main
    from services.ota_coordinator.a2a_dispatcher import A2ADispatcher

    from services.ota_coordinator.main import app
    # 第一次构建 app.state 时填充默认值；fixture 会覆盖 orchestrator / plan_store。
    if not getattr(app.state, "dispatcher", None):
        app.state.dispatcher = A2ADispatcher()
    if not getattr(app.state, "resolver", None):
        app.state.resolver = None
    if not getattr(app.state, "registry", None):
        app.state.registry = None

    async def fake_list(self):
        return []
    ota_main.RegistryClient.list = fake_list
    async def fake_register(self, card):
        return True
    ota_main.RegistryClient.register = fake_register
    async def fake_heartbeat(self, agent_id):
        return True
    ota_main.RegistryClient.heartbeat = fake_heartbeat

    return TestClient(app)


def _stub_plan():
    """构造测试用 Plan：3 个 leg 的 read step + 3 个 leg 的 write step。"""
    from services.planner_agent.plan_ir import Plan, PlanStep
    return Plan(
        goal="订北京出差",
        steps=[
            PlanStep(id="r1", agent_id="flight-agent-v1", action="search_flights",
                     mode="read", leg="departure"),
            PlanStep(id="r2", agent_id="hotel-agent-v1", action="search_hotels",
                     mode="read", leg="hotel"),
            PlanStep(id="r3", agent_id="train-agent-v1", action="search_trains",
                     mode="read", leg="return"),
            PlanStep(id="w1", agent_id="booking-agent-v1", action="create_flight_order",
                     mode="write", leg="departure"),
            PlanStep(id="w2", agent_id="booking-agent-v1", action="create_hotel_order",
                     mode="write", leg="hotel"),
            PlanStep(id="w3", agent_id="booking-agent-v1", action="create_train_order",
                     mode="write", leg="return"),
        ],
    )


@pytest.fixture
def mocked_endpoint(monkeypatch):
    """给 /plan 端点 6 处依赖打桩，让端点走完到 orchestrator.run_plan：

    1. capability_router.get 返回真实 ota.book_trip
    2. user_input_extractor.extract 返回有效 params（4 个必填字段都填）
    3. user_input_extractor.missing_required_inputs 返回 []
    4. dispatcher.call_planner 返回伪 Task（含 plan artifact）
    5. _extract_plan_from_task 解析 Task 返回 plan dict
    6. new_trace_id 返回固定 ID
    7. plan_store.save 是 no-op
    8. orchestrator 是 FakeOrchestrator（捕获 plan）
    """
    from services.ota_coordinator import main as ota_main

    fake_plan = _stub_plan()
    plan_dict = fake_plan.model_dump(exclude_none=True)

    # 1) capability_router.get（保留真实路由表 + 直接返回 ota.book_trip）
    class FakeCap:
        capability_id = "ota.book_trip"
        planner_skill = "book_trip"
        matches = staticmethod(lambda text: True)
    monkeypatch.setattr(ota_main.capability_router, "get", lambda cid: FakeCap)

    # 2,3) user_input_extractor：直接返回有效参数 + 缺字段空
    monkeypatch.setattr(
        ota_main.user_input_extractor, "extract",
        lambda cap, text: {
            "from_city": "BJS", "to_city": "SHA",
            "depart_date": "2026-09-01", "return_date": "2026-09-05",
        },
    )
    monkeypatch.setattr(
        ota_main.user_input_extractor, "missing_required_inputs",
        lambda cap, params: [],
    )

    # 4,5) dispatcher.call_planner + _extract_plan_from_task
    #    端点用 request.app.state.dispatcher.call_planner，
    #    而 _build_test_app() 已注入 A2ADispatcher() 到 app.state.dispatcher。
    #    直接 monkeypatch A2ADispatcher 类方法，覆盖所有实例。
    monkeypatch.setattr(
        ota_main.A2ADispatcher, "call_planner",
        _async_return(_fake_task_with_plan(plan_dict)),
    )
    monkeypatch.setattr(ota_main, "_extract_plan_from_task", lambda task: plan_dict)

    # 6) trace id 固定
    monkeypatch.setattr(ota_main, "new_trace_id", lambda: "trace-fixed")

    # 7) plan_store save
    class FakePlanStore:
        async def save(self, request_id, payload):
            pass
    ota_main.app.state.plan_store = FakePlanStore()

    # 8) FakeOrchestrator：捕获 plan
    captured: dict = {"plans": [], "mode_filters": []}

    class FakeOrchestrator:
        async def run_plan(self, plan, mode_filter="all"):
            captured["plans"].append(plan)
            captured["mode_filters"].append(mode_filter)
            class _Result:
                overall_status = "completed"
                step_results = []
            return _Result()
    ota_main.app.state.orchestrator = FakeOrchestrator()

    return {"captured": captured, "fake_plan": fake_plan, "plan_dict": plan_dict}


def _async_return(value):
    async def _coro(*args, **kwargs):
        return value
    return _coro


def _fake_task_with_plan(plan_dict):
    """构造伪 A2A Task（含 plan artifact），给 dispatcher.call_planner 返回。"""
    class _Part:
        data = plan_dict
    class _Artifact:
        parts = [_Part()]
    class _Task:
        artifacts = [_Artifact()]
    return _Task()


# ─────────────────────────── PlanRequest.leg 字段 ───────────────────────────

class TestPlanRequestLeg:
    """PlanRequest 接受 leg 字段（None 时按旧路径）。"""

    def test_leg_field_accepts_departure(self):
        from services.ota_coordinator.main import PlanRequest
        req = PlanRequest(user_input="test", leg="departure")
        assert req.leg == "departure"

    def test_leg_field_accepts_hotel(self):
        from services.ota_coordinator.main import PlanRequest
        req = PlanRequest(user_input="test", leg="hotel")
        assert req.leg == "hotel"

    def test_leg_field_accepts_return(self):
        from services.ota_coordinator.main import PlanRequest
        req = PlanRequest(user_input="test", leg="return")
        assert req.leg == "return"

    def test_leg_field_default_none_backward_compatible(self):
        from services.ota_coordinator.main import PlanRequest
        req = PlanRequest(user_input="test")
        assert req.leg is None


# ─────────────────────────── /plan 端点 per-leg 过滤 ───────────────────────────

class TestPlanEndpointLegFilter:
    """端点级别——/plan 加 leg 参数后只跑该 leg 的 read step。"""

    def test_plan_with_leg_departure_filters_read_steps(self, mocked_endpoint):
        """leg=departure → run_plan 收到的 plan.steps 只含 departure read + 全部 write。"""
        client = _build_test_app()

        resp = client.post("/api/v1/plan", json={
            "user_input": "订北京出差",
            "capability_id": "ota.book_trip",
            "leg": "departure",
        })

        assert resp.status_code == 200, resp.text
        captured = mocked_endpoint["captured"]
        # run_plan 被调一次
        assert len(captured["plans"]) == 1
        assert captured["mode_filters"][0] == "read"
        plan_in = captured["plans"][0]
        # 过滤后的 step 数：1 个 departure read + 3 个 write = 4
        assert len(plan_in.steps) == 4
        # read step 只能是 departure
        read_steps = [s for s in plan_in.steps if s.mode == "read"]
        assert len(read_steps) == 1
        assert read_steps[0].leg == "departure"
        assert read_steps[0].id == "r1"
        # write step 全部保留（mode_filter="read" 会跳过，但过滤不应删）
        write_steps = [s for s in plan_in.steps if s.mode == "write"]
        assert len(write_steps) == 3
        write_legs = sorted(s.leg for s in write_steps)
        assert write_legs == ["departure", "hotel", "return"]

    def test_plan_with_leg_hotel_filters_read_steps(self, mocked_endpoint):
        """leg=hotel → 只跑 hotel 的 read step。"""
        client = _build_test_app()

        resp = client.post("/api/v1/plan", json={
            "user_input": "订北京出差",
            "capability_id": "ota.book_trip",
            "leg": "hotel",
        })

        assert resp.status_code == 200, resp.text
        plan_in = mocked_endpoint["captured"]["plans"][0]
        read_steps = [s for s in plan_in.steps if s.mode == "read"]
        assert len(read_steps) == 1
        assert read_steps[0].leg == "hotel"

    def test_plan_without_leg_runs_all_read_steps(self, mocked_endpoint):
        """leg=None → 跑全部 3 个 leg 的 read step（向后兼容）。"""
        client = _build_test_app()

        resp = client.post("/api/v1/plan", json={
            "user_input": "订北京出差",
            "capability_id": "ota.book_trip",
        })

        assert resp.status_code == 200, resp.text
        plan_in = mocked_endpoint["captured"]["plans"][0]
        # 3 个 leg 的 read step 都在（write step 也保留）
        read_steps = [s for s in plan_in.steps if s.mode == "read"]
        assert len(read_steps) == 3
        read_legs = sorted(s.leg for s in read_steps)
        assert read_legs == ["departure", "hotel", "return"]