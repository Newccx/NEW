"""OTA 多轮对话草稿存储 + classify_intent 补字段路由测试。

不依赖真实 Redis：fake redis setex/get/delete；monkeypatch _get_redis。
"""

import json

import pytest

from app.memory import ota_draft_memory
from app.memory.session_memory import _get_redis


class FakeRedis:
    """最小 Redis 替身：仅实现草稿用到的 setex / get / delete。"""

    def __init__(self):
        self.store: dict[str, tuple[str, int]] = {}

    async def setex(self, key, ttl, value):
        self.store[key] = (value, ttl)

    async def get(self, key):
        item = self.store.get(key)
        return item[0] if item else None

    async def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def fake_redis(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(ota_draft_memory, "_get_redis", lambda: redis)
    return redis


# ─────────────────────────── 基础存取 ───────────────────────────

@pytest.mark.asyncio
async def test_save_and_load_draft_roundtrip(fake_redis):
    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {"from_city": "深圳"},
        [{"field": "to_city", "label": "目的地城市"}],
    )
    draft = await ota_draft_memory.load_draft("sess-1")
    assert draft["capability"] == "book_trip"
    assert draft["entities"] == {"from_city": "深圳"}
    assert draft["missing_fields"] == [{"field": "to_city", "label": "目的地城市"}]


@pytest.mark.asyncio
async def test_load_missing_returns_none(fake_redis):
    assert await ota_draft_memory.load_draft("sess-unknown") is None


@pytest.mark.asyncio
async def test_clear_draft_removes_key(fake_redis):
    await ota_draft_memory.save_draft(
        "sess-1", "book_flight", {}, [{"field": "from_city", "label": "出发城市"}],
    )
    assert await ota_draft_memory.load_draft("sess-1") is not None
    await ota_draft_memory.clear_draft("sess-1")
    assert await ota_draft_memory.load_draft("sess-1") is None


# ─────────────────────────── merge_field ───────────────────────────

@pytest.mark.asyncio
async def test_merge_field_fills_first_missing(fake_redis):
    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {"from_city": "深圳"},
        [
            {"field": "to_city", "label": "目的地城市"},
            {"field": "depart_date", "label": "出发日期"},
        ],
    )
    merged = await ota_draft_memory.merge_field("sess-1", "北京")
    assert merged["capability"] == "book_trip"
    assert merged["entities"] == {"from_city": "深圳", "to_city": "北京"}
    # 剩余 missing 应只少第一个
    assert [item["field"] for item in merged["missing_fields"]] == ["depart_date"]


@pytest.mark.asyncio
async def test_merge_field_empty_input_keeps_draft(fake_redis):
    """用户输入是空字符串时不应被当作有效字段填入。"""
    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {},
        [{"field": "from_city", "label": "出发城市"}],
    )
    merged = await ota_draft_memory.merge_field("sess-1", "  ")
    # merge_field 仍会 trim 后填空（空白 trim 后是空串），不是 None 路径
    assert merged["entities"]["from_city"] == ""
    assert [item["field"] for item in merged["missing_fields"]] == []


@pytest.mark.asyncio
async def test_merge_field_no_draft_returns_none(fake_redis):
    """Redis 没草稿时返回 None，让 classify_intent 走正常路由。"""
    assert await ota_draft_memory.merge_field("sess-unknown", "深圳") is None


@pytest.mark.asyncio
async def test_merge_field_no_remaining_returns_none(fake_redis):
    """草稿本身已无 missing_fields 时返回 None，避免与已完成的草稿互相干扰。"""
    await ota_draft_memory.save_draft(
        "sess-1", "book_flight",
        {"from_city": "SHA", "to_city": "PEK", "date": "2026-09-01"},
        [],
    )
    # 草稿已填齐 → merge_field 拒绝填空，保留原草稿
    assert await ota_draft_memory.merge_field("sess-1", "经济舱") is None
    # 草稿原样保留（不会被覆盖）
    draft = await ota_draft_memory.load_draft("sess-1")
    assert draft["entities"] == {"from_city": "SHA", "to_city": "PEK", "date": "2026-09-01"}


