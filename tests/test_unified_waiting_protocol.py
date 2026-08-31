"""统一 Approval 图级集成测试（节点级 + interrupt spy）

覆盖 Phase 3：
1. _check_policy 改造：写路径命中 REQUIRE_CONFIRMATION 时 interrupt 挂起（policy_confirm）
2. _maybe_request_approval：write_node 末尾建审批实例 → interrupt 等审批（erp_approval）
3. ota_node / business_trip_node：返回 waiting_confirm 时 interrupt 挂起（ota_confirm / business_trip_confirm）
4. 回归 Phase 1 OTA 补参 interrupt 不被破坏（跑 test_native_interrupt_resume.py）

策略：monkeypatch `langgraph_flow.interrupt` 为 spy，避免 LangGraph 图栈依赖。
不依赖真实 Redis/MySQL；approval_tool / WriteAgent / handle_* 全部 monkeypatch。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


# ─────────────────────────── interrupt spy ───────────────────────────

class InterruptSpy:
    """拦截 LangGraph interrupt() 调用，记录入参并返回可控值。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.next_returns: list = []  # 队列：每次调用 pop 一个返回

    def __call__(self, value):
        self.calls.append(value)
        if self.next_returns:
            return self.next_returns.pop(0)
        return True  # 默认确认


def _capability_result(status, data=None, capability=None, message=""):
    """构造模拟 CapabilityResult：含 .status / .data 属性 + .model_dump() 方法。"""
    obj = SimpleNamespace(status=status, data=data or {}, capability=capability,
                          message=message)
    obj.model_dump = lambda: {"status": status, "data": data or {},
                              "capability": capability, "message": message}
    return obj


# ─────────────────────────── 基础设施 mock（Phase 1 同款） ───────────────────────────

class _FakeSessionMemory:
    async def add_message(self, *args, **kwargs): pass
    async def get_messages(self, *args, **kwargs): return []
    async def get_context(self, *args, **kwargs): return {}
    async def update_context(self, *args, **kwargs): pass


class _FakeTaskMemory:
    async def save_task(self, *args, **kwargs): return True


class _FakeMemoryExtractor:
    async def should_extract(self, messages): return False


class _FakeAuditLogger:
    async def log(self, *args, **kwargs): pass


async def _noop_async(*args, **kwargs): return None


@pytest.fixture(autouse=True)
def mock_infra(monkeypatch):
    """替换外部基础设施依赖；避免真实 Redis/MySQL。"""
    from app.orchestrator import langgraph_flow
    from app.memory import session_memory as session_memory_module

    monkeypatch.setattr(langgraph_flow, "session_memory", _FakeSessionMemory())
    monkeypatch.setattr(langgraph_flow, "task_memory", _FakeTaskMemory())
    monkeypatch.setattr(langgraph_flow, "memory_extractor", _FakeMemoryExtractor())
    monkeypatch.setattr(langgraph_flow, "audit_logger", _FakeAuditLogger())
    # ota_draft_memory 的 Redis 操作替换为无操作
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "save_draft", _noop_async)
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "clear_draft", _noop_async)
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "load_draft", _noop_async)
    # orchestrator.process 局部 import 的会话存储函数
    async def _noop_get_messages(session_id): return []
    async def _noop_get_context(session_id): return {}
    monkeypatch.setattr(session_memory_module, "get_messages", _noop_get_messages)
    monkeypatch.setattr(session_memory_module, "get_context", _noop_get_context)
    langgraph_flow._compiled_graph = None


def _fake_permission_snapshot(monkeypatch):
    from app.services.permission_snapshot_service import permission_snapshot_service

    async def fake_snapshot(user_id):
        return SimpleNamespace(
            user_id=user_id, username="t", real_name="t",
            is_super_admin=False, roles=[], permission_codes=[],
            warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[],
        )

    monkeypatch.setattr(permission_snapshot_service, "get", fake_snapshot)


# ============================================================
# Task 1：_check_policy 改造
# ============================================================

def test_policy_check_interrupts_on_update(monkeypatch):
    """_check_policy("update", state) 命中 REQUIRE_CONFIRMATION → interrupt 挂起 policy_confirm"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    state = {"intent": "update", "user_info": {}, "user_id": 1, "tenant_id": 1, "trace_id": "t1"}
    result = langgraph_flow._check_policy("update", state)

    # resume=True 默认 → 放行（返回 None）
    assert result is None
    assert len(spy.calls) == 1
    payload = spy.calls[0]
    assert payload["status"] == "waiting_confirm"
    assert payload["waiting_type"] == "policy_confirm"
    assert payload["error_code"] == "REQUIRE_CONFIRMATION"
    assert payload["data"]["waiting_type"] == "policy_confirm"
    assert payload["data"]["actions"] == ["confirm", "cancel"]


def test_policy_check_resume_confirm(monkeypatch):
    """interrupt resume=True → 返回 None（放行，不返回 denied）"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    spy.next_returns = [True]
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    state = {"intent": "update", "user_info": {}, "user_id": 1, "trace_id": "t1"}
    result = langgraph_flow._check_policy("update", state)
    assert result is None  # 放行


