# Phase 5：能力 / 表 / 注册表三向映射

> 阶段 5 通用化成果文档。**新增 doc_type 三处必登**：
> 1. [app/services/order_table_registry.py](../app/services/order_table_registry.py)（读侧 OrderTableConfig）
> 2. [app/services/doc_type_registry.py](../app/services/doc_type_registry.py)（写侧 OrderDocTypeConfig）
> 3. [app/orchestrator/capability_registry.py](../app/orchestrator/capability_registry.py)（capability 名）

---

## 1. 适用范围

阶段 5 仅覆盖 **`sys_approval_*` 协同审批流**（与生产 DDL 一致）：

| doc_type | 中文名 | 业务场景 |
|---|---|---|
| `sales_order` | 销售订单 | 客户下单 → 销售出库 → 收款 |
| `purchase_order` | 采购订单 | 下单给供应商 → 采购入库 → 付款 |
| `stock_in_order` | 入库单 | 采购入库 / 退货入库 / 调拨入库 |
| `stock_out_order` | 出库单 | 销售出库 / 领料出库 / 调拨出库 |
| `stock_transfer_order` | 调拨单 | 仓库间库存调拨 |
| `sales_return_order` | 销售退货单 | 客户退货 |
| `expense_reimbursement` | 报销单 | 差旅 / 办公 / 招待费报销 |

### 不在阶段 5 范围（独立审批流，不走 `sys_approval_*`）

| doc_type | 现状 |
|---|---|
| `purchase_requisition` | 自带 `approval_status` 字段，独立流程 |
| `finance_account_adjust` | 自带 `status` 字段，独立流程 |
| `business_trip_requests` | Agent 自建，不走 `sys_approval_*` |
| `finance_payment_order` / `finance_receipt_order` | 独立流程（Phase 6+） |

---

## 2. 三向映射表

### 2.1 读侧：能力 → handler → 注册表

| capability | handler | 注册表方法 | doc_type 解析 |
|---|---|---|---|
| `get_my_orders` | `my_orders` | `MyOrdersService.get_orders_by_doc_type` | `_resolve_my_orders_doc_type` → `"sales_order"` |
| `get_purchase_order` | `my_orders` | 同上 | `_resolve_my_orders_doc_type` → `"purchase_order"` |
| `get_sales_return_order` | `my_orders` | 同上 | `_resolve_my_orders_doc_type` → `"sales_return_order"` |
| `get_stock_transfer_order` | `my_orders` | 同上 | `_resolve_my_orders_doc_type` → `"stock_transfer_order"` |
| `get_order_workflow` | `order_workflow` | `OrderWorkflowService.get` | `doc_type=None`（向后兼容 → sales_order） |
| `get_order_current_approver` | `order_workflow` | 同上 | 同上 |
| `get_purchase_order_workflow` | `order_workflow` | 同上 | `_resolve_order_workflow_doc_type` → `"purchase_order"` |
| `get_purchase_order_current_approver` | `order_workflow` | 同上 | 同上 |
| `get_sales_return_order_workflow` | `order_workflow` | 同上 | `_resolve_order_workflow_doc_type` → `"sales_return_order"` |
| `get_sales_return_order_current_approver` | `order_workflow` | 同上 | 同上 |
| `get_stock_transfer_order_workflow` | `order_workflow` | 同上 | `_resolve_order_workflow_doc_type` → `"stock_transfer_order"` |
| `get_stock_transfer_order_current_approver` | `order_workflow` | 同上 | 同上 |

### 2.2 写侧：capability → handler → 注册表

| capability | handler | 注册表方法 |
|---|---|---|
| `purchase_order` | `write` | `WriteAgent` → `DocTypeRegistry.get("purchase_order")` |
| `sales_order` | `write` | `DocTypeRegistry.get("sales_order")` |
| `stock_in_order` | `write` | `DocTypeRegistry.get("stock_in_order")` |
| `stock_out_order` | `write` | `DocTypeRegistry.get("stock_out_order")` |
| `expense_reimbursement` | `write` | `DocTypeRegistry.get("expense_reimbursement")` |

> 写单据 capability 名与 doc_type 名相同（Phase 2 已对齐）。

---

## 3. 注册表字段对照

### 3.1 `OrderTableConfig`（读侧）

