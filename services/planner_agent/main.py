"""planner-agent FastAPI 入口（行程规划 agent）。"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from services.planner_agent.a2a_server import (
    AgentCardCache,
    build_dispatcher,
    mount_a2a,
)
from services.planner_agent.plan_generator import PlanGenerator
from services.planner_agent.plan_validator import PlanValidator
from services.planner_agent.registry_client import PlannerAgentRegistrar

logger = logging.getLogger(__name__)

AGENT_PORT = int(os.environ.get("AGENT_PORT", "8001"))
AGENT_CARD_PATH = os.environ.get(
    "AGENT_CARD_PATH",
    str(Path(__file__).parent / "agent_card.json"),
)
AGENT_REGISTRY_URL = os.environ.get("A2A_REGISTRY_URL", "http://ota-coordinator:8000/api/v1/admin/agents")
AGENT_JWT = os.environ.get("A2A_AGENT_JWT", "")

# 可选：传入项目共享 LLM client（实际 LLM 调用）
LLM_CLIENT: Any = None
try:
    from app.agent.llm_client import llm_client as _shared_llm  # type: ignore
    LLM_CLIENT = _shared_llm
except Exception:
    # 独立部署或 llm_client 不可用时降级为 None
    LLM_CLIENT = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    registrar = PlannerAgentRegistrar(
        agent_card_path=AGENT_CARD_PATH,
        registry_url=AGENT_REGISTRY_URL,
        jwt=AGENT_JWT or None,
    )
    await registrar.startup()
    app.state.registrar = registrar

    # 构造 card cache + dispatcher
    card_cache = AgentCardCache(admin_url=AGENT_REGISTRY_URL, jwt=AGENT_JWT or None)
    await card_cache.load()
    plan_generator = PlanGenerator(llm_client=LLM_CLIENT)
    plan_validator = PlanValidator(registry_cards=card_cache.list_cards())
    dispatcher = build_dispatcher(card_cache, plan_generator, plan_validator)
    mount_a2a(app, dispatcher)
    app.state.card_cache = card_cache
    app.state.plan_generator = plan_generator
    app.state.plan_validator = plan_validator
    logger.info(f"planner-agent 启动完成：AgentCard 缓存 {len(card_cache.list_cards())} 个")
    try:
        yield
    finally:
        await registrar.shutdown()


app = FastAPI(title="planner-agent", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/healthz/ready")
async def healthz_ready():
    registrar: PlannerAgentRegistrar = app.state.registrar
    if not registrar.card:
        return {"status": "starting"}
    return {
        "status": "ok",
        "agent_id": registrar.card.agent_id,
        "url": registrar.card.url,
        "cached_agents": len(app.state.card_cache.list_cards()) if hasattr(app.state, "card_cache") else 0,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "services.planner_agent.main:app",
        host="0.0.0.0",
        port=AGENT_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info"),
    )