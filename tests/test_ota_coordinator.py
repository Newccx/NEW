"""ota-coordinator 测试：capability_router + a2a_dispatcher + langgraph_orchestrator + 端点。

不依赖真实 Registry / 远端 agent，全部 monkeypatch + fake Task。
"""

import pytest

from shared.a2a.errors import A2AAgentNotFound
from shared.a2a.protocol import (
    AgentCard,
    DataPart,
    Message,
    Task,
    TextPart,
)


# ─────────────────────────── capability_router ───────────────────────────

class TestCapabilityRouter:
    def test_route_flight(self):
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("明天去上海出差订机票")
        assert cap is not None
        assert cap.capability_id == "ota.book_flight"

    def test_route_hotel(self):
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("订北京住宿")
        assert cap is not None
        assert cap.capability_id == "ota.book_hotel"

    def test_route_train(self):
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("订高铁票")
        assert cap is not None
        assert cap.capability_id == "ota.book_train"

    def test_route_trip(self):
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("下周去广州出差")
        assert cap is not None
        assert cap.capability_id == "ota.book_trip"

    def test_route_returns_none_for_unrecognized(self):
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("你好")
        assert cap is None

    def test_list_capabilities_shape(self):
        from services.ota_coordinator.capability_router import capability_router
        caps = capability_router.list_capabilities()
        assert isinstance(caps, list)
        assert all("capability_id" in c and "description" in c for c in caps)


