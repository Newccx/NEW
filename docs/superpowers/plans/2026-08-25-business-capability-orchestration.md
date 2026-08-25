# 业务能力编排与权限实时校验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将企业 AI 从通用 SQL 路由升级为可校验的业务能力编排，并使权限、订单审批与内部差旅申请能得到可信、可追踪的结果。

**Architecture:** LLM 只输出经过 Pydantic 校验的能力请求和实体；能力注册表决定处理器、是否需要确认和权限要求。所有处理器在执行时实时加载权限快照；订单审批使用专用仓储查询，单能力直达，只有多能力请求才构造任务计划。

**Tech Stack:** Python 3.12、FastAPI、LangGraph、Pydantic、SQLAlchemy Async、MySQL、Redis、pytest。

**Spec:** `docs/superpowers/specs/2026-08-25-business-capability-orchestration-design.md`

## Global Constraints

- LLM 不得生成或执行未注册的能力、SQL、权限结论或写操作。
- JWT 只用于认证；权限和数据范围必须在执行时实时从 MySQL 读取。
- 任何写操作都先返回 `waiting_confirm` 预览，确认后才落库。
- 所有业务拒绝均通过 SSE `result` 事件返回；只有认证失败返回 HTTP 401。
- 只使用中文日志、错误信息和测试说明。
- 保留现有 `query/create/update/report/knowledge` 接口兼容层，分阶段迁移。

---

## 文件结构

| 文件 | 责任 |
|---|---|
| `app/orchestrator/capability_schema.py` | 能力请求、执行结果、缺参和确认的 Pydantic 模型 |
| `app/orchestrator/capability_registry.py` | 能力白名单、处理器和策略元数据的唯一来源 |
| `app/services/permission_snapshot_service.py` | 实时加载用户、角色、功能权限和数据范围 |
| `app/services/order_workflow_service.py` | 使用真实审批表字段查询订单审批状态与处理人 |
| `app/services/business_trip_service.py` | 内部差旅申请预览、确认和创建 |
| `app/orchestrator/langgraph_flow.py` | 能力识别、路由、单能力执行和多能力计划入口 |
| `app/orchestrator/query_understanding.py` | 仅按能力数量与依赖判断是否需要规划 |
| `app/orchestrator/plan_schema.py` / `task_executor.py` | 计划步骤改为能力 ID，并分发到注册处理器 |
| `app/runtime/engine.py` | 将步骤存储主键改为任务命名空间内唯一 |
| `scripts/migrate_capability_orchestration.sql` | 迁移 `task_steps` 主键及创建差旅申请表 |
| `tests/test_*` | 合约、权限、订单审批、差旅、流式和迁移回归测试 |

### Task 1: 固化真实审批表映射与测试夹具

**Files:**
- Create: `tests/fixtures/workflow_schema.py`
- Create: `tests/test_order_workflow_schema.py`
- Modify: `scripts/init_full_schema.sql`
- Modify: `docs/superpowers/specs/2026-08-25-business-capability-orchestration-design.md`

**Interfaces:**
- Produces: `OrderWorkflowTableMap`，包含销售订单号字段、审批实例关联字段、审批节点字段、待办处理人字段和审批日志字段。
- Consumes: 生产 MySQL 的 `SHOW CREATE TABLE` 只读结果。

- [ ] **Step 1: 写失败测试，要求映射包含所有必要字段。**

```python
def test_sales_order_workflow_map_has_real_join_columns():
    mapping = OrderWorkflowTableMap.load()
    assert mapping.order_no_column
    assert mapping.instance_order_fk
    assert mapping.current_node_column
    assert mapping.assignee_column
```

- [ ] **Step 2: 在 Ubuntu 生产库执行只读 schema 勘察。**

运行：`SHOW CREATE TABLE` 查询销售订单、审批实例、审批节点/待办和审批日志的表结构；将结果写入部署审计记录，不输出数据库凭据。

预期：确定真实表名和字段，禁止把 `biz_no` 写入任何映射。

- [ ] **Step 3: 实现显式表映射和初始化 schema 注释。**

