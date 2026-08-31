"""通用 Slot Filling 图级集成测试

Phase 2 通用化 infrastructure：
1. need_input_node 不再依赖 _OTA_REQUIRED_FIELDS 白名单：registry 有 field_labels 即挂起
2. _ota_missing_fields 通用化为 _missing_fields（从 registry 读）
3. WriteAgent 缺参改 status=need_input + 结构化 missing_fields
4. _compose_user_input_from_draft 非 OTA capability 返回 fallback

策略：复用 Phase 3 同款 InterruptSpy + monkeypatch 拦截。
不依赖真实 Redis/MySQL。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


# ─────────────────────────── interrupt spy ───────────────────────────

class InterruptSpy:
    """拦截 LangGraph interrupt() 调用，记录入参并返回可控值（队列）。

    默认首次调用返回 "深圳"，模拟用户补参；测试可预设 next_returns 队列。
    """

    def __init__(self):
        self.calls: list[dict] = []
        self.next_returns: list = []

    def __call__(self, value):
        self.calls.append(value)
        if self.next_returns:
            return self.next_returns.pop(0)
        return "深圳"


def _capability_result(status, data=None, capability=None, message=""):
    """构造模拟 CapabilityResult：含 .status / .data 属性 + .model_dump() 方法。"""
    obj = SimpleNamespace(status=status, data=data or {}, capability=capability,
                          message=message)
    obj.model_dump = lambda: {"status": status, "data": data or {},
                              "capability": capability, "message": message}
    return obj


async def _no_emit(*args, **kwargs):
    """_emit_progress 替身：异步无操作，抑制进度回调。"""
    return None


# ─────────────────────────── 基础设施 mock ───────────────────────────

class _FakeSessionMemory:
    async def add_message(self, *args, **kwargs): pass
    async def get_messages(self, *args, **kwargs): return []
    async def get_context(self, *args, **kwargs): return {}
    async def update_context(self, *args, **kwargs): pass


class _FakeOtaDraftMemory:
    """ota_draft_memory 替身：内存草稿存储。"""

    def __init__(self):
        self.drafts: dict[str, dict] = {}

    async def save_draft(self, session_id, capability, entities, missing_fields, **kwargs):
        self.drafts[session_id] = {
            "capability": capability, "entities": entities,
            "missing_fields": missing_fields, **kwargs,
        }

    async def load_draft(self, session_id):
        return self.drafts.get(session_id)

    async def clear_draft(self, session_id):
        self.drafts.pop(session_id, None)


@pytest.fixture
def mock_infra(monkeypatch):
    """monkeypatch 基础设施：session_memory / ota_draft_memory / audit。

    复用 Phase 1 同款 fixture 模式：
    - 直接 patch langgraph_flow 模块的属性（而非 session_memory 模块的 session_memory 单例）
    - patch ota_draft_memory 的方法为 noop（防止真实 Redis 调用）
    """
    import app.orchestrator.langgraph_flow as flow
    import app.security.audit as audit_mod

    fake_session = _FakeSessionMemory()
    fake_drafts = _FakeOtaDraftMemory()
    monkeypatch.setattr(flow, "session_memory", fake_session)
    monkeypatch.setattr(flow, "ota_draft_memory", fake_drafts)
    monkeypatch.setattr(flow, "_emit_progress", _no_emit)

    async def _noop_async(*args, **kwargs): return None
    monkeypatch.setattr(audit_mod.audit_logger, "log", _noop_async)
    monkeypatch.setattr(flow, "audit_logger", audit_mod.audit_logger)
    return {"session_memory": fake_session, "drafts": fake_drafts}


# ─────────────────────────── need_input_node 通用化 ───────────────────────────

@pytest.mark.asyncio
async def test_need_input_node_interrupts_for_ota(mock_infra, monkeypatch):
    """OTA 能力缺参 → interrupt 挂起，missing_fields 含中文 label（从 registry 读）。

    book_flight 缺 3 字段 → 3 轮 interrupt（每轮填一个字段），最终返回完整 capability_request。
    """
    from app.orchestrator import langgraph_flow as flow

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "capability_request": {"capability": "book_flight", "entities": {}, "capabilities": []},
        "session_id": "sess-1",
        "trace_id": "trace-1",
    }
    result = await flow.need_input_node(state)

    # 3 轮 interrupt（缺 3 → 缺 2 → 缺 1），第 4 轮字段已填齐 → 返回
    assert len(spy.calls) == 3
    # 第 1 轮挂起 payload：含全部 3 个 missing fields，含中文 label
    first_payload = spy.calls[0]
    assert first_payload["status"] == "need_input"
    assert first_payload["capability"] == "book_flight"
    missing = first_payload["data"]["missing_fields"]
    assert {"field": "from_city", "label": "出发城市"} in missing
    assert {"field": "to_city", "label": "目的地城市"} in missing
    assert {"field": "date", "label": "出发日期"} in missing
    # 最终返回：capability_request.entities 全部填齐
    assert result["capability_request"]["entities"]["from_city"]
    assert result["capability_request"]["entities"]["to_city"]
    assert result["capability_request"]["entities"]["date"]


@pytest.mark.asyncio
async def test_need_input_node_interrupts_for_write_doc(mock_infra, monkeypatch):
    """写单据能力缺参 → interrupt 挂起（与 OTA 一致路径）。"""
    from app.orchestrator import langgraph_flow as flow

    spy = InterruptSpy()
    spy.next_returns = ["ABC 供应商", "上海仓", "2026-09-01"]  # 按顺序补 3 个字段
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "capability_request": {
            "capability": "purchase_order",
            "entities": {},
            "capabilities": [],
        },
        "session_id": "sess-2",
    }
    result = await flow.need_input_node(state)

    # 3 轮 interrupt；最终 entities 全部填齐
    assert len(spy.calls) == 3
    first_missing = spy.calls[0]["data"]["missing_fields"]
    assert {"field": "supplier_name", "label": "供应商名称"} in first_missing
    assert {"field": "warehouse_name", "label": "仓库名称"} in first_missing
    assert {"field": "order_date", "label": "订单日期（如：今天、明天、2026-01-01）"} in first_missing
    # 最终返回：capability_request.entities 填齐
    assert result["capability_request"]["entities"]["supplier_name"] == "ABC 供应商"
    assert result["capability_request"]["entities"]["warehouse_name"] == "上海仓"
    assert result["capability_request"]["entities"]["order_date"] == "2026-09-01"


@pytest.mark.asyncio
async def test_need_input_node_no_labels_returns_legacy(mock_infra, monkeypatch):
    """无 field_labels 的 capability（如 query_knowledge）走旧 need_input 兜底，不挂起。"""
    from app.orchestrator import langgraph_flow as flow

    spy = InterruptSpy()
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "capability_request": {
            "capability": "query_knowledge",
            "entities": {},
            "capabilities": [],
        },
    }
    result = await flow.need_input_node(state)

    assert len(spy.calls) == 0  # 未触发 interrupt
    assert result["result"]["status"] == "need_input"
    assert result["result"]["capability"] == "query_knowledge"
    assert result["agent_name"] == "capability_router"


# ─────────────────────────── _ota_fill_loop 多轮补参 ───────────────────────────

@pytest.mark.asyncio
async def test_fill_loop_resume_fills_first_field(mock_infra, monkeypatch):
    """resume 后第一个字段被填入；缺字段继续 interrupt，直到字段填齐。"""
    from app.orchestrator import langgraph_flow as flow

    spy = InterruptSpy()
    # book_flight 缺 from_city/to_city/date → 3 轮 interrupt，每轮填一个字段
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "capability_request": {
            "capability": "book_flight",
            "entities": {},
            "capabilities": [],
        },
        "session_id": "sess-3",
        "trace_id": "trace-3",
    }
    result = await flow.need_input_node(state)

    # 3 轮 interrupt（缺 3 → 缺 2 → 缺 1），最后返回完整 capability_request
    assert len(spy.calls) == 3
    # 第二轮挂起时 from_city 已填入
    second_payload = spy.calls[1]
    fields_now = {item["field"] for item in second_payload["data"]["missing_fields"]}
    assert "from_city" not in fields_now
    assert "to_city" in fields_now
    assert "date" in fields_now
    # 第三轮：只剩 date
    third_fields = {item["field"] for item in spy.calls[2]["data"]["missing_fields"]}
    assert third_fields == {"date"}
    # 最终返回：capability_request.entities 填齐
    assert result["capability_request"]["entities"]["from_city"]
    assert result["capability_request"]["entities"]["to_city"]
    assert result["capability_request"]["entities"]["date"]


@pytest.mark.asyncio
async def test_fill_loop_all_fields_filled_returns_capability_request(mock_infra, monkeypatch):
    """全部字段填齐 → 合成 user_input + 返回完整 capability_request（不再 interrupt）。"""
    from app.orchestrator import langgraph_flow as flow

    spy = InterruptSpy()
    spy.next_returns = ["上海", "2026-09-01"]  # 补 to_city + date
    monkeypatch.setattr(flow, "interrupt", spy)
    monkeypatch.setattr(flow, "_is_in_langgraph_context", lambda: True)

    state = {
        "capability_request": {
            "capability": "book_flight",
            "entities": {"from_city": "北京"},
            "capabilities": [],
        },
        "session_id": "sess-4",
        "trace_id": "trace-4",
        "user_input": "订北京到上海的机票",
    }
    result = await flow.need_input_node(state)

    # 第一次挂起：缺 to_city → resume="上海"；第二次挂起：缺 date → resume="2026-09-01"
    # 第三次：字段全填齐 → 返回完整 capability_request，不再 interrupt
    assert len(spy.calls) == 2
    assert result["capability_request"]["entities"]["from_city"] == "北京"
    assert result["capability_request"]["entities"]["to_city"] == "上海"
    assert result["capability_request"]["entities"]["date"] == "2026-09-01"
    assert "上海" in result["user_input"]  # 合成的自然语言句子
    assert "2026-09-01" in result["user_input"]


# ─────────────────────────── _missing_fields 通用化 ───────────────────────────

def test_missing_fields_ota_from_registry():
    """OTA 能力的 missing_fields 从 registry 读（不再依赖 _OTA_REQUIRED_FIELDS 硬编码）。"""
    from app.orchestrator.langgraph_flow import _missing_fields

    missing = _missing_fields("book_flight", {})
    fields = {item["field"] for item in missing}
    assert fields == {"from_city", "to_city", "date"}
    labels = {item["field"]: item["label"] for item in missing}
    assert labels["from_city"] == "出发城市"


def test_missing_fields_write_doc_from_registry():
    """写单据能力的 missing_fields 同样从 registry 读。"""
    from app.orchestrator.langgraph_flow import _missing_fields

    missing = _missing_fields("purchase_order", {})
    fields = {item["field"] for item in missing}
    assert fields == {"supplier_name", "warehouse_name", "order_date"}


def test_missing_fields_partial_entities():
    """部分字段已填时，missing_fields 只返回未填字段。"""
    from app.orchestrator.langgraph_flow import _missing_fields

    missing = _missing_fields(
        "book_flight",
        {"from_city": "北京", "to_city": "  "},  # to_city 是空白字符串视作未填
    )
    fields = {item["field"] for item in missing}
    assert "from_city" not in fields
    assert "to_city" in fields
    assert "date" in fields


def test_missing_fields_unknown_capability_returns_empty():
    """未登记能力 → 空列表（不抛错）。"""
    from app.orchestrator.langgraph_flow import _missing_fields

    assert _missing_fields("nonexistent_capability", {}) == []


def test_missing_fields_legacy_alias_works():
    """_ota_missing_fields 旧名字 = _missing_fields 通用名（向后兼容）。"""
    from app.orchestrator.langgraph_flow import _ota_missing_fields, _missing_fields

    assert _ota_missing_fields is _missing_fields


# ─────────────────────────── _compose_user_input_from_draft 通用化 ───────────────────────────

def test_compose_user_input_ota_branch():
    """OTA 能力（book_trip）走拼句分支，返回完整中文句子。"""
    from app.orchestrator.langgraph_flow import _compose_user_input_from_draft

    draft = {
        "capability": "book_trip",
        "entities": {
            "from_city": "北京", "to_city": "上海",
            "depart_date": "2026-09-01", "return_date": "2026-09-05",
        },
    }
    text = _compose_user_input_from_draft(draft, fallback="fallback")
    assert "北京" in text and "上海" in text
    assert "2026-09-01" in text
    assert "返程" in text or "2026-09-05" in text


def test_compose_user_input_non_ota_returns_fallback():
    """非 OTA 能力（如 purchase_order）走 fallback 分支，不做特定拼句。"""
    from app.orchestrator.langgraph_flow import _compose_user_input_from_draft

    draft = {
        "capability": "purchase_order",
        "entities": {"supplier_name": "ABC", "warehouse_name": "上海仓"},
    }
    text = _compose_user_input_from_draft(draft, fallback="建采购订单：供应商 ABC，仓库 上海仓")
    assert text == "建采购订单：供应商 ABC，仓库 上海仓"


# ─────────────────────────── WriteAgent 缺参结构化 ───────────────────────────

@pytest.mark.asyncio
async def test_write_agent_returns_need_input_structure(monkeypatch):
    """WriteAgent.execute → LLM 抽 doc_type + params，缺参改 status=need_input + 结构化 missing_fields。"""
    from app.agents.write_agent import WriteAgent
    from app.agent.llm_client import llm_client
    import app.adapter.erp_adapter as erp_mod

    monkeypatch.setattr(llm_client, "chat",
                        AsyncMock(return_value='{"doc_type":"purchase_order","params":{}}'))
    # 防止真的创建单据
    async def _fake_create(*args, **kwargs):
        return {"status": "ok", "doc_no": "PO-1"}
    monkeypatch.setattr(erp_mod.erp_adapter, "create_document", _fake_create)

    agent = WriteAgent()
    result = await agent.execute(
        user_input="建采购订单",
        messages=[],
        context={},
        session_id="sess-1",
        user_id=1,
        tenant_id=1,
    )
    assert result["status"] == "need_input"
    assert result["capability"] == "purchase_order"
    assert result["doc_type"] == "purchase_order"
    missing = result["data"]["missing_fields"]
    fields = {item["field"] for item in missing}
    assert fields == {"supplier_name", "warehouse_name", "order_date"}
    # 中文 label
    labels = {item["field"]: item["label"] for item in missing}
    assert "供应商" in labels["supplier_name"]


@pytest.mark.asyncio
async def test_write_agent_returns_ok_when_all_fields_provided(monkeypatch):
    """WriteAgent.execute LLM 返回完整 params → status=ok，调 erp_adapter.create_document。"""
    from app.agents.write_agent import WriteAgent
    from app.agent.llm_client import llm_client
    import app.adapter.erp_adapter as erp_mod

    monkeypatch.setattr(
        llm_client, "chat",
        AsyncMock(return_value='{"doc_type":"purchase_order","params":{"supplier_name":"ABC","warehouse_name":"上海仓","order_date":"2026-09-01"}}'),
    )
    create_calls = []

    async def _fake_create(doc_type, params, **kwargs):
        create_calls.append({"doc_type": doc_type, "params": params})
        return {"status": "ok", "doc_no": "PO-1"}
    monkeypatch.setattr(erp_mod.erp_adapter, "create_document", _fake_create)

    agent = WriteAgent()
    result = await agent.execute(
        user_input="建采购订单：供应商 ABC，仓库 上海仓，日期 2026-09-01",
        messages=[],
        context={},
        session_id="sess-2",
        user_id=1,
        tenant_id=1,
    )
    assert result["status"] == "ok"
    assert result["doc_no"] == "PO-1"
    assert len(create_calls) == 1
    assert create_calls[0]["doc_type"] == "purchase_order"
    assert create_calls[0]["params"]["supplier_name"] == "ABC"


@pytest.mark.asyncio
async def test_write_agent_unknown_doc_type_returns_error(monkeypatch):
    """WriteAgent.execute LLM 抽到未知 doc_type → status=error, error_code=UNKNOWN_DOC_TYPE。"""
    from app.agents.write_agent import WriteAgent
    from app.agent.llm_client import llm_client

    monkeypatch.setattr(
        llm_client, "chat",
        AsyncMock(return_value='{"doc_type":"nonexistent_doc","params":{}}'),
    )

    agent = WriteAgent()
    result = await agent.execute(
        user_input="建未知单据",
        messages=[],
        context={},
        session_id="sess-3",
        user_id=1,
        tenant_id=1,
    )
    assert result["status"] == "error"
    assert result.get("error_code") == "UNKNOWN_DOC_TYPE"
    # 消息文案可选「未知单据类型」或「不支持的单据类型」（两者都标识未登记）
    assert ("未知" in result["message"] or "不支持" in result["message"])