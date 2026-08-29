"""JSON-RPC 2.0 协议包装。

A2A 协议（Google A2A spec）以 JSON-RPC 2.0 为传输层，本模块：
- 定义 JSON-RPC 2.0 请求/响应/错误 Pydantic 模型
- 提供 make_request / make_response / make_error 工厂函数
- 提供 parse_jsonrpc_request 严格解析器（拒绝非法输入）
"""

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from shared.a2a.errors import (
    A2AError,
    A2AInvalidRequest,
    A2AParseError,
)


# ─────────────────────────── Pydantic 模型 ───────────────────────────

class JSONRPCError(BaseModel):
    """JSON-RPC 2.0 错误对象。"""

    code: int
    message: str
    data: dict[str, Any] | None = None


class JSONRPCRequest(BaseModel):
    """JSON-RPC 2.0 请求。

    method: 调用的方法名（如 "tasks/send"、"tasks/sendSubscribe"、"tasks/get"）
    params: 方法参数（dict；具体结构由 method 决定）
    id: 请求标识，字符串或整数
    """

    jsonrpc: str = Field(default="2.0")
    method: str
    params: dict[str, Any] = Field(default_factory=dict)
    id: str | int


class JSONRPCResponse(BaseModel):
    """JSON-RPC 2.0 响应（成功）。"""

    jsonrpc: str = "2.0"
    result: dict[str, Any]
    id: str | int


class JSONRPCErrorResponse(BaseModel):
    """JSON-RPC 2.0 响应（失败）。"""

    jsonrpc: str = "2.0"
    error: JSONRPCError
    id: str | int | None = None


# ─────────────────────────── 工厂函数 ───────────────────────────

def make_request(method: str, params: dict[str, Any], id: str | int) -> dict[str, Any]:
    """构造合法 JSON-RPC 请求字典。"""
    return JSONRPCRequest(method=method, params=params, id=id).model_dump(exclude_none=True)


def make_response(result: dict[str, Any], id: str | int) -> dict[str, Any]:
    """构造成功响应字典。"""
    return JSONRPCResponse(result=result, id=id).model_dump(exclude_none=True)


def make_error_response(
    code: int, message: str, id: str | int | None = None, data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造错误响应字典。"""
    return JSONRPCErrorResponse(
        error=JSONRPCError(code=code, message=message, data=data),
        id=id,
    ).model_dump(exclude_none=True)


def error_to_response(error: A2AError, id: str | int | None = None) -> dict[str, Any]:
    """把 A2AError 异常转换为 JSON-RPC 错误响应字典。"""
    return make_error_response(
        code=error.code, message=error.message, id=id, data=error.data or None,
    )


# ─────────────────────────── 解析器 ───────────────────────────

def parse_jsonrpc_request(payload: Any) -> JSONRPCRequest:
    """严格解析 JSON-RPC 请求。

    抛出：
    - A2AParseError：payload 不是合法 JSON 结构
    - A2AInvalidRequest：JSON 合法但缺少 method / jsonrpc 字段

    注意：本函数不校验 method 是否被支持（那是 dispatcher 的职责）。
    """
    if not isinstance(payload, dict):
        raise A2AParseError(data={"received_type": type(payload).__name__})

    try:
        return JSONRPCRequest.model_validate(payload)
    except ValidationError as e:
        raise A2AInvalidRequest(
            message="JSON-RPC 请求字段校验失败",
            data={"errors": e.errors(include_url=False)},
        ) from e


__all__ = [
    "JSONRPCError",
    "JSONRPCErrorResponse",
    "JSONRPCRequest",
    "JSONRPCResponse",
    "error_to_response",
    "make_error_response",
    "make_request",
    "make_response",
    "parse_jsonrpc_request",
]