```python
table_name             # sales_order / purchase_order / stock_in_order / ...
primary_key_column     # "id"
no_column              # order_no / in_no / out_no / transfer_no / return_no / reimbursement_no
scope_columns          # 范围守卫字段（warehouse_id / customer_id / region_id 子集）
approval_instance_table # "sys_approval_instance"（Phase 3 统一 Approval）
approval_instance_fk    # "biz_id"
current_node_column    # "current_node_id"
approval_node_table    # "sys_approval_node_instance"
approval_node_fk        # "instance_id"
assignee_column        # "approver_id"
approval_log_table     # "sys_approval_record"
approval_log_fk         # "instance_id"
log_action_column      # "action"
view_permission_code    # SALES_ORDER_VIEW / PURCHASE_ORDER_VIEW / ...
doc_type               # 写侧 capability 名
list_default_limit     # 默认列表大小（20 / 50 / ...）
no_prefix_hint         # "SO-" / "PO-" / "STO-" / "SR-" / "IN-" / "OUT-" / "EX-"（剪枝）
```

### 3.2 `OrderDocTypeConfig`（写侧）

```python
doc_type               # 唯一键
table                  # 同 OrderTableConfig.table_name
no_field               # 同 OrderTableConfig.no_column
required_fields        # create_document_tool 落库列（supplier_id / warehouse_id / ...）
optional_fields        # 扩展字段（total_amount / discount_amount / ...）
status_field           # "status"
default_status         # "DRAFT"
add_permission_code    # SALES_ORDER_ADD / PURCHASE_ORDER_ADD / ...
view_permission_code   # SALES_ORDER_VIEW / PURCHASE_ORDER_VIEW / ...
chinese_name           # "销售订单" / "采购订单" / "调拨单" / ...
capability_name        # 默认等于 doc_type
```

---

## 4. 权限码矩阵

| doc_type | ADD 权限 | VIEW 权限 |
|---|---|---|
| `sales_order` | `SALES_ORDER_ADD` | `SALES_ORDER_VIEW` |
| `purchase_order` | `PURCHASE_ORDER_ADD` | `PURCHASE_ORDER_VIEW` |
| `stock_in_order` | `STOCK_IN_ADD` | `STOCK_IN_VIEW` |
| `stock_out_order` | `STOCK_OUT_ADD` | `STOCK_OUT_VIEW` |
| `stock_transfer_order` | `STOCK_TRANSFER_ADD` | `STOCK_TRANSFER_VIEW` |
| `sales_return_order` | `SALES_RETURN_ADD` | `SALES_ORDER_VIEW`（复用） |
| `expense_reimbursement` | `EXPENSE_ADD` | `EXPENSE_VIEW` |

> 范围守卫（`MyOrdersService._in_data_scope`）按 `cfg.scope_columns` 拒绝优先：
> - `is_super_admin=True` 跳过范围守卫
> - `snapshot.warehouse_ids / region_ids / customer_ids / product_ids` 任一非空时启用
> - 字段未配置时不放大权限

---

## 5. 新增 doc_type 流程（运维手册）

### Step 1：`OrderTableConfig` 注册（读侧）

```python
# app/services/order_table_registry.py —— _register_defaults() 末尾追加
OrderTableConfig(
    doc_type="new_doc_type",                # 唯一键
    table_name="new_table",
    primary_key_column="id",
    no_column="new_no",
    scope_columns=("warehouse_id",),         # 范围守卫字段
    approval_instance_table="sys_approval_instance",
    approval_instance_fk="biz_id",
    current_node_column="current_node_id",
    approval_node_table="sys_approval_node_instance",
    approval_node_fk="instance_id",
    assignee_column="approver_id",
    approval_log_table="sys_approval_record",
    approval_log_fk="instance_id",
    log_action_column="action",
    view_permission_code="NEW_VIEW",
    no_prefix_hint="NEW-",
)
```

### Step 2：`OrderDocTypeConfig` 注册（写侧）

```python
# app/services/doc_type_registry.py —— _register_defaults() 末尾追加
OrderDocTypeConfig(
    doc_type="new_doc_type",
    table="new_table",
    no_field="new_no",
    required_fields=("warehouse_id", "type"),  # 落库列
    optional_fields=("remark",),
    add_permission_code="NEW_ADD",
    view_permission_code="NEW_VIEW",
    chinese_name="新单据",
    capability_name="new_doc_type",
)
```

### Step 3：`CapabilityRegistry` 注册

```python
# app/orchestrator/capability_registry.py —— registry 中追加
CapabilityDefinition(name="new_doc_type", handler="write",
    required_entities=(...), write_operation=True, requires_confirmation=True,
    permission_code=DOC_TYPE_ADD_PERMISSION["new_doc_type"]),

# 读侧（如需）
CapabilityDefinition(name="get_new_doc_type", handler="my_orders"),
CapabilityDefinition(name="get_new_doc_type_current_approver",
    required_entities=("order_no",), handler="order_workflow"),
```

### Step 4：`ACTION_AGENT_MAP` 同步

```python
# app/orchestrator/plan_schema.py —— ACTION_AGENT_MAP 中追加
"new_doc_type": "write",
"get_new_doc_type": "my_orders",
"get_new_doc_type_current_approver": "order_workflow",
```

### Step 5：测试