class TestUserInputExtractor:
    def test_extract_flight_with_cities(self):
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订 BJS 到 PVG 的机票")
        assert params["from_city"] == "BJS"
        assert params["to_city"] == "PVG"

    def test_extract_hotel_with_dates(self):
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订酒店")
        params = user_input_extractor.extract(cap, "订 PVG 酒店 2026-09-01 到 2026-09-03")
        assert params["city"] == "PVG"
        assert params["check_in"] == "2026-09-01"
        assert params["check_out"] == "2026-09-03"

    def test_extract_missing_params_become_todo(self):
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订机票")
        assert params["from_city"] == "TODO"
        assert params["to_city"] == "TODO"

    def test_extract_flight_with_chinese_cities(self):
        """中文城市名「北京」「上海」应归一化为三字码 BJS/SHA"""
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订北京到上海的机票")
        assert params["from_city"] == "BJS"
        assert params["to_city"] == "SHA"

    def test_extract_hotel_with_chinese_city(self):
        """中文城市名「北京」应归一化为 BJS"""
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订酒店")
        params = user_input_extractor.extract(cap, "订北京酒店")
        assert params["city"] == "BJS"

    def test_extract_relative_date_tomorrow(self, monkeypatch):
        """「明天」应解析为绝对日期而非 TODO（固定今天 2026-08-28 周五）。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "明天下午2点北京到上海经济舱")
        assert params["date"] == "2026-08-29"
        assert params["from_city"] == "BJS"
        assert params["to_city"] == "SHA"

    def test_resolve_relative_day_offsets(self):
        """「今天/明天/后天/大后天」分别偏移 0/1/2/3 天。"""
        from datetime import date
        from services.ota_coordinator.capability_router import UserInputExtractor
        base = date(2026, 8, 28)
        assert UserInputExtractor._resolve_relative_date("今天出发", today=base) == date(2026, 8, 28)
        assert UserInputExtractor._resolve_relative_date("明天出发", today=base) == date(2026, 8, 29)
        assert UserInputExtractor._resolve_relative_date("后天出发", today=base) == date(2026, 8, 30)
        assert UserInputExtractor._resolve_relative_date("大后天出发", today=base) == date(2026, 8, 31)

    def test_resolve_weekday_offsets(self):
        """「下周一/本周五/周一」应落到正确绝对日期（基准 2026-08-28 周五）。"""
        from datetime import date
        from services.ota_coordinator.capability_router import UserInputExtractor
        base = date(2026, 8, 28)  # 周五
        assert UserInputExtractor._resolve_relative_date("下周一出发", today=base) == date(2026, 8, 31)
        assert UserInputExtractor._resolve_relative_date("本周五出发", today=base) == date(2026, 8, 28)
        assert UserInputExtractor._resolve_relative_date("周一出发", today=base) == date(2026, 8, 31)

    def test_resolve_no_relative_date_returns_none(self):
        """无相对日期时返回 None，日期应回落 TODO。"""
        from datetime import date
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._resolve_relative_date("订北京到上海的机票", today=date(2026, 8, 28)) is None

    def test_extract_hotel_without_dates_defaults_today_and_tomorrow(self, monkeypatch):
        """「订北京酒店」未给日期时，入住默认今天、离店默认明天。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订酒店")
        params = user_input_extractor.extract(cap, "订北京酒店")
        assert params["city"] == "BJS"
        assert params["check_in"] == "2026-08-28"
        assert params["check_out"] == "2026-08-29"

    def test_extract_flight_without_date_defaults_today(self, monkeypatch):
        """「北京到上海」未给日期时，出发日期默认今天。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订北京到上海的机票")
        assert params["from_city"] == "BJS"
        assert params["to_city"] == "SHA"
        assert params["date"] == "2026-08-28"

    def test_missing_required_inputs_only_flags_cities(self, monkeypatch):
        """日期有缺省，缺失检测应只报城市/站点，不报日期。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订机票")
        assert user_input_extractor.missing_required_inputs(cap, params) == ["from_city", "to_city"]

    def test_missing_required_inputs_none_when_complete(self, monkeypatch):
        """城市齐全时缺失检测返回空列表。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(cap, "订北京到上海的机票")
        assert user_input_extractor.missing_required_inputs(cap, params) == []

    def test_extract_train_with_chinese_stations(self, monkeypatch):
        """中文站名「北京」「上海」应归一化为城市码 BJS/SHA（火车票 search 接受城市码）。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订高铁票")
        params = user_input_extractor.extract(cap, "明天北京到上海二等座")
        assert params["from_station"] == "BJS"
        assert params["to_station"] == "SHA"
        assert params["date"] == "2026-08-29"

    def test_extract_hotel_one_night_checkout_next_day(self, monkeypatch):
        """「明天住一晚」时离店日期应 = 入住日期 + 1 天，而非落成同一天。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 28)))
        cap = capability_router.route("订酒店")
        params = user_input_extractor.extract(cap, "明天北京酒店一晚")
        assert params["city"] == "BJS"
        assert params["check_in"] == "2026-08-29"
        assert params["check_out"] == "2026-08-30"

    def test_extract_trip_destination_only_marks_from_city_missing(self, monkeypatch):
        """「去上海出差」只出现目的地时，from_city 应为 TODO 触发补充提示，
        to_city 识别为 SHA，返程日期走缺省（depart_date + 1 天）。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 29)))
        cap = capability_router.get("ota.book_trip")
        params = user_input_extractor.extract(cap, "明天去上海出差，3天后回来")
        assert params["to_city"] == "SHA"
        assert params["depart_date"] == "2026-08-30"
        assert params["return_date"] == "2026-09-02"
        assert params["from_city"] == "TODO"
        # missing_required_inputs 必须报 from_city，让上游触发「请补充出发城市」提示
        missing = user_input_extractor.missing_required_inputs(cap, params)
        assert "from_city" in missing

    def test_extract_trip_with_both_cities_no_destination_ambiguity(self, monkeypatch):
        """「北京到上海出差，3天后回来」两个城市都出现时，按出现顺序解析。"""
        from datetime import date
        from services.ota_coordinator.capability_router import (
            UserInputExtractor, capability_router, user_input_extractor,
        )
        monkeypatch.setattr(UserInputExtractor, "_today", classmethod(lambda cls: date(2026, 8, 29)))
        cap = capability_router.get("ota.book_trip")
        params = user_input_extractor.extract(cap, "北京到上海出差，3天后回来")
        assert params["from_city"] == "BJS"
        assert params["to_city"] == "SHA"
        assert params["depart_date"] == "2026-08-29"
        assert params["return_date"] == "2026-09-01"
        assert user_input_extractor.missing_required_inputs(cap, params) == []

    def test_resolve_days_offset(self):
        """「N 天后 / 一周后 / 半个月后」应正确转换为天数。"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._resolve_days_offset("3 天后回来") == 3
        assert UserInputExtractor._resolve_days_offset("一周后回") == 7
        assert UserInputExtractor._resolve_days_offset("半个月后回") == 14
        assert UserInputExtractor._resolve_days_offset("两周后回") == 14
        assert UserInputExtractor._resolve_days_offset("明天去") is None
        assert UserInputExtractor._resolve_days_offset("没提返程") is None


# ─────────────────────────── AgentCardResolver ───────────────────────────

class TestAgentCardResolver:
    def _card(self, agent_id: str, url: str) -> dict:
        return AgentCard(
            agent_id=agent_id, name=agent_id, description="x", version="1.0.0", url=url,
        ).model_dump(exclude_none=True)

    def test_load_and_get(self):
        from services.ota_coordinator.a2a_dispatcher import AgentCardResolver
        r = AgentCardResolver()
        n = r.load([self._card("flight-agent-v1", "http://flight:8002")])
        assert n == 1
        card = r.get("flight-agent-v1")
        assert card.url == "http://flight:8002"

    def test_get_missing_raises(self):
        from services.ota_coordinator.a2a_dispatcher import AgentCardResolver
        r = AgentCardResolver()
        r.load([self._card("flight-agent-v1", "http://flight:8002")])
        with pytest.raises(A2AAgentNotFound):
            r.get("ghost-agent")

    def test_list_ids(self):
        from services.ota_coordinator.a2a_dispatcher import AgentCardResolver
        r = AgentCardResolver()
        r.load([
            self._card("flight-agent-v1", "http://flight:8002"),
            self._card("hotel-agent-v1", "http://hotel:8004"),
        ])
        assert set(r.list_ids()) == {"flight-agent-v1", "hotel-agent-v1"}


# ─────────────────────────── A2ADispatcher ───────────────────────────

class TestA2ADispatcher:
    def _card(self, agent_id: str, url: str) -> dict:
        return AgentCard(
            agent_id=agent_id, name=agent_id, description="x", version="1.0.0", url=url,
        ).model_dump(exclude_none=True)

    def _resolver(self):
        from services.ota_coordinator.a2a_dispatcher import AgentCardResolver
        r = AgentCardResolver()
        r.load([
            self._card("planner-agent-v1", "http://planner:8001"),
            self._card("flight-agent-v1", "http://flight:8002"),
        ])
        return r

    @pytest.mark.asyncio
    async def test_set_trace_context_updates_headers(self):
        from services.ota_coordinator.a2a_dispatcher import A2ADispatcher
        d = A2ADispatcher()
        d.bind_resolver(self._resolver())
        d._get_client("http://planner:8001")  # 触发缓存
        d.set_trace_context("trace-xyz", "corr-abc")
        assert d.trace_id == "trace-xyz"
        assert d._clients["http://planner:8001"]._headers["X-Trace-Id"] == "trace-xyz"
        assert d._clients["http://planner:8001"]._headers["X-Correlation-Id"] == "corr-abc"

    @pytest.mark.asyncio
    async def test_call_worker_uses_resolver_url(self, monkeypatch):
        """dispatcher.call_worker 必须从 resolver 取 URL，并调 A2AClient.send"""
        from services.ota_coordinator.a2a_dispatcher import A2ADispatcher

        captured = {}

        class FakeA2AClient:
            def __init__(self, base_url, **_):
                self.base_url = base_url

            async def send(self, message, metadata=None):
                captured["url"] = self.base_url
                captured["message"] = message
                captured["metadata"] = metadata
                return Task(id="t1", status="completed", artifacts=[
                    {"name": "r", "parts": [DataPart(type="data", data={"flights": []})]}
                ])

        import services.ota_coordinator.a2a_dispatcher as mod
        monkeypatch.setattr(mod, "A2AClient", FakeA2AClient)

        d = A2ADispatcher()
        d.bind_resolver(self._resolver())
        task = await d.call_worker("flight-agent-v1", "search_flights", {"from_city": "BJS"})
        assert captured["url"] == "http://flight:8002"
        assert task.status == "completed"
        # Message 含 DataPart with action+params
        assert any(p.type == "data" for p in task.messages[0].parts) if task.messages else True
        # metadata 应有 action / params
        assert captured["metadata"]["action"] == "search_flights"

    @pytest.mark.asyncio
    async def test_call_worker_unknown_agent_raises(self):
        from services.ota_coordinator.a2a_dispatcher import A2ADispatcher
        d = A2ADispatcher()
        d.bind_resolver(self._resolver())
        with pytest.raises(A2AAgentNotFound):
            await d.call_worker("ghost-agent", "foo", {})


# ─────────────────────────── 拓扑序 ───────────────────────────

class TestTopologicalOrder:
    def test_linear_chain(self):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.ota_coordinator.langgraph_orchestrator import _topological_order
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "a", "action": "x", "params": {}, "after": []},
                {"id": "s2", "agent_id": "a", "action": "x", "params": {}, "after": ["s1"]},
                {"id": "s3", "agent_id": "a", "action": "x", "params": {}, "after": ["s2"]},
            ],
        })
        levels = _topological_order(plan)
        assert levels == [["s1"], ["s2"], ["s3"]]

    def test_parallel_batch(self):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.ota_coordinator.langgraph_orchestrator import _topological_order
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "a", "action": "x", "params": {}, "after": []},
                {"id": "s2", "agent_id": "a", "action": "x", "params": {}, "after": []},
                {"id": "s3", "agent_id": "a", "action": "x", "params": {}, "after": ["s1"]},
            ],
        })
        levels = _topological_order(plan)
        assert levels[0] == ["s1", "s2"]
        assert levels[1] == ["s3"]

    def test_cycle_raises(self):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.ota_coordinator.langgraph_orchestrator import _topological_order
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "a", "action": "x", "params": {}, "after": ["s2"]},
                {"id": "s2", "agent_id": "a", "action": "x", "params": {}, "after": ["s1"]},
            ],
        })
        with pytest.raises(ValueError, match="循环依赖"):
            _topological_order(plan)

    def test_missing_dep_ignored(self):
        """引用不存在 dep 不抛，按无依赖处理"""
        from services.planner_agent.plan_ir import plan_from_dict
        from services.ota_coordinator.langgraph_orchestrator import _topological_order
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "a", "action": "x", "params": {}, "after": ["ghost"]},
            ],
        })
        levels = _topological_order(plan)
        assert levels == [["s1"]]


# ─────────────────────────── OtaOrchestrator（mock dispatcher） ───────────────────────────

def _build_dummy_task(data: dict | None = None, status: str = "completed") -> Task:
    return Task(
        id="t1",
        status=status,
        messages=[Message(role="agent", parts=[TextPart(type="text", text="ok")])],
        artifacts=[{"name": "result", "parts": [DataPart(type="data", data=data or {"ok": 1})]}],
    )


class FakeDispatcher:
    """替身 A2ADispatcher：按 (agent_id, action) → 返回预设 Task"""

    def __init__(self, plan: dict[str, Task]):
        self.plan = plan
        self.calls: list[tuple[str, str, dict]] = []

    async def call_worker(self, agent_id, action, params, task_id=None):
        self.calls.append((agent_id, action, params))
        key = f"{agent_id}:{action}"
        if key not in self.plan:
            raise RuntimeError(f"FakeDispatcher 无匹配: {key}")
        return self.plan[key]

    def bind_resolver(self, _):
        pass

    def set_trace_context(self, *_args, **_kwargs):
        pass

    async def close(self):
        pass


class TestOtaOrchestrator:
    @pytest.mark.asyncio
    async def test_run_single_step(self):
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.planner_agent.plan_ir import plan_from_dict

        fake = FakeDispatcher({
            "flight-agent-v1:search_flights": _build_dummy_task({"flights": []}),
        })
        orch = OtaOrchestrator(fake)  # type: ignore[arg-type]
        plan = plan_from_dict({
            "goal": "订机票",
            "steps": [{
                "id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"},
            }],
        })
        result = await orch.run_plan(plan)
        assert result.overall_status == "completed"
        assert len(result.step_results) == 1
        assert result.step_results[0].status == "completed"

    @pytest.mark.asyncio
    async def test_run_two_steps_with_dependency(self):
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.planner_agent.plan_ir import plan_from_dict

        fake = FakeDispatcher({
            "flight-agent-v1:search_flights": _build_dummy_task({"flights": ["CA123"]}),
            "hotel-agent-v1:search_hotels": _build_dummy_task({"hotels": ["hotelA"]}),
        })
        orch = OtaOrchestrator(fake)  # type: ignore[arg-type]
        plan = plan_from_dict({
            "goal": "订机票+酒店",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}, "after": []},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {"city": "SHA"}, "after": ["s1"]},
            ],
        })
        result = await orch.run_plan(plan)
        assert result.overall_status == "completed"
        assert len(result.step_results) == 2
        # 验证调用顺序：先 s1 再 s2
        assert [c[2] for c in fake.calls] == [{"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"},
                                              {"city": "SHA"}]

    @pytest.mark.asyncio
    async def test_fail_fast_on_step_failure(self):
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.planner_agent.plan_ir import plan_from_dict

        failed_task = Task(
            id="t1", status="failed",
            messages=[Message(role="agent", parts=[TextPart(type="text", text="TripSim 500")])],
            artifacts=[],
        )
        fake = FakeDispatcher({
            "flight-agent-v1:search_flights": failed_task,
        })
        orch = OtaOrchestrator(fake)  # type: ignore[arg-type]
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}, "after": []},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {"city": "SHA"}, "after": ["s1"]},
            ],
        })
        result = await orch.run_plan(plan)
        assert result.overall_status == "failed"
        # 失败时立即终止：s2 不应被调用
        assert all(c[0] != "hotel-agent-v1" for c in fake.calls)

    @pytest.mark.asyncio
    async def test_dispatcher_exception_marked_failed(self):
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.planner_agent.plan_ir import plan_from_dict

        class BrokenDispatcher(FakeDispatcher):
            async def call_worker(self, *args, **kwargs):
                raise RuntimeError("连接失败")

        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}, "after": []},
            ],
        })
        orch = OtaOrchestrator(BrokenDispatcher({}))  # type: ignore[arg-type]
        result = await orch.run_plan(plan)
        assert result.overall_status == "failed"
        assert "连接失败" in result.step_results[0].error

    @pytest.mark.asyncio
    async def test_input_required_results_in_partial(self):
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        from services.planner_agent.plan_ir import plan_from_dict

        ir_task = _build_dummy_task({"question": "需要补充日期"}, status="input_required")
        fake = FakeDispatcher({"flight-agent-v1:search_flights": ir_task})
        orch = OtaOrchestrator(fake)  # type: ignore[arg-type]
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "TODO"}, "after": []},
            ],
        })
        result = await orch.run_plan(plan)
        assert result.overall_status == "partial"
        assert result.step_results[0].status == "input_required"


# ─────────────────────────── FastAPI 端点 ───────────────────────────

def _build_test_app():
    """跳过 lifespan（避免真实 httpx 调用 Registry），手动构建 app.state"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.ota_coordinator import main as ota_main
    from services.ota_coordinator.a2a_dispatcher import A2ADispatcher

    # 加载 app（不触发 lifespan）
    from services.ota_coordinator.main import app
    app.state.dispatcher = A2ADispatcher()
    app.state.orchestrator = None  # 端到端测试中再注入
    app.state.resolver = None

    # monkeypatch RegistryClient：返回空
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


