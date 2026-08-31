"""LangGraph 原生 interrupt/resume 改造测试

验证：
1. 编译后的图带 checkpointer
2. OTA 补字段轮（intent="need_input"）时图挂起（ainvoke 返回 __interrupt__）
3. Command(resume) 恢复时不重跑 classify_intent / security_check / capability_permission
4. Orchestrator.process 检测挂起并 resume，透出 need_input 结果（前端契约不变）

不依赖真实 Redis/MySQL，用 monkeypatch 替换存储层。
"""

from types import SimpleNamespace

import pytest

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.orchestrator import langgraph_flow
from app.memory import session_memory as session_memory_module


# ─────────────────────────── 基础设施 mock ───────────────────────────

class FakeSessionMemory:
    async def add_message(self, *args, **kwargs):
        pass

    async def get_messages(self, *args, **kwargs):
        return []

    async def get_context(self, *args, **kwargs):
        return {}

    async def update_context(self, *args, **kwargs):
        pass


class FakeTaskMemory:
    async def save_task(self, *args, **kwargs):
        return True


class FakeMemoryExtractor:
    async def should_extract(self, messages):
        return False


class FakeAuditLogger:
    async def log(self, *args, **kwargs):
        pass


@pytest.fixture(autouse=True)
def mock_infra(monkeypatch):
    """替换外部基础设施依赖，并清理图单例。"""
    monkeypatch.setattr(langgraph_flow, "session_memory", FakeSessionMemory())
    monkeypatch.setattr(langgraph_flow, "task_memory", FakeTaskMemory())
    monkeypatch.setattr(langgraph_flow, "memory_extractor", FakeMemoryExtractor())
    monkeypatch.setattr(langgraph_flow, "audit_logger", FakeAuditLogger())
    # ota_draft_memory 的 Redis 操作替换为无操作（中断恢复测试不关注草稿持久化）
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "save_draft",
                        _noop_async)
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "clear_draft",
                        _noop_async)
    monkeypatch.setattr(langgraph_flow.ota_draft_memory, "load_draft",
                        _noop_async_return_none)
    # orchestrator.process 局部 import 的会话存储函数，避免真实 Redis
    monkeypatch.setattr(session_memory_module, "get_messages",
                        _noop_get_messages)
    monkeypatch.setattr(session_memory_module, "get_context",
                        _noop_get_context)
    langgraph_flow._compiled_graph = None


async def _noop_get_messages(session_id):
    return []


async def _noop_get_context(session_id):
    return {}


async def _noop_async(*args, **kwargs):
    return None


async def _noop_async_return_none(*args, **kwargs):
    return None


def _fake_permission_snapshot(monkeypatch):
    from app.services.permission_snapshot_service import permission_snapshot_service

    async def fake_snapshot(user_id):
        return SimpleNamespace(
            user_id=user_id, username="t", real_name="t",
            is_super_admin=False, roles=[], permission_codes=[],
            warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[],
        )

    monkeypatch.setattr(permission_snapshot_service, "get", fake_snapshot)


# 补字段轮 state：classify_intent 已把用户补充填入草稿，置 intent="need_input"
def _fill_turn_state(session_id: str) -> dict:
    return {
        "user_input": "北京",
        "session_id": session_id,
        "user_id": 1,
        "tenant_id": 1,
        "intent": "need_input",
        "capability_request": {
            "capability": "book_train",
            "entities": {"from_station": "北京"},
        },
    }


# ─────────────────────────── Task 1 ───────────────────────────

def test_build_graph_default_has_no_checkpointer():
    """默认 build_graph() 不带 checkpointer，保持旧行为（直接 ainvoke 无需 config）。"""
    g = langgraph_flow.build_graph()
    assert g.checkpointer is None


def test_build_graph_opt_in_checkpointer():
    from langgraph.checkpoint.memory import MemorySaver
    g = langgraph_flow.build_graph(checkpointer=MemorySaver())
    assert g.checkpointer is not None


