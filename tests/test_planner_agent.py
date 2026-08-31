"""planner-agent 测试：plan_ir / plan_validator / plan_generator(stub) / A2A 端点。

不依赖真实 Registry 与 LLM，全部用 monkeypatch + fake。
"""

import json
import pytest


# ─────────────────────────── plan_ir ───────────────────────────

class TestPlanIR:
    def test_plan_from_dict_basic(self):
        from services.planner_agent.plan_ir import plan_from_dict
        data = {
            "goal": "明天去上海出差",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-08-29"}},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {"city": "SHA"}, "after": ["s1"]},
            ],
        }
        plan = plan_from_dict(data)
        assert plan.goal == "明天去上海出差"
        assert len(plan.steps) == 2
        assert plan.steps[1].after == ["s1"]

    def test_plan_from_dict_tolerates_missing_fields(self):
        """缺 id / after / params 时自动补默认"""
        from services.planner_agent.plan_ir import plan_from_dict
        data = {
            "goal": "x",
            "steps": [{"agent_id": "a", "action": "b"}],  # 缺 id/after/params
        }
        plan = plan_from_dict(data)
        assert plan.steps[0].id == "s1"
        assert plan.steps[0].after == []

    def test_plan_from_dict_raises_on_missing_goal(self):
        from services.planner_agent.plan_ir import plan_from_dict
        with pytest.raises(ValueError, match="goal"):
            plan_from_dict({"steps": [{"agent_id": "a", "action": "b"}]})

    def test_plan_from_dict_raises_on_empty_steps(self):
        from services.planner_agent.plan_ir import plan_from_dict
        with pytest.raises(ValueError, match="steps"):
            plan_from_dict({"goal": "x", "steps": []})


# ─────────────────────────── plan_validator ───────────────────────────

class TestPlanValidator:
    @pytest.fixture
    def cards(self):
        """两个 worker agent 的 AgentCard 简化版"""
        return [
            {
                "agent_id": "flight-agent-v1",
                "capabilities": [
                    {"name": "search_flights", "required_params": ["from_city", "to_city", "date"]},
                    {"name": "reprice_flight", "required_params": ["flight_id", "sku"]},
                ],
            },
            {
                "agent_id": "hotel-agent-v1",
                "capabilities": [
                    {"name": "search_hotels", "required_params": ["city"]},
                ],
            },
        ]

    @pytest.fixture
    def validator(self, cards):
        from services.planner_agent.plan_validator import PlanValidator
        return PlanValidator(registry_cards=cards)

    @pytest.mark.asyncio
    async def test_valid_plan_passes(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-08-29"}},
            ],
        })
        await validator.validate(plan)  # 不抛异常

    @pytest.mark.asyncio
    async def test_unknown_agent_raises(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.planner_agent.plan_validator import PlanValidationError
        plan = plan_from_dict({
            "goal": "x",
            "steps": [{"agent_id": "ghost-agent", "action": "foo", "params": {}}],
        })
        with pytest.raises(PlanValidationError, match="未在 Registry 注册"):
            await validator.validate(plan)

    @pytest.mark.asyncio
    async def test_action_not_in_capabilities_raises(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.planner_agent.plan_validator import PlanValidationError
        plan = plan_from_dict({
            "goal": "x",
            "steps": [{"agent_id": "flight-agent-v1", "action": "search_hotels",
                       "params": {"city": "SHA"}}],
        })
        with pytest.raises(PlanValidationError, match="不在 agent 能力白名单"):
            await validator.validate(plan)

    @pytest.mark.asyncio
    async def test_missing_required_param_raises(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.planner_agent.plan_validator import PlanValidationError
        plan = plan_from_dict({
            "goal": "x",
            "steps": [{"agent_id": "flight-agent-v1", "action": "search_flights",
                       "params": {"from_city": "BJS"}}],  # 缺 to_city + date
        })
        with pytest.raises(PlanValidationError, match="必填参数缺失"):
            await validator.validate(plan)

    @pytest.mark.asyncio
    async def test_after_dep_not_exists_raises(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.planner_agent.plan_validator import PlanValidationError
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-08-29"},
                 "after": ["s999"]},
            ],
        })
        with pytest.raises(PlanValidationError, match="after 依赖"):
            await validator.validate(plan)

    @pytest.mark.asyncio
    async def test_cycle_dependency_raises(self, validator):
        from services.planner_agent.plan_ir import plan_from_dict
        from services.planner_agent.plan_validator import PlanValidationError
        plan = plan_from_dict({
            "goal": "x",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-08-29"},
                 "after": ["s2"]},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {"city": "SHA"}, "after": ["s1"]},
            ],
        })
        with pytest.raises(PlanValidationError, match="循环依赖"):
            await validator.validate(plan)