```python
@dataclass(frozen=True)
class OrderWorkflowTableMap:
    order_table: str
    order_no_column: str
    approval_instance_table: str
    instance_order_fk: str
    current_node_column: str
    assignee_column: str
```

- [ ] **Step 4: 验证测试通过并提交。**

运行：`pytest tests/test_order_workflow_schema.py -q`

提交：`git commit -m "test: 固化订单审批表映射"`

### Task 2: 实时权限快照服务

**Files:**
- Create: `app/services/permission_snapshot_service.py`
- Create: `tests/test_permission_snapshot_service.py`
- Modify: `app/security/auth_service.py`
- Modify: `app/orchestrator/langgraph_flow.py`

**Interfaces:**
- Produces: `PermissionSnapshot(user_id, username, real_name, is_super_admin, roles, permission_codes, warehouse_ids, region_ids, customer_ids, product_ids)`。
- Consumes: `user_id: int`。

- [ ] **Step 1: 写失败测试，区分超级管理员和范围受限管理员。**

```python
@pytest.mark.asyncio
async def test_snapshot_for_admin5_uses_database_scopes(snapshot_service):
    snapshot = await snapshot_service.get(12)
    assert snapshot.is_super_admin is False
    assert snapshot.warehouse_ids == [5, 6]
    assert "ROLE_ADMIN" in snapshot.roles

@pytest.mark.asyncio
async def test_snapshot_for_root_is_unrestricted(snapshot_service):
    snapshot = await snapshot_service.get(1)
    assert snapshot.is_super_admin is True
    assert snapshot.permission_codes is None
```

- [ ] **Step 2: 运行测试确认当前缺少服务。**

运行：`pytest tests/test_permission_snapshot_service.py -q`

预期：失败原因是 `PermissionSnapshotService` 不存在。

- [ ] **Step 3: 实现单次实时快照查询。**

```python
class PermissionSnapshotService:
    async def get(self, user_id: int) -> PermissionSnapshot:
        user = (await execute_query(
            "SELECT id, username, real_name, is_super_admin FROM sys_user "
            "WHERE id = :uid AND deleted = 0", {"uid": user_id}
        ))[0]
        roles = await auth_service.get_user_roles(user_id)
        permission_codes = await auth_service.get_user_permission_codes(user_id)
        scopes = await auth_service.get_user_permissions(user_id)
        return PermissionSnapshot(
            user_id=user["id"], username=user["username"],
            real_name=user["real_name"],
            is_super_admin=bool(user["is_super_admin"]), roles=roles,
            permission_codes=permission_codes, **scopes,
        )
```

`auth_service` 保留登录时 JWT 装配逻辑，但 `profile` 和业务能力执行一律调用该服务。

- [ ] **Step 4: 运行服务测试和现有授权测试。**

运行：`pytest tests/test_permission_snapshot_service.py tests/test_row_level_security.py tests/test_write_agent_permission.py -q`

- [ ] **Step 5: 提交。**

提交：`git commit -m "feat: 增加实时权限快照"`

### Task 3: 能力请求协议与注册表

**Files:**
- Create: `app/orchestrator/capability_schema.py`
- Create: `app/orchestrator/capability_registry.py`
- Create: `tests/test_capability_registry.py`
- Modify: `app/orchestrator/planner.py`
- Modify: `app/orchestrator/plan_schema.py`

**Interfaces:**
- Produces: `CapabilityRequest`, `CapabilityResult`, `CapabilityDefinition`。
- Consumes: LLM JSON 和 `PermissionSnapshot`。

- [ ] **Step 1: 写失败测试，验证能力白名单与缺参。**

```python
def test_order_workflow_request_requires_order_number():
    request = CapabilityRequest(capability="get_order_workflow", entities={})
    assert request.missing_fields == ["order_no"]

def test_registry_rejects_unregistered_capability():
    assert registry.get("drop_all_tables") is None
```

- [ ] **Step 2: 运行测试确认协议尚不存在。**

运行：`pytest tests/test_capability_registry.py -q`

- [ ] **Step 3: 实现 Pydantic 模型和注册表。**

```python
CapabilityDefinition(
    name="get_order_workflow",
    required_entities=("order_no",),
    write_operation=False,
    requires_confirmation=False,
    handler="order_workflow",
)
```

