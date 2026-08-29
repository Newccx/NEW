"""ota-coordinator 中间态存储（Redis）。

阶段 2 需求：
- /api/v1/plan  跑 READ 步骤后把 Plan + READ 结果缓存到 Redis，返回 request_id
- /api/v1/confirm 按 request_id 取出 Plan，跑 WRITE 步骤
- TTL：pending_confirm 阶段 1800s；completed 阶段 600s

key 格式：a2a:plan:{request_id}

设计原则（CLAUDE.md: Simplicity First）：
- 只用 Redis 字符串 + JSON 序列化（不引入 Hash/Stream）
- 单例 redis.asyncio.Redis 连接池
- 优雅降级：Redis 不可达时抛 RuntimeError，让上层显式 503
"""

import asyncio
import json
import logging
import os
from typing import Any, Optional

import redis.asyncio as redis_async

logger = logging.getLogger(__name__)


# ─────────────────────────── Redis 连接池 ───────────────────────────

REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", "6379"))
REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD") or None

# TTL 策略
TTL_PENDING_CONFIRM = 1800   # 30 分钟：等用户确认的最大窗口
TTL_COMPLETED = 600          # 10 分钟：完成后保留窗口（防短时重放）

KEY_PREFIX = "a2a:plan:"


_pool: Optional[redis_async.Redis] = None
_pool_lock = asyncio.Lock()


async def init_redis_pool() -> redis_async.Redis:
    """初始化全局 Redis 连接池（lifespan 启动时调用）。

    Returns:
        redis.asyncio.Redis 实例

    Raises:
        RuntimeError: Redis 不可达
    """
    global _pool
    async with _pool_lock:
        if _pool is not None:
            return _pool
        try:
            client = redis_async.Redis(
                host=REDIS_HOST,
                port=REDIS_PORT,
                password=REDIS_PASSWORD,
                decode_responses=True,
                socket_connect_timeout=3,
                socket_timeout=3,
            )
            # 启动时 ping 一次（不健康则抛）
            await client.ping()
            _pool = client
            logger.info(
                f"Redis 连接池已初始化 host={REDIS_HOST} port={REDIS_PORT}"
                f"{'（带密码）' if REDIS_PASSWORD else ''}"
            )
            return _pool
        except Exception as e:
            logger.error(f"Redis 初始化失败: {e}")
            raise RuntimeError(f"Redis 不可达: {e}") from e


async def close_redis_pool() -> None:
    """关闭全局 Redis 连接池（lifespan 关闭时调用）。"""
    global _pool
    async with _pool_lock:
        if _pool is not None:
            try:
                await _pool.close()
            except Exception as e:
                logger.warning(f"Redis 关闭异常（忽略）: {e}")
            _pool = None
            logger.info("Redis 连接池已关闭")


def get_pool() -> redis_async.Redis:
    """取当前连接池（必须先 init_redis_pool）。"""
    if _pool is None:
        raise RuntimeError("Redis 连接池未初始化，请先调用 init_redis_pool()")
    return _pool


# ─────────────────────────── 状态常量 ───────────────────────────

STATUS_PENDING_CONFIRM = "pending_confirm"   # /plan 跑完 READ，等待用户确认
STATUS_COMPLETED = "completed"               # /confirm 跑完 WRITE


# ─────────────────────────── PlanStore ───────────────────────────

class PlanStore:
    """Plan 中间态存取：保存 → 加载 → 标记完成。"""

    def __init__(self, pool: redis_async.Redis | None = None):
        self.pool = pool or get_pool()

    @staticmethod
    def _key(request_id: str) -> str:
        return f"{KEY_PREFIX}{request_id}"

    async def save(
        self,
        request_id: str,
        payload: dict[str, Any],
        ttl: int = TTL_PENDING_CONFIRM,
    ) -> None:
        """保存 payload（覆盖式）。TTL 到期后自动清理。"""
        key = self._key(request_id)
        body = json.dumps(payload, ensure_ascii=False, default=str)
        await self.pool.set(key, body, ex=ttl)
        logger.debug(f"PlanStore.save key={key} ttl={ttl} bytes={len(body)}")

    async def load(self, request_id: str) -> dict[str, Any] | None:
        """加载 payload；不存在返回 None。"""
        key = self._key(request_id)
        raw = await self.pool.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            logger.error(f"PlanStore.load 反序列化失败 key={key}: {e}")
            return None

    async def get_status(self, request_id: str) -> str | None:
        """只读 status 字段；不存在返回 None。"""
        payload = await self.load(request_id)
        if payload is None:
            return None
        return payload.get("status")

    async def mark_completed(
        self,
        request_id: str,
        result: dict[str, Any],
        ttl: int = TTL_COMPLETED,
    ) -> None:
        """把 payload 标记为 completed 并写入最终 result。"""
        payload = await self.load(request_id)
        if payload is None:
            logger.warning(f"PlanStore.mark_completed 未找到 key={self._key(request_id)}")
            return
        payload["status"] = STATUS_COMPLETED
        payload["result"] = result
        await self.save(request_id, payload, ttl=ttl)
        logger.debug(f"PlanStore.mark_completed key={self._key(request_id)} ttl={ttl}")


__all__ = [
    "PlanStore",
    "init_redis_pool",
    "close_redis_pool",
    "get_pool",
    "STATUS_PENDING_CONFIRM",
    "STATUS_COMPLETED",
    "TTL_PENDING_CONFIRM",
    "TTL_COMPLETED",
    "KEY_PREFIX",
]