def test_policy_check_resume_cancel(monkeypatch):
    """interrupt resume=False → 返回 denied dict（不调用 ERP 写入）"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    spy.next_returns = [False]
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    state = {"intent": "update", "user_info": {}, "user_id": 1, "trace_id": "t1"}
    result = langgraph_flow._check_policy("update", state)
    assert result is not None
    assert result["status"] == "denied"
    assert result["error_code"] == "POLICY_REJECTED"


def test_policy_check_query_no_interrupt(monkeypatch):
    """_check_policy("query", state) → ALLOW，不 interrupt"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    state = {"intent": "query", "user_info": {}, "user_id": 1}
    result = langgraph_flow._check_policy("query", state)
    assert result is None
    assert len(spy.calls) == 0


def test_policy_check_outside_graph_returns_legacy_dict(monkeypatch):
    """不在 LangGraph 图栈内（直接调用）→ 退回原 waiting_confirm dict 行为"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    # _is_in_langgraph_context 默认返回 False（get_config 抛 RuntimeError）

    state = {"intent": "update", "user_info": {}, "user_id": 1}
    result = langgraph_flow._check_policy("update", state)
    assert result is not None
    assert result["status"] == "waiting_confirm"
    assert result["error_code"] == "REQUIRE_CONFIRMATION"
    assert len(spy.calls) == 0  # 未调 interrupt


# ============================================================
# Task 2：_maybe_request_approval（write_node 末尾 helper）
# ============================================================

@pytest.mark.asyncio
async def test_approval_helper_interrupts_after_write(monkeypatch):
    """write_node 末尾 + doc_type=purchase_order → 调 approval_tool.create_approval → interrupt"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    # monkeypatch approval_tool.create_approval
    from app.tools import approval_tool as approval_tool_module
    monkeypatch.setattr(
        approval_tool_module.approval_tool, "create_approval",
        AsyncMock(return_value={"status": "ok", "approval_id": "A1", "approval_level": 2,
                                "message": "审批已提交"}),
    )

    state = {"user_id": 1, "tenant_id": 1, "trace_id": "t1"}
    write_result = {"status": "ok", "doc_type": "purchase_order", "doc_id": "D1",
                    "doc_no": "PO1", "amount": 12000}
    final = await langgraph_flow._maybe_request_approval(state, write_result)

    # resume=True 默认 → 返回原 write_result（不动）
    assert final == write_result
    assert len(spy.calls) == 1
    payload = spy.calls[0]
    assert payload["status"] == "waiting_confirm"
    assert payload["waiting_type"] == "erp_approval"
    assert payload["error_code"] == "APPROVAL_PENDING"
    assert payload["data"]["actions"] == ["approve", "reject"]
    assert payload["data"]["doc_type"] == "purchase_order"
    assert payload["data"]["doc_no"] == "PO1"
    assert payload["data"]["amount"] == 12000
    assert payload["data"]["approval_level"] == 2


@pytest.mark.asyncio
async def test_approval_helper_resume_approve(monkeypatch):
    """interrupt resume="APPROVED" → approval_tool.approve 调用"""
    from app.orchestrator import langgraph_flow
    from app.tools import approval_tool as approval_tool_module

    spy = InterruptSpy()
    spy.next_returns = ["APPROVED"]
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)
    monkeypatch.setattr(
        approval_tool_module.approval_tool, "create_approval",
        AsyncMock(return_value={"status": "ok", "approval_id": "A1", "approval_level": 1}),
    )
    approve_spy = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(approval_tool_module.approval_tool, "approve", approve_spy)

    state = {"user_id": 1, "tenant_id": 1, "trace_id": "t1"}
    write_result = {"status": "ok", "doc_type": "purchase_order", "doc_id": "D1",
                    "doc_no": "PO1", "amount": 12000}
    await langgraph_flow._maybe_request_approval(state, write_result)

    approve_spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_approval_helper_resume_reject(monkeypatch):
    """interrupt resume="REJECTED" → approval_tool.reject 调用"""
    from app.orchestrator import langgraph_flow
    from app.tools import approval_tool as approval_tool_module

    spy = InterruptSpy()
    spy.next_returns = ["REJECTED"]
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)
    monkeypatch.setattr(
        approval_tool_module.approval_tool, "create_approval",
        AsyncMock(return_value={"status": "ok", "approval_id": "A1", "approval_level": 1}),
    )
    reject_spy = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(approval_tool_module.approval_tool, "reject", reject_spy)

    state = {"user_id": 1, "tenant_id": 1, "trace_id": "t1"}
    write_result = {"status": "ok", "doc_type": "purchase_order", "doc_id": "D1",
                    "doc_no": "PO1", "amount": 12000}
    await langgraph_flow._maybe_request_approval(state, write_result)

    reject_spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_approval_helper_skips_non_required_doc(monkeypatch):
    """doc_type 未命中审批配置 → 不调 approval_tool，不 interrupt"""
    from app.orchestrator import langgraph_flow
    from app.tools import approval_tool as approval_tool_module

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)
    create_spy = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(approval_tool_module.approval_tool, "create_approval", create_spy)

    state = {"user_id": 1, "tenant_id": 1, "trace_id": "t1"}
    write_result = {"status": "ok", "doc_type": "unrelated_doc", "doc_id": "D1",
                    "doc_no": "X1", "amount": 100}
    final = await langgraph_flow._maybe_request_approval(state, write_result)

    assert final == write_result  # 原样返回
    create_spy.assert_not_awaited()
    assert len(spy.calls) == 0


