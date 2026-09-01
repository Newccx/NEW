"""业务能力白名单与处理策略的唯一来源。

阶段 5：新增 6 个读侧订单 capability（按 OrderTableRegistry 覆盖范围展开），
新增 doc_type 时三处必登：
- 本 registry（CapabilityDefinition + handler）
- [app/services/order_table_registry.py](app/services/order_table_registry.py)（读侧 OrderTableConfig）
- [app/services/doc_type_registry.py](app/services/doc_type_registry.py)（写侧 OrderDocTypeConfig）
"""

from app.orchestrator.capability_schema import CapabilityDefinition
from app.policy.engine import DOC_TYPE_ADD_PERMISSION


class CapabilityRegistry:
    """只允许读取已登记的业务能力，未知名称一律返回 ``None``。"""

    def __init__(self, definitions: tuple[CapabilityDefinition, ...] = ()):
        self._definitions: dict[str, CapabilityDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: CapabilityDefinition) -> None:
        """登记能力；同名定义覆盖前一项以便测试和显式配置。"""
        self._definitions[definition.name] = definition

    def get(self, name: str | None) -> CapabilityDefinition | None:
        """安全获取能力定义，绝不为未知能力提供默认处理器。"""
        return self._definitions.get(name or "")

    def names(self) -> tuple[str, ...]:
        """返回稳定排序的能力名称，供 Prompt 和校验复用。"""
        return tuple(sorted(self._definitions))


