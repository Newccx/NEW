"""ota-coordinator 服务主入口（FastAPI）。

端点：
- GET  /healthz                   存活探针
- GET  /api/v1/capabilities       业务能力白名单
- POST /api/v1/chat               主入口：用户文本 → 路由 → planner → 编排 → 聚合
- POST /api/v1/orchestrate        直接接收 Plan 编排（调试 / 复用）

启动流程（lifespan）：
1. 从 REGISTRY_URL 拉取已注册 agent 列表，灌入 resolver
2. 构造 dispatcher / orchestrator
3. 注册到 Registry（self-register）并启动心跳守护
4. 退出时优雅关闭心跳 + httpx 连接
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from shared.a2a.auth import extract_jwt, extract_trace_id
from shared.a2a.errors import A2AAgentNotFound, A2AError
from shared.a2a.protocol import AgentCard
from shared.a2a.transport import new_trace_id

from services.ota_coordinator.a2a_dispatcher import A2ADispatcher, AgentCardResolver
from services.ota_coordinator.capability_router import (
    FIELD_LABELS,
    capability_router,
    user_input_extractor,
)
from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
from services.planner_agent.plan_ir import Plan, plan_from_dict

logger = logging.getLogger(__name__)

REGISTRY_URL = os.environ.get(
    "A2A_REGISTRY_URL",
    "http://localhost:8000/api/v1/admin/agents",
)
SELF_AGENT_ID = os.environ.get(
    "OTA_COORDINATOR_AGENT_ID", "ota-coordinator-v1",
)
SELF_AGENT_URL = os.environ.get(
    "OTA_COORDINATOR_A2A_URL", "http://ota-coordinator:8000/a2a",
)
SELF_JWT = os.environ.get("A2A_AGENT_JWT", "")


# ─────────────────────────── 请求/响应模型 ───────────────────────────

class ChatRequest(BaseModel):
    user_input: str
    session_id: str | None = None
    user_constraints: dict[str, Any] | None = None
    capability_id: str | None = None  # 上游已识别的业务能力 ID（跳过关键词路由）


class ChatResponse(BaseModel):
    goal: str
    capability_id: str | None
    overall_status: str
    step_results: list[dict]
    trace_id: str
    plan: dict | None = None  # 调通的完整 Plan IR（前端可展示）
    message: str | None = None  # 缺必填信息时的明确补充提示（优先级高于 step_results 聚合文本）
    missing_fields: list[dict] | None = None  # 结构化缺失字段：[{field, label, current_value}]，前端可列表渲染
    extracted_params: dict | None = None  # 已抽取的参数（缺字段时供前端预填表单）


class OrchestrateRequest(BaseModel):
    plan: dict


# ─────────────────────────── Registry 客户端 ───────────────────────────

class RegistryClient:
    """精简 Registry 客户端：仅查询与 self-register/heartbeat。"""

    def __init__(self, base_url: str, jwt: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self._headers: dict[str, str] = {"Content-Type": "application/json"}
        if jwt:
            self._headers["Authorization"] = jwt if jwt.lower().startswith("bearer ") else f"Bearer {jwt}"

    async def list(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.get(self.base_url, headers=self._headers)
            if resp.status_code != 200:
                raise RuntimeError(f"Registry list 失败: HTTP {resp.status_code}")
            body = resp.json()
            return (body or {}).get("data") or []

    async def register(self, card: AgentCard) -> bool:
        # admin 端点是 /register（POST body 是 AgentCard）
        url = f"{self.base_url}/register"
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.post(url, json=card.model_dump(exclude_none=True), headers=self._headers)
            return resp.status_code == 200

    async def heartbeat(self, agent_id: str) -> bool:
        url = f"{self.base_url}/{agent_id}/heartbeat"
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.post(url, headers=self._headers)
            return resp.status_code == 200


# ─────────────────────────── 自注册 AgentCard ───────────────────────────

def _self_agent_card() -> AgentCard:
    """ota-coordinator 自身的 AgentCard（注册到 Registry）"""
    return AgentCard(
        agent_id=SELF_AGENT_ID,
        name="OTA Coordinator",
        description="差旅申请 / 行程规划 / 订票订酒店统一入口，调用 planner-agent 拆解为 A2A 任务序列并串行 dispatch 到 worker agent。",
        version="1.0.0",
        url=SELF_AGENT_URL,
        capabilities=[
            {"name": "capabilities/list_ota_capabilities",
             "description": "列出 ota-coordinator 业务能力白名单",
             "required_params": []},
            {"name": "capabilities/chat",
             "description": "主入口：用户文本 → 业务路由 → planner-agent → 编排",
             "required_params": ["user_input"]},
        ],
        skills=["ota-orchestration", "trip-planning", "langgraph"],
        authentication={"type": "jwt", "scopes": ["user"]},
        metadata={"role": "coordinator"},
    )


async def _heartbeat_loop(registry: RegistryClient, agent_id: str, interval: int = 30) -> None:
    """周期心跳守护：每 interval 秒向 Registry 续期一次，保持 active。"""
    while True:
        await asyncio.sleep(interval)
        try:
            await registry.heartbeat(agent_id)
        except Exception as e:
            logger.warning(f"心跳失败（忽略）: {e}")


# ─────────────────────────── Lifespan ───────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动 / 关闭钩子"""
    registry = RegistryClient(REGISTRY_URL, jwt=SELF_JWT or None)
    resolver = AgentCardResolver()
    dispatcher = A2ADispatcher(jwt=None, trace_id=new_trace_id(), user_agent=SELF_AGENT_ID)
    orchestrator = OtaOrchestrator(dispatcher)

    # 1. 从 Registry 加载 agent 列表
    try:
        cards = await registry.list()
        n = resolver.load(cards)
        logger.info(f"已加载 Registry: {n} 个 agent")
    except Exception as e:
        logger.warning(f"Registry 加载失败（继续启动）: {e}")

    dispatcher.bind_resolver(resolver)
    app.state.resolver = resolver
    app.state.dispatcher = dispatcher
    app.state.orchestrator = orchestrator
    app.state.registry = registry

    # 2. 自注册 + 周期心跳守护（保持 effective_status=active）
    try:
        ok = await registry.register(_self_agent_card())
        logger.info(f"自注册结果: {ok}")
    except Exception as e:
        logger.warning(f"自注册失败（继续运行）: {e}")

    heartbeat_task = asyncio.create_task(_heartbeat_loop(registry, SELF_AGENT_ID))

    try:
        yield
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        await dispatcher.close()


