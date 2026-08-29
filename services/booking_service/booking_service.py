"""booking-service 业务能力（订单编排 worker）。

5 个 capability，对应 TripSim 订单全生命周期：
- booking.reserve  → create_order（创建未支付订单）
- booking.confirm  → pay_order（支付订单，确认出票）
- booking.cancel   → cancel_order（取消订单）
- booking.refund   → refund_order（退款）
- booking.query    → get_order（订单查询，read-only）

幂等约束：
- reserve / confirm / cancel / refund 强制 idempotency_key（防重放/防双下单）
- query 无需幂等键（read 副作用）
- 同 key 重放直接返回首次结果（Redis 命中 → MySQL 兜底）

返回结构（与 hotel/flight 一致）：
- 成功：{"ok": True, "data": <TripSim data>}
- 失败：{"ok": False, "code": <CODE>, "message": <用户可见>}

注意：worker 容器只 COPY shared/，不能 import app/。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Awaitable, Callable

from shared.ota.error_codes import map_tripsim_code
from shared.ota.tripsim_client import TripSimClient, TripSimError, tripsim_client

from services.booking_service.idempotency_store import IdempotencyStore

logger = logging.getLogger(__name__)

# 缺幂等键错误码（前端 / 编排器必须传）
MISSING_IDEMPOTENCY_KEY = "MISSING_IDEMPOTENCY_KEY"


def _fail(code: str, message: str | None = None) -> dict:
    """构造统一业务失败结构（message 走错误码映射，可被覆盖）。"""
    if message is None:
        message = map_tripsim_code(code)[1]
    return {"ok": False, "code": code, "message": message}


class BookingService:
    """订单编排业务能力集合。"""

    def __init__(
        self,
        client: TripSimClient | None = None,
        store: IdempotencyStore | None = None,
    ):
        self.client = client or tripsim_client
        self.store = store

    # ─────────────────────────── 幂等装饰器 ───────────────────────────

    async def _with_idempotency(
        self,
        action: str,
        params: dict,
        run: Callable[[dict], Awaitable[dict]],
    ) -> dict:
        """统一幂等流程：强制 idempotency_key → 查幂等 → 命中返回/未命中执行 → 落库。

        action：capability 名（如 "booking.reserve"），用于日志追踪。
        params：业务参数 dict，必含 idempotency_key。
        run：实际业务逻辑 coroutine fn(params) -> result dict。
        """
        idem_key = params.get("idempotency_key")
        if not idem_key:
            return _fail(MISSING_IDEMPOTENCY_KEY, "缺少幂等键 idempotency_key")

        # 1) 查幂等（Redis → MySQL）
        if self.store is not None:
            cached = await self.store.get(idem_key)
            if cached is not None:
                logger.info(f"幂等命中: {idem_key} action={action} status={cached.get('_idempotent_status')}")
                return cached

        # 2) 执行实际业务
        result = await run(params)

        # 3) 落库（即使失败也保存，便于重放拿相同结果）
        if self.store is not None:
            trip_id = params.get("trip_id") or _extract_trip_id_from_key(idem_key)
            task_id = params.get("task_id")
            await self.store.save(
                key=idem_key,
                trip_id=trip_id,
                task_id=task_id,
                action=action,
                result=result,
                status=result.get("status") or "completed",
            )
        return result

    # ─────────────────────────── reserve ───────────────────────────

    async def reserve(self, params: dict) -> dict:
        """创建订单（未支付）。

        必填：idempotency_key, product_type, contact, items
        可选：trip_id, task_id, client_request_id
        """
        return await self._with_idempotency("booking.reserve", params, self._do_reserve)

    async def _do_reserve(self, params: dict) -> dict:
        product_type = params.get("product_type")
        contact = params.get("contact")
        items = params.get("items")
        if not product_type or not isinstance(contact, dict) or not isinstance(items, list) or not items:
            return _fail("INVALID_ARGUMENT")

        try:
            data = await self.client.create_order(
                product_type=product_type,
                client_request_id=params.get("client_request_id") or f"booking-{uuid.uuid4().hex}",
                contact=contact,
                items=items,
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    # ─────────────────────────── confirm ───────────────────────────

    async def confirm(self, params: dict) -> dict:
        """支付订单（确认出票）。

        必填：idempotency_key, order_no
        可选：channel (默认 ALIPAY), simulate (默认 success), trip_id, task_id
        """
        return await self._with_idempotency("booking.confirm", params, self._do_confirm)

    async def _do_confirm(self, params: dict) -> dict:
        order_no = params.get("order_no")
        if not order_no:
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.pay_order(
                order_no=order_no,
                channel=params.get("channel") or "ALIPAY",
                simulate=params.get("simulate") or "success",
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    # ─────────────────────────── cancel ───────────────────────────

    async def cancel(self, params: dict) -> dict:
        """取消订单（未支付/已支付均可，TripSim 内部判断）。

        必填：idempotency_key, order_no
        """
        return await self._with_idempotency("booking.cancel", params, self._do_cancel)

    async def _do_cancel(self, params: dict) -> dict:
        order_no = params.get("order_no")
        if not order_no:
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.cancel_order(order_no=order_no)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    # ─────────────────────────── refund ───────────────────────────

    async def refund(self, params: dict) -> dict:
        """申请退款（已支付订单）。

        必填：idempotency_key, order_no
        """
        return await self._with_idempotency("booking.refund", params, self._do_refund)

    async def _do_refund(self, params: dict) -> dict:
        order_no = params.get("order_no")
        if not order_no:
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.refund_order(order_no=order_no)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    # ─────────────────────────── query（read-only，无幂等） ───────────────────────────

    async def query(self, params: dict) -> dict:
        """订单查询（读操作，无副作用，无需幂等键）。

        必填：order_no
        """
        order_no = params.get("order_no")
        if not order_no:
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.get_order(order_no=order_no)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}


# ─────────────────────────── capability 路由表 ───────────────────────────

CAPABILITY_DISPATCH: dict[str, str] = {
    "booking.reserve": "reserve",
    "booking.confirm": "confirm",
    "booking.cancel":  "cancel",
    "booking.refund":  "refund",
    "booking.query":   "query",
}


def bind_store(store: IdempotencyStore) -> None:
    """把 IdempotencyStore 注入到全局单例（lifespan 启动时调用一次）。"""
    booking_service.store = store


# 全局单例（lifespan 启动时注入 store；注入前 store=None，调用将走无幂等降级）
booking_service = BookingService()


def get_capability_methods() -> dict:
    """构造 A2A dispatcher method 表：capabilities/{name} → handler(params, request)。"""
    from typing import Any
    dispatchers: dict[str, Any] = {}
    for cap_name, method_name in CAPABILITY_DISPATCH.items():
        method = getattr(booking_service, method_name)

        async def handler(params, _request, _m=method):
            return await _m(params)

        dispatchers[f"capabilities/{cap_name}"] = handler
    return dispatchers


__all__ = [
    "BookingService",
    "CAPABILITY_DISPATCH",
    "MISSING_IDEMPOTENCY_KEY",
    "bind_store",
    "booking_service",
    "get_capability_methods",
]