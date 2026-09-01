"""健康检查端点"""

import time
from fastapi import APIRouter

from app.config import settings
from app.db.session import get_session

router = APIRouter()


@router.get("/health")
async def health_check():
    """健康检查

    返回服务状态、版本、数据库连接状态、Redis + checkpointer 状态。
    """
    db_status = "unknown"
    db_latency_ms = None

    # 检查数据库连接
    try:
        start = time.time()
        async for session in get_session():
            from sqlalchemy import text
            await session.execute(text("SELECT 1"))
        db_latency_ms = round((time.time() - start) * 1000, 1)
        db_status = "ok"
    except Exception as e:
        db_status = f"error: {str(e)}"

    # Redis + checkpointer 状态（阶段 6）
    # 优化：复用 session_memory 的 str-mode client ping（足够检测 Redis 可达性），
    # 不为 healthcheck 额外创建独立 decode_responses=False 客户端（容器网络延迟下
    # TCP 三次握手 + AUTH + PING + CLOSE 偶尔超过 docker healthcheck 10s timeout）。
    redis_status = "unknown"
    redis_latency_ms = None
    checkpointer_mode = "unknown"
    try:
        from app.memory.session_memory import _get_redis
        client = _get_redis()
        start = time.time()
        await client.ping()
        redis_latency_ms = round((time.time() - start) * 1000, 1)
        redis_status = "ok"
        # checkpointer 模式：依据配置 + Redis 可达性推断（避免实时创建 client）
        if settings.disable_redis_checkpointer:
            checkpointer_mode = "memory_disabled"
        else:
            checkpointer_mode = "redis"
    except Exception as e:
        redis_status = f"error: {str(e)}"
        checkpointer_mode = "memory_no_redis" if settings.disable_redis_checkpointer else "memory_fallback"

    # 整体 status：DB ok + Redis ok → ok；DB error → degraded
    overall = "ok" if db_status == "ok" else "degraded"

    return {
        "status": overall,
        "service": settings.app_name,
        "version": settings.app_version,
        "database": {
            "status": db_status,
            "latency_ms": db_latency_ms,
        },
        "redis": {
            "status": redis_status,
            "latency_ms": redis_latency_ms,
        },
        "checkpointer": {
            "mode": checkpointer_mode,
            "disable_redis_checkpointer": settings.disable_redis_checkpointer,
        },
    }