# ─────────────────────────── FastAPI app ───────────────────────────

app = FastAPI(title="ota-coordinator", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "ota-coordinator"}


@app.get("/api/v1/capabilities")
async def list_capabilities():
    """业务能力白名单（前端展示 / 调试）"""
    return {"status": "ok", "data": capability_router.list_capabilities()}


@app.post("/api/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request):
    """主入口：用户文本 → 业务路由 → planner-agent generate_plan → 编排 → 聚合。"""
    trace_id = extract_trace_id(request) or new_trace_id()
    jwt = extract_jwt(request)
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    dispatcher.set_trace_context(trace_id, correlation_id=req.session_id)

    # 1. 业务能力路由（上游已识别能力时按 ID 直取，否则关键词路由）
    cap = capability_router.get(req.capability_id) if req.capability_id else None
    if cap is None:
        cap = capability_router.route(req.user_input)
    if cap is None:
        return ChatResponse(
            goal=req.user_input,
            capability_id=None,
            overall_status="rejected",
            step_results=[],
            trace_id=trace_id,
            plan=None,
        )

    # 2. 构造传给 planner-agent 的 goal（带 planner_skill + 用户上下文）
    extracted_params = user_input_extractor.extract(cap, req.user_input)

    # 2.5 必填信息校验：城市/站点等无法缺省的字段缺失时，直接返回结构化补充提示，
    #     前端用 missing_fields 列表渲染「还缺什么」并用 extracted_params 预填表单。
    missing = user_input_extractor.missing_required_inputs(cap, extracted_params)
    if missing:
        missing_fields = [
            {
                "field": f,
                "label": FIELD_LABELS.get(f, f),
                "current_value": extracted_params.get(f),
            }
            for f in missing
        ]
        labels = "、".join(item["label"] for item in missing_fields)
        return ChatResponse(
            goal=req.user_input,
            capability_id=cap.capability_id,
            overall_status="rejected",
            step_results=[],
            trace_id=trace_id,
            plan=None,
            message=f"请补充：{labels}",
            missing_fields=missing_fields,
            extracted_params=extracted_params,
        )

    user_input = req.user_input
    goal = (
        f"{req.user_input}\n"
        f"[capability: {cap.capability_id}]\n"
        f"[skill: {cap.planner_skill}]\n"
        f"[extracted_params: {extracted_params}]"
    )

    # 3. 调 planner-agent generate_plan
    try:
        plan_task = await dispatcher.call_planner(
            skill="generate_plan",
            params={
                "goal": goal,
                "context": {"user_input": user_input, "extracted_params": extracted_params},
                "user_constraints": req.user_constraints or {},
            },
            task_id=f"chat-{trace_id[:8]}",
        )
    except A2AAgentNotFound as e:
        raise HTTPException(status_code=503, detail=f"planner-agent 不可达: {e}")
    except A2AError as e:
        raise HTTPException(status_code=502, detail=f"planner-agent 错误: {e.message}")

    # 4. 从 planner-agent artifact 提取 Plan
    plan_dict = _extract_plan_from_task(plan_task)
    if not plan_dict:
        raise HTTPException(status_code=502, detail="planner-agent 返回的 Task 不含 Plan")
    plan: Plan = plan_from_dict(plan_dict)

    # 5. 编排：拓扑序 dispatch 到 worker agent
    result = await orchestrator.run_plan(plan)

    return ChatResponse(
        goal=plan.goal,
        capability_id=cap.capability_id,
        overall_status=result.overall_status,
        step_results=[r.to_dict() for r in result.step_results],
        trace_id=trace_id,
        plan=plan.model_dump(exclude_none=True),
    )


@app.post("/api/v1/orchestrate")
async def orchestrate(req: OrchestrateRequest, request: Request):
    """直接接收 Plan（绕过 planner-agent），用于调试 / 复用编排器。"""
    trace_id = extract_trace_id(request) or new_trace_id()
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    dispatcher.set_trace_context(trace_id)
    plan: Plan = plan_from_dict(req.plan)
    result = await orchestrator.run_plan(plan)
    return {"status": "ok", "data": result.to_dict(), "trace_id": trace_id}


# ─────────────────────────── 工具方法 ───────────────────────────

def _extract_plan_from_task(task) -> dict | None:
    """从 planner-agent 返回的 Task 中提取 Plan dict（artifacts[0].parts[0].data）"""
    for art in task.artifacts or []:
        for part in art.parts or []:
            data = getattr(part, "data", None) if hasattr(part, "type") else part.get("data")
            if data:
                return data
    return None


__all__ = ["app", "lifespan"]