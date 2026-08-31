"""OTA 待确认行程存储（Redis）——替代进程内存 _pending_plans。

存储 plan() 生成的待确认行程，confirm() 时校验归属用户后消费。
迁出内存的原因：多实例部署 / 服务重启时，待确认行程不能丢。

Redis key: a2a:ota-pending:{request_id}
TTL: 900s（15 分钟，与原 _PLAN_TTL 一致），由 Redis SETEX 自动过期，
    不再需要进程内手动 GC。
"""

import json
import logging
from typing import Optional

from app.memory.session_memory import _get_redis

logger = logging.getLogger(__name__)

_KEY_PREFIX = "a2a:ota-pending"
_TTL = 900  # 15 分钟，与原内存表 _PLAN_TTL 一致


def _key(request_id: str) -> str:
    return f"{_KEY_PREFIX}:{request_id}"


async def save_pending_plan(request_id: str, user_id: int, plan_payload: dict) -> None:
    """写入待确认行程，TTL 自动过期。Redis 不可用静默跳过（降级为无 pending）。"""
    try:
        r = _get_redis()
    except RuntimeError:
        logger.warning("Redis 未初始化，跳过保存待确认行程 request_id=%s", request_id)
        return
    payload = {"user_id": user_id, "plan_payload": plan_payload}
    try:
        await r.setex(_key(request_id), _TTL, json.dumps(payload, ensure_ascii=False))
    except Exception as exc:
        logger.error("待确认行程保存失败 request_id=%s err=%s", request_id, exc)


async def load_pending_plan(request_id: str) -> Optional[dict]:
    """读取待确认行程（不删除）。不存在 / 反序列化失败 / Redis 不可用返回 None。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return None
    data = await r.get(_key(request_id))
    if not data:
        return None
    try:
        return json.loads(data)
    except (TypeError, ValueError):
        logger.warning("待确认行程反序列化失败 request_id=%s", request_id)
        return None


async def consume_pending_plan(request_id: str) -> None:
    """消费（删除）待确认行程。confirm 归属校验通过后调用，阻断并发重复确认。"""
    try:
        r = _get_redis()
    except RuntimeError:
        return
    try:
        await r.delete(_key(request_id))
    except Exception as exc:
        logger.error("待确认行程删除失败 request_id=%s err=%s", request_id, exc)


__all__ = ["save_pending_plan", "load_pending_plan", "consume_pending_plan"]
