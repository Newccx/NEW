"""ReferenceResolver 模块测试。

不依赖数据库 / Redis / LLM，纯 Pydantic + 函数调用，覆盖：
- 中文 / 阿拉伯数字序数
- 指代词（这趟 / 这家 / 刚才那个）
- 属性排序（最便宜 / 最早 / 评分最高 / 最快）
- 上下文语义（reset / 上一个 / 不对换第二个）
- 边界（空串 / 超长 / 异常 / last_options 为空）
"""

import pytest

from app.orchestrator.reference_resolver import (
    LONG_TEXT_THRESHOLD,
    ReferenceResolver,
    ResolvedReference,
    SHORT_TEXT_THRESHOLD,
    _cn_to_int,
    attribute_match,
    context_match,
    demonstrative_match,
    maybe_resolve_reference,
    ordinal_match,
)
from app.orchestrator.trip_context import PresentedOption, TripContext, TripLeg, HotelLeg


# ─────────────────────────── 测试夹具 ───────────────────────────

def _opt(idx: int, option_id: str, leg: str = "departure", summary: str | None = None) -> PresentedOption:
    """快速构造 PresentedOption。"""
    return PresentedOption(
        display_index=idx,
        option_id=option_id,
        leg=leg,  # type: ignore[arg-type]
        summary=summary,
    )


@pytest.fixture
def departure_options() -> list[PresentedOption]:
    """3 个去程选项。"""
    return [
        _opt(1, "FLIGHT_A", "departure", "HO5984 08:00-10:37 ¥2327"),
        _opt(2, "FLIGHT_B", "departure", "HO5986 11:00-13:30 ¥1890"),
        _opt(3, "FLIGHT_C", "departure", "MU5102 18:00-20:15 ¥1654"),
    ]


@pytest.fixture
def hotel_options() -> list[PresentedOption]:
    """3 个酒店选项。"""
    return [
        _opt(1, "HOTEL_A", "hotel", "汉庭酒店 ¥299"),
        _opt(2, "HOTEL_B", "hotel", "全季酒店 ¥459"),
        _opt(3, "HOTEL_C", "hotel", "亚朵酒店 ¥689"),
    ]


@pytest.fixture
def return_options() -> list[PresentedOption]:
    """2 个返程选项。"""
    return [
        _opt(1, "RETURN_A", "return", "HO5987 09:00-11:30"),
        _opt(2, "RETURN_B", "return", "MU5103 19:00-21:15"),
    ]


@pytest.fixture
def search_results() -> dict[str, list[dict]]:
    """mock 搜索结果（含各字段用于属性排序）。"""
    return {
        "departure": [
            {"option_id": "FLIGHT_A", "price": 2327, "departure_time": "08:00", "duration": 157},
            {"option_id": "FLIGHT_B", "price": 1890, "departure_time": "11:00", "duration": 150},
            {"option_id": "FLIGHT_C", "price": 1654, "departure_time": "18:00", "duration": 135},
        ],
        "hotel": [
            {"option_id": "HOTEL_A", "price": 299, "rating": 4.2},
            {"option_id": "HOTEL_B", "price": 459, "rating": 4.7},
            {"option_id": "HOTEL_C", "price": 689, "rating": 4.9},
        ],
        "return": [
            {"option_id": "RETURN_A", "price": 2000, "duration": 150},
            {"option_id": "RETURN_B", "price": 1700, "duration": 135},
        ],
    }


@pytest.fixture
def trip_ctx(departure_options, hotel_options) -> TripContext:
    """带 6 个最近呈现选项的 TripContext（departure 已搜索）。"""
    ctx = TripContext(trip_id="T1", user_id=1)
    ctx.last_presented_options = departure_options + hotel_options
    ctx.selected_options = {"departure": "FLIGHT_A", "hotel": "HOTEL_B"}
    # 标记 departure 已搜索，让 maybe_resolve_reference 推断 active_leg="departure"
    ctx.departure.status = "SEARCHED"
    return ctx


# ─────────────────────────── 单元：_cn_to_int ───────────────────────────