注册第一期能力：`get_my_profile`、`get_my_permissions`、`get_my_orders`、`get_order_workflow`、`get_order_current_approver`、`get_travel_policy`、`create_task`、`create_business_trip_request`、`query_business_data`、`query_knowledge`。

- [ ] **Step 4: 将 `planner.classify_intent` 替换为 `classify_capability`。**

Prompt 只能返回 `CapabilityRequest` JSON；解析失败时返回 `need_input`，不得默认成为通用 SQL 查询。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_capability_registry.py tests/test_planner_rules.py -q`

提交：`git commit -m "feat: 定义业务能力请求协议"`

### Task 4: 重建 LangGraph 能力路由和复杂度判断

**Files:**
- Modify: `app/orchestrator/langgraph_flow.py`
- Modify: `app/orchestrator/query_understanding.py`
- Modify: `app/orchestrator/orchestrator.py`
- Create: `tests/test_capability_routing.py`
- Modify: `tests/test_langgraph_flow.py`

**Interfaces:**
- Consumes: `state["capability_request"]: CapabilityRequest`。
- Produces: 直达能力节点或 `plan_capabilities`。

- [ ] **Step 1: 写失败测试，保证指定订单审批不进入规划。**

```python
def test_single_order_workflow_capability_skips_planning():
    state = {"capability_request": {"capability": "get_order_workflow", "entities": {"order_no": "DFSDF4444"}}}
    assert route_after_capability_understanding(state) == "order_workflow_node"

def test_trip_request_with_policy_and_create_requires_plan():
    state = {"capability_request": {"capability": "create_business_trip_request", "entities": {"destination": "北京"}}}
    assert route_after_capability_understanding(state) == "need_input_node"
```

- [ ] **Step 2: 运行测试确认当前路由仍依赖关键词。**

运行：`pytest tests/test_capability_routing.py -q`

- [ ] **Step 3: 实现能力路由。**

删除 `_WRITE_SIGNALS` 中“审批”造成的跨域误判。单能力直接进入注册处理器；只有 `CapabilityRequest` 明确包含多个能力或依赖时才调用 `planner.plan_task`。

- [ ] **Step 4: 保持 SSE 进度和最终事件兼容。**

新增进度名称：`正在识别业务能力`、`正在校验权限`、`正在查询订单审批流程`、`正在等待确认`。最终结果必须包含 `capability` 与 `trace_id`。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_capability_routing.py tests/test_langgraph_flow.py tests/test_query_stream_contract.py -q`

提交：`git commit -m "feat: 按业务能力路由对话请求"`

### Task 5: 订单审批流程专用查询

**Files:**
- Create: `app/services/order_workflow_service.py`
- Create: `app/orchestrator/capability_handlers.py`
- Create: `tests/test_order_workflow_service.py`
- Modify: `app/orchestrator/langgraph_flow.py`
- Modify: `app/tools/database_tool.py`

**Interfaces:**
- Produces: `OrderWorkflowResult(order_no, order_status, approval_status, current_node, current_assignees, next_node, history)`。
- Consumes: `order_no: str`、`PermissionSnapshot`。

- [ ] **Step 1: 写失败测试，覆盖存在、无权限、超范围和不存在。**

```python
@pytest.mark.asyncio
async def test_returns_current_assignee_for_accessible_order(service, admin5_snapshot):
    result = await service.get("DFSDF4444", admin5_snapshot)
    assert result.status == "ok"
    assert result.current_node

@pytest.mark.asyncio
async def test_hides_order_outside_scope(service, scoped_user_snapshot):
    result = await service.get("OUTSIDE-SCOPE-ORDER", scoped_user_snapshot)
    assert result.status == "denied"
    assert result.data is None
```

- [ ] **Step 2: 运行测试确认当前通用 SQL 无法满足合约。**

运行：`pytest tests/test_order_workflow_service.py -q`

- [ ] **Step 3: 实现参数化仓储查询。**

只允许 Task 1 映射中的表名；订单号、用户范围 ID 一律使用 SQLAlchemy 参数绑定。执行顺序为订单查找、功能权限校验、数据范围校验、审批实例查询、当前节点/待办查询、历史查询。

