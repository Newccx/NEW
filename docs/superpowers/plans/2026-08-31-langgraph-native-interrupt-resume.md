# LangGraph 原生 interrupt/resume 改造（Phase 1 P0 MVP）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 OTA 商旅「缺参 → `return need_input`」的模拟暂停，升级为 LangGraph 原生 `interrupt()` / `Command(resume=...)` 真暂停恢复，让用户补充参数时不再重跑 `security_check → save_user_message → classify_intent → capability_permission`，从挂起点直接续跑。

**Architecture:** 引入 `MemorySaver` Checkpointer + `thread_id = session_id`；在 `need_input_node` 的 OTA 路径用 `interrupt()` 挂起并循环填空；`Orchestrator.process()` 通过 `aget_state` 自动检测挂起点，用 `Command(resume=...)` 恢复；`__interrupt__` 返回值被转换成原 `status="need_input"` 结果，**前端契约不变**。

**Tech Stack:** LangGraph 1.2.11（`interrupt`/`Command`/`MemorySaver`/`aget_state` 均已验证可用）、FastAPI、Redis（ota_draft_memory）。

## Global Constraints

- 所有注释、日志、输出使用中文（CLAUDE.md §5）。
- 前端契约不变：`/query` 与 `/query/stream` 返回的 `result` 结构仍为 `{status, capability, message, data, trace_id}`，`need_input` 时 `status="need_input"`。
- 非 OTA 的 `need_input` 路径**保持原样**（仍 `return need_input`），本次只改 OTA 路径，缩小爆炸半径。
- 确定性优先：resume 判定用确定性代码（`_looks_like_field_fill` + `aget_state`），不引入 LLM。
- 单测不依赖真实 Redis/MySQL，沿用 `monkeypatch` 替换存储层。

---

## 文件结构

- **修改** `app/orchestrator/langgraph_flow.py`：`build_graph(checkpointer=None)` 编译带 checkpointer；`need_input_node` OTA 路径改用 `interrupt()` 循环；新增 `_ota_interrupt_loop()`；`get_graph()` 用 MemorySaver；`need_input_node` 的条件路由（OTA 填满 → ota_node，否则 → save_history）。
- **修改** `app/orchestrator/orchestrator.py`：`process()` 传 `config`（thread_id）、`aget_state` 自动检测 resume、`Command(resume=...)`、处理 `__interrupt__` 返回值。
- **新增测试** `tests/test_native_interrupt_resume.py`：验证挂起、恢复、不重跑 classify/permission、前端契约不变。
- **回归**：`tests/test_langgraph_flow.py`、`tests/test_query_api.py`、`tests/test_ota_draft_memory.py`、`tests/test_ota_keyword_routing.py`、`tests/test_frontend_chat_contract.py` 等须全绿。

---

### Task 1: build_graph / get_graph 接入 MemorySaver

**Files:**
- Modify: `app/orchestrator/langgraph_flow.py:1731-1846`（`build_graph` / `get_graph`）

**Interfaces:**
- Consumes: `from langgraph.checkpoint.memory import MemorySaver`
- Produces: `build_graph(checkpointer=None) -> CompiledGraph`；`get_graph() -> CompiledGraph`（单例，带 MemorySaver）

- [ ] **Step 1: 写失败测试**（验证编译后的图带 checkpointer）

```python
# tests/test_native_interrupt_resume.py
import pytest
from app.orchestrator import langgraph_flow


@pytest.fixture(autouse=True)
def reset_graph():
    langgraph_flow._compiled_graph = None
    yield
    langgraph_flow._compiled_graph = None


def test_build_graph_has_checkpointer():
    g = langgraph_flow.build_graph()
    assert g.checkpointer is not None


def test_get_graph_returns_checkpointed_singleton():
    g = langgraph_flow.get_graph()
    assert g.checkpointer is not None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_native_interrupt_resume.py -v`
Expected: FAIL（`checkpointer is None`）

- [ ] **Step 3: 实现最小改动**

```python
# langgraph_flow.py 顶部 import 增加
from langgraph.checkpoint.memory import MemorySaver

# build_graph 签名与返回（原 line 1731 / 1834）
def build_graph(checkpointer=None):
    g = StateGraph(AgentState)
    ...  # 原有节点与边不变
    return g.compile(checkpointer=checkpointer or MemorySaver())

# get_graph（原 line 1841-1846）
def get_graph():
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = build_graph(checkpointer=MemorySaver())
    return _compiled_graph
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_native_interrupt_resume.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/orchestrator/langgraph_flow.py tests/test_native_interrupt_resume.py
git commit -m "feat: LangGraph 编译接入 MemorySaver checkpointer"
```

---

### Task 2: Orchestrator 传 thread_id config + 处理 __interrupt__

