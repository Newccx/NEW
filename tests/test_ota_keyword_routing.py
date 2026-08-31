"""OTA 关键词兜底路由 + need_input_node 中文化测试。

覆盖两个修改点：
1. _match_ota_keyword：LLM 不可用时按关键词路由到 OTA 能力
2. need_input_node：OTA 能力缺字段时用中文标签拼提示，data.missing_fields 结构化
3. _dispatch_validated_capability：兜底分支同样用中文标签
"""

import pytest

from app.orchestrator import langgraph_flow


# ─────────────────────────── 关键词路由 ───────────────────────────

class TestMatchOtaKeyword:
    def test_trip_keywords_route_to_book_trip(self):
        """「出差/行程/差旅/商务出行」优先路由到 book_trip（先于子能力）。"""
        assert langgraph_flow._match_ota_keyword("北京出差规划行程") == "book_trip"
        assert langgraph_flow._match_ota_keyword("下周去上海出差") == "book_trip"
        assert langgraph_flow._match_ota_keyword("商务出行") == "book_trip"

    def test_trip_application_signals_defer_to_llm(self):
        """「差旅申请」是独立方向：含申请语义信号词时不做 OTA 兜底，交 LLM 识别。

        避免「我的差旅申请 / 出差审批 / 提交差旅申请」被 book_trip 关键词兜底
        遮蔽，导致差旅申请（create_business_trip_request，走审批流）被误路由到直接订票。
        """
        assert langgraph_flow._match_ota_keyword("我的差旅申请") is None
        assert langgraph_flow._match_ota_keyword("出差审批") is None
        assert langgraph_flow._match_ota_keyword("提交差旅申请") is None
        # 纯订票/规划语义（无申请信号词）仍走 book_trip 兜底
        assert langgraph_flow._match_ota_keyword("去北京出差") == "book_trip"
        assert langgraph_flow._match_ota_keyword("规划出差行程") == "book_trip"

    def test_flight_keywords_route_to_book_flight(self):
        assert langgraph_flow._match_ota_keyword("订一张明天的机票") == "book_flight"
        assert langgraph_flow._match_ota_keyword("CA1234 航班") == "book_flight"

    def test_train_keywords_route_to_book_train(self):
        assert langgraph_flow._match_ota_keyword("明天的高铁") == "book_train"
        assert langgraph_flow._match_ota_keyword("订一张动车") == "book_train"

    def test_hotel_keywords_route_to_book_hotel(self):
        """纯酒店关键词路由 book_hotel；含「出差」时优先 book_trip（设计选择）。"""
        assert langgraph_flow._match_ota_keyword("订北京酒店") == "book_hotel"
        assert langgraph_flow._match_ota_keyword("出差住宿") == "book_trip"  # trip 优先级高于 hotel

    def test_unrelated_input_returns_none(self):
        """非 OTA 输入（普通业务查询）返回 None，不误命中。"""
        assert langgraph_flow._match_ota_keyword("查询销售报表") is None
        assert langgraph_flow._match_ota_keyword("你好") is None
        assert langgraph_flow._match_ota_keyword("") is None


# ─────────────────────────── OTA missing_fields 拼装 ───────────────────────────

class TestOtaMissingFields:
    def test_book_trip_empty_entities_returns_all_required(self):
        """空 entities 时 book_trip 返回所有 4 个必填字段结构化标签。"""
        result = langgraph_flow._ota_missing_fields("book_trip", {})
        assert {"field": "from_city", "label": "出发城市"} in result
        assert {"field": "to_city", "label": "目的地城市"} in result
        assert {"field": "depart_date", "label": "出发日期"} in result
        assert {"field": "return_date", "label": "返程日期"} in result

    def test_partial_entities_only_returns_missing(self):
        """已提供 destination 时，只返回剩余缺失字段。"""
        result = langgraph_flow._ota_missing_fields("book_trip", {"to_city": "SHA"})
        labels = [item["field"] for item in result]
        assert "to_city" not in labels
        assert "from_city" in labels

    def test_book_flight_labels(self):
        result = langgraph_flow._ota_missing_fields("book_flight", {})
        labels = [item["label"] for item in result]
        assert "出发城市" in labels
        assert "目的地城市" in labels
        assert "出发日期" in labels

    def test_unknown_capability_returns_empty(self):
        """非 OTA 能力返回空，由原 need_input 兜底处理。"""
        assert langgraph_flow._ota_missing_fields("query_business_data", {}) == []