- [ ] **Step 4: 将 `get_order_workflow` 和 `get_order_current_approver` 注册到处理器。**

`database_tool.py` 对该能力不参与 SQL 生成；其他通用业务查询维持现有安全校验。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_order_workflow_schema.py tests/test_order_workflow_service.py tests/test_row_level_security.py -q`

提交：`git commit -m "feat: 支持订单审批流程查询"`

### Task 6: 个人资料与权限能力

**Files:**
- Modify: `app/orchestrator/langgraph_flow.py`
- Modify: `app/memory/user_memory.py`
- Create: `tests/test_profile_capabilities.py`
- Modify: `tests/test_user_identity_memory.py`

**Interfaces:**
- Produces: `CapabilityResult`，其 `data` 含实时权限快照，`message` 仅可总结已验证字段。

- [ ] **Step 1: 写失败测试，禁止把受限管理员描述为全量管理员。**

```python
@pytest.mark.asyncio
async def test_admin5_permission_reply_includes_real_scopes(handler):
    result = await handler.get_my_permissions(user_id=12)
    assert result.data["is_super_admin"] is False
    assert result.data["warehouse_ids"] == [5, 6]
    assert "全部数据权限" not in result.message
```

- [ ] **Step 2: 运行测试确认现有 profile 节点依赖 JWT。**

运行：`pytest tests/test_profile_capabilities.py -q`

- [ ] **Step 3: 实现实时权限处理器与安全回复模板。**

“我是谁”读取用户名、姓名和持久称呼；“查询我的权限”返回结构化快照和确定性摘要。LLM 可润色文本，但不得改变 `data` 中的真值。

- [ ] **Step 4: 验证权限变更立即生效。**

测试先 mock/fixture 修改 `sys_user_warehouse`，再重复调用处理器，断言第二次结果反映新范围且不重签 JWT。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_profile_capabilities.py tests/test_user_identity_memory.py -q`

提交：`git commit -m "feat: 实时返回个人权限和数据范围"`

### Task 7: 内部差旅申请与确认机制

**Files:**
- Create: `app/services/business_trip_service.py`
- Create: `scripts/migrate_capability_orchestration.sql`
- Create: `tests/test_business_trip_service.py`
- Modify: `app/orchestrator/capability_handlers.py`
- Modify: `app/routers/query.py`

**Interfaces:**
- Produces: `CapabilityResult(status="need_input"|"waiting_confirm"|"ok")`。
- Consumes: `destination`、`departure_date`、`return_date`、`reason`、`user_id`。

- [ ] **Step 1: 写失败测试，分别验证缺参与确认。**

```python
@pytest.mark.asyncio
async def test_trip_to_beijing_without_dates_requests_missing_fields(service):
    result = await service.preview({"destination": "北京"}, user_id=12)
    assert result.status == "need_input"
    assert result.data["missing_fields"] == ["departure_date", "return_date", "reason"]

@pytest.mark.asyncio
async def test_complete_trip_returns_confirmation_before_insert(service):
    result = await service.preview(TRIP_INPUT, user_id=12)
    assert result.status == "waiting_confirm"
```

- [ ] **Step 2: 运行测试确认服务和表尚不存在。**

运行：`pytest tests/test_business_trip_service.py -q`

- [ ] **Step 3: 创建迁移并实现服务。**

迁移创建 `business_trip_requests`，字段固定为 `id`、`user_id`、`destination`、`departure_date`、`return_date`、`reason`、`status`、`created_at`、`confirmed_at`。预览不写库；确认接口以请求 ID 和当前用户 ID 校验后插入/确认。

- [ ] **Step 4: 接入能力处理器和 SSE 确认事件。**

