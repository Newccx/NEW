"""OTA 多轮对话草稿存储（Redis）+ TripContext 双写（MySQL）

设计目的：
- 用户分多轮填写订票参数时（例如"明天去北京出差"→"深圳"→"北京"→"2026-09-01"→"2026-09-03"），
  主服务 classify_intent 需要识别「补字段」语义，避免每轮都把空 entities 路由到 ota-coordinator。
- 把最近一次「需要补字段」的快照存到 Redis；下次用户输入很短、且不含 OTA 关键词时，
  视为「补字段回复」，按上一轮 missing_fields 顺序填空。

Redis key: a2a:chat:{session_id}:draft
TTL: settings.draft_ttl（默认 1800s = 30 分钟）

阶段 1 新增：TripContext 维度
- save_draft 增加可选 trip_context / workflow_state / task_list / selected_options / orders 参数
- 同步写 Redis key `a2a:trip:{trip_id}:context`（TTL trip_context_ttl，默认 2h）
- 若 trip_context 已存在（MySQL 权威），同时双写到 MySQL trip_contexts 表
- load_draft 优先 Redis；miss 时按 session_id 反查 trip_contexts.session_id
"""

import json
import logging
from typing import Any, Optional

import redis.asyncio as redis

from app.config import settings
from app.memory.session_memory import _get_redis

logger = logging.getLogger(__name__)

_DRAFT_KEY_PREFIX = "a2a:chat"
_DRAFT_KEY_SUFFIX = ":draft"
_TRIP_KEY_PREFIX = "a2a:trip"
_TRIP_KEY_SUFFIX = ":context"
_DEFAULT_DRAFT_TTL = 1800       # 30 分钟
_DEFAULT_TRIP_CONTEXT_TTL = 7200  # 2 小时


def _draft_key(session_id: str) -> str:
    return f"{_DRAFT_KEY_PREFIX}:{session_id}{_DRAFT_KEY_SUFFIX}"


def _trip_key(trip_id: str) -> str:
    return f"{_TRIP_KEY_PREFIX}:{trip_id}{_TRIP_KEY_SUFFIX}"


def _draft_ttl() -> int:
    return int(getattr(settings, "draft_ttl", _DEFAULT_DRAFT_TTL))


def _trip_context_ttl() -> int:
    return int(getattr(settings, "trip_context_ttl", _DEFAULT_TRIP_CONTEXT_TTL))


# ─────────────────────────── 草稿保存（Redis fast path） ───────────────────────────

async def save_draft(
    session_id: str,
    capability: str,
    entities: dict,
    missing_fields: list[dict],
    *,
    trip_id: str | None = None,
    trip_context: dict | None = None,
    workflow_state: str | None = None,
    task_list: list[dict] | None = None,
    selected_options: dict[str, str] | None = None,
    orders: list[dict] | None = None,
) -> None:
    """保存草稿快照。

    必填：session_id / capability / entities / missing_fields
    选填（阶段 1 扩展）：trip_id / trip_context / workflow_state /
                       task_list / selected_options / orders
    """
    try:
        r = _get_redis()
    except RuntimeError:
        logger.warning("Redis 未初始化，跳过保存 OTA 草稿")
        return
    payload: dict[str, Any] = {
        "capability": capability,
        "entities": entities,
        "missing_fields": missing_fields,
    }
    if trip_id is not None:
        payload["trip_id"] = trip_id
    if trip_context is not None:
        payload["trip_context"] = trip_context
    if workflow_state is not None:
        payload["workflow_state"] = workflow_state
    if task_list is not None:
        payload["task_list"] = task_list
    if selected_options is not None:
        payload["selected_options"] = selected_options
    if orders is not None:
        payload["orders"] = orders

    try:
        await r.setex(_draft_key(session_id), _draft_ttl(), json.dumps(payload, ensure_ascii=False))
        logger.info(
            "OTA 草稿已保存: session=%s cap=%s missing=%d trip_id=%s",
            session_id, capability, len(missing_fields), trip_id or "-",
        )
    except Exception as exc:
        logger.error("OTA 草稿保存失败: session=%s err=%s", session_id, exc)

    # TripContext 双写（Redis trip_id 维度 + MySQL 权威）
    if trip_id and trip_context is not None:
        await _save_trip_context_redis(
            r, trip_id, trip_context, workflow_state, task_list, selected_options, orders,
        )
        await _save_trip_context_mysql(trip_id, trip_context, workflow_state, session_id)