class TestCnToInt:
    """中文数字解析单元测试。"""

    def test_arabic_digits(self):
        assert _cn_to_int("0") == 0
        assert _cn_to_int("3") == 3
        assert _cn_to_int("30") == 30

    def test_single_cn_digit(self):
        assert _cn_to_int("零") == 0
        assert _cn_to_int("一") == 1
        assert _cn_to_int("九") == 9

    def test_liang_equals_two(self):
        """口语「两」必须等于 2。"""
        assert _cn_to_int("两") == 2

    def test_zero_variants(self):
        assert _cn_to_int("零") == 0
        assert _cn_to_int("〇") == 0

    def test_double_digit_predefined(self):
        """字典中 11-20 直查。"""
        assert _cn_to_int("十一") == 11
        assert _cn_to_int("十五") == 15
        assert _cn_to_int("二十") == 20

    def test_compound_xia_yi(self):
        """「二十三 / 三十」组合解析。"""
        assert _cn_to_int("二十三") == 23
        assert _cn_to_int("三十") == 30
        assert _cn_to_int("一十五") == 15  # 容错

    def test_invalid_returns_none(self):
        assert _cn_to_int("") is None
        assert _cn_to_int("abc") is None
        assert _cn_to_int("百") is None  # 超出 0-30 范围


# ─────────────────────────── 序数匹配 ───────────────────────────

class TestOrdinalMatch:
    """「第二个 / 第 3 号」序数引用。"""

    def test_arabic_ordinal(self, departure_options):
        """阿拉伯数字「第 2 个」→ 第 2 个。"""
        r = ordinal_match("我要第 2 个", departure_options)
        assert r is not None
        assert r.option_id == "FLIGHT_B"
        assert r.matched_rule == "ordinal"
        assert r.leg == "departure"

    def test_chinese_ordinal_yi(self, departure_options):
        """「一」= 第一个（验证「一」在 1-30 范围且 n=1 不被当作 0）。"""
        r = ordinal_match("就第一个吧", departure_options)
        assert r is not None
        assert r.option_id == "FLIGHT_A"

    def test_chinese_ordinal_liang(self, departure_options):
        """「两个」= 第二个（口语「两」）。"""
        r = ordinal_match("两个", departure_options)
        assert r is not None
        assert r.option_id == "FLIGHT_B"

    def test_chinese_ordinal_er(self, departure_options):
        """「第二」/「第三个」标准表达。"""
        r = ordinal_match("第二个", departure_options)
        assert r is not None
        assert r.option_id == "FLIGHT_B"
        r = ordinal_match("第三个方案", departure_options)
        assert r is not None
        assert r.option_id == "FLIGHT_C"

    def test_out_of_range_returns_none(self, departure_options):
        """「第四个」超出 3 个选项 → 返 None（让上游走 LLM 兜底）。"""
        r = ordinal_match("第四个", departure_options)
        assert r is None

    def test_empty_options_returns_none(self):
        assert ordinal_match("第二个", []) is None


# ─────────────────────────── 指代匹配 ───────────────────────────

class TestDemonstrativeMatch:
    """「这趟 / 这家 / 刚才那个」指代词。"""

    def test_zhe_tang_train(self, departure_options):
        """「这趟高铁」→ 最近一次去程选项。"""
        r = demonstrative_match("就要这趟高铁", departure_options)
        assert r is not None
        assert r.matched_rule == "demonstrative"
        assert r.leg == "departure"
        assert r.option_id == "FLIGHT_C"  # display_index 最大

    def test_zhe_jia_hotel(self, hotel_options):
        """「这家酒店」→ 最近一次酒店选项。"""
        r = demonstrative_match("住这家酒店吧", hotel_options)
        assert r is not None
        assert r.leg == "hotel"
        assert r.option_id == "HOTEL_C"

    def test_zhe_jia_no_hotel_in_pool_returns_none(self, departure_options):
        """「这家酒店」但 pool 里只有交通选项 → 返 None（不跨 leg 误匹配）。"""
        r = demonstrative_match("这家", departure_options)
        assert r is None

    def test_gangcai_most_recent_global(self, departure_options, hotel_options):
        """「刚才那个」→ 全局最近一次呈现。"""
        all_opts = departure_options + hotel_options
        r = demonstrative_match("就刚才那个", all_opts)
        assert r is not None
        assert r.option_id == "HOTEL_C"  # 最后加入的
        assert r.leg == "hotel"


# ─────────────────────────── 属性匹配 ───────────────────────────

