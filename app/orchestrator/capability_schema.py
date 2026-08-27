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
        """按注册定义计算未提供的必填实体，不因无效输入抛出异常。"""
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
    write_operation: bool = False
    requires_confirmation: bool = False
    handler: str
    permission_code: str | None = None
