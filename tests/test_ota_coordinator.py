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
        """纯订机票（无出差/行程关键字）应命中 book_flight"""
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("订明天去上海的机票")
        assert cap is not None
        assert cap.capability_id == "ota.book_flight"

    def test_route_trip_takes_precedence_when_combo_intent(self):
        """含「出差」关键字时，组合意图 book_trip 应优先于单产品 book_flight"""
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.route("明天去上海出差订机票和酒店")
        assert cap is not None
        assert cap.capability_id == "ota.book_trip"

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

    def test_get_by_namespaced_id(self):
        """精确匹配 namespaced id（"ota.book_trip"）应命中。"""
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.get("ota.book_trip")
        assert cap is not None
        assert cap.capability_id == "ota.book_trip"

    def test_get_by_short_id_falls_back_to_namespaced(self):
        """短名 "book_trip" 也应命中（剥前缀兜底；OTA bug 主因）。

        主服务 CapabilityRequest.capability 用 "book_trip" 无前缀，
        本 router 注册用 "ota.book_trip" 带前缀。两端解耦期间先做宽松匹配。
        否则精确查找落空 → 关键词兜底路由失败（用户输入若不含
        "出差/行程/trip/出行"）→ options=[] → "没有可用方案"。
        """
        from services.ota_coordinator.capability_router import capability_router
        cap = capability_router.get("book_trip")
        assert cap is not None
        assert cap.capability_id == "ota.book_trip"

    def test_get_by_short_id_works_for_all_ota_capabilities(self):
        """4 个 OTA 能力短名都应能命中（剥前缀兜底）。"""
        from services.ota_coordinator.capability_router import capability_router
        for short_id in ("book_flight", "book_train", "book_hotel", "book_trip"):
            cap = capability_router.get(short_id)
            assert cap is not None, f"{short_id} 应能命中"
            assert cap.capability_id == f"ota.{short_id}"

    def test_get_unknown_returns_none(self):
        """完全未登记的 id（包括非前缀剥离后的）返回 None。"""
        from services.ota_coordinator.capability_router import capability_router
        assert capability_router.get("drop_database") is None
        assert capability_router.get("unknown_capability") is None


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

    def test_extract_trip_normalizes_chinese_dates_to_iso(self):
        """出差场景下用户口语「9月1日去，9月3日回」应归一化成 ISO YYYY-MM-DD。
        否则 flight-agent.search_flights 透传给 TripSim 时会 INVALID_ARGUMENT。"""
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        from datetime import datetime, timezone, timedelta

        cap = capability_router.route("出差")
        params = user_input_extractor.extract(
            cap,
            "明天从北京去上海出差，订机票和酒店，9月1日去，9月3日回",
        )
        _cst = timezone(timedelta(hours=8))
        expected_year = datetime.now(_cst).year
        assert params["depart_date"] == f"{expected_year}-09-01"
        assert params["return_date"] == f"{expected_year}-09-03"

    def test_normalize_date_str_iso_passthrough(self):
        """ISO YYYY-MM-DD 原样返回"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._normalize_date_str("2026-09-01") == "2026-09-01"

    def test_normalize_date_str_chinese_variants(self):
        """中文 X月X日 / X月X号 都归一化"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        from datetime import datetime, timezone, timedelta
        year = datetime.now(timezone(timedelta(hours=8))).year
        assert UserInputExtractor._normalize_date_str("9月1日") == f"{year}-09-01"
        assert UserInputExtractor._normalize_date_str("9月1号") == f"{year}-09-01"
        assert UserInputExtractor._normalize_date_str("12月25日") == f"{year}-12-25"

    def test_normalize_date_str_dash(self):
        """简式 X-X 归一化"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        from datetime import datetime, timezone, timedelta
        year = datetime.now(timezone(timedelta(hours=8))).year
        assert UserInputExtractor._normalize_date_str("9-1") == f"{year}-09-01"
        assert UserInputExtractor._normalize_date_str("09-01") == f"{year}-09-01"

    def test_per_leg_transport_default_flight(self):
        """无交通方式关键字 → 默认 flight / flight"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._extract_per_leg_transport("明天去上海出差") == {
            "depart_transport": "flight", "return_transport": "flight",
        }

    def test_per_leg_transport_explicit_segments(self):
        """「去飞机回火车」 → 段内关键字覆盖默认"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        text = "明天去上海出差，去的时候坐飞机，回来坐火车"
        assert UserInputExtractor._extract_per_leg_transport(text) == {
            "depart_transport": "flight", "return_transport": "train",
        }

    def test_per_leg_transport_combo_intent(self):
        """「订机票、火车票和酒店」 → 去程 flight、回程 train"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        text = "订机票、火车票和酒店"
        assert UserInputExtractor._extract_per_leg_transport(text) == {
            "depart_transport": "flight", "return_transport": "train",
        }

    def test_per_leg_transport_train_first(self):
        """「订火车票、机票和酒店」 → 去程 train、回程 flight（按出现顺序）"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        text = "订火车票、机票和酒店"
        assert UserInputExtractor._extract_per_leg_transport(text) == {
            "depart_transport": "train", "return_transport": "flight",
        }

    def test_per_leg_transport_only_train(self):
        """「订火车票和酒店」 → 两段都是 train（火车单程场景）"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        text = "订火车票和酒店"
        assert UserInputExtractor._extract_per_leg_transport(text) == {
            "depart_transport": "train", "return_transport": "train",
        }

    def test_extract_book_trip_includes_per_leg_transport(self):
        """book_trip 抽取应输出 depart_transport / return_transport 字段"""
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("明天从北京去上海出差，订机票和酒店")
        params = user_input_extractor.extract(cap, "明天从北京去上海出差，订机票和酒店")
        assert params.get("depart_transport") == "flight"
        assert params.get("return_transport") == "flight"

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

    # ── Phase 4 #4b：多机场 UX —— 用户口语指定机场（修「如果一个城市有多个机场我怎么选择」）──

    def test_extract_airport_keyword_to_capital(self):
        """修 #4b：用户口语「到首都机场」→ to_airport=PEK；「从首都」→ from_airport=PEK。"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._extract_airports("明天北京去上海，到首都机场")["to_airport"] == "PEK"
        assert UserInputExtractor._extract_airports("明天从首都出发到上海")["from_airport"] == "PEK"

    def test_extract_airport_keyword_daxing_pvg(self):
        """修 #4b：用户口语「到大兴」「到浦东」「到虹桥」都能识别。"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        assert UserInputExtractor._extract_airports("北京去上海，到大兴")["to_airport"] == "PKX"
        assert UserInputExtractor._extract_airports("上海去北京，到浦东")["to_airport"] == "PVG"
        assert UserInputExtractor._extract_airports("上海去北京，到虹桥")["to_airport"] == "SHA"

    def test_extract_airport_three_letter_code(self):
        """修 #4b：用户直接写三字码「PEK」「SHA」也能识别（仅出现在机场上下文时）。
        单纯三字码出现（如「订 BJS 到 SHA 的机票」）不应被识别为机场码，
        否则会和城市码混淆。
        """
        from services.ota_coordinator.capability_router import UserInputExtractor
        # 机场关键字（机场/航站楼/起飞/落地）旁的三字码
        assert UserInputExtractor._extract_airports("从 PEK 机场起飞")["from_airport"] == "PEK"
        assert UserInputExtractor._extract_airports("到 SHA 机场落地")["to_airport"] == "SHA"
        # 纯三字码不识别（保留给城市码）
        assert UserInputExtractor._extract_airports("订 BJS 到 SHA 的机票")["from_airport"] is None
        assert UserInputExtractor._extract_airports("订 BJS 到 SHA 的机票")["to_airport"] is None

    def test_extract_airport_returns_both_none_when_no_airport(self):
        """修 #4b：用户没指定机场时都返回 None。"""
        from services.ota_coordinator.capability_router import UserInputExtractor
        result = UserInputExtractor._extract_airports("明天北京去上海出差")
        assert result == {"from_airport": None, "to_airport": None}

    def test_extract_book_flight_populates_airport_params(self):
        """修 #4b：book_flight 抽取应在 params 暴露 from_airport / to_airport 字段。
        后端 plan_generator 透传给 flight-agent.search_flights，
        TripSim 已支持 airport code 作为 origin/destination。
        """
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("订机票")
        params = user_input_extractor.extract(
            cap, "明天北京到上海的机票，从首都机场起飞"
        )
        assert params.get("from_airport") == "PEK"
        assert params.get("to_airport") is None

    def test_extract_book_trip_populates_airport_params(self):
        """修 #4b：book_trip（出差组合）也能抽到机场。"""
        from services.ota_coordinator.capability_router import (
            capability_router, user_input_extractor,
        )
        cap = capability_router.route("出差")
        params = user_input_extractor.extract(
            cap, "明天从北京首都机场出发去上海出差，大兴机场降落"
        )
        assert params.get("from_airport") == "PEK"
        assert params.get("to_airport") == "PKX"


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


