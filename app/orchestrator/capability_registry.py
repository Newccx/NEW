"""业务能力白名单与处理策略的唯一来源。"""

from app.orchestrator.capability_schema import CapabilityDefinition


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
))
