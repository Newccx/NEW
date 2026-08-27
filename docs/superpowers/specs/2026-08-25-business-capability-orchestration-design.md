# 业务能力编排与权限实时校验设计

## 目标

将当前以通用意图和通用 SQL 为主的对话链路，升级为以业务能力为中心的编排链路。系统必须能可靠处理个人权限、订单、审批流程、任务和内部差旅申请，并在每一步强制执行功能权限、数据范围和写操作确认。

第一期只使用内部系统能力；机票、酒店等外部预订属于第二期范围。

## 当前问题

1. LLM 将业务问题降级为通用 `query` 后，SQL 会猜测表和字段；例如订单审批流程查询错误使用不存在的 `biz_no` 字段。
2. 查询理解会把包含“审批”的只读问题误判为复杂的“查询 + 写操作”，导致不必要的任务拆解。
3. `profile` 节点读取登录 JWT 中的权限快照，而不是实时数据库权限；LLM 可以遗漏数据范围或夸大权限。
4. `task_steps.step_id` 全局唯一，规划步骤常用 `s1` 会发生主键冲突。
5. 当前意图类别无法表示订单审批、个人权限、差旅申请等明确业务能力。

## 目标架构

```text
用户输入
  → LLM 语义识别（结构化能力请求）
  → 缺参检查 / 追问
  → 能力规划（单能力直达；多能力按依赖拆解）
  → 实时权限快照与策略校验
  → 专用执行器或受控通用查询
  → 结果聚合、审计与流式返回
```

LLM 负责语义理解、实体提取、缺参判断和自然语言表述。后端负责能力白名单、真实数据查询、权限、数据范围、审批状态、写操作确认和审计。

## 结构化能力请求

分类模型输出 JSON，后端使用 Pydantic 校验：

```json
{
  "goal": "查询销售订单审批状态",
  "capability": "get_order_workflow",
  "entities": {
    "order_no": "DFSDF4444",
    "order_type": "sales_order"
  },
  "missing_fields": [],
  "requires_confirmation": false
}
```

可用能力（第一期）：

- `get_my_profile`
- `get_my_permissions`
- `get_my_orders`
- `get_order_workflow`
- `get_order_current_approver`
- `get_travel_policy`
- `create_task`
- `create_business_trip_request`
- `query_business_data`
- `query_knowledge`

未知能力、无效实体或不完整 JSON 不得直接调用执行器；系统应返回澄清问题或安全错误。

## 单能力与任务拆解

单一只读请求直接调度专用能力，不进入规划器。例如“查询 DFSDF4444 的审批流程，当前是谁处理”直接调用 `get_order_workflow`。

只有存在多个独立或有依赖的能力时才拆解任务。例如完整差旅申请可拆为：查询制度、校验预算、创建申请、发起审批。规划步骤使用任务 ID 作为命名空间，避免全局 `s1` 主键冲突。

## 实时权限快照

每个权限相关请求实时读取：

```text
sys_user
→ sys_user_role / sys_role
→ sys_role_permission / sys_permission
→ sys_user_warehouse / sys_user_region / sys_user_customer / sys_user_product
```

权限快照包含：用户身份、是否超级管理员、角色、功能权限码和四类数据范围。JWT 仅用于认证与识别用户，不能作为权限查询的权威来源。

超级管理员由 `sys_user.is_super_admin = 1` 判定；角色名含“管理员”不代表全量数据权限。

## 专用订单审批流程能力

### 已核对的订单审批表契约

2026-08-25 已通过 Ubuntu 生产 MySQL 的 `SHOW CREATE TABLE` 只读核对。订单审批专用仓储必须使用以下固定关联，不允许按名称猜测字段：

| 目的 | 表 | 字段 | 关联方式 |
| --- | --- | --- | --- |
| 销售订单 | `sales_order` | `id`、`order_no` | 以 `order_no` 查询订单，并取得 `id` |
| 审批实例 | `sys_approval_instance` | `biz_id`、`current_node_id` | `biz_id = sales_order.id`；`current_node_id` 为当前节点 |
| 审批节点/待办 | `sys_approval_node_instance` | `instance_id`、`approver_id` | `instance_id = sys_approval_instance.id`；`approver_id` 为待办处理人 |
| 审批日志 | `sys_approval_record` | `instance_id`、`action` | `instance_id = sys_approval_instance.id`；`action` 为审批动作 |

该契约由 `tests.fixtures.workflow_schema.OrderWorkflowTableMap` 固化；它仅描述既有 ERP 表，不改变运行时行为或表定义。

`get_order_workflow` 的执行顺序：

1. 根据订单号和单据类型查找订单；
2. 校验订单查看功能权限和行级数据范围；
3. 使用实际数据库字段关联审批实例、节点、待办人与审批历史；
4. 返回订单状态、审批状态、当前节点、当前处理人、下一步和历史记录；
5. 对订单不存在、无权限、超出数据范围、已完成、已驳回和会签节点返回不同的结构化状态。

LLM 不生成该能力的 SQL。表名与字段由专用仓储查询维护，并通过数据库集成测试验证。

## 差旅申请能力

“我要到北京出差”被识别为 `create_business_trip_request`。目的地可提取，但出发日期、返程日期和事由缺失时必须追问。

信息完整时，系统先生成预览，包含差旅制度、预算影响、将创建的申请和审批流程。用户确认后才创建内部差旅申请、任务或审批实例。第一期不订票、不订酒店、不调用外部服务。

## 响应与流式规范

每个请求流式发出：语义理解、缺参追问或权限校验、执行能力、聚合结果。最终结果统一包含：

```json
{
  "status": "ok|denied|not_found|need_input|waiting_confirm|error",
  "capability": "get_order_workflow",
  "data": {},
  "message": "",
  "trace_id": ""
}
```

无 Token 或无效 Token 返回 HTTP 401；有效 Token 的业务拒绝必须通过最终 SSE `result` 事件返回，不能伪装为流式请求失败。

## 测试验收矩阵

1. `root`：实时权限快照显示超级管理员和全量范围。
2. `admin5`：显示非超级管理员、角色、功能权限和仓库/区域/客户/商品范围。
3. 普通用户无数据范围：业务数据查询被拒绝。
4. “查询我的订单”：只返回当前用户归属订单。
5. “查询 DFSDF4444 的审批流程，当前流程是谁”：返回真实审批节点、处理人和状态。
6. 订单不存在、无订单权限、订单超出范围、已完成、驳回、会签分别可验证。
7. “我是谁”、设置称呼、跨会话称呼持久化。
8. “我要到北京出差”：缺少日期时追问；信息完整时返回预览；确认后才创建申请。
9. 有效 Token 流式成功；无效 Token 返回 401；权限变更后下次权限查询实时生效。
10. 多能力计划步骤在多个任务并发或连续运行时不发生主键冲突。

## 非目标

- 第一期不接入机票、酒店、地图或第三方预订服务。
- 不改变既有业务表的数据定义；专用查询必须先基于实际数据库 schema 实现。
- 不允许 LLM 绕过权限、数据范围、确认和审计逻辑。