**Files:**
- Modify: `app/orchestrator/orchestrator.py:66-143`（`process`）

**Interfaces:**
- Consumes: `from langgraph.types import Command`
- Produces: `process()` 内部 `config = {"configurable": {"thread_id": session_id}}`；`ainvoke(state, config=config)`；`__interrupt__` → 直接返回 `out["__interrupt__"][0].value`

- [ ] **Step 1: 写失败测试**（图挂起时 `process` 返回 need_input 结果而非空 result）

```python
# tests/test_native_interrupt_resume.py 追加
import asyncio
from types import SimpleNamespace
from app.orchestrator.orchestrator import Orchestrator


async def test_process_surfaces_interrupt_as_need_input(monkeypatch):
    # 让 classify 直接产出 OTA book_train 空 entities → need_input_node 挂起
    from app.services.permission_snapshot_service import permission_snapshot_service

    async def fake_snapshot(user_id):
        return SimpleNamespace(
            user_id=user_id, username="t", real_name="t",
            is_super_admin=False, roles=[], permission_codes=[],
            warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[],
        )
    monkeypatch.setattr(permission_snapshot_service, "get", fake_snapshot)

    from app.agent.llm_client import llm_client
    async def fake_chat(prompt):
        return '{"capability":"book_train","entities":{}}'
    monkeypatch.setattr(llm_client, "chat", fake_chat)

    orch = Orchestrator()
    result = await orch.process(
        user_input="帮我订明天去上海的高铁", session_id="s1",
        user_id=1, tenant_id=1,
    )
    assert result["status"] == "need_input"
    assert result["capability"] == "book_train"
```

- [ ] **Step 2: 跑测试确认失败**（当前返回 `EMPTY_RESULT` 或 status 不是 need_input）

Run: `python -m pytest tests/test_native_interrupt_resume.py::test_process_surfaces_interrupt_as_need_input -v`
Expected: FAIL

- [ ] **Step 3: 实现最小改动**

```python
# orchestrator.py 顶部 import 增加
from langgraph.types import Command

# process() 内（原 line 112-133 附近）
thread_id = session_id
config = {"configurable": {"thread_id": thread_id}}
# ... 组装 state（不变） ...
try:
    final_state = await self.graph.ainvoke(state, config=config)
    # 图挂起：把 interrupt 值（已是 {status, capability, message, data, trace_id}）作为结果返回
    interrupts = final_state.get("__interrupt__")
    if interrupts:
        return interrupts[0].value
    result = final_state.get("result") or {
        "status": "error", "message": "编排执行未返回结果", "error_code": "EMPTY_RESULT",
    }
    ...
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_native_interrupt_resume.py::test_process_surfaces_interrupt_as_need_input -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/orchestrator/orchestrator.py tests/test_native_interrupt_resume.py
git commit -m "feat: Orchestrator 传 thread_id 并透出 interrupt 挂起结果"
```

---

### Task 3: need_input_node OTA 路径改 interrupt 循环 + 条件路由

**Files:**
- Modify: `app/orchestrator/langgraph_flow.py:477-525`（`need_input_node`）、`:1828-1832`（need_input_node 路由）
- Add: `_ota_interrupt_loop()` 函数

**Interfaces:**
- Consumes: `from langgraph.types import interrupt`；`_ota_missing_fields`；`ota_draft_memory.save_draft/clear_draft`；`_compose_user_input_from_draft`
- Produces: `_ota_interrupt_loop(state, capability, entities, session_id) -> dict`；`route_after_need_input(state) -> str`（`"ota_node"` 或 `"save_history"`）

- [ ] **Step 1: 写失败测试**（挂起后 resume 不重跑 classify）

```python
# tests/test_native_interrupt_resume.py 追加
async def test_resume_continues_without_reclassify(monkeypatch):
    from app.orchestrator import langgraph_flow
    calls = []
    orig_classify = langgraph_flow.classify_intent

    async def spy_classify(state):
        calls.append("classify")
        return await orig_classify(state)
    monkeypatch.setattr(langgraph_flow, "classify_intent", spy_classify)

    from app.services.permission_snapshot_service import permission_snapshot_service
    async def fake_snapshot(user_id):
        return SimpleNamespace(user_id=user_id, username="t", real_name="t",
            is_super_admin=False, roles=[], permission_codes=[],
            warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[])
    monkeypatch.setattr(permission_snapshot_service, "get", fake_snapshot)

    from app.agent.llm_client import llm_client
    async def fake_chat(prompt):
        return '{"capability":"book_train","entities":{}}'
    monkeypatch.setattr(llm_client, "chat", fake_chat)

    orch = Orchestrator()
    cfg = {"configurable": {"thread_id": "s2"}}
    r1 = await orch.process(user_input="订高铁", session_id="s2", user_id=1, tenant_id=1)
    assert r1["status"] == "need_input"
    calls_before = len(calls)  # 首轮已 classify 一次

    # 补参恢复：不应再次进入 classify_intent
    from langgraph.types import Command
    out = await orch.graph.ainvoke(Command(resume="北京"), config=cfg)
    assert len(calls) == calls_before  # 未重跑 classify
```

