"""业务能力请求与结果的受限数据协议。"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class CapabilityRequest(BaseModel):
    """LLM 仅可提交已定义业务能力及其实体，不能携带 SQL 或执行指令。"""

    capability: str
    entities: dict[str, Any] = Field(default_factory=dict)
    capabilities: list["CapabilityRequest"] = Field(default_factory=list)

    @property
    def missing_fields(self) -> list[str]:
        """按注册定义计算未提供的必填实体，不因无效输入抛出异常。

        旧接口（Phase 2 前）：返回 list[str]（field 名字符串列表）。
        新接口（Phase 2）：missing_fields_with_labels 返回 list[dict] 含 label。
        旧接口保留以兼容既有调用方。
        """
        from app.orchestrator.capability_registry import registry

        definition = registry.get(self.capability)
        if definition is None:
            return []
        return [
            field for field in definition.required_entities
            if not isinstance(self.entities.get(field), str)
            or not self.entities[field].strip()
        ]

    @property
    def missing_fields_with_labels(self) -> list[dict[str, str]]:
        """按注册定义计算未提供的必填实体，返回 [{field, label}] 结构化列表。

        通用 Slot Filling（Phase 2）：need_input_node / WriteAgent 据此渲染「请补充：XX」
        中文提示。label 来自 CapabilityDefinition.field_labels；缺失时 fallback 到 field 名。
        """
        from app.orchestrator.capability_registry import registry

        definition = registry.get(self.capability)
        if definition is None or not definition.field_labels:
            return []
        return [
            {"field": field, "label": definition.field_labels.get(field, field)}
            for field in definition.required_entities
            if not isinstance(self.entities.get(field), str)
            or not self.entities[field].strip()
        ]

    @property
    def is_registered(self) -> bool:
        """能力是否存在于业务白名单。"""
        from app.orchestrator.capability_registry import registry

        return registry.get(self.capability) is not None


class CapabilityResult(BaseModel):
    """能力执行后的统一安全响应。"""

    status: Literal["ok", "need_input", "waiting_confirm", "denied", "not_found", "error"]
    capability: str
    message: str
    data: dict[str, Any] | None = None
    trace_id: str | None = None


class CapabilityDefinition(BaseModel):
    """单个业务能力的注册元数据。"""

    name: str
    required_entities: tuple[str, ...] = ()
    optional_entities: tuple[str, ...] = ()
    field_labels: dict[str, str] = Field(default_factory=dict)
    write_operation: bool = False
    requires_confirmation: bool = False
    handler: str
    permission_code: str | None = None