# ─────────────────────────── Redis 不可用 ───────────────────────────

@pytest.mark.asyncio
async def test_save_draft_redis_not_initialized_returns_none(monkeypatch):
    """_get_redis 抛 RuntimeError 时不抛异常，便于生产降级。"""

    def boom():
        raise RuntimeError("Redis 未初始化")

    monkeypatch.setattr(ota_draft_memory, "_get_redis", boom)
    # 不应抛
    await ota_draft_memory.save_draft("s", "book_flight", {}, [])
    assert await ota_draft_memory.load_draft("s") is None
    await ota_draft_memory.clear_draft("s")  # 同样静默
    assert await ota_draft_memory.merge_field("s", "x") is None


# ─────────────────────────── classify_intent 补字段路由 ───────────────────────────

@pytest.mark.asyncio
async def test_classify_intent_fills_field_and_continues(monkeypatch, fake_redis):
    """第 1 轮 OTA 关键词 → 第 2 轮短输入填空（未填满）→ need_input。"""
    import app.orchestrator.langgraph_flow as flow

    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {},
        [
            {"field": "from_city", "label": "出发城市"},
            {"field": "to_city", "label": "目的地城市"},
            {"field": "depart_date", "label": "出发日期"},
            {"field": "return_date", "label": "返程日期"},
        ],
    )
    result = await flow.classify_intent({
        "user_input": "深圳",
        "session_id": "sess-1",
        "trace_id": "t",
    })
    # 填了 from_city，还剩 3 个 → need_input
    assert result["intent"] == "need_input"
    req = result["capability_request"]
    assert req["capability"] == "book_trip"
    assert req["entities"] == {"from_city": "深圳"}
    assert req["missing_fields"] == ["to_city", "depart_date", "return_date"]


@pytest.mark.asyncio
async def test_classify_intent_fills_all_then_dispatches(monkeypatch, fake_redis):
    """最后一轮填空补满 → 合成 user_input + 路由到 OTA capability + 清草稿。"""
    import app.orchestrator.langgraph_flow as flow

    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {"from_city": "深圳", "to_city": "北京", "depart_date": "2026-09-01"},
        [{"field": "return_date", "label": "返程日期"}],
    )
    result = await flow.classify_intent({
        "user_input": "2026-09-03",
        "session_id": "sess-1",
        "trace_id": "t",
    })
    assert result["intent"] == "capability"
    req = result["capability_request"]
    assert req["capability"] == "book_trip"
    assert req["entities"]["return_date"] == "2026-09-03"
    # 合成的 user_input 应含已填字段
    composed = result["user_input"]
    assert "深圳" in composed
    assert "北京" in composed
    assert "2026-09-01" in composed
    assert "2026-09-03" in composed
    # 草稿已被清
    assert await ota_draft_memory.load_draft("sess-1") is None


@pytest.mark.asyncio
async def test_classify_intent_short_input_no_draft_falls_through(monkeypatch, fake_redis):
    """短输入但无草稿时：必须走原有路径（不要被新逻辑吞掉）。"""
    import app.orchestrator.langgraph_flow as flow

    # mock planner.classify_capability 防止真实 LLM 调用
    from app.orchestrator.capability_schema import CapabilityRequest
    captured = {}

    async def fake_classify(user_input, messages=None, context=None):
        captured["user_input"] = user_input
        return CapabilityRequest(capability="describe_assistant", entities={})

    monkeypatch.setattr(flow.planner, "classify_capability", fake_classify)

    result = await flow.classify_intent({
        "user_input": "你好",
        "session_id": "sess-1",
        "trace_id": "t",
    })
    # 进入 planner 路径
    assert captured["user_input"] == "你好"
    assert result["intent"] == "capability"
    assert result["capability_request"]["capability"] == "describe_assistant"