- [ ] **Step 2: 跑测试确认失败**（resume 前 `aget_state` 检测不到挂起点）

Run: `python -m pytest tests/test_native_interrupt_resume.py::test_resume_continues_without_reclassify -v`
Expected: FAIL

- [ ] **Step 3: 实现 `_ota_interrupt_loop` 与 `need_input_node` 改造**

```python
# langgraph_flow.py 顶部 import 增加
from langgraph.types import interrupt

async def need_input_node(state: AgentState) -> dict:
    """OTA 缺参走原生 interrupt 循环；非 OTA 保留原有 return need_input。"""
    request = state.get("capability_request") or {}
    capability = request.get("capability", "need_input")
    entities = dict(request.get("entities") or {})
    session_id = state.get("session_id", "")

    if capability in _OTA_REQUIRED_FIELDS:
        return await _ota_interrupt_loop(state, capability, entities, session_id)

    missing_fields = request.get("missing_fields", [])
    result = CapabilityResult(
        status="need_input", capability=capability,
        message="请补充必要的业务信息后再试",
        data={"missing_fields": missing_fields}, trace_id=state.get("trace_id"),
    )
    return {"result": result.model_dump(), "agent_name": "capability_router"}


async def _ota_interrupt_loop(state, capability, entities, session_id):
    """OTA 缺参挂起循环：interrupt 等待补充 → resume 后填入缺失字段 → 填满后路由 ota_node。"""
    while True:
        missing = _ota_missing_fields(capability, entities)
        if not missing:
            # 填满：合成完整 user_input，清草稿，路由到 ota_node 真正出方案
            await ota_draft_memory.clear_draft(session_id)
            composed = _compose_user_input_from_draft(
                {"capability": capability, "entities": entities}, "",
            )
            request = CapabilityRequest(capability=capability, entities=entities)
            return {
                "intent": "capability",
                "capability_request": request.model_dump(),
                "user_input": composed,
            }

        if session_id:
            await ota_draft_memory.save_draft(session_id, capability, entities, missing)
        labels = "、".join(item["label"] for item in missing)
        payload = {
            "status": "need_input", "capability": capability,
            "message": f"请补充：{labels}",
            "data": {"missing_fields": missing},
            "trace_id": state.get("trace_id"),
        }
        answer = interrupt(payload)  # 原生挂起；resume 后返回用户补充
        entities[missing[0]["field"]] = (answer or "").strip()
```

- [ ] **Step 4: 改造 `need_input_node` 的条件路由**

```python
# 原 line 1828-1830：把 need_input_node 从「→ save_history」循环中移除
for node in ("data_node", "knowledge_node", "report_node", "write_node",
             "conversation_node", "profile_node", "profile_capability_node",
             "time_node", "weather_node", "task_plan_node", "task_create_node",
             "order_workflow_node", "my_orders_node", "business_trip_node",
             "ota_node", "unavailable_capability_node", "plan_capabilities"):
    g.add_edge(node, "save_history")

# 新增：need_input_node 条件路由（OTA 填满 → ota_node；否则 → save_history）
g.add_conditional_edges(
    "need_input_node",
    route_after_need_input,
    {"ota_node": "ota_node", "save_history": "save_history"},
)


def route_after_need_input(state: AgentState) -> str:
    """need_input_node 之后：OTA 已填满（intent=capability）路由到 ota_node，否则落库。"""
    request = _capability_request(state)
    if request is not None and request.capability in _OTA_REQUIRED_FIELDS \
            and state.get("intent") == "capability":
        return "ota_node"
    return "save_history"
```

- [ ] **Step 5: 跑测试确认通过**

Run: `python -m pytest tests/test_native_interrupt_resume.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add app/orchestrator/langgraph_flow.py tests/test_native_interrupt_resume.py
git commit -m "feat: need_input_node OTA 路径改原生 interrupt 循环"
```

---

### Task 4: Orchestrator 自动检测 resume

**Files:**
- Modify: `app/orchestrator/orchestrator.py`（`process` 起始处 + `_should_resume`）

**Interfaces:**
- Consumes: `from app.orchestrator.langgraph_flow import _looks_like_field_fill`
- Produces: `_should_resume(config, user_input) -> bool`；`process()` 在 resume 时用 `Command(resume=user_input)`

- [ ] **Step 1: 写失败测试**（同 session 第二句短输入自动走 resume，不重跑 classify）

