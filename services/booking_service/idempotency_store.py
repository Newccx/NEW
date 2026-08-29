"""booking-service 自建幂等键存储（Redis 快路径 + MySQL 兜底）。

设计要点：
- worker 镜像只 COPY shared/，不能 import app/；因此必须自建 SQLAlchemy async 引擎
- Redis 优先查（TTL 24h）→ 未命中再查 MySQL（authoritative）→ 执行后写穿双层
- SQL 与 app/services/trip_context_repository.py 的 trip_idempotency_keys 同构

环境变量：
- DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME：MySQL 连接
- REDIS_HOST / REDIS_PORT / REDIS_PASSWORD / REDIS_DB：Redis 连接
- IDEMPOTENCY_TTL_SECONDS：TTL（默认 86400s = 24h）
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger(__name__)

# 默认 TTL（24h），与 app/services/trip_context_repository.py 默认值一致
DEFAULT_TTL_SECONDS = 86400

# Redis key 前缀
REDIS_KEY_PREFIX = "a2a:booking:idem:"


def _build_mysql_url() -> str:
    """组装 mysql+aiomysql DSN。"""
    host = os.environ.get("DB_HOST", "127.0.0.1")
    port = int(os.environ.get("DB_PORT", "3306"))
    user = os.environ.get("DB_USER", "root")
    password = os.environ.get("DB_PASSWORD", "")
    db = os.environ.get("DB_NAME", "agent_zs")
    return f"mysql+aiomysql://{user}:{password}@{host}:{port}/{db}?charset=utf8mb4"


class IdempotencyStore:
    """幂等键双层存储：Redis（快路径）+ MySQL（authoritative 兜底）。

    协议约定（同 trip_context_repository.trip_idempotency_keys 表结构）：
        idempotency_key  VARCHAR(128) PRIMARY KEY
        trip_id          VARCHAR(64)
        task_id          VARCHAR(64)
        action           VARCHAR(64)
        result_json      JSON
        status           VARCHAR(32)
        expires_at       DATETIME
        updated_at       DATETIME
    """

    def __init__(self) -> None:
        self.ttl_seconds: int = int(os.environ.get("IDEMPOTENCY_TTL_SECONDS", str(DEFAULT_TTL_SECONDS)))
        self._engine: Optional[AsyncEngine] = None
        self._redis: Optional[Any] = None  # redis.asyncio.Redis 实例（懒加载）

    # ─────────────────────────── 生命周期 ───────────────────────────

    async def startup(self) -> None:
        """启动时建 MySQL async engine + 尝试连 Redis。"""
        url = _build_mysql_url()
        self._engine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=3600,
            pool_size=5,
            max_overflow=2,
        )
        # 健康检查：执行一条 SELECT 1
        async with self._engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("MySQL 引擎已建: %s", url.split("@")[-1])

        # Redis 懒连接（不阻塞启动；get/save 时再尝试）
        try:
            import redis.asyncio as aioredis
            redis_host = os.environ.get("REDIS_HOST", "127.0.0.1")
            redis_port = int(os.environ.get("REDIS_PORT", "6379"))
            redis_db = int(os.environ.get("REDIS_DB", "0"))
            redis_password = os.environ.get("REDIS_PASSWORD") or None
            self._redis = aioredis.Redis(
                host=redis_host,
                port=redis_port,
                db=redis_db,
                password=redis_password,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
            )
            # 尝试 ping（失败不抛，降级为仅 MySQL 模式）
            try:
                await self._redis.ping()
                logger.info("Redis 已连接: %s:%s db=%s", redis_host, redis_port, redis_db)
            except Exception as e:
                logger.warning(f"Redis ping 失败，降级仅 MySQL 模式: {e}")
                self._redis = None
        except Exception as e:
            logger.warning(f"Redis 客户端初始化失败: {e}")
            self._redis = None

    async def shutdown(self) -> None:
        """关闭引擎 + Redis 连接。"""
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
            self._redis = None
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
        logger.info("IdempotencyStore 已关闭")

    # ─────────────────────────── 读 ───────────────────────────

    async def get(self, key: str) -> dict | None:
        """查幂等键：先 Redis，命中即返回；未命中查 MySQL 并回填 Redis。

        返回格式：{"ok": bool, "code": str, "message": str, "data": {...}, "status": str, "_trip_id": str, "_task_id": str}
        未命中或已过期返回 None。
        """
        # 1) Redis 快路径
        if self._redis is not None:
            try:
                cached = await self._redis.get(REDIS_KEY_PREFIX + key)
                if cached:
                    logger.debug(f"Redis 幂等命中: {key}")
                    return json.loads(cached)
            except Exception as e:
                logger.warning(f"Redis 读失败，降级查 MySQL: {e}")

        # 2) MySQL 兜底
        if self._engine is None:
            return None
        sql = text(
            """
            SELECT result_json, status, trip_id, task_id, expires_at
              FROM trip_idempotency_keys
             WHERE idempotency_key = :key
               AND expires_at > NOW()
            """
        )
        try:
            async with self._engine.begin() as conn:
                result = await conn.execute(sql, {"key": key})
                row = result.first()
            if row is None:
                return None
            result_json, status, trip_id, task_id, expires_at = row[0], row[1], row[2], row[3], row[4]
            try:
                payload = json.loads(result_json) if result_json else {}
            except (TypeError, ValueError):
                payload = {}
            payload.setdefault("_idempotent_status", status)
            payload["_trip_id"] = trip_id
            payload["_task_id"] = task_id
            # 回填 Redis（best-effort）
            if self._redis is not None:
                try:
                    remaining = max(1, int((expires_at - _now_utc()).total_seconds()))
                    await self._redis.set(
                        REDIS_KEY_PREFIX + key,
                        json.dumps(payload, ensure_ascii=False),
                        ex=remaining,
                    )
                except Exception as e:
                    logger.warning(f"Redis 回填失败: {e}")
            return payload
        except Exception as e:
            logger.error(f"MySQL 幂等查询失败: {e}")
            return None

    # ─────────────────────────── 写 ───────────────────────────

    async def save(
        self,
        key: str,
        trip_id: str,
        task_id: str | None,
        action: str,
        result: dict,
        status: str = "completed",
    ) -> None:
        """写入幂等结果到 Redis + MySQL。status 默认 completed。

        result 必须含 {"ok", "code"|"data", ...}；status 取自 result.get('status')，缺省 completed。
        """
        ttl = self.ttl_seconds
        effective_status = result.get("status") or status
        payload_json = json.dumps(result, ensure_ascii=False)

        # 1) Redis 先写（快路径命中下次直接走 Redis）
        if self._redis is not None:
            try:
                payload_for_redis = dict(result)
                payload_for_redis["_trip_id"] = trip_id
                payload_for_redis["_task_id"] = task_id
                payload_for_redis["_idempotent_status"] = effective_status
                await self._redis.set(
                    REDIS_KEY_PREFIX + key,
                    json.dumps(payload_for_redis, ensure_ascii=False),
                    ex=ttl,
                )
            except Exception as e:
                logger.warning(f"Redis 写失败（不影响 MySQL）: {e}")

        # 2) MySQL authoritative 落库（trip_id NOT NULL，缺省从 key 前缀解析）
        if self._engine is None:
            logger.warning("MySQL 引擎未就绪，幂等键未持久化")
            return
        effective_trip_id = trip_id or _extract_trip_id_from_key(key)
        sql = text(
            """
            INSERT INTO trip_idempotency_keys
                (idempotency_key, trip_id, task_id, action, result_json, status, expires_at, updated_at)
            VALUES
                (:key, :trip_id, :task_id, :action, :result_json, :status,
                 DATE_ADD(NOW(), INTERVAL :ttl_seconds SECOND), NOW())
            ON DUPLICATE KEY UPDATE
                result_json = VALUES(result_json),
                status      = VALUES(status),
                expires_at  = VALUES(expires_at),
                updated_at  = NOW()
            """
        )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(sql, {
                    "key": key,
                    "trip_id": effective_trip_id or "",
                    "task_id": task_id,
                    "action": action,
                    "result_json": payload_json,
                    "status": effective_status,
                    "ttl_seconds": ttl,
                })
        except Exception as e:
            logger.error(f"MySQL 幂等保存失败: {e}")


# ─────────────────────────── 内部工具 ───────────────────────────

def _now_utc():
    """返回 UTC datetime（用于计算 Redis 剩余 TTL）。"""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def _extract_trip_id_from_key(key: str) -> str:
    """从 idempotency_key 前缀解析 trip_id。

    约定 key 格式：`{trip_id}:{task_id}:{action}`，例 `TRIP001:T6:booking.reserve`。
    解析失败返回空串（MySQL trip_id NOT NULL 兜底）。
    """
    if not key or not isinstance(key, str):
        return ""
    parts = key.split(":")
    return parts[0] if parts else ""


__all__ = ["IdempotencyStore", "DEFAULT_TTL_SECONDS", "REDIS_KEY_PREFIX"]