class TestAttributeMatch:
    """「最便宜 / 时间最早 / 评分最高 / 最快」属性排序。"""

    def test_cheapest(self, departure_options, search_results):
        """「最便宜」→ price 升序 → FLIGHT_C (¥1654)。"""
        r = attribute_match("最便宜的那个", departure_options, search_results, "departure")
        assert r is not None
        assert r.option_id == "FLIGHT_C"
        assert r.attribute_key == "price"
        assert r.matched_rule == "attribute"

    def test_earliest_time(self, departure_options, search_results):
        """「时间最早」→ departure_time 升序 → FLIGHT_A (08:00)。"""
        r = attribute_match("时间最早的", departure_options, search_results, "departure")
        assert r is not None
        assert r.option_id == "FLIGHT_A"
        assert r.attribute_key == "departure_time"

    def test_highest_rating(self, hotel_options, search_results):
        """「评分最高」→ rating 降序 → HOTEL_C (4.9)。"""
        r = attribute_match("评分最高的", hotel_options, search_results, "hotel")
        assert r is not None
        assert r.option_id == "HOTEL_C"
        assert r.attribute_key == "rating"

    def test_fastest(self, departure_options, search_results):
        """「最快」→ duration 升序 → FLIGHT_C (135 分钟)。"""
        r = attribute_match("最快的航班", departure_options, search_results, "departure")
        assert r is not None
        assert r.option_id == "FLIGHT_C"
        assert r.attribute_key == "duration"

    def test_missing_field_returns_none(self, search_results):
        """search_results 缺字段 → 返 None，不抛错。"""
        bad_results = {"departure": [{"option_id": "FLIGHT_X", "price": None}]}
        opts = [_opt(1, "FLIGHT_X")]
        r = attribute_match("最便宜", opts, bad_results, "departure")
        assert r is None

    def test_no_search_results_returns_none(self, departure_options):
        assert attribute_match("最便宜", departure_options, None, "departure") is None

    def test_attribute_outside_known_pool_returns_with_lower_confidence(
        self, departure_options, search_results
    ):
        """属性命中的 option_id 不在 last_options → 仍返回（confidence 较低）。"""
        # 假设 search_results 里有一个额外的选项
        enriched = dict(search_results)
        enriched["departure"] = list(search_results["departure"]) + [
            {"option_id": "FLIGHT_D", "price": 1000, "departure_time": "07:00", "duration": 130},
        ]
        r = attribute_match("最便宜", departure_options, enriched, "departure")
        assert r is not None
        assert r.option_id == "FLIGHT_D"
        assert r.confidence == 0.7


# ─────────────────────────── 上下文修正 ───────────────────────────

class TestContextMatch:
    """「重新选 / 上一个 / 不对换第二个」上下文语义。"""

    def test_reset_general(self, departure_options):
        """「重新选」→ action=reset，指向第一个选项（让上游清空后重新搜索）。"""
        r = context_match("重新选", departure_options)
        assert r is not None
        assert r.action == "reset"
        assert r.matched_rule == "context"
        assert r.option_id == "FLIGHT_A"

    def test_previous_returns_last(self, departure_options):
        """「上一个」→ 取 display_index 最大的最近选项。"""
        r = context_match("上一个", departure_options)
        assert r is not None
        assert r.action == "select"
        assert r.option_id == "FLIGHT_C"

    def test_reset_with_ordinal(self, departure_options):
        """「不对换第二个」→ action=reset + 第二个选项。"""
        r = context_match("不对换第二个", departure_options)
        assert r is not None
        assert r.action == "reset"
        assert r.option_id == "FLIGHT_B"

    def test_empty_options_returns_none(self):
        assert context_match("重新选", []) is None


# ─────────────────────────── 主入口 ReferenceResolver.resolve ───────────────────────────

class TestReferenceResolverMain:
    """ReferenceResolver.resolve 调度优先级 & 异常兜底。"""

    def test_priority_context_over_ordinal(self, departure_options):
        """「不对换第二个」既可命中 context 也可命中 ordinal → context 优先（action=reset）。"""
        r = ReferenceResolver.resolve("不对换第二个", departure_options)
        assert r is not None
        assert r.matched_rule == "context"
        assert r.action == "reset"

    def test_priority_ordinal_over_attribute(self, departure_options, search_results):
        """「第二」只命中 ordinal（属性正则需要中文数字+形容词组合，不冲突）。"""
        r = ReferenceResolver.resolve(
            "第二个", departure_options, search_results, "departure"
        )
        assert r is not None
        assert r.matched_rule == "ordinal"

    def test_attribute_takes_over_when_no_ordinal(self, departure_options, search_results):
        """「最便宜」没有序数 → 属性匹配兜底。"""
        r = ReferenceResolver.resolve(
            "最便宜的", departure_options, search_results, "departure"
        )
        assert r is not None
        assert r.matched_rule == "attribute"

    def test_no_match_returns_none(self, departure_options):
        assert ReferenceResolver.resolve("我要去北京出差", departure_options) is None

    def test_empty_input_returns_none(self, departure_options):
        assert ReferenceResolver.resolve("", departure_options) is None
        assert ReferenceResolver.resolve("   ", departure_options) is None
        assert ReferenceResolver.resolve(None, departure_options) is None  # type: ignore[arg-type]

    def test_long_text_returns_none(self, departure_options):
        """超过 LONG_TEXT_THRESHOLD → 跳过（视为新需求）。"""
        long_text = "啊" * (LONG_TEXT_THRESHOLD + 1)
        assert ReferenceResolver.resolve(long_text, departure_options) is None


