"""flight-agent FastAPI 入口。

启动流程：
1. lifespan.startup：读 agent_card.json + 注册到 ota-coordinator + 启动心跳守护
2. lifespan.shutdown：优雅停止心跳 + 主动 unregister

A2A endpoint：POST /a2a（JSON-RPC 2.0）
"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from services.flight_agent.a2a_server import mount_a2a
from services.flight_agent.registry_client import FlightAgentRegistrar

logger = logging.getLogger(__name__)

# 端口与 AgentCard 路径
AGENT_PORT = int(os.environ.get("AGENT_PORT", "8002"))
AGENT_CARD_PATH = os.environ.get(
    "AGENT_CARD_PATH",
    str(Path(__file__).parent / "agent_card.json"),
)
AGENT_REGISTRY_URL = os.environ.get("A2A_REGISTRY_URL", "http://ota-coordinator:8000/api/v1/admin/agents")
AGENT_JWT = os.environ.get("A2A_AGENT_JWT", "")  # 注册时使用的 JWT（与主服务共享密钥签发）


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan：启动注册，关闭下架"""
    registrar = FlightAgentRegistrar(
        agent_card_path=AGENT_CARD_PATH,
        registry_url=AGENT_REGISTRY_URL,
        jwt=AGENT_JWT or None,
    )
    await registrar.startup()
    app.state.registrar = registrar
    try:
        yield
    finally:
        await registrar.shutdown()


app = FastAPI(
    title="flight-agent",
    version="1.0.0",
    lifespan=lifespan,
)


# ─────────────────────────── 健康检查 ───────────────────────────

@app.get("/healthz")
async def healthz():
    """存活探针：进程是否在跑"""
    return {"status": "ok"}


@app.get("/healthz/ready")
async def healthz_ready():
    """就绪探针：是否已成功注册 + 心跳存活"""
    registrar: FlightAgentRegistrar = app.state.registrar
    if not registrar.card:
        return {"status": "starting"}
    return {
        "status": "ok",
        "agent_id": registrar.card.agent_id,
        "url": registrar.card.url,
    }


# ─────────────────────────── A2A 路由 ───────────────────────────

mount_a2a(app)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "services.flight_agent.main:app",
        host="0.0.0.0",
        port=AGENT_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info"),
    )