# ─────────────────────────── need_input_node 中文标签 ───────────────────────────

@pytest.mark.asyncio
async def test_need_input_node_ota_interrupts_with_chinese_labels(monkeypatch):
    """need_input_node 对 OTA 能力挂起（interrupt），payload 含中文 message + 结构化 missing_fields。"""
    captured = []

    class _Interrupted(Exception):
        pass

    def fake_interrupt(payload):
        captured.append(payload)
        raise _Interrupted()

    monkeypatch.setattr(langgraph_flow, "interrupt", fake_interrupt)

    state = {
        "user_input": "北京出差规划行程",
        "capability_request": {"capability": "book_trip", "entities": {}},
        "trace_id": "t-1",
        "session_id": "s-1",
    }
    with pytest.raises(_Interrupted):
        await langgraph_flow.need_input_node(state)

    payload = captured[0]
    assert payload["status"] == "need_input"
    assert "出发城市" in payload["message"]
    assert "目的地城市" in payload["message"]
    # 结构化 missing_fields：前端可直接列表渲染
    labels = [item["label"] for item in payload["data"]["missing_fields"]]
    assert "出发城市" in labels
    assert "目的地城市" in labels


@pytest.mark.asyncio
async def test_need_input_node_non_ota_uses_generic_message():
    """非 OTA 能力保留旧的兜底文案。"""
    state = {
        "user_input": "x",
        "capability_request": {"capability": "query_business_data", "entities": {}, "missing_fields": ["question"]},
        "trace_id": "t-2",
        "session_id": "s-2",
    }
    result_dict = await langgraph_flow.need_input_node(state)
    result = result_dict["result"]
    assert "请补充必要的业务信息后再试" == result["message"]
    assert result["data"]["missing_fields"] == ["question"]


# ─────────────────────────── _dispatch_validated_capability 中文标签 ───────────────────────────

@pytest.mark.asyncio
async def test_dispatch_ota_missing_uses_chinese_message():
    """_dispatch_validated_capability 对 OTA 缺字段同样用中文标签。"""
    from app.orchestrator.capability_schema import CapabilityRequest

    request = CapabilityRequest(capability="book_trip", entities={})
    # Phase 2：book_trip 在 registry 中已声明 required_entities + field_labels；
    # 此处用 to_city 单字段触发 missing_fields 非空，验证 _dispatch_validated_capability
    # 从 registry 读 label 而非硬编码 _OTA_REQUIRED_FIELDS。
    from app.orchestrator import capability_registry
    from app.orchestrator.capability_schema import CapabilityDefinition

    saved = capability_registry.registry._definitions.get("book_trip")
    capability_registry.registry._definitions["book_trip"] = CapabilityDefinition(
        name="book_trip",
        required_entities=("to_city",),
        field_labels={"to_city": "目的地城市"},
        handler="ota",
    )
    try:
        result = await langgraph_flow._dispatch_validated_capability(
            {"trace_id": "t", "user_info": {}, "permission_snapshot": None}, request,
        )
        # 应返回带中文标签的 need_input 提示（从 registry.field_labels 读）
        assert "目的地城市" in result.message
    finally:
        # 还原
        if saved is None:
            capability_registry.registry._definitions.pop("book_trip", None)
        else:
            capability_registry.registry._definitions["book_trip"] = saved