"""booking-service A2A 服务端。

挂载 /a2a JSON-RPC 2.0 endpoint，把 capabilities/booking.* 方法注册为 dispatcher。
业务结果 → A2A Task status 映射：
- result.ok=true         → completed
- code∈{MISSING_IDEMPOTENCY_KEY, INVALID_ARGUMENT, CITY_NOT_FOUND} → input_required
- 其他（资源不存在/被拒/系统异常）→ failed
"""

import logging
from typing import Any

from fastapi import FastAPI, Request

from shared.a2a.errors import A2AInvalidParams, A2AMethodNotFound
from shared.a2a.protocol import Message, Task
from shared.a2a.transport import register_a2a_routes

from services.booking_service.booking_service import (
    MISSING_IDEMPOTENCY_KEY,
    get_capability_methods,
)

logger = logging.getLogger(__name__)

# A2A 状态映射：业务失败码 → A2A Task status
_INPUT_REQUIRED_CODES = {
    MISSING_IDEMPOTENCY_KEY,  # 缺幂等键
    "INVALID_ARGUMENT",        # 参数无效
    "CITY_NOT_FOUND",          # 城市无法识别（保留以兼容混合产品）
}


def _build_task(task_id: str, skill: str, params: dict, result: dict) -> dict:
    """业务 result dict → A2A Task dict。"""
    if result.get("ok"):
        status = "completed"
    elif result.get("code") in _INPUT_REQUIRED_CODES:
        status = "input_required"
    else:
        status = "failed"

    message = Message(role="user", parts=[])
    task = Task(
        id=task_id,
        status=status,
        messages=[message],
        artifacts=[{
            "name": f"{skill}_result",
            "description": f"{skill} 返回结果",
            "parts": [{"type": "data", "data": result}],
        }],
        metadata={"skill": skill, "params_echo": params},
    )
    return task.model_dump(exclude_none=True)


def build_dispatcher() -> dict:
    """构造 A2A method → handler 映射。

    协议约定：
    - tasks/send：通用入口（params.message.parts[0].text 解析为 skill）
    - capabilities/booking.*：直接调用对应 skill
    - tasks/get：返回 task_id 的当前状态（骨架阶段返回 completed stub）
    """
    capability_methods = get_capability_methods()

    async def tasks_get(params: dict, request: Request) -> dict:
        task_id = params.get("task_id")
        if not task_id:
            raise A2AInvalidParams(message="task_id 必填", data={"missing": ["task_id"]})
        # 骨架阶段：所有 GET 都返回 completed 占位
        return {"task_id": task_id, "status": "completed", "stub": True}

    async def tasks_send(params: dict, request: Request) -> dict:
        message = params.get("message", {})
        metadata = params.get("metadata", {})
        # 解析 metadata.skill（或从 parts[0].text 第一行 "skill:xxx" 解析）
        skill = metadata.get("skill")
        if not skill:
            parts = message.get("parts") or []
            for p in parts:
                if p.get("type") == "text":
                    text = p.get("text", "")
                    if text.startswith("skill:"):
                        skill = text.split(":", 1)[1].strip()
                        break
        if not skill:
            raise A2AInvalidParams(
                message="无法确定 skill（metadata.skill 或 parts[0].text 'skill:xxx'）",
                data={"metadata": metadata, "message": message},
            )

        method_key = f"capabilities/{skill}"
        if method_key not in capability_methods:
            raise A2AMethodNotFound(method=method_key)

        method = capability_methods[method_key]
        # 解析 params（来自 metadata.params 或 message.parts[0].data）
        call_params = metadata.get("params", {})
        if not call_params:
            for p in message.get("parts") or []:
                if p.get("type") == "data":
                    call_params = p.get("data", {})
                    break

        result = await method(call_params, request)
        task_id = metadata.get("task_id") or f"task-{skill}-stub"
        return _build_task(task_id, skill, call_params, result)

    # 组装 dispatcher
    dispatcher: dict[Any, Any] = {
        "tasks/send": tasks_send,
        "tasks/get": tasks_get,
        **capability_methods,  # 直接 capabilities/booking.reserve 等
    }
    return dispatcher


def mount_a2a(app: FastAPI) -> None:
    """挂载 A2A 路由到 booking-service FastAPI app。"""
    dispatcher = build_dispatcher()
    register_a2a_routes(app, dispatcher, path="/a2a")
    logger.info(f"booking-service A2A endpoint 已挂载: {len(dispatcher)} 个 method")


__all__ = ["build_dispatcher", "mount_a2a"]