# ─────────────────────────── 业务入口 maybe_resolve_reference ───────────────────────────

class TestMaybeResolveReference:
    """业务封装：TripContext 联动 + reset 副作用。"""

    def test_happy_path(self, trip_ctx, search_results):
        """「第二个」+ 有 last_options → 解析成功。"""
        r = maybe_resolve_reference("第二个", trip_ctx, search_results)
        assert r is not None
        assert r.option_id == "FLIGHT_B"
        # trip_ctx.selected_options 不变（action=select）
        assert trip_ctx.selected_options == {"departure": "FLIGHT_A", "hotel": "HOTEL_B"}

    def test_reset_clears_selected_option(self, trip_ctx, search_results):
        """「重新选」+ trip_ctx.selected_options[leg] 被清空。"""
        r = maybe_resolve_reference("重新选", trip_ctx, search_results)
        assert r is not None
        assert r.action == "reset"
        # action=reset 副作用：leg="departure" 的 selected_option 被清空
        assert "departure" not in trip_ctx.selected_options
        # hotel 不受影响
        assert trip_ctx.selected_options.get("hotel") == "HOTEL_B"

    def test_empty_last_options_returns_none(self, search_results):
        ctx = TripContext(trip_id="T2", user_id=1)
        assert ctx.last_presented_options == []
        assert maybe_resolve_reference("第二个", ctx, search_results) is None

    def test_long_input_skipped(self, trip_ctx, search_results):
        """超长文本视为新需求 → 跳过。"""
        long_text = "请帮我订" * (LONG_TEXT_THRESHOLD // 4 + 5)
        assert maybe_resolve_reference(long_text, trip_ctx, search_results) is None

    def test_empty_input_returns_none(self, trip_ctx, search_results):
        assert maybe_resolve_reference("", trip_ctx, search_results) is None


# ─────────────────────────── 边界 & 异常 ───────────────────────────

class TestEdgeCases:
    """边界条件 & 异常兜底。"""

    def test_short_threshold_constant(self):
        """阈值常量存在 & 合理。"""
        assert SHORT_TEXT_THRESHOLD == 8
        assert LONG_TEXT_THRESHOLD == SHORT_TEXT_THRESHOLD * 10

    def test_rule_exception_does_not_break_resolver(self, monkeypatch, departure_options):
        """单条规则抛异常 → 走下一条，不影响整体流程。"""

        def boom():
            raise RuntimeError("模拟规则内部异常")

        # 把第一条规则（context）patch 成抛异常
        from app.orchestrator import reference_resolver as rr

        monkeypatch.setattr(rr, "context_match", lambda *a, **kw: boom())
        # 仍然能命中 ordinal
        r = ReferenceResolver.resolve("第二个", departure_options)
        assert r is not None
        assert r.matched_rule == "ordinal"

    def test_all_rules_fail_returns_none(self, monkeypatch, departure_options):
        """所有规则都失败 → 返 None（不抛错）。"""
        from app.orchestrator import reference_resolver as rr

        monkeypatch.setattr(rr, "context_match", lambda *a, **kw: None)
        monkeypatch.setattr(rr, "demonstrative_match", lambda *a, **kw: None)
        monkeypatch.setattr(rr, "ordinal_match", lambda *a, **kw: None)
        monkeypatch.setattr(rr, "attribute_match", lambda *a, **kw: None)
        assert ReferenceResolver.resolve("第二个", departure_options) is None

    def test_resolved_reference_confidence_validation(self):
        """confidence 必须在 [0, 1]。"""
        ResolvedReference(option_id="X", leg="departure", matched_rule="ordinal", confidence=0.5)
        with pytest.raises(Exception):  # pydantic ValidationError
            ResolvedReference(
                option_id="X", leg="departure", matched_rule="ordinal", confidence=1.5
            )

    def test_mixed_inputs(self, departure_options):
        """「第二个方案吧」混合尾缀「方案」应被 ordinal 正则吃掉。"""
        r = ReferenceResolver.resolve("第二个方案吧", departure_options)
        assert r is not None
        assert r.matched_rule == "ordinal"
        assert r.option_id == "FLIGHT_B"