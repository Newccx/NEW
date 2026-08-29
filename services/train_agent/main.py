"""train-agent FastAPI 入口（火车票 worker agent）。"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from services.train_agent.a2a_server import mount_a2a
from services.train_agent.registry_client import TrainAgentRegistrar

logger = logging.getLogger(__name__)

AGENT_PORT = int(os.environ.get("AGENT_PORT", "8003"))
AGENT_CARD_PATH = os.environ.get(
    "AGENT_CARD_PATH",
    str(Path(__file__).parent / "agent_card.json"),
)
AGENT_REGISTRY_URL = os.environ.get("A2A_REGISTRY_URL", "http://ota-coordinator:8000/api/v1/admin/agents")
AGENT_JWT = os.environ.get("A2A_AGENT_JWT", "")


@asynccontextmanager
async def lifespan(app: FastAPI):
    registrar = TrainAgentRegistrar(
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


app = FastAPI(title="train-agent", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/healthz/ready")
async def healthz_ready():
    registrar: TrainAgentRegistrar = app.state.registrar
    if not registrar.card:
        return {"status": "starting"}
    return {
        "status": "ok",
        "agent_id": registrar.card.agent_id,
        "url": registrar.card.url,
    }


mount_a2a(app)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "services.train_agent.main:app",
        host="0.0.0.0",
        port=AGENT_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info"),
    )