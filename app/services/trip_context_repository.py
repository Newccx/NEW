"""TripContext / Trip 订单 / 幂等键 MySQL CRUD。

设计目的：
- 把规格要求的 Trip 事实源持久化到 MySQL（生命周期比 Redis 草稿长）。
- session_id 维度：Redis draft（fast path，TTL 2h）
- trip_id 维度：MySQL trip_contexts（authoritative，TTL 直到订单完成）
- 幂等键：trip_idempotency_keys（同 key 重放返原结果，防重复下单）

所有函数都是 async；异常向上抛，由调用方决定是否降级。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import text

from app.db.session import get_session
from app.orchestrator.trip_context import (
    TripContext,
    TripOrder,
    TripTask,
    WorkflowState,
)

logger = logging.getLogger(__name__)

_CST = timezone(timedelta(hours=8))
_DEFAULT_IDEMPOTENCY_TTL = timedelta(hours=24)


def _now_iso() -> str:
    """返回 CST ISO8601 字符串。"""
    return datetime.now(_CST).isoformat(timespec="seconds")


# ─────────────────────────── TripContext CRUD ───────────────────────────

async def save_trip_context(ctx: TripContext) -> None:
    """写入 / 覆盖 TripContext 行（按 trip_id PK）。"""
    payload_json = json.dumps(
        ctx.model_dump(by_alias=True), ensure_ascii=False
    )
    sql = text(
        """
        INSERT INTO trip_contexts
            (trip_id, user_id, session_id, workflow_state, context_json, schema_version, updated_at)
        VALUES
            (:trip_id, :user_id, :session_id, :workflow_state, :context_json, 1, NOW())
        ON DUPLICATE KEY UPDATE
            user_id        = VALUES(user_id),
            session_id     = VALUES(session_id),
            workflow_state = VALUES(workflow_state),
            context_json   = VALUES(context_json),
            updated_at     = NOW()
        """
    )
    async for session in get_session():
        await session.execute(sql, {
            "trip_id": ctx.trip_id,
            "user_id": ctx.user_id,
            "session_id": ctx.session_id,
            "workflow_state": ctx.workflow_state,
            "context_json": payload_json,
        })
        await session.commit()
    logger.info("TripContext 已保存: trip_id=%s state=%s", ctx.trip_id, ctx.workflow_state)


async def load_trip_context(trip_id: str) -> TripContext | None:
    """按 trip_id 读取；不存在或解析失败返回 None。"""
    sql = text(
        "SELECT context_json FROM trip_contexts WHERE trip_id = :trip_id"
    )
    async for session in get_session():
        result = await session.execute(sql, {"trip_id": trip_id})
        row = result.first()
        if row is None:
            return None
        try:
            return TripContext.model_validate(json.loads(row[0]))
        except Exception as exc:
            logger.warning("TripContext 反序列化失败: trip_id=%s err=%s", trip_id, exc)
            return None
    return None


async def update_workflow_state(trip_id: str, new_state: WorkflowState) -> bool:
    """推进 TripContext 的 workflow_state；返回是否更新成功。"""
    sql = text(
        """
        UPDATE trip_contexts
           SET workflow_state = :new_state, updated_at = NOW()
         WHERE trip_id = :trip_id
        """
    )
    async for session in get_session():
        result = await session.execute(sql, {"trip_id": trip_id, "new_state": new_state})
        await session.commit()
        return (result.rowcount or 0) > 0
    return False


async def append_task(trip_id: str, task: TripTask) -> bool:
    """把任务加到 TripContext.pending_tasks 数组；返回是否成功。"""
    async for session in get_session():
        async with session.begin():
            ctx = await _load_in_session(session, trip_id)
            if ctx is None:
                return False
            if any(t.task_id == task.task_id for t in ctx.pending_tasks):
                return False  # 已存在
            ctx.pending_tasks.append(task)
            payload_json = json.dumps(
                ctx.model_dump(by_alias=True), ensure_ascii=False
            )
            await session.execute(
                text(
                    """
                    UPDATE trip_contexts
                       SET context_json = :ctx, updated_at = NOW()
                     WHERE trip_id = :trip_id
                    """
                ),
                {"trip_id": trip_id, "ctx": payload_json},
            )
            return True
    return False


async def mark_task_done(
    trip_id: str,
    task_id: str,
    status: Literal["completed", "failed"],
    result_data: dict | None = None,
) -> bool:
    """把任务从 pending_tasks 移到 completed_tasks / failed_tasks。"""
    async for session in get_session():
        async with session.begin():
            ctx = await _load_in_session(session, trip_id)
            if ctx is None:
                return False
            idx = next(
                (i for i, t in enumerate(ctx.pending_tasks) if t.task_id == task_id),
                None,
            )
            if idx is None:
                return False
            task = ctx.pending_tasks.pop(idx)
            if status == "completed":
                ctx.completed_tasks.append(task)
            else:
                ctx.failed_tasks.append(task)
            payload_json = json.dumps(
                ctx.model_dump(by_alias=True), ensure_ascii=False
            )
            await session.execute(
                text(
                    """
                    UPDATE trip_contexts
                       SET context_json = :ctx, updated_at = NOW()
                     WHERE trip_id = :trip_id
                    """
                ),
                {"trip_id": trip_id, "ctx": payload_json},
            )
            return True
    return False


async def record_order(trip_id: str, order: TripOrder, detail: dict | None = None) -> None:
    """插入一行 trip_orders；同时把订单 ID 加到 TripContext.orders 数组。"""
    async for session in get_session():
        async with session.begin():
            await session.execute(
                text(
                    """
                    INSERT INTO trip_orders
                        (order_id, trip_id, task_id, capability, leg, status,
                         provider_order_id, amount, detail_json)
                    VALUES
                        (:order_id, :trip_id, :task_id, :capability, :leg, :status,
                         :provider_order_id, :amount, :detail_json)
                    ON DUPLICATE KEY UPDATE
                        status            = VALUES(status),
                        provider_order_id = VALUES(provider_order_id),
                        amount            = VALUES(amount),
                        detail_json       = VALUES(detail_json),
                        updated_at        = NOW()
                    """
                ),
                {
                    "order_id": order.order_id,
                    "trip_id": trip_id,
                    "task_id": order.task_id,
                    "capability": order.capability,
                    "leg": order.leg,
                    "status": order.status,
                    "provider_order_id": order.provider_order_id,
                    "amount": order.amount,
                    "detail_json": json.dumps(detail or {}, ensure_ascii=False),
                },
            )
            ctx = await _load_in_session(session, trip_id)
            if ctx is not None and not any(o.order_id == order.order_id for o in ctx.orders):
                ctx.orders.append(order)
                payload_json = json.dumps(
                    ctx.model_dump(by_alias=True), ensure_ascii=False
                )
                await session.execute(
                    text(
                        """
                        UPDATE trip_contexts
                           SET context_json = :ctx, updated_at = NOW()
                         WHERE trip_id = :trip_id
                        """
                    ),
                    {"trip_id": trip_id, "ctx": payload_json},
                )


async def update_session_binding(trip_id: str, session_id: str) -> None:
    """更新 trip_contexts.session_id 字段（多轮草稿绑定）。"""
    async for session in get_session():
        await session.execute(
            text(
                """
                UPDATE trip_contexts
                   SET session_id = :sid, updated_at = NOW()
                 WHERE trip_id = :trip_id
                """
            ),
            {"trip_id": trip_id, "sid": session_id},
        )
        await session.commit()


async def update_trip_context(trip_id: str, ctx: TripContext) -> bool:
    """整体覆盖 TripContext（用于 session 内 mutate 后回写）。"""
    async for session in get_session():
        async with session.begin():
            payload_json = json.dumps(
                ctx.model_dump(by_alias=True), ensure_ascii=False
            )
            result = await session.execute(
                text(
                    """
                    UPDATE trip_contexts
                       SET context_json = :ctx,
                           workflow_state = :state,
                           user_id = :user_id,
                           updated_at = NOW()
                     WHERE trip_id = :trip_id
                    """
                ),
                {
                    "trip_id": trip_id,
                    "ctx": payload_json,
                    "state": ctx.workflow_state,
                    "user_id": ctx.user_id,
                },
            )
            return (result.rowcount or 0) > 0
    return False


# ─────────────────────────── 幂等键 CRUD ───────────────────────────

async def get_idempotency_result(key: str) -> dict | None:
    """查幂等键结果；过期或不存在返回 None。"""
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
        try:
            payload = json.loads(row[0]) if row[0] else {}
        except (TypeError, ValueError):
            payload = {}
        payload["_idempotent_status"] = row[1]
        return payload
    return None


async def save_idempotency_result(
    key: str,
    trip_id: str,
    task_id: str | None,
    action: str,
    result: dict,
    ttl: timedelta | None = None,
) -> None:
    """写入幂等键结果；同 key 已存在则覆盖（同进程内重入场景）。"""
    ttl = ttl or _DEFAULT_IDEMPOTENCY_TTL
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
    status = result.get("status") or "completed"
    async for session in get_session():
        await session.execute(sql, {
            "key": key,
            "trip_id": trip_id,
            "task_id": task_id,
            "action": action,
            "result_json": json.dumps(result, ensure_ascii=False),
            "status": status,
            "ttl_seconds": int(ttl.total_seconds()),
        })
        await session.commit()


# ─────────────────────────── 内部工具 ───────────────────────────

async def _load_in_session(session, trip_id: str) -> TripContext | None:
    """在同一 SQLAlchemy session 内加载 TripContext（用于事务内 mutate）。"""
    result = await session.execute(
        text("SELECT context_json FROM trip_contexts WHERE trip_id = :trip_id"),
        {"trip_id": trip_id},
    )
    row = result.first()
    if row is None:
        return None
    try:
        return TripContext.model_validate(json.loads(row[0]))
    except Exception:
        return None


__all__ = [
    "save_trip_context",
    "load_trip_context",
    "update_workflow_state",
    "update_trip_context",
    "append_task",
    "mark_task_done",
    "record_order",
    "update_session_binding",
    "get_idempotency_result",
    "save_idempotency_result",
]