async def _save_trip_context_redis(
    r,
    trip_id: str,
    trip_context: dict,
    workflow_state: str | None,
    task_list: list[dict] | None,
    selected_options: dict[str, str] | None,
    orders: list[dict] | None,
) -> None:
    """写 Redis trip_id 维度缓存。"""
    try:
        payload = {
            "trip_context": trip_context,
            "workflow_state": workflow_state,
            "task_list": task_list or [],
            "selected_options": selected_options or {},
            "orders": orders or [],
        }
        await r.setex(_trip_key(trip_id), _trip_context_ttl(), json.dumps(payload, ensure_ascii=False))
    except Exception as exc:
        logger.error("TripContext Redis 缓存失败: trip_id=%s err=%s", trip_id, exc)


async def _save_trip_context_mysql(
    trip_id: str,
    trip_context: dict,
    workflow_state: str | None,
    session_id: str,
) -> None:
    """同步写 MySQL trip_contexts 表（权威源）。失败不抛，仅 warn。"""
    try:
        from app.services.trip_context_repository import save_trip_context, update_session_binding
        from app.orchestrator.trip_context import TripContext

        # trip_context 必须是 dict 形态；尝试用 Pydantic 重建一次
        ctx = TripContext.model_validate(trip_context)
        if workflow_state:
            ctx.workflow_state = workflow_state  # type: ignore[assignment]
        ctx.trip_id = trip_id  # 保证一致
        await save_trip_context(ctx)
        await update_session_binding(trip_id, session_id)
    except Exception as exc:
        logger.warning(
            "TripContext MySQL 双写失败（仅 Redis 落库）: trip_id=%s err=%s",
            trip_id, exc,
        )


# ─────────────────────────── 草稿读取 ───────────────────────────

async def load_draft(session_id: str) -> Optional[dict]:
    """读取草稿快照（Redis fast path）。不存在返回 None。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return None
    data = await r.get(_draft_key(session_id))
    if not data:
        return None
    try:
        return json.loads(data)
    except (TypeError, ValueError):
        logger.warning("OTA 草稿反序列化失败: %s", session_id)
        return None


async def load_trip_context(trip_id: str) -> Optional[dict]:
    """按 trip_id 读取 TripContext 缓存（Redis 优先）。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return None
    data = await r.get(_trip_key(trip_id))
    if data:
        try:
            return json.loads(data)
        except (TypeError, ValueError):
            return None
    # miss 时回退 MySQL（auth source）
    try:
        from app.services.trip_context_repository import load_trip_context as _mysql_load
        ctx = await _mysql_load(trip_id)
        if ctx is None:
            return None
        return ctx.model_dump(by_alias=True)
    except Exception as exc:
        logger.warning("TripContext MySQL 回退失败: trip_id=%s err=%s", trip_id, exc)
        return None


# ─────────────────────────── 草稿清除 ───────────────────────────

async def clear_draft(session_id: str) -> None:
    """清除 session 草稿（订票成功或用户改主意开始新需求时调用）。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return
    await r.delete(_draft_key(session_id))


async def clear_trip_context_cache(trip_id: str) -> None:
    """清除 trip_id 维度的 Redis 缓存（MySQL 保留）。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return
    await r.delete(_trip_key(trip_id))


# ─────────────────────────── 字段合并 ───────────────────────────

async def merge_field(
    session_id: str, user_input: str,
) -> Optional[dict]:
    """把用户当前输入填到草稿的第一个 missing_field，返回更新后的完整草稿。

    找不到草稿 / 草稿无 missing_fields / Redis 不可用都返回 None。
    调用方按 None 走正常 classify 路径。
    """
    draft = await load_draft(session_id)
    if not draft or not draft.get("missing_fields"):
        return None
    missing_fields = list(draft["missing_fields"])
    target = missing_fields[0]
    draft["entities"] = {**(draft.get("entities") or {}), target["field"]: user_input.strip()}
    missing_fields = missing_fields[1:]
    draft["missing_fields"] = missing_fields
    await save_draft(
        session_id,
        draft["capability"],
        draft["entities"],
        missing_fields,
        trip_id=draft.get("trip_id"),
        trip_context=draft.get("trip_context"),
        workflow_state=draft.get("workflow_state"),
        task_list=draft.get("task_list"),
        selected_options=draft.get("selected_options"),
        orders=draft.get("orders"),
    )
    return draft


__all__ = [
    "save_draft",
    "load_draft",
    "clear_draft",
    "merge_field",
    "load_trip_context",
    "clear_trip_context_cache",
]