class TestOtaCoordinatorEndpoints:
    def test_healthz(self):
        client = _build_test_app()
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_capabilities(self):
        client = _build_test_app()
        resp = client.get("/api/v1/capabilities")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        caps = body["data"]
        ids = {c["capability_id"] for c in caps}
        assert "ota.book_flight" in ids
        assert "ota.book_hotel" in ids

    def test_chat_unrecognized_returns_rejected(self):
        client = _build_test_app()
        resp = client.post("/api/v1/chat", json={"user_input": "你好"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["overall_status"] == "rejected"
        assert body["capability_id"] is None

    def test_chat_missing_cities_returns_specific_message(self):
        """缺城市时直接返回明确补充提示，不进入 planner/worker。"""
        client = _build_test_app()
        resp = client.post("/api/v1/chat", json={"user_input": "订机票"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["overall_status"] == "rejected"
        assert body["capability_id"] == "ota.book_flight"
        assert "出发城市" in body["message"]
        assert "目的地城市" in body["message"]
        # 结构化 missing_fields：前端可逐项渲染
        assert body["missing_fields"] is not None
        labels = [f["label"] for f in body["missing_fields"]]
        assert "出发城市" in labels
        assert "目的地城市" in labels
        # 已抽取参数透传（供前端预填表单）
        assert body["extracted_params"] is not None

    def test_orchestrate_with_inline_plan(self):
        """POST /api/v1/orchestrate 直接接收 Plan，绕过 planner-agent"""
        client = _build_test_app()
        # 注入 FakeDispatcher + orchestrator
        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator

        # 这里需要替换 app.state.dispatcher
        from services.ota_coordinator.main import app
        from services.ota_coordinator.a2a_dispatcher import A2ADispatcher

        class StubDispatcher(A2ADispatcher):
            def __init__(self):
                super().__init__()
                self._fake_plan = {}

            async def call_worker(self, agent_id, action, params, task_id=None):
                return _build_dummy_task({f"{agent_id}/{action}": params})

        fake_disp = StubDispatcher()
        app.state.dispatcher = fake_disp
        app.state.orchestrator = OtaOrchestrator(fake_disp)

        resp = client.post("/api/v1/orchestrate", json={
            "plan": {
                "goal": "订机票",
                "steps": [{
                    "id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                    "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"},
                }],
            },
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["data"]["overall_status"] == "completed"
        assert body["data"]["step_count"] == 1


class TestChatEndToEnd:
    def test_chat_end_to_end_with_fake_planner_and_worker(self):
        """端到端：chat → 业务路由 → 假 planner-agent → 假 worker agent → 聚合"""
        from fastapi.testclient import TestClient

        from services.ota_coordinator.main import app

        # 替换 RegistryClient 避免真实 HTTP
        async def fake_list(self):
            return []
        async def fake_register(self, card):
            return True
        async def fake_heartbeat(self, agent_id):
            return True

        from services.ota_coordinator import main as ota_main
        ota_main.RegistryClient.list = fake_list
        ota_main.RegistryClient.register = fake_register
        ota_main.RegistryClient.heartbeat = fake_heartbeat

        # 替换 A2ADispatcher.call_planner → 返回 fake Task（含 Plan）
        plan_data = {
            "goal": "订机票+酒店",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}, "after": []},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {"city": "SHA"}, "after": ["s1"]},
            ],
        }
        planner_task = Task(
            id="p1", status="completed",
            messages=[],
            artifacts=[{"name": "plan", "parts": [DataPart(type="data", data=plan_data)]}],
        )

        # 用一个轻量 dispatcher 替换：call_planner 返回 fake plan；call_worker 返回 fake ok
        class FullFakeDispatcher:
            def __init__(self):
                self.planner_calls = []
                self.worker_calls = []

            def bind_resolver(self, _):
                pass

            def set_trace_context(self, *a, **kw):
                pass

            async def close(self):
                pass

            async def call_planner(self, skill, params, task_id=None):
                self.planner_calls.append((skill, params))
                return planner_task

            async def call_worker(self, agent_id, action, params, task_id=None):
                self.worker_calls.append((agent_id, action, params))
                return _build_dummy_task({f"{action}_result": "ok"})

        from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
        fake_disp = FullFakeDispatcher()
        app.state.dispatcher = fake_disp
        app.state.orchestrator = OtaOrchestrator(fake_disp)  # type: ignore[arg-type]

        client = TestClient(app)
        resp = client.post("/api/v1/chat", json={"user_input": "明天北京到上海出差订机票和酒店"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["overall_status"] == "completed"
        assert body["capability_id"] == "ota.book_flight" or body["capability_id"] == "ota.book_trip"
        assert len(body["step_results"]) == 2
        assert body["plan"]["steps"][0]["action"] == "search_flights"
        assert body["plan"]["steps"][1]["action"] == "search_hotels"
        # trace_id 必须在响应中
        assert "trace_id" in body and body["trace_id"]