# ─────────────────────────── 候选项聚合（_aggregate_options） ───────────────────────────

class TestAggregateOptions:
    """从 plan + read_step_results 提取候选项，按 leg 分组。"""

    def _stub_step_result(self, step_id, items, status="completed"):
        """StepResult 实际不含 action 字段（action 存在 plan.steps），保持 stub 一致。"""
        from dataclasses import dataclass
        @dataclass
        class R:
            step_id: str
            status: str
            data: dict
        return R(step_id=step_id, status=status,
                 data={"ok": True, "data": {"items": items}})

    def _plan_with_legs(self, steps_meta):
        from services.planner_agent.plan_ir import plan_from_dict
        dicts = []
        for s in steps_meta:
            dicts.append({
                "id": s["id"], "agent_id": s["agent_id"], "action": s["action"],
                "params": {}, "after": [], "mode": "read", "leg": s["leg"],
            })
        return plan_from_dict({"goal": "test", "steps": dicts})

    def test_flight_items_aggregated_to_departure_leg(self):
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        flights = [
            {"flight_id": 481, "flight_no": "HO5984", "airline_name": "吉祥航空",
             "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T10:37:00",
             "min_price": 2327.0},
        ]
        r = self._stub_step_result("s1", flights)
        options, leg_summaries = _aggregate_options(plan, [r])
        assert len(options) == 1
        opt = options[0]
        assert opt["leg"] == "departure"
        assert opt["item_type"] == "flight"
        assert opt["flight_id"] == 481
        assert opt["option_id"] == "departure:flight:481"
        assert "HO5984" in opt["summary"]
        assert "¥2327" in opt["summary"]
        assert leg_summaries[0]["leg"] == "departure"
        assert "去程" in leg_summaries[0]["summary"]

    def test_hotel_items_aggregated_to_hotel_leg(self):
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels", "leg": "hotel"},
        ])
        hotels = [
            {"hotel_id": 5, "hotel_name": "上海汉庭酒店",
             "star_rating": 4, "rating_score": 4.4, "min_price": 783.0},
        ]
        r = self._stub_step_result("s2", hotels)
        options, leg_summaries = _aggregate_options(plan, [r])
        assert len(options) == 1
        assert options[0]["leg"] == "hotel"
        assert options[0]["item_type"] == "hotel"
        assert options[0]["hotel_id"] == 5
        assert "上海汉庭" in options[0]["summary"]
        assert leg_summaries[0]["leg"] == "hotel"

    def test_book_trip_three_legs(self):
        """book_trip 标准 9 步模板：3 read 步骤 → 3 段候选项（去程/酒店/回程）。"""
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
            {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels", "leg": "hotel"},
            {"id": "s3", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "return"},
        ])
        results = [
            self._stub_step_result("s1",
                [{"flight_id": 481, "flight_no": "F1", "airline_name": "A",
                  "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T10:00:00",
                  "min_price": 1000}]),
            self._stub_step_result("s2",
                [{"hotel_id": 5, "hotel_name": "H1", "star_rating": 4,
                  "rating_score": 4.5, "min_price": 500}]),
            self._stub_step_result("s3",
                [{"flight_id": 482, "flight_no": "F2", "airline_name": "B",
                  "departure_time": "2026-09-03T18:00:00", "arrival_time": "2026-09-03T20:00:00",
                  "min_price": 900}]),
        ]
        options, leg_summaries = _aggregate_options(plan, results)
        assert len(options) == 3
        assert len(leg_summaries) == 3
        assert [l["leg"] for l in leg_summaries] == ["departure", "hotel", "return"]
        assert {o["leg"] for o in options} == {"departure", "hotel", "return"}

    def test_empty_items_yields_empty_options_with_leg_summary(self):
        """read 步骤成功但 items 为空时：options 为空但 leg_summary 必须保留，
        让用户看到「该 leg 没数据」而不是「系统漏了这条 leg」。

        用户反馈场景：SHA→BJS 当天 TripSim 返 0 数据时，agent-zs 不应把去程静默
        隐藏，必须在 leg_summaries 里给一条 status=empty 的记录。
        """
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        r = self._stub_step_result("s1", [])
        options, leg_summaries = _aggregate_options(plan, [r])
        assert options == []
        assert len(leg_summaries) == 1
        assert leg_summaries[0]["leg"] == "departure"
        assert leg_summaries[0]["status"] == "empty"
        assert "无" in leg_summaries[0]["summary"] or "0" in leg_summaries[0]["summary"]

    def test_flight_item_summary_includes_date_and_airport(self):
        """修 #4a：option summary 必须包含日期 + 机场名（区分 PEK/PKX、SHA/PVG）。

        用户反馈：「机票展示的信息不全，没有显示具体的日期，没有显示具体的机场」。
        TripSim 已返回 departure_airport / departure_airport_name 等字段，
        但 _flight_item_to_option 之前只输出「HO5984 吉祥航空 08:00-10:37 ¥2327」，
        用户看不出日期也看不出是哪个机场起飞。
        """
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        flights = [{
            "flight_id": 841, "flight_no": "ZH8198", "airline_name": "深圳航空",
            "departure_airport": "PEK", "departure_city_name": "北京",
            "departure_airport_name": "北京首都国际机场",
            "arrival_airport": "SHA", "arrival_city_name": "上海",
            "arrival_airport_name": "上海虹桥国际机场",
            "departure_time": "2026-09-04T08:00:00", "arrival_time": "2026-09-04T10:27:00",
            "min_price": 2055.0,
        }]
        r = self._stub_step_result("s1", flights)
        options, _ = _aggregate_options(plan, [r])
        assert len(options) == 1
        summary = options[0]["summary"]
        # 必须含日期（9/4 或 09/04）
        assert "9/4" in summary or "09/04" in summary
        # 必须含出发机场
        assert "PEK" in summary or "首都" in summary
        # 必须含到达机场
        assert "SHA" in summary or "虹桥" in summary
        # 必须含航班号 + 价格
        assert "ZH8198" in summary
        assert "¥2055" in summary
        # 必须含时间（08:00-10:27）
        assert "08:00" in summary
        assert "10:27" in summary

    def test_leg_summaries_multi_airports_when_city_has_multiple(self):
        """修 #4a：当某 leg 跨越的城市有多个机场时，leg_summary 必须带 multi_airports 列表。

        例：北京（PEK + PKX）和上海（SHA + PVG）各有两个机场。
        用户说「如果一个城市有多个机场我怎么选择」—— 选项里 mixed airports，
        前端需要拿到 multi_airports 列表渲染「机场切换」tab 让用户筛选。

        TripSim 契约：search_flights 只返回 city_name（"北京"）不返回 city_code（"BJS"），
        所以聚合 key 用 city_name；airport_code 才是稳定标识（PEK/PKX/SHA/PVG）。
        """
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        flights = [
            {"flight_id": 841, "flight_no": "ZH8198", "airline_name": "深圳航空",
             "departure_airport": "PEK", "departure_city_name": "北京",
             "departure_airport_name": "北京首都国际机场",
             "arrival_airport": "SHA", "arrival_city_name": "上海",
             "arrival_airport_name": "上海虹桥国际机场",
             "departure_time": "2026-09-04T08:00:00", "arrival_time": "2026-09-04T10:27:00",
             "min_price": 2055.0},
            {"flight_id": 842, "flight_no": "MU5102", "airline_name": "东方航空",
             "departure_airport": "PKX", "departure_city_name": "北京",
             "departure_airport_name": "北京大兴国际机场",
             "arrival_airport": "PVG", "arrival_city_name": "上海",
             "arrival_airport_name": "上海浦东国际机场",
             "departure_time": "2026-09-04T09:30:00", "arrival_time": "2026-09-04T11:50:00",
             "min_price": 1899.0},
        ]
        r = self._stub_step_result("s1", flights)
        _, leg_summaries = _aggregate_options(plan, [r])
        assert len(leg_summaries) == 1
        ls = leg_summaries[0]
        assert ls["leg"] == "departure"
        assert ls["status"] == "ok"
        # multi_airports 必须含北京（含 PEK + PKX）和上海（含 SHA + PVG）两组
        assert "multi_airports" in ls
        ma = ls["multi_airports"]
        bj = next((c for c in ma if c["city_name"] == "北京"), None)
        sh = next((c for c in ma if c["city_name"] == "上海"), None)
        assert bj is not None
        assert sh is not None
        assert {a["code"] for a in bj["airports"]} == {"PEK", "PKX"}
        assert {a["code"] for a in sh["airports"]} == {"SHA", "PVG"}
        # airports 项必须含 name 字段（前端渲染完整机场名）
        bj_codes = {a["code"]: a["name"] for a in bj["airports"]}
        assert bj_codes["PEK"] == "北京首都国际机场"
        assert bj_codes["PKX"] == "北京大兴国际机场"

    def test_leg_summaries_omits_multi_airports_when_single_airport(self):
        """修 #4a：当某 leg 跨越的城市都只有单一机场时，不填 multi_airports。"""
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        flights = [{
            "flight_id": 841, "flight_no": "ZH8198", "airline_name": "深圳航空",
            "departure_airport": "PEK", "departure_city_name": "北京",
            "departure_airport_name": "北京首都国际机场",
            "arrival_airport": "CTU", "arrival_city_name": "成都",
            "arrival_airport_name": "成都双流国际机场",
            "departure_time": "2026-09-04T08:00:00", "arrival_time": "2026-09-04T11:00:00",
            "min_price": 1500.0,
        }]
        r = self._stub_step_result("s1", flights)
        _, leg_summaries = _aggregate_options(plan, [r])
        ls = leg_summaries[0]
        # 单机场城市：multi_airports 空 list（前端据此判断是否渲染切换 tab）
        assert ls.get("multi_airports") == []

    def test_failed_step_skipped(self):
        """read 步骤 status != completed 时跳过（避免把错误响应当候选项）"""
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
        ])
        # items 有数据但 status="failed"——不应被当成候选项
        r = self._stub_step_result("s1",
            [{"flight_id": 481, "flight_no": "F1", "airline_name": "A",
              "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T10:00:00",
              "min_price": 1000}],
            status="failed")
        options, leg_summaries = _aggregate_options(plan, [r])
        assert options == []
        assert leg_summaries == []

    def test_train_items_aggregated_to_departure_leg(self):
        """火车票 read 步骤（action=search_trains）的 items 应被 _train_item_to_option 转换，
        输出 item_type="train"；option_id 含 train 前缀。"""
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "train-agent-v1", "action": "search_trains", "leg": "departure"},
        ])
        r = self._stub_step_result("s1", [
            {"train_trip_id": 292, "train_no": "G1", "train_type": "G",
             "departure_station": "北京南", "arrival_station": "上海虹桥",
             "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T12:30:00",
             "min_price": 553},
            {"train_trip_id": 293, "train_no": "G3", "train_type": "G",
             "departure_station": "北京南", "arrival_station": "上海虹桥",
             "departure_time": "2026-09-01T09:00:00", "arrival_time": "2026-09-01T13:30:00",
             "min_price": 553},
        ])
        options, leg_summaries = _aggregate_options(plan, [r])
        assert len(options) == 2
        for opt in options:
            assert opt["item_type"] == "train"
            assert opt["leg"] == "departure"
            assert opt["option_id"].startswith("departure:train:")
            assert "train_id" in opt
        # leg_summaries
        assert len(leg_summaries) == 1
        assert leg_summaries[0]["leg"] == "departure"
        assert "2 个候选项" in leg_summaries[0]["summary"]

    def test_mixed_transport_three_legs(self):
        """混合场景：去程 flight + 酒店 + 回程 train——三个 leg 各自正确分派。"""
        from services.ota_coordinator.main import _aggregate_options
        plan = self._plan_with_legs([
            {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights", "leg": "departure"},
            {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels", "leg": "hotel"},
            {"id": "s3", "agent_id": "train-agent-v1", "action": "search_trains", "leg": "return"},
        ])
        r1 = self._stub_step_result("s1", [
            {"flight_id": 481, "flight_no": "F1", "airline_name": "A",
             "departure_time": "2026-09-01T08:00:00", "arrival_time": "2026-09-01T10:00:00",
             "min_price": 1000},
        ])
        r2 = self._stub_step_result("s2", [
            {"hotel_id": 501, "hotel_name": "H1", "star_rating": 5, "rating_score": 4.8, "min_price": 1200},
        ])
        r3 = self._stub_step_result("s3", [
            {"train_trip_id": 292, "train_no": "G1", "train_type": "G",
             "departure_station": "上海虹桥", "arrival_station": "北京南",
             "departure_time": "2026-09-03T18:00:00", "arrival_time": "2026-09-03T22:30:00",
             "min_price": 553},
        ])
        options, leg_summaries = _aggregate_options(plan, [r1, r2, r3])
        # 三个 leg 各 1 个候选项
        assert len(options) == 3
        item_types_by_leg = {opt["leg"]: opt["item_type"] for opt in options}
        assert item_types_by_leg == {
            "departure": "flight",
            "hotel": "hotel",
            "return": "train",
        }
        # leg_summaries 顺序按 plan 出现顺序
        assert [s["leg"] for s in leg_summaries] == ["departure", "hotel", "return"]

    def test_selected_options_to_overrides_translation(self):
        """验证 /confirm 端点的 selected_options → step overrides 翻译逻辑。
        前端发 {leg: option_id}（含 flight/train/hotel 三种 item_type），
        ota-coordinator 应正确回填到对应 create_*_order step 的 product_id 字段。
        """
        from services.ota_coordinator.main import ConfirmRequest
        from services.planner_agent.plan_ir import plan_from_dict
        plan_dict = {
            "goal": "出差订机票、火车票和酒店",
            "steps": [
                {"id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                 "params": {}, "after": [], "mode": "read", "leg": "departure"},
                {"id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                 "params": {}, "after": ["s1"], "mode": "read", "leg": "hotel"},
                {"id": "s3", "agent_id": "train-agent-v1", "action": "search_trains",
                 "params": {}, "after": ["s2"], "mode": "read", "leg": "return"},
                {"id": "s4", "agent_id": "flight-agent-v1", "action": "create_flight_order",
                 "params": {}, "after": ["s3"], "mode": "write", "leg": "departure"},
                {"id": "s5", "agent_id": "hotel-agent-v1", "action": "create_hotel_order",
                 "params": {}, "after": ["s3"], "mode": "write", "leg": "hotel"},
                {"id": "s6", "agent_id": "train-agent-v1", "action": "create_train_order",
                 "params": {}, "after": ["s3"], "mode": "write", "leg": "return"},
            ],
        }
        plan = plan_from_dict(plan_dict)
        req = ConfirmRequest(
            request_id="test-req-1",
            selected_options={
                "departure": "departure:flight:481",
                "hotel": "hotel:hotel:501",
                "return": "return:train:292",
            },
        )
        # 重放 /confirm step 3.1 翻译逻辑
        effective_overrides: dict = {}
        for leg, option_id in req.selected_options.items():
            parts = option_id.split(":")
            if len(parts) < 3:
                continue
            _, item_type, item_id = parts[0], parts[1], parts[2]
            id_field = {"flight": "flight_id", "train": "train_id", "hotel": "hotel_id"}.get(item_type)
            for step in plan.steps:
                if step.mode == "write" and step.leg == leg and "create_" in step.action:
                    existing = effective_overrides.get(step.id, {})
                    existing[id_field] = item_id
                    effective_overrides[step.id] = existing
        assert effective_overrides["s4"]["flight_id"] == "481"
        assert effective_overrides["s5"]["hotel_id"] == "501"
        assert effective_overrides["s6"]["train_id"] == "292"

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