registry = CapabilityRegistry((
    CapabilityDefinition(name="chat", handler="conversation"),
    CapabilityDefinition(name="describe_assistant", handler="assistant"),
    CapabilityDefinition(name="get_my_profile", handler="profile"),
    CapabilityDefinition(name="set_preferred_name", required_entities=("preferred_name",), handler="profile"),
    CapabilityDefinition(name="get_my_permissions", handler="permissions"),
    CapabilityDefinition(name="get_my_orders", handler="my_orders"),
    CapabilityDefinition(
        name="get_order_workflow", required_entities=("order_no",), handler="order_workflow",
    ),
    CapabilityDefinition(
        name="get_order_current_approver", required_entities=("order_no",), handler="order_workflow",
    ),
    CapabilityDefinition(name="get_travel_policy", handler="travel_policy"),
    CapabilityDefinition(
        name="create_task", required_entities=("title",), write_operation=True,
        requires_confirmation=True, handler="task",
    ),
    CapabilityDefinition(
        name="create_business_trip_request",
        required_entities=("destination", "departure_date", "return_date", "reason"),
        write_operation=True, requires_confirmation=True, handler="business_trip",
    ),
    CapabilityDefinition(
        name="query_business_data", required_entities=("question",), handler="database",
    ),
    CapabilityDefinition(
        name="query_knowledge", required_entities=("question",), handler="knowledge",
    ),
    # ── 实时工具能力：零 LLM 成本的确定性工具 ──
    # 城市等参数由对应 worker 节点自行抽取，故不在主协议 required_entities 中约束。
    CapabilityDefinition(name="get_current_time", handler="time"),
    CapabilityDefinition(name="query_weather", handler="weather"),
    # ── OTA 票务能力：识别到订票/查票意图后，转发到 ota-coordinator 编排多智能体查询 ──
    # Phase 2 通用 Slot Filling：本地声明必填字段 + 中文 label，
    # need_input_node 据此挂起等用户补参；ota-coordinator 仍负责最终抽取。
    CapabilityDefinition(
        name="book_flight",
        required_entities=("from_city", "to_city", "date"),
        field_labels={"from_city": "出发城市", "to_city": "目的地城市", "date": "出发日期"},
        handler="ota",
    ),
    CapabilityDefinition(
        name="book_train",
        required_entities=("from_station", "to_station", "date"),
        field_labels={"from_station": "出发站", "to_station": "到达站", "date": "出发日期"},
        handler="ota",
    ),
    CapabilityDefinition(
        name="book_hotel",
        required_entities=("city", "check_in", "check_out"),
        field_labels={"city": "城市", "check_in": "入住日期", "check_out": "离店日期"},
        handler="ota",
    ),
    CapabilityDefinition(
        name="book_trip",
        required_entities=("from_city", "to_city", "depart_date", "return_date"),
        field_labels={
            "from_city": "出发城市", "to_city": "目的地城市",
            "depart_date": "出发日期", "return_date": "返程日期",
        },
        handler="ota",
    ),
    # ── ERP 写单据能力：Phase 2 从 WriteAgent.DOC_TYPE_FIELDS 迁入 registry，
    # 消除双份维护；permission_code 与 policy/engine.py DOC_TYPE_ADD_PERMISSION 对齐。
    CapabilityDefinition(
        name="purchase_order",
        required_entities=("supplier_name", "warehouse_name", "order_date"),
        optional_entities=("total_amount", "remark"),
        field_labels={
            "supplier_name": "供应商名称",
            "warehouse_name": "仓库名称",
            "order_date": "订单日期（如：今天、明天、2026-01-01）",
            "total_amount": "订单金额",
            "remark": "备注",
        },
        write_operation=True, requires_confirmation=True,
        handler="write", permission_code=DOC_TYPE_ADD_PERMISSION["purchase_order"],
    ),
    CapabilityDefinition(
        name="sales_order",
        required_entities=("customer_name", "warehouse_name", "order_date"),
        optional_entities=("total_amount", "remark"),
        field_labels={
            "customer_name": "客户名称",
            "warehouse_name": "仓库名称",
            "order_date": "订单日期（如：今天、明天、2026-01-01）",
            "total_amount": "订单金额",
            "remark": "备注",
        },
        write_operation=True, requires_confirmation=True,
        handler="write", permission_code=DOC_TYPE_ADD_PERMISSION["sales_order"],
    ),
    CapabilityDefinition(
        name="stock_in_order",
        required_entities=("warehouse_name", "in_type"),
        optional_entities=("source_no", "remark"),
        field_labels={
            "warehouse_name": "仓库名称",
            "in_type": "入库类型（如：采购入库、退货入库）",
            "source_no": "源单号",
            "remark": "备注",
        },
        write_operation=True, requires_confirmation=True,
        handler="write", permission_code=DOC_TYPE_ADD_PERMISSION["stock_in_order"],
    ),
    CapabilityDefinition(
        name="stock_out_order",
        required_entities=("warehouse_name", "out_type"),
        optional_entities=("source_no", "remark"),
        field_labels={
            "warehouse_name": "仓库名称",
            "out_type": "出库类型（如：销售出库、领料出库）",
            "source_no": "源单号",
            "remark": "备注",
        },
        write_operation=True, requires_confirmation=True,
        handler="write", permission_code=DOC_TYPE_ADD_PERMISSION["stock_out_order"],
    ),
    CapabilityDefinition(
        name="expense_reimbursement",
        required_entities=("expense_type", "amount", "expense_date"),
        optional_entities=("description", "attachment"),
        field_labels={
            "expense_type": "报销类型（如：差旅费、办公费、招待费）",
            "amount": "报销金额",
            "expense_date": "费用发生日期",
            "description": "费用说明",
            "attachment": "附件",
        },
        write_operation=True, requires_confirmation=True,
        handler="write", permission_code=DOC_TYPE_ADD_PERMISSION["expense_reimbursement"],
    ),
    # ── 阶段 5：6 个读侧订单 capability，按 OrderTableRegistry 覆盖范围展开 ──
    # my_orders 类：复用 MyOrdersService.get_orders_by_doc_type，按 doc_type 推表。
    CapabilityDefinition(name="get_purchase_order", handler="my_orders"),
    CapabilityDefinition(name="get_sales_return_order", handler="my_orders"),
    CapabilityDefinition(name="get_stock_transfer_order", handler="my_orders"),
    # order_workflow 类：复用 OrderWorkflowService.get，按 doc_type 推表 + 取精简 data。
    CapabilityDefinition(
        name="get_purchase_order_current_approver",
        required_entities=("order_no",), handler="order_workflow",
    ),
    CapabilityDefinition(
        name="get_sales_return_order_current_approver",
        required_entities=("order_no",), handler="order_workflow",
    ),
    CapabilityDefinition(
        name="get_stock_transfer_order_current_approver",
        required_entities=("order_no",), handler="order_workflow",
    ),
))
