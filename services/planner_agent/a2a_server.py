"""planner-agent A2A 服务端。

能力：
- capabilities/generate_plan：从用户目标生成 A2A Plan IR（调 LLM 或 stub）
- capabilities/validate_plan：强校验传入的 Plan IR
- tasks/send：通用入口（从 metadata.skill 路由到对应 capability）

planner-agent 启动时通过 HTTP GET 从 ota-coordinator 拉取全部 agent cards，
缓存为内存映射（agent_id → AgentCard），用于 plan_generator 拼装 LLM prompt。
"""

import logging
import os
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Request

from shared.a2a.errors import A2AInvalidParams, A2AMethodNotFound
from shared.a2a.protocol import Message, Task
from shared.a2a.transport import register_a2a_routes

from services.planner_agent.plan_generator import PlanGenerator
from services.planner_agent.plan_ir import Plan, plan_from_dict
from services.planner_agent.plan_validator import PlanValidationError, PlanValidator

logger = logging.getLogger(__name__)

REGISTRY_ADMIN_URL = os.environ.get(
    "A2A_REGISTRY_ADMIN_URL",
    "http://ota-coordinator:8000/api/v1/admin/agents",
)
PLANNER_JWT = os.environ.get("A2A_AGENT_JWT", "")


# ─────────────────────────── AgentCard 缓存 ───────────────────────────

class AgentCardCache:
    """ota-coordinator Registry 中的 agent cards 缓存（启动时载入）"""

    def __init__(self, admin_url: str, jwt: Optional[str] = None):
        self.admin_url = admin_url.rstrip("/")
        self.jwt = jwt
        self.cards: dict[str, dict] = {}

    async def load(self) -> int:
        """从 ota-coordinator GET /admin/agents 拉取全部 AgentCard。

        Returns:
        加载到的 card 数。
        """
        url = self.admin_url
        headers = {"Content-Type": "application/json"}
        if self.jwt:
            headers["Authorization"] = self.jwt if self.jwt.lower().startswith("bearer ") else f"Bearer {self.jwt}"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code != 200:
                    logger.warning(f"拉取 AgentCard 失败: HTTP {resp.status_code}")
                    return 0
                body = resp.json()
                items = (body or {}).get("data") or []
                self.cards = {c["agent_id"]: c for c in items if c.get("agent_id")}
                return len(self.cards)
        except Exception as e:
            logger.warning(f"拉取 AgentCard 异常（Registry 暂时不可达）: {e}")
            return 0

    def list_cards(self) -> list[dict]:
        return list(self.cards.values())

    def get(self, agent_id: str) -> Optional[dict]:
        return self.cards.get(agent_id)


# ─────────────────────────── Task 构造 ───────────────────────────

def _build_task(task_id: str, skill: str, params: dict, result: dict) -> dict:
    message = Message(role="user", parts=[])
    task = Task(
        id=task_id,
        status="completed",
        messages=[message],
        artifacts=[
            {"name": f"{skill}_result",
             "description": f"{skill} 返回结果",
             "parts": [{"type": "data", "data": result}]}
        ],
        metadata={"skill": skill, "params_echo": params},
    )
    return task.model_dump(exclude_none=True)


# ─────────────────────────── Dispatcher 构建 ───────────────────────────

def build_dispatcher(card_cache: AgentCardCache, plan_generator: PlanGenerator, plan_validator: PlanValidator):
    async def capabilities_generate_plan(params: dict, _request: Request) -> dict:
        goal = params.get("goal")
        if not goal:
            raise A2AInvalidParams(message="goal 必填", data={"missing": ["goal"]})
        # 每次都重新拉一次 Registry（确保 plan 用最新能力白名单）
        await card_cache.load()
        plan = await plan_generator.generate(
            goal=goal,
            agent_cards=card_cache.list_cards(),
            context=params.get("context"),
            user_constraints=params.get("user_constraints"),
        )
        # 强校验（防御 LLM 幻觉）
        plan_validator.load_from_registry(card_cache.list_cards())
        await plan_validator.validate(plan)
        return plan.model_dump(exclude_none=True)

    async def capabilities_validate_plan(params: dict, _request: Request) -> dict:
        plan_data = params.get("plan")
        if not isinstance(plan_data, dict):
            raise A2AInvalidParams(message="plan 必填（dict）", data={"missing": ["plan"]})
        plan = plan_from_dict(plan_data)
        plan_validator.load_from_registry(card_cache.list_cards())
        try:
            await plan_validator.validate(plan)
            return {"valid": True, "plan": plan.model_dump(exclude_none=True)}
        except PlanValidationError as e:
            return {"valid": False, "reason": e.reason, "step_id": e.step_id, "extra": e.extra}

    async def tasks_send(params: dict, request: Request) -> dict:
        message = params.get("message", {})
        metadata = params.get("metadata", {})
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
            raise A2AInvalidParams(message="无法确定 skill", data={"metadata": metadata})

        method_key = f"capabilities/{skill}"
        dispatcher = {
            "capabilities/generate_plan": capabilities_generate_plan,
            "capabilities/validate_plan": capabilities_validate_plan,
        }
        if method_key not in dispatcher:
            raise A2AMethodNotFound(method=method_key)
        call_params = metadata.get("params", {})
        if not call_params:
            for p in message.get("parts") or []:
                if p.get("type") == "data":
                    call_params = p.get("data", {})
                    break
        result = await dispatcher[method_key](call_params, request)
        task_id = metadata.get("task_id") or f"task-{skill}-stub"
        return _build_task(task_id, skill, call_params, result)

    async def tasks_get(params: dict, _request: Request) -> dict:
        task_id = params.get("task_id")
        if not task_id:
            raise A2AInvalidParams(message="task_id 必填")
        return {"task_id": task_id, "status": "completed", "stub": True}

    return {
        "tasks/send": tasks_send,
        "tasks/get": tasks_get,
        "capabilities/generate_plan": capabilities_generate_plan,
        "capabilities/validate_plan": capabilities_validate_plan,
    }


def mount_a2a(app: FastAPI, dispatcher: dict) -> None:
    register_a2a_routes(app, dispatcher, path="/a2a")
    logger.info(f"planner-agent A2A endpoint 已挂载: {len(dispatcher)} 个 method")


__all__ = ["AgentCardCache", "build_dispatcher", "mount_a2a"]