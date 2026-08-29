"""A2A 协议错误定义。

两类错误：
1. JSON-RPC 2.0 标准错误码（-32700 ~ -32603）
2. A2A 扩展错误码（-32000 ~ -32099，本项目使用）
"""

from typing import Any


# ─────────────────────────── JSON-RPC 2.0 标准错误码 ───────────────────────────

PARSE_ERROR = -32700            # 解析 JSON 失败
INVALID_REQUEST = -32600        # JSON 符合规范但不是合法 request
METHOD_NOT_FOUND = -32601       # method 不存在
INVALID_PARAMS = -32602         # params 校验失败
INTERNAL_ERROR = -32603         # 服务端内部异常

# JSON-RPC 2.0 预留码段 -32000 ~ -32099 供服务端自定义使用


# ─────────────────────────── A2A 扩展错误码 ───────────────────────────

# Agent Registry / 通信层
AGENT_NOT_FOUND = -32001         # Registry 中查不到目标 agent
AGENT_UNAVAILABLE = -32002       # agent 在 Registry 但心跳过期
AUTHENTICATION_FAILED = -32003   # JWT 鉴权失败
PERMISSION_DENIED = -32004       # JWT 合法但无权限

# Task 生命周期
TASK_NOT_FOUND = -32010          # 任务不存在（可能已过期清理）
TASK_ALREADY_CANCELED = -32011   # 任务已被取消
TASK_UNSUPPORTED_OPERATION = -32012  # 任务当前状态不支持该操作

# Plan / Capability
CAPABILITY_NOT_REGISTERED = -32020  # 请求的能力不在 AgentCard 中
PLAN_VALIDATION_FAILED = -32021      # Plan IR 强校验失败
MISSING_REQUIRED_PARAM = -32022      # 必填参数缺失

# 阶段 2：WAIT_USER_CONFIRM 中间态
CONFIRMATION_REQUIRED = -32023        # Plan 含 WRITE 步骤，需用户确认才能继续执行
IDEMPOTENT_REPLAY = -32024            # 相同幂等键的请求命中已完成的 Task，重放旧结果


# ─────────────────────────── 错误信息映射 ───────────────────────────

ERROR_MESSAGES: dict[int, str] = {
    PARSE_ERROR: "JSON 解析失败",
    INVALID_REQUEST: "请求格式不合法",
    METHOD_NOT_FOUND: "方法不存在",
    INVALID_PARAMS: "参数校验失败",
    INTERNAL_ERROR: "服务端内部异常",

    AGENT_NOT_FOUND: "目标 agent 未在 Registry 注册",
    AGENT_UNAVAILABLE: "目标 agent 不可用（心跳过期）",
    AUTHENTICATION_FAILED: "鉴权失败",
    PERMISSION_DENIED: "权限不足",

    TASK_NOT_FOUND: "任务不存在或已过期",
    TASK_ALREADY_CANCELED: "任务已被取消",
    TASK_UNSUPPORTED_OPERATION: "任务当前状态不支持该操作",

    CAPABILITY_NOT_REGISTERED: "请求的能力不在 AgentCard 中",
    PLAN_VALIDATION_FAILED: "Plan IR 校验失败",
    MISSING_REQUIRED_PARAM: "必填参数缺失",

    CONFIRMATION_REQUIRED: "Plan 含 WRITE 步骤，需用户确认后才能执行",
    IDEMPOTENT_REPLAY: "幂等键命中已完成的 Task，返回旧结果",
}


