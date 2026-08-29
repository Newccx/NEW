"""幂等键仓储（独立封装，阶段 3 booking-service 复用）。

设计目的：
- 把 trip_idempotency_keys 表的 CRUD 抽到独立模块，避免和 TripContext 仓储耦合。
- 阶段 3 booking-service 会用同样的函数做"重复请求返回同一结果"。
- 底层用 SQLAlchemy 2.0 异步 + get_session() 模式；与
  trip_context_repository.py 行为一致（只是暴露 API 不同）。

表结构（scripts/migrate_trip_context.sql:45-58）：
- trip_idempotency_keys(idempotency_key PK, trip_id NOT NULL, task_id,
  action, result_json, status, expires_at)
- expires_at 默认 24h；过期数据可由 cleanup_expired() 清理。
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from app.db.session import get_session


logger = logging.getLogger(__name__)

# 默认 TTL：与 trip_context_repository.py 保持一致（24h）。
_DEFAULT_TTL = timedelta(hours=24)


# ─────────────────────────── 公开 API ───────────────────────────

async def get_idempotency_result(key: str) -> dict | None:
    """按 idempotency_key 查询历史结果；过期或不存在返回 None。

    返回值带 ``_idempotent_status`` 字段（completed / failed），调用方按需判断。
    """
    if not key:
        return None
    sql = text(
        """
        SELECT result_json, status
          FROM trip_idempotency_keys
         WHERE idempotency_key = :key
           AND expires_at > NOW()
        """
    )
    async for session in get_session():
        result = await session.execute(sql, {"key": key})
        row = result.first()
        if row is None:
            return None
        raw_json = row[0]
        try:
            payload = json.loads(raw_json) if raw_json else {}
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {"_value": payload}
        payload["_idempotent_status"] = row[1]
        return payload
    return None


async def save_idempotency_result(
    key: str,
    trip_id: str,
    task_id: str | None,
    action: str,
    result: dict[str, Any],
    ttl: timedelta | None = None,
) -> None:
    """写入幂等键结果；同 key 已存在则覆盖（同进程重入 / 手动重放）。

    - ``status`` 字段从 ``result['status']`` 取；缺省为 ``completed``。
    - ``expires_at`` 用 ``DATE_ADD(NOW(), INTERVAL ttl_seconds SECOND)`` 计算。
    """
    if not key or not trip_id or not action:
        raise ValueError("idempotency key/trip_id/action 必填")
    ttl = ttl or _DEFAULT_TTL
    status = str(result.get("status") or "completed")
    sql = text(
        """
        INSERT INTO trip_idempotency_keys
            (idempotency_key, trip_id, task_id, action, result_json, status, expires_at)
        VALUES
            (:key, :trip_id, :task_id, :action, :result_json, :status,
             DATE_ADD(NOW(), INTERVAL :ttl_seconds SECOND))
        ON DUPLICATE KEY UPDATE
            result_json = VALUES(result_json),
            status      = VALUES(status)
        """
    )
    async for session in get_session():
        await session.execute(sql, {
            "key": key,
            "trip_id": trip_id,
            "task_id": task_id,
            "action": action,
            "result_json": json.dumps(result, ensure_ascii=False, default=str),
            "status": status,
            "ttl_seconds": int(ttl.total_seconds()),
        })
        await session.commit()
    logger.info(
        "幂等键已保存: key=%s trip_id=%s action=%s status=%s ttl=%ss",
        key, trip_id, action, status, int(ttl.total_seconds()),
    )


async def cleanup_expired() -> int:
    """清理已过期的幂等键；返回清理条数。

    用于定时任务（如每日 cron）回收表空间；不影响热路径。
    """
    sql = text(
        """
        DELETE FROM trip_idempotency_keys
         WHERE expires_at <= NOW()
        """
    )
    count = 0
    async for session in get_session():
        async with session.begin():
            result = await session.execute(sql)
            count = result.rowcount or 0
    logger.info("幂等键过期清理: 删除 %d 条", count)
    return int(count)


__all__ = [
    "get_idempotency_result",
    "save_idempotency_result",
    "cleanup_expired",
]