@pytest.mark.asyncio
async def test_approval_helper_outside_graph_returns_legacy(monkeypatch):
    """不在 LangGraph 图栈内 → 不调 interrupt，原样返回 write_result（兼容直接单元测试）"""
    from app.orchestrator import langgraph_flow
    from app.tools import approval_tool as approval_tool_module

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    # _is_in_langgraph_context 默认返回 False
    create_spy = AsyncMock(return_value={"status": "ok", "approval_id": "A1", "approval_level": 1})
    monkeypatch.setattr(approval_tool_module.approval_tool, "create_approval", create_spy)

    state = {"user_id": 1, "tenant_id": 1}
    write_result = {"status": "ok", "doc_type": "purchase_order", "doc_id": "D1",
                    "doc_no": "PO1", "amount": 12000}
    final = await langgraph_flow._maybe_request_approval(state, write_result)
    assert final == write_result
    assert len(spy.calls) == 0  # 未调 interrupt


# ============================================================
# Task 3：ota_node / business_trip_node interrupt wrapper
# ============================================================

@pytest.mark.asyncio
async def test_ota_node_interrupts_with_ota_confirm_type(monkeypatch):
    """ota_node 返回 waiting_confirm → interrupt 带 ota_confirm"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)
    # ota_draft_memory 等 Redis 操作 mock 干净
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "save_draft", AsyncMock(return_value=None))
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "clear_draft", AsyncMock(return_value=None))
    # monkeypatch handle_ota_trip：返回 waiting_confirm
    from app.orchestrator import capability_handlers
    monkeypatch.setattr(
        capability_handlers, "handle_ota_trip",
        AsyncMock(return_value=_capability_result(
            "waiting_confirm", {"request_id": "r-ota-1", "plan": {"leg": "L1"},
                                "options": [{"id": "O1"}], "leg_summaries": ["L1"]},
            capability="book_trip", message="已生成行程方案")),
    )

    state = {"user_input": "出差", "session_id": "s", "user_id": 1, "tenant_id": 1,
             "intent": "capability",
             "capability_request": {"capability": "book_trip"},
             "confirm": False, "trace_id": "t1"}
    out = await langgraph_flow.ota_node(state)

    assert out["result"]["status"] == "waiting_confirm"
    assert len(spy.calls) == 1
    payload = spy.calls[0]
    assert payload["waiting_type"] == "ota_confirm"
    assert payload["data"]["waiting_type"] == "ota_confirm"
    assert payload["data"]["request_id"] == "r-ota-1"
    assert payload["data"]["plan"] == {"leg": "L1"}


@pytest.mark.asyncio
async def test_business_trip_node_interrupts_with_trip_confirm_type(monkeypatch):
    """business_trip_node 返回 waiting_confirm → interrupt 带 business_trip_confirm"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    monkeypatch.setattr(langgraph_flow, "_is_in_langgraph_context", lambda: True)

    from app.orchestrator import capability_handlers
    monkeypatch.setattr(
        capability_handlers, "handle_business_trip",
        AsyncMock(return_value=_capability_result(
            "waiting_confirm", {"request_id": "r-trip-1", "preview": {"destination": "北京"}},
            capability="create_business_trip_request", message="请确认差旅")),
    )

    state = {"user_input": "申请出差", "session_id": "s", "user_id": 1, "tenant_id": 1,
             "intent": "capability",
             "capability_request": {"capability": "create_business_trip_request"},
             "confirm": False, "trace_id": "t1"}
    out = await langgraph_flow.business_trip_node(state)

    assert out["result"]["status"] == "waiting_confirm"
    assert len(spy.calls) == 1
    payload = spy.calls[0]
    assert payload["waiting_type"] == "business_trip_confirm"
    assert payload["data"]["waiting_type"] == "business_trip_confirm"
    assert payload["data"]["request_id"] == "r-trip-1"
    assert payload["data"]["preview"]["destination"] == "北京"