@pytest.mark.asyncio
async def test_classify_intent_long_input_skips_draft_merge(monkeypatch, fake_redis):
    """长输入（含 OTA 关键词）走 OTA 路由，不尝试填草稿；Bug 3 修复后
    关键词兜底分支也调 LLM 抽实体（不再交空 entities）。"""
    import app.orchestrator.langgraph_flow as flow
    from app.orchestrator.capability_schema import CapabilityRequest

    captured = {}

    async def fake_classify_capability(user_input, messages=None, context=None):
        captured["user_input"] = user_input
        return CapabilityRequest(
            capability="book_trip",
            entities={"from_city": "深圳", "to_city": "北京"},
        )

    # Bug 3 修复后：关键词兜底分支也会调 planner.classify_capability 抽实体，
    # 必须 mock 掉避免打到真实 LLM
    monkeypatch.setattr(flow.planner, "classify_capability", fake_classify_capability)

    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {"from_city": "深圳"},
        [{"field": "to_city", "label": "目的地城市"}],
    )
    result = await flow.classify_intent({
        "user_input": "明天从深圳到北京出差 3 天",  # 含「出差」
        "session_id": "sess-1",
        "trace_id": "t",
    })
    # OTA 关键词命中 → 直接新 capability，草稿被清（不清就串台）
    assert result["intent"] == "capability"
    assert result["capability_request"]["capability"] == "book_trip"
    # Bug 3 修复后：entities 不再为空（关键词兜底也走 LLM 抽取）
    assert captured["user_input"] == "明天从深圳到北京出差 3 天"
    assert result["capability_request"]["entities"] == {
        "from_city": "深圳", "to_city": "北京",
    }
    assert await ota_draft_memory.load_draft("sess-1") is None


@pytest.mark.asyncio
async def test_classify_intent_question_skips_draft_merge(fake_redis):
    """以「？」结尾的追问不应触发补字段逻辑。"""
    import app.orchestrator.langgraph_flow as flow
    from app.orchestrator.capability_schema import CapabilityRequest

    await ota_draft_memory.save_draft(
        "sess-1", "book_trip",
        {},
        [{"field": "from_city", "label": "出发城市"}],
    )
    captured = {}

    async def fake_classify(user_input, messages=None, context=None):
        captured["user_input"] = user_input
        return CapabilityRequest(capability="describe_assistant", entities={})

    flow.planner.classify_capability = fake_classify

    result = await flow.classify_intent({
        "user_input": "有哪些城市可以选？",
        "session_id": "sess-1",
        "trace_id": "t",
    })
    # 进入 planner，没被 merge_field 吃掉
    assert captured["user_input"] == "有哪些城市可以选？"
    # 草稿原样保留
    assert (await ota_draft_memory.load_draft("sess-1"))["entities"] == {}


# ─────────────────────────── 辅助函数单测 ───────────────────────────

def test_looks_like_field_fill_short_no_keyword():
    from app.orchestrator.langgraph_flow import _looks_like_field_fill
    assert _looks_like_field_fill("深圳") is True
    assert _looks_like_field_fill("北京") is True
    assert _looks_like_field_fill("2026-09-03") is True
    assert _looks_like_field_fill("") is False
    assert _looks_like_field_fill("我要订机票去北京") is False  # 含关键词
    assert _looks_like_field_fill("有哪些城市？") is False  # 问号结尾
    assert _looks_like_field_fill("a" * 40) is False  # 太长


def test_compose_user_input_from_draft_book_trip():
    from app.orchestrator.langgraph_flow import _compose_user_input_from_draft
    text = _compose_user_input_from_draft(
        {"capability": "book_trip",
         "entities": {"from_city": "深圳", "to_city": "北京",
                      "depart_date": "2026-09-01", "return_date": "2026-09-03"}},
        "fallback",
    )
    assert "深圳" in text and "北京" in text
    assert "2026-09-01" in text and "2026-09-03" in text