class A2AError(Exception):
    """A2A 协议错误基类。"""

    def __init__(self, code: int, message: str | None = None, data: dict[str, Any] | None = None):
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, "未知错误")
        self.data = data or {}
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON-RPC error 对象。"""
        result = {"code": self.code, "message": self.message}
        if self.data:
            result["data"] = self.data
        return result


class A2AParseError(A2AError):
    def __init__(self, data=None):
        super().__init__(PARSE_ERROR, data=data)


class A2AInvalidRequest(A2AError):
    def __init__(self, message: str | None = None, data=None):
        super().__init__(INVALID_REQUEST, message=message, data=data)


class A2AMethodNotFound(A2AError):
    def __init__(self, method: str):
        super().__init__(METHOD_NOT_FOUND, data={"method": method})


class A2AInvalidParams(A2AError):
    def __init__(self, message: str | None = None, data=None):
        super().__init__(INVALID_PARAMS, message=message, data=data)


class A2AInternalError(A2AError):
    def __init__(self, message: str | None = None, data=None):
        super().__init__(INTERNAL_ERROR, message=message, data=data)


class A2AAgentNotFound(A2AError):
    def __init__(self, agent_id: str):
        super().__init__(AGENT_NOT_FOUND, data={"agent_id": agent_id})


class A2AAgentUnavailable(A2AError):
    def __init__(self, agent_id: str):
        super().__init__(AGENT_UNAVAILABLE, data={"agent_id": agent_id})


class A2AAuthenticationFailed(A2AError):
    def __init__(self, reason: str = ""):
        super().__init__(AUTHENTICATION_FAILED, data={"reason": reason})


class A2APermissionDenied(A2AError):
    def __init__(self, required_scope: str = ""):
        super().__init__(PERMISSION_DENIED, data={"required_scope": required_scope})


class A2ATaskNotFound(A2AError):
    def __init__(self, task_id: str):
        super().__init__(TASK_NOT_FOUND, data={"task_id": task_id})


class A2ACapabilityNotRegistered(A2AError):
    def __init__(self, capability: str, agent_id: str = ""):
        super().__init__(CAPABILITY_NOT_REGISTERED, data={"capability": capability, "agent_id": agent_id})


class A2APlanValidationFailed(A2AError):
    def __init__(self, reason: str, step_id: str = ""):
        super().__init__(PLAN_VALIDATION_FAILED, message=reason, data={"step_id": step_id})


class A2AMissingRequiredParam(A2AError):
    def __init__(self, param: str, capability: str = ""):
        super().__init__(MISSING_REQUIRED_PARAM, data={"param": param, "capability": capability})


class A2AConfirmationRequired(A2AError):
    """Plan 含 WRITE 步骤，需用户确认。携带 request_id 与 plan 摘要，前端展示后调用 /confirm。"""

    def __init__(self, request_id: str, plan_summary: dict[str, Any] | None = None):
        super().__init__(
            CONFIRMATION_REQUIRED,
            message=ERROR_MESSAGES[CONFIRMATION_REQUIRED],
            data={"request_id": request_id, "plan_summary": plan_summary or {}},
        )


class A2AIdempotentReplay(A2AError):
    """幂等键命中已完成的 Task，重放旧结果（不视为错误，但用错误码透传给上层做语义识别）。"""

    def __init__(self, idempotency_key: str, replayed_task_id: str = ""):
        super().__init__(
            IDEMPOTENT_REPLAY,
            message=ERROR_MESSAGES[IDEMPOTENT_REPLAY],
            data={"idempotency_key": idempotency_key, "replayed_task_id": replayed_task_id},
        )


__all__ = [
    # 错误码常量
    "PARSE_ERROR", "INVALID_REQUEST", "METHOD_NOT_FOUND", "INVALID_PARAMS", "INTERNAL_ERROR",
    "AGENT_NOT_FOUND", "AGENT_UNAVAILABLE", "AUTHENTICATION_FAILED", "PERMISSION_DENIED",
    "TASK_NOT_FOUND", "TASK_ALREADY_CANCELED", "TASK_UNSUPPORTED_OPERATION",
    "CAPABILITY_NOT_REGISTERED", "PLAN_VALIDATION_FAILED", "MISSING_REQUIRED_PARAM",
    "CONFIRMATION_REQUIRED", "IDEMPOTENT_REPLAY",
    "ERROR_MESSAGES",
    # 异常类
    "A2AError",
    "A2AParseError", "A2AInvalidRequest", "A2AMethodNotFound", "A2AInvalidParams", "A2AInternalError",
    "A2AAgentNotFound", "A2AAgentUnavailable", "A2AAuthenticationFailed", "A2APermissionDenied",
    "A2ATaskNotFound",
    "A2ACapabilityNotRegistered", "A2APlanValidationFailed", "A2AMissingRequiredParam",
    "A2AConfirmationRequired", "A2AIdempotentReplay",
]