| 测试 | 验证 |
|---|---|
| `test_order_table_registry.py` | 新 cfg 已 register / get 命中 |
| `test_doc_type_registry.py` | 新 cfg 已 register / required_fields 对齐 |
| `test_new_order_capabilities.py` | 新 capability 注册 + handler 路由 |
| `test_my_orders_service_registry_driven.py` | 列表查询走新 cfg |
| `test_order_workflow_service_registry_driven.py` | 流程查询走新 cfg |

---

## 6. 设计要点

### 6.1 注册表驱动替代硬编码

**改造前**（4 份分散字典）：
- `app/services/order_workflow_schema.py` —— `OrderWorkflowTableMap.load(doc_type)` 写死 sales_order
- `app/services/my_orders_service.py` —— `MyOrdersService.get()` 写死 `SELECT * FROM sales_order`
- `app/tools/create_document_tool.py` —— `DOCUMENT_TYPES = {...}` 5 项
- `app/tools/erp_api_tool.py` —— `DOCUMENT_TYPES = {...}` 4 项
- `app/agents/write_agent.py` —— `_doc_name()` 5 项硬编码

**改造后**（2 份注册表 + 3 处必登）：
- `OrderTableRegistry`（读侧 + 列表 + 工作流）
- `DocTypeRegistry`（写侧 + 工具 + 中文名）
- 三处必登：capability / OrderTableConfig / OrderDocTypeConfig

### 6.2 `no_prefix_hint` 剪枝

`OrderWorkflowService._resolve_cfg` 在无显式 doc_type 时按 `cfg.no_prefix_hint` 剪枝：
- `PO-xxx` → 只查 purchase_order
- `STO-xxx` → 只查 stock_transfer_order
- 全 cfg 兜底仅在极少数旧 order_no（无 prefix）时触发

### 6.3 iter_configs 顺序

`OrderTableRegistry.iter_configs()` 按注册顺序（Python 3.7+ dict 保插入序），不按字母序。
原因：旧 2 参签名 `OrderWorkflowService.get(order_no, snapshot)` 无 prefix 时兜底走第一个注册 cfg = sales_order（向后兼容）。

### 6.4 approval_tool.py 退役

旧 `approval_instance` / `approval_log`（无 `sys_` 前缀）表与生产 DDL 不一致：
- Phase 3「统一 Approval」已迁至 `sys_approval_instance` / `sys_approval_record`
- 阶段 5 清理 `approval_tool.py` 中 6 处死代码（INSERT/UPDATE/SELECT），保留方法签名
- 所有方法返回 `status="error"` 引导调用方改用 `sys_approval_*` 链路
- Phase 6 讨论整文件退役

---

## 7. 端到端验收场景

| # | 场景 | 验证测试 |
|---|---|---|
| 1 | 「我的销售订单」→ get_my_orders → 行为与 Phase 4 完全一致 | `test_my_orders_service.py` |
| 2 | 「我的采购订单」→ get_purchase_order → PURCHASE_ORDER_VIEW + warehouse 过滤 | `test_my_orders_service_registry_driven.py` |
| 3 | 「查 SR-20260801-001 审批」→ get_sales_return_order_current_approver | `test_order_workflow_service_registry_driven.py` |
| 4 | 「STO-20260801-007 谁审批」→ 精简 data + 当前节点 approver_id 列表 | `test_new_order_capabilities.py` |
| 5 | 「查 xyz_order12345」→ 全 cfg 未命中 → NotImplementedError | `test_order_workflow_service_registry_driven.py` |
| 6 | 「创建销售退货单」→ DocTypeRegistry.get("sales_return_order") | `test_doc_type_registry.py` |
| 7 | approval_tool.py 源码不含 `INSERT INTO approval_instance` 字面量 | `test_approval_tool_dead_code_removed.py` |
| 8 | 6 个新 capability 全部注册 + ACTION_AGENT_MAP 命中 | `test_new_order_capabilities.py` |

---

## 8. 不做的事（明确边界）

- ❌ purchase_requisition（独立审批流）
- ❌ finance_account_adjust（独立 status 字段）
- ❌ business_trip_requests（Agent 自建）
- ❌ finance_payment_order / finance_receipt_order（独立流程）
- ❌ 持久化 checkpointer（Phase 6）
- ❌ 替换 LLM 链路（仍用现有 planner / write_agent）
- ❌ 前端 capability 列表（前端按需拉）

---

## 9. 参考

- Phase 1：interrupt/resume + MemorySaver（commit cdaf38b）
- Phase 2：通用 Slot Filling（commit 001a02e）
- Phase 3：统一 Approval（commit 72f5440）
- Phase 4：per-leg WAIT 状态机细化（commit caae317）
- 阶段 5：注册表驱动（OrderTableRegistry + DocTypeRegistry）