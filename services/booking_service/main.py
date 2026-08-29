"""booking-service FastAPI 入口（订单编排 worker agent，独立微服务）。

启动流程（lifespan.startup 严格顺序）：
1. IdempotencyStore.startup()            —— 建 MySQL 引擎 + Redis 连接
2. booking_service.bind_store(store)     —— 把 store 注入到全局单例
3. BookingServiceRegistrar.startup()     —— 注册 AgentCard + 启动心跳守护
（yield）

关闭流程（lifespan.shutdown 严格逆序）：
1. BookingServiceRegistrar.shutdown()    —— 停心跳 + 主动 unregister
2. （bind_store 无 IO）
3. IdempotencyStore.shutdown()           —— 关 MySQL + Redis

A2A endpoint：POST /a2a（JSON-RPC 2.0）
端口：AGENT_PORT=8006
"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from services.booking_service.a2a_server import mount_a2a
from services.booking_service.booking_service import bind_store
from services.booking_service.idempotency_store import IdempotencyStore
from services.booking_service.registry_client import BookingServiceRegistrar

logger = logging.getLogger(__name__)

# 端口与 AgentCard 路径
AGENT_PORT = int(os.environ.get("AGENT_PORT", "8006"))
AGENT_CARD_PATH = os.environ.get(
    "AGENT_CARD_PATH",
    str(Path(__file__).parent / "agent_card.json"),
)
AGENT_REGISTRY_URL = os.environ.get(
    "A2A_REGISTRY_URL",
    "http://ota-coordinator:8000/api/v1/admin/agents",
)
AGENT_JWT = os.environ.get("A2A_AGENT_JWT", "")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan：建幂等存储 + 注册，关闭逆序。"""
    # 1. 幂等存储（必须先于业务调用）
    store = IdempotencyStore()
    await store.startup()
    app.state.store = store

    # 2. 注入到业务单例（reserve/confirm/cancel/refund 都走 store）
    bind_store(store)

    # 3. 注册 + 心跳
    registrar = BookingServiceRegistrar(
        agent_card_path=AGENT_CARD_PATH,
        registry_url=AGENT_REGISTRY_URL,
        jwt=AGENT_JWT or None,
    )
    await registrar.startup()
    app.state.registrar = registrar

    try:
        yield
    finally:
        # 逆序关闭
        await registrar.shutdown()
        await store.shutdown()


app = FastAPI(
    title="booking-service",
    version="1.0.0",
    lifespan=lifespan,
)


# ─────────────────────────── 健康检查 ───────────────────────────

@app.get("/healthz")
async def healthz():
    """存活探针：进程是否在跑。"""
    return {"status": "ok"}


@app.get("/healthz/ready")
async def healthz_ready():
    """就绪探针：是否已成功注册 + 心跳存活 + 幂等存储就绪。"""
    registrar: BookingServiceRegistrar = app.state.registrar
    store: IdempotencyStore = app.state.store
    if not registrar.card or not store:
        return {"status": "starting"}
    return {
        "status": "ok",
        "agent_id": registrar.card.agent_id,
        "url": registrar.card.url,
        "store": {
            "mysql": store._engine is not None,
            "redis": store._redis is not None,
            "ttl_seconds": store.ttl_seconds,
        },
    }


# ─────────────────────────── A2A 路由 ───────────────────────────

mount_a2a(app)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "services.booking_service.main:app",
        host="0.0.0.0",
        port=AGENT_PORT,
        log_level=os.environ.get("LOG_LEVEL", "info"),
    )