def test_route_after_capability_permission_sends_need_input_to_interrupt():
    """intent="need_input" 的补字段轮应路由到 need_input_node（挂起补参）。"""
    state = {"intent": "need_input", "capability_request": {
        "capability": "book_train", "entities": {"from_station": "北京"},
    }}
    assert langgraph_flow.route_after_capability_permission(state) == "need_input_node"


# ─────────────────────────── Task 3：图挂起 / 恢复 ───────────────────────────

@pytest.mark.asyncio
async def test_fill_turn_interrupts_graph(monkeypatch):
    """OTA 补字段轮（intent="need_input"）时，图 ainvoke 返回 __interrupt__。"""
    _fake_permission_snapshot(monkeypatch)
    graph = langgraph_flow.build_graph(checkpointer=MemorySaver())

    out = await graph.ainvoke(
        _fill_turn_state("s1"),
        config={"configurable": {"thread_id": "t1"}},
    )
    interrupts = out.get("__interrupt__")
    assert interrupts, "缺参应触发 interrupt 挂起"
    payload = interrupts[0].value
    assert payload["status"] == "need_input"
    assert payload["capability"] == "book_train"
    assert payload["data"]["missing_fields"]  # 有结构化缺失字段


@pytest.mark.asyncio
async def test_resume_does_not_rerun_classify(monkeypatch):
    """Command(resume) 恢复时不重跑 classify_intent。"""
    _fake_permission_snapshot(monkeypatch)
    calls = []
    orig = langgraph_flow.classify_intent

    async def spy(state):
        calls.append("classify")
        return await orig(state)

    monkeypatch.setattr(langgraph_flow, "classify_intent", spy)
    graph = langgraph_flow.build_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t2"}}

    out = await graph.ainvoke(_fill_turn_state("s2"), config=cfg)
    assert out.get("__interrupt__")
    n_after_first = len(calls)
    assert n_after_first == 1  # 首轮 classify 一次

    # 恢复：填入「深圳」，不应再次进入 classify_intent
    out2 = await graph.ainvoke(Command(resume="深圳"), config=cfg)
    assert len(calls) == n_after_first  # 未重跑 classify
    # 仍缺 date → 再次挂起
    assert out2.get("__interrupt__")


# ─────────────────────────── Task 4：Orchestrator 层 ───────────────────────────

@pytest.mark.asyncio
async def test_has_pending_interrupt_detection(monkeypatch):
    """_has_pending_interrupt 正确区分「无挂起」与「挂起中」。"""
    _fake_permission_snapshot(monkeypatch)
    from app.orchestrator.orchestrator import Orchestrator

    orch = Orchestrator()
    cfg = {"configurable": {"thread_id": "t3"}}
    assert await orch._has_pending_interrupt(cfg) is False  # 空 thread

    await orch.graph.ainvoke(_fill_turn_state("s3"), config=cfg)
    assert await orch._has_pending_interrupt(cfg) is True  # 已挂起


@pytest.mark.asyncio
async def test_process_resumes_pending_interrupt_and_surfaces_need_input(monkeypatch):
    """同 session 已有挂起时，process 用 Command(resume) 原地继续，不重跑 classify。"""
    _fake_permission_snapshot(monkeypatch)
    calls = []
    orig = langgraph_flow.classify_intent

    async def spy(state):
        calls.append("classify")
        return await orig(state)

    monkeypatch.setattr(langgraph_flow, "classify_intent", spy)

    from app.orchestrator.orchestrator import Orchestrator
    orch = Orchestrator()

    # 先造一个挂起的 interrupt（模拟上一轮 OTA 补字段挂起）
    cfg = {"configurable": {"thread_id": "s4"}}
    await orch.graph.ainvoke(_fill_turn_state("s4"), config=cfg)
    n_after_setup = len(calls)
    assert n_after_setup == 1

    # process 补参 → 应 resume，不重跑 classify，透出 need_input
    result = await orch.process(user_input="深圳", session_id="s4", user_id=1, tenant_id=1)
    assert len(calls) == n_after_setup  # 未重跑 classify
    assert result["status"] == "need_input"
    assert result["capability"] == "book_train"