只有 `confirm=true` 的二次请求可以调用 `create_confirmed`；第一次请求永远返回预览。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_business_trip_service.py tests/test_query_stream_contract.py -q`

提交：`git commit -m "feat: 支持内部差旅申请预览与确认"`

### Task 8: 修复任务步骤主键与多能力计划执行

**Files:**
- Modify: `app/runtime/engine.py`
- Modify: `app/orchestrator/plan_schema.py`
- Modify: `app/orchestrator/langgraph_flow.py`
- Modify: `scripts/init_full_schema.sql`
- Modify: `scripts/migrate_capability_orchestration.sql`
- Create: `tests/test_runtime_task_step_identity.py`

**Interfaces:**
- Produces: 持久化步骤 ID `"{task_id}:{plan_step_id}"`；计划内引用仍使用逻辑 ID `s1`。

- [ ] **Step 1: 写失败测试，两个任务均使用 s1 时不冲突。**

```python
@pytest.mark.asyncio
async def test_two_tasks_can_each_persist_s1(runtime):
    first = await runtime.create_task(
        "session-a", "12", "1", "first",
        [Step(step_id="s1", step_index=0, tool_name="query")],
    )
    second = await runtime.create_task(
        "session-b", "12", "1", "second",
        [Step(step_id="s1", step_index=0, tool_name="query")],
    )
    assert first != second
```

- [ ] **Step 2: 运行测试确认现有全局主键冲突。**

运行：`pytest tests/test_runtime_task_step_identity.py -q`

- [ ] **Step 3: 实现逻辑步骤 ID 与持久化步骤 ID 分离。**

`task_steps` 使用复合主键 `(task_id, step_id)`；所有状态更新、依赖检查和确认查询均以 `task_id + step_id` 定位。

- [ ] **Step 4: 编写并在测试数据库执行迁移。**

迁移先添加新复合主键，再删除旧 `step_id` 单列主键；执行前检查现存重复数据并报告，不能静默覆盖。

- [ ] **Step 5: 验证并提交。**

运行：`pytest tests/test_runtime_task_step_identity.py tests/test_task_executor.py tests/test_langgraph_flow.py -q`

提交：`git commit -m "fix: 隔离任务步骤主键"`

### Task 9: 端到端权限与业务能力验收

**Files:**
- Create: `tests/test_capability_e2e.py`
- Modify: `tests/test_query_stream_contract.py`
- Modify: `tests/test_erp_jwt_claims.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: 测试库中的 `root`、`admin5`、范围为空普通用户、订单和审批流程 fixture。
- Produces: 可重复执行的 SSE 事件断言和部署验收清单。

- [ ] **Step 1: 写端到端失败测试矩阵。**

```python
@pytest.mark.parametrize("question, expected_capability", [
    ("查询我的权限", "get_my_permissions"),
    ("查询DFSDF4444的审批流程，当前流程是谁？", "get_order_workflow"),
    ("我要到北京出差", "create_business_trip_request"),
])
async def test_stream_returns_capability_result(question, expected_capability):
    events = await stream_as_admin5(question)
    assert events[-1]["type"] == "result"
    assert events[-1]["data"]["capability"] == expected_capability
```

- [ ] **Step 2: 运行测试确认旧链路不满足新协议。**

运行：`pytest tests/test_capability_e2e.py -q`

- [ ] **Step 3: 建立 fixture 和 HTTP 断言。**

覆盖 root 全量权限、admin5 受限范围、普通用户拒绝、订单不存在、订单超范围、已完成/驳回/会签、称呼跨会话、差旅缺参与确认、有效/无效 Token。

- [ ] **Step 4: 运行相关全量测试与部署前检查。**

运行：`pytest tests/test_capability_*.py tests/test_profile_capabilities.py tests/test_order_workflow_service.py tests/test_runtime_task_step_identity.py tests/test_query_stream_contract.py -q`

运行：`git diff --check`

- [ ] **Step 5: 更新 README 验收说明并提交。**

提交：`git commit -m "test: 覆盖业务能力编排场景"`

## 部署顺序

1. 在测试库执行 `scripts/migrate_capability_orchestration.sql`，确认 `task_steps` 迁移和 `business_trip_requests` 建表成功。
2. 在测试环境执行 Task 9 的回归命令。
3. 备份生产 `task_steps` 结构与数据；检查无未解决重复记录后执行迁移。
4. 构建并重建 `agent-zs` 容器。
5. 用 `root`、`admin5` 和范围为空用户分别验证 SSE 查询。
6. 检查 `/health`、容器日志和最终 SSE `result`，确认不存在 `biz_no`、`Duplicate entry 's1'` 或未认证流式失败。