@pytest.mark.asyncio
async def test_ota_node_outside_graph_returns_legacy(monkeypatch):
    """不在 LangGraph 图栈内（直接单元测试）→ 跳过 interrupt wrapper，保留旧契约"""
    from app.orchestrator import langgraph_flow

    spy = InterruptSpy()
    monkeypatch.setattr(langgraph_flow, "interrupt", spy)
    # _is_in_langgraph_context 默认 False（直接调节点函数）
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "save_draft", AsyncMock(return_value=None))
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "clear_draft", AsyncMock(return_value=None))
    from app.orchestrator import capability_handlers
    monkeypatch.setattr(
        capability_handlers, "handle_ota_trip",
        AsyncMock(return_value=_capability_result(
            "waiting_confirm", {"request_id": "r-1"}, capability="book_trip")),
    )

    state = {"user_input": "出差", "session_id": "s", "user_id": 1, "tenant_id": 1,
             "intent": "capability",
             "capability_request": {"capability": "book_trip"},
             "confirm": False, "trace_id": "t1"}
    out = await langgraph_flow.ota_node(state)
    assert out["result"]["status"] == "waiting_confirm"
    assert len(spy.calls) == 0  # 未调 interrupt


# ============================================================
# Task 4：回归 Phase 1 OTA 补参 interrupt
# ============================================================

@pytest.mark.asyncio
async def test_phase1_ota_interrupt_regression(monkeypatch):
    """Phase 1 OTA 补参路径行为不变（interrupt spy 不被新的 _check_policy 改造破坏）。

    基础设施 mock 由 autouse mock_infra 覆盖：session_memory / ota_draft_memory / permission snapshot。
    """
    from langgraph.checkpoint.memory import MemorySaver
    from app.orchestrator import langgraph_flow

    _fake_permission_snapshot(monkeypatch)

    langgraph_flow._compiled_graph = None
    graph = langgraph_flow.build_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t-regress"}}

    state = {
        "user_input": "北京",
        "session_id": "s-regress",
        "user_id": 1, "tenant_id": 1,
        "intent": "need_input",
        "capability_request": {
            "capability": "book_train",
            "entities": {"from_station": "北京"},
        },
    }

    out = await graph.ainvoke(state, config=cfg)
    interrupts = out.get("__interrupt__")
    assert interrupts, "Phase 1 OTA 补参仍应挂起"
    payload = interrupts[0].value
    assert payload["status"] == "need_input"
    assert payload["capability"] == "book_train"


# ============================================================
# Task 5：execute_plan_node 多任务路径不变（不强制 interrupt）
# ============================================================

def test_execute_plan_node_policy_path_unchanged():
    """evaluate_policy 行为不变（Phase 3 不动 execute_plan_node 多任务路径）。"""
    from app.policy.engine import PolicyDecision, evaluate_policy

    assert evaluate_policy("update") == PolicyDecision.REQUIRE_CONFIRMATION
    assert evaluate_policy("query") == PolicyDecision.ALLOW
    assert evaluate_policy("create") == PolicyDecision.ALLOW
    assert evaluate_policy("knowledge") == PolicyDecision.ALLOW


# ============================================================
# Task 6：Orchestrator 4 种 waiting_type 统一识别
# ============================================================

def test_resolve_waiting_recognizes_all_four_types():
    """resolve_waiting 能从 4 种 waiting_type 反向构造 payload"""
    from app.services.approval_gateway import resolve_waiting, WaitingType

    for wt, expected in [
        ("ota_confirm", WaitingType.OTA_CONFIRM),
        ("business_trip_confirm", WaitingType.BUSINESS_TRIP_CONFIRM),
        ("policy_confirm", WaitingType.POLICY_CONFIRM),
        ("erp_approval", WaitingType.ERP_APPROVAL),
    ]:
        interrupt_value = {
            "status": "waiting_confirm",
            "waiting_type": wt,
            "message": f"等待 {wt}",
            "error_code": "TEST",
            "data": {"request_id": f"r-{wt}", "waiting_type": wt,
                     "actions": ["confirm", "cancel"]},
        }
        fake_interrupt = type("I", (), {"value": interrupt_value})()
        state = {"__interrupt__": [fake_interrupt]}
        payload = resolve_waiting(state)
        assert payload is not None
        assert payload.waiting_type == expected
        assert payload.approval_id == f"r-{wt}"