```python
# tests/test_native_interrupt_resume.py 追加
async def test_process_auto_resume_on_field_fill(monkeypatch):
    from app.orchestrator import langgraph_flow
    calls = []
    orig = langgraph_flow.classify_intent
    async def spy(state):
        calls.append("classify")
        return await orig(state)
    monkeypatch.setattr(langgraph_flow, "classify_intent", spy)

    from app.services.permission_snapshot_service import permission_snapshot_service
    async def fake_snapshot(user_id):
        return SimpleNamespace(user_id=user_id, username="t", real_name="t",
            is_super_admin=False, roles=[], permission_codes=[],
            warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[])
    monkeypatch.setattr(permission_snapshot_service, "get", fake_snapshot)
    from app.agent.llm_client import llm_client
    async def fake_chat(prompt):
        return '{"capability":"book_train","entities":{}}'
    monkeypatch.setattr(llm_client, "chat", fake_chat)

    orch = Orchestrator()
    r1 = await orch.process(user_input="订高铁", session_id="s3", user_id=1, tenant_id=1)
    assert r1["status"] == "need_input"
    n1 = len(calls)
    # 第二句短输入 → 自动 resume，不重跑 classify
    r2 = await orch.process(user_input="北京", session_id="s3", user_id=1, tenant_id=1)
    assert len(calls) == n1
```

- [ ] **Step 2: 跑测试确认失败**（当前第二句会走全新 classify）

Run: `python -m pytest tests/test_native_interrupt_resume.py::test_process_auto_resume_on_field_fill -v`
Expected: FAIL

- [ ] **Step 3: 实现 resume 自动检测**

```python
# orchestrator.py import 增加
from app.orchestrator.langgraph_flow import _looks_like_field_fill

# process() 内（组装 state 前）
thread_id = session_id
config = {"configurable": {"thread_id": thread_id}}

if await self._should_resume(config, user_input):
    final_state = await self.graph.ainvoke(Command(resume=user_input), config=config)
else:
    state = { ... 原组装 ... }
    final_state = await self.graph.ainvoke(state, config=config)

interrupts = final_state.get("__interrupt__")
if interrupts:
    return interrupts[0].value
result = final_state.get("result") or { ... }

# 新增私有方法
async def _should_resume(self, config: dict, user_input: str) -> bool:
    """短输入且当前线程存在挂起点时，判定为补参续答。"""
    if not _looks_like_field_fill(user_input):
        return False
    try:
        snapshot = await self.graph.aget_state(config)
    except Exception:
        return False
    return bool(snapshot.tasks and any(getattr(t, "interrupts", None) for t in snapshot.tasks))
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_native_interrupt_resume.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add app/orchestrator/orchestrator.py tests/test_native_interrupt_resume.py
git commit -m "feat: Orchestrator 自动检测挂起点并 Command(resume) 恢复"
```

---

### Task 5: 全量回归验证

- [ ] **Step 1: 跑相关测试套件**

Run: `python -m pytest tests/test_langgraph_flow.py tests/test_ota_draft_memory.py tests/test_ota_keyword_routing.py tests/test_ota_coordinator_client.py tests/test_query_api.py tests/test_frontend_chat_contract.py tests/test_query_stream_contract.py tests/test_capability_routing.py tests/test_trip_orchestrator.py -v`
Expected: 全绿（无回归）

- [ ] **Step 2: 若有失败，按失败点修复（不跳过）**

- [ ] **Step 3: 提交最终修正**

```bash
git add -A
git commit -m "test: 原生 interrupt/resume 回归验证"
```

---

## 自审

**1. Spec 覆盖：** 源报告 Phase 1 四件事（Checkpointer / thread_id / interrupt / resume 不重跑全图）→ Task 1/2/3/4 全覆盖；「前端契约不变」→ Task 2 的 `__interrupt__` 转 result 保证。

**2. Placeholder 扫描：** 无 TBD/TODO；所有代码步骤含完整代码。

**3. 类型一致性：** `_ota_interrupt_loop` 返回 `{"intent","capability_request","user_input"}`，与 `route_after_need_input` 检查 `intent=="capability"` 一致；`_should_resume` 依赖 `_looks_like_field_fill`（已存在于 langgraph_flow）。

**已知取舍（需知晓）：**
- MVP 用 `MemorySaver`（进程内存）：服务重启后挂起点丢失，此时 `_should_resume` 因 `aget_state` 无挂起点返回 False，回退到原有 classify 补参路径（优雅降级）。
- 非 OTA `need_input` 仍走原 `return need_input`，未本次改造。
- 「一句补多参」仍按 `missing[0]` 逐个填（与现状一致），Slot Extractor 留待 Phase 2。
