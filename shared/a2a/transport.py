"""A2A 协议 transport 层（HTTP 客户端 + FastAPI 服务端）。

基于 JSON-RPC 2.0 over HTTP：
- 客户端：A2AClient 调用远端 agent（tasks/send / tasks/get）
- 服务端：register_a2a_routes(app, dispatcher) 把 /a2a endpoint 挂到 FastAPI
- SSE：sendSubscribe 流式返回 task 状态变化（本期最小实现：直接返回 completed）

不引入第三方 SDK（Google a2a-sdk / langchain-a2a），按 plan 自研薄层。
"""

import json
import logging
import uuid
from typing import Any, AsyncIterator, Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from shared.a2a.jsonrpc import (
    make_error_response,
    parse_jsonrpc_request,
)
from shared.a2a.errors import (
    A2AAgentNotFound,
    A2AError,
    A2AInternalError,
    A2AInvalidParams,
    A2AMethodNotFound,
)
from shared.a2a.protocol import Message, Task

logger = logging.getLogger(__name__)


# ─────────────────────────── 客户端 ───────────────────────────

class A2AClient:
    """A2A HTTP 客户端（调用远端 agent）。

    典型用法：
        client = A2AClient("http://flight-agent:8002", jwt=token, trace_id=tid)
        task = await client.send(message)
    """

    def __init__(
        self,
        base_url: str,
        jwt: Optional[str] = None,
        trace_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        user_agent: Optional[str] = None,
        timeout: float = 30.0,
    ):
        # base_url 去掉尾部 /
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._headers = self._build_headers(jwt, trace_id, correlation_id, user_agent)
        self._client: Optional[httpx.AsyncClient] = None

    @staticmethod
    def _build_headers(jwt, trace_id, correlation_id, user_agent) -> dict[str, str]:
        h: dict[str, str] = {"Content-Type": "application/json"}
        if jwt:
            h["Authorization"] = f"Bearer {jwt}" if not jwt.startswith("Bearer ") else jwt
        if trace_id:
            h["X-Trace-Id"] = trace_id
        if correlation_id:
            h["X-Correlation-Id"] = correlation_id
        if user_agent:
            h["X-User-Agent"] = user_agent
        return h

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        client = await self._get_client()
        # base_url 可能是完整 endpoint（含 /a2a，来自 AgentCard.url）或纯 host
        url = self.base_url if self.base_url.endswith("/a2a") else f"{self.base_url}/a2a"
        try:
            resp = await client.post(url, json=payload, headers=self._headers)
            if resp.status_code != 200:
                raise A2AInternalError(
                    message=f"远端返回 HTTP {resp.status_code}",
                    data={"url": url, "body": resp.text[:200]},
                )
            return resp.json()
        except httpx.RequestError as e:
            raise A2AAgentNotFound(agent_id=self.base_url) if "connection" in str(e).lower() else \
                A2AInternalError(message=f"网络错误: {e}")

    async def send(self, message: Message, metadata: Optional[dict] = None) -> Task:
        """tasks/send：同步发送消息，返回完整 Task。"""
        payload = {
            "jsonrpc": "2.0",
            "method": "tasks/send",
            "params": {
                "message": message.model_dump(exclude_none=True),
                "metadata": metadata or {},
            },
            "id": str(uuid.uuid4()),
        }
        resp = await self._post(payload)
        if "error" in resp:
            err = resp["error"]
            raise A2AInternalError(message=err.get("message"), data=err.get("data"))
        return Task.model_validate(resp["result"])

    async def get(self, task_id: str) -> Task:
        """tasks/get：查询任务状态。"""
        payload = {
            "jsonrpc": "2.0",
            "method": "tasks/get",
            "params": {"task_id": task_id},
            "id": str(uuid.uuid4()),
        }
        resp = await self._post(payload)
        if "error" in resp:
            err = resp["error"]
            raise A2AInternalError(message=err.get("message"), data=err.get("data"))
        return Task.model_validate(resp["result"])


# ─────────────────────────── 服务端 dispatch ───────────────────────────

# Dispatcher 类型：method name → async handler(params, request) → result dict
Dispatcher = dict[str, Callable[[dict, Request], Any]]


def register_a2a_routes(app, dispatcher: Dispatcher, path: str = "/a2a") -> APIRouter:
    """注册 A2A endpoint 到 FastAPI app。

    Dispatcher 示例：
        {
            "tasks/send": handle_send,
            "tasks/get": handle_get,
        }
    """
    router = APIRouter()

    @router.post(path)
    async def a2a_endpoint(request: Request):
        """JSON-RPC 2.0 入口。"""
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(make_error_response(-32700, "JSON 解析失败"))

        try:
            req = parse_jsonrpc_request(body)
        except Exception as e:  # A2AError 子类
            return JSONResponse(e.to_dict() if hasattr(e, "to_dict") else
                make_error_response(e.code, e.message, data=e.data or None))

        method = req.method
        if method not in dispatcher:
            err = A2AMethodNotFound(method=method)
            return JSONResponse(make_error_response(err.code, err.message, id=req.id, data=err.data))

        try:
            result = await dispatcher[method](req.params, request)
            if not isinstance(result, dict):
                result = {"value": result}
            return JSONResponse({"jsonrpc": "2.0", "result": result, "id": req.id})
        except A2AError as e:
            # A2A 协议错误（含 InvalidParams / AgentNotFound / MethodNotFound 等）
            return JSONResponse(make_error_response(e.code, e.message, id=req.id, data=e.data))
        except Exception as e:
            logger.exception(f"A2A handler 异常: {method}")
            err = A2AInternalError(message=str(e))
            return JSONResponse(make_error_response(err.code, err.message, id=req.id, data=err.data))

    app.include_router(router)
    return router


# ─────────────────────────── 工具方法 ───────────────────────────

def new_trace_id() -> str:
    """生成新的全链路 trace_id。"""
    return uuid.uuid4().hex


__all__ = [
    "A2AClient",
    "Dispatcher",
    "new_trace_id",
    "register_a2a_routes",
]