# ─────────────────────────── plan_generator (stub) ───────────────────────────

class TestPlanGeneratorStub:
    @pytest.mark.asyncio
    async def test_generate_with_no_llm_uses_stub_for_flight(self):
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)  # 强制 stub
        plan = await gen.generate(goal="明天去上海出差订机票")
        actions = [s.action for s in plan.steps]
        assert "search_flights" in actions

    @pytest.mark.asyncio
    async def test_generate_with_no_llm_uses_stub_for_hotel(self):
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        plan = await gen.generate(goal="出差订酒店")
        actions = [s.action for s in plan.steps]
        assert "search_hotels" in actions

    @pytest.mark.asyncio
    async def test_generate_combo_orders_correctly(self):
        """出差（机票+酒店+返程）：酒店查询依赖去程航班查询"""
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        plan = await gen.generate(goal="明天去上海出差订机票和酒店")
        assert len(plan.steps) == 9
        # 酒店查询 s2 依赖去程航班查询 s1
        assert plan.steps[1].action == "search_hotels"
        assert plan.steps[1].after == ["s1"]

    @pytest.mark.asyncio
    async def test_generate_book_trip_per_leg_train(self):
        """出差 + depart_transport=train 时：去程 s1 应用 train-agent-v1 + search_trains，
        字段名 from_station/to_station；其他 leg 仍 flight/hotel 默认。"""
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        plan = await gen.generate(
            goal="明天去上海出差订火车票和酒店",
            context={
                "extracted_params": {
                    "from_city": "BJS", "to_city": "SHA",
                    "depart_date": "2026-09-01", "return_date": "2026-09-03",
                    "depart_transport": "train", "return_transport": "train",
                },
            },
        )
        # s1：去程用 train
        assert plan.steps[0].agent_id == "train-agent-v1"
        assert plan.steps[0].action == "search_trains"
        assert plan.steps[0].params.get("from_station") == "BJS"
        assert plan.steps[0].params.get("to_station") == "SHA"
        # s2：酒店仍 hotel-agent
        assert plan.steps[1].agent_id == "hotel-agent-v1"
        # s3：回程也是 train
        assert plan.steps[2].agent_id == "train-agent-v1"
        assert plan.steps[2].action == "search_trains"
        # s4：去程 create 用 train agent
        assert plan.steps[3].action == "create_train_order"
        # s6：回程 create 也用 train agent
        assert plan.steps[5].action == "create_train_order"
        # s7/s9：pay 都用 train agent
        assert plan.steps[6].action == "pay_train_order"
        assert plan.steps[8].action == "pay_train_order"

    @pytest.mark.asyncio
    async def test_generate_book_trip_mixed_transport(self):
        """出差 + depart=flight / return=train：去程 flight，回程 train。"""
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        plan = await gen.generate(
            goal="明天去上海出差，去飞机回火车",
            context={
                "extracted_params": {
                    "from_city": "BJS", "to_city": "SHA",
                    "depart_date": "2026-09-01", "return_date": "2026-09-03",
                    "depart_transport": "flight", "return_transport": "train",
                },
            },
        )
        # s1 去程 flight
        assert plan.steps[0].agent_id == "flight-agent-v1"
        assert plan.steps[0].action == "search_flights"
        assert plan.steps[0].params.get("from_city") == "BJS"
        # s3 回程 train
        assert plan.steps[2].agent_id == "train-agent-v1"
        assert plan.steps[2].action == "search_trains"
        assert plan.steps[2].params.get("from_station") == "SHA"
        assert plan.steps[2].params.get("to_station") == "BJS"
        # s4 去程 create_flight_order
        assert plan.steps[3].action == "create_flight_order"
        # s6 回程 create_train_order
        assert plan.steps[5].action == "create_train_order"
        # s7 pay flight, s9 pay train
        assert plan.steps[6].action == "pay_flight_order"
        assert plan.steps[8].action == "pay_train_order"

    @pytest.mark.asyncio
    async def test_generate_empty_goal_raises(self):
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        with pytest.raises(ValueError, match="goal"):
            await gen.generate(goal="")

    @pytest.mark.asyncio
    async def test_generate_unrecognized_goal_raises(self):
        """目标不含任何关键词时 stub 规则不命中"""
        from services.planner_agent.plan_generator import PlanGenerator
        gen = PlanGenerator(llm_client=None)
        with pytest.raises(ValueError, match="无法从目标识别"):
            await gen.generate(goal="你好")

    @pytest.mark.asyncio
    async def test_generate_with_fake_llm(self):
        """传入 fake llm_client 时使用 LLM 路径"""
        from services.planner_agent.plan_generator import PlanGenerator
        llm_response = json.dumps({
            "goal": "订机票",
            "steps": [{"agent_id": "flight-agent-v1", "action": "search_flights",
                       "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}}],
        }, ensure_ascii=False)

        class FakeLLM:
            async def chat(self, prompt):
                return llm_response

        gen = PlanGenerator(llm_client=FakeLLM())
        plan = await gen.generate(goal="订机票")
        assert plan.steps[0].action == "search_flights"

    @pytest.mark.asyncio
    async def test_generate_with_fake_llm_in_markdown_fence(self):
        """LLM 输出带 ```json``` 围栏时也能解析"""
        from services.planner_agent.plan_generator import PlanGenerator

        class FakeLLM:
            async def chat(self, prompt):
                return "```json\n" + json.dumps({
                    "goal": "订机票",
                    "steps": [{"agent_id": "flight-agent-v1", "action": "search_flights",
                               "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}}],
                }, ensure_ascii=False) + "\n```"

        gen = PlanGenerator(llm_client=FakeLLM())
        plan = await gen.generate(goal="订机票")
        assert len(plan.steps) == 1


# ─────────────────────────── A2A 端点 ───────────────────────────

class TestPlannerA2AEndpoint:
    @pytest.fixture
    def client(self):
        """跳过 lifespan（避免真实 httpx），手动构建 dispatcher 挂到 FastAPI app。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from services.planner_agent.a2a_server import (
            AgentCardCache, build_dispatcher, mount_a2a,
        )
        from services.planner_agent.plan_generator import PlanGenerator
        from services.planner_agent.plan_validator import PlanValidator

        app = FastAPI()

        @app.get("/healthz")
        async def healthz():
            return {"status": "ok"}

        async def fake_load(self):
            self.cards = {
                "flight-agent-v1": {
                    "agent_id": "flight-agent-v1",
                    "capabilities": [
                        {"name": "search_flights", "required_params": ["from_city", "to_city", "date"]},
                        {"name": "create_flight_order"},
                        {"name": "pay_flight_order"},
                    ],
                },
                "hotel-agent-v1": {
                    "agent_id": "hotel-agent-v1",
                    "capabilities": [
                        {"name": "search_hotels", "required_params": ["city"]},
                        {"name": "create_hotel_order"},
                        {"name": "pay_hotel_order"},
                    ],
                },
                "ota-coordinator-v1": {
                    "agent_id": "ota-coordinator-v1",
                    "capabilities": [
                        {"name": "compare_options"},
                        {"name": "wait_user_confirm"},
                    ],
                },
            }
            return len(self.cards)

        AgentCardCache.load = fake_load

        async def fake_register(self, card):
            return True
        async def fake_heartbeat(self):
            return True
        async def fake_unregister(self):
            return True

        from shared.a2a.registry import AgentRegistryClient, HeartbeatDaemon
        AgentRegistryClient.register = fake_register
        AgentRegistryClient.heartbeat = fake_heartbeat
        AgentRegistryClient.unregister = fake_unregister

        async def fake_daemon_start(self):
            return None
        async def fake_daemon_stop(self):
            return None
        HeartbeatDaemon.start = fake_daemon_start
        HeartbeatDaemon.stop = fake_daemon_stop

        # 手动构造 dispatcher
        cache = AgentCardCache(admin_url="http://test", jwt=None)
        cache.cards = {
            "flight-agent-v1": {
                "agent_id": "flight-agent-v1",
                "capabilities": [
                    {"name": "search_flights", "required_params": ["from_city", "to_city", "date"]},
                    {"name": "create_flight_order"},
                    {"name": "pay_flight_order"},
                ],
            },
            "hotel-agent-v1": {
                "agent_id": "hotel-agent-v1",
                "capabilities": [
                    {"name": "search_hotels", "required_params": ["city"]},
                    {"name": "create_hotel_order"},
                    {"name": "pay_hotel_order"},
                ],
            },
            "ota-coordinator-v1": {
                "agent_id": "ota-coordinator-v1",
                "capabilities": [
                    {"name": "compare_options"},
                    {"name": "wait_user_confirm"},
                ],
            },
        }
        gen = PlanGenerator(llm_client=None)
        val = PlanValidator(registry_cards=cache.list_cards())
        dispatcher = build_dispatcher(cache, gen, val)
        mount_a2a(app, dispatcher)

        return TestClient(app)

    def test_healthz(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_capabilities_generate_plan_with_stub(self, client):
        """无 LLM 时降级为 stub Plan"""
        payload = {
            "jsonrpc": "2.0",
            "method": "capabilities/generate_plan",
            "params": {"goal": "明天去上海出差订机票和酒店"},
            "id": 1,
        }
        resp = client.post("/a2a", json=payload)
        body = resp.json()
        assert "result" in body
        plan = body["result"]
        assert plan["goal"] == "明天去上海出差订机票和酒店"
        actions = [s["action"] for s in plan["steps"]]
        assert "search_flights" in actions
        assert "search_hotels" in actions

    def test_capabilities_generate_plan_missing_goal(self, client):
        payload = {
            "jsonrpc": "2.0",
            "method": "capabilities/generate_plan",
            "params": {},
            "id": 2,
        }
        resp = client.post("/a2a", json=payload)
        body = resp.json()
        assert body["error"]["code"] == -32602

    def test_capabilities_validate_plan_valid(self, client):
        payload = {
            "jsonrpc": "2.0",
            "method": "capabilities/validate_plan",
            "params": {
                "plan": {
                    "goal": "x",
                    "steps": [{"agent_id": "flight-agent-v1", "action": "search_flights",
                               "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}}],
                },
            },
            "id": 3,
        }
        resp = client.post("/a2a", json=payload)
        body = resp.json()
        assert body["result"]["valid"] is True

    def test_capabilities_validate_plan_invalid(self, client):
        payload = {
            "jsonrpc": "2.0",
            "method": "capabilities/validate_plan",
            "params": {
                "plan": {
                    "goal": "x",
                    "steps": [{"agent_id": "ghost-agent", "action": "foo", "params": {}}],
                },
            },
            "id": 4,
        }
        resp = client.post("/a2a", json=payload)
        body = resp.json()
        assert body["result"]["valid"] is False
        assert "未在 Registry" in body["result"]["reason"]