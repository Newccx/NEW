"""火车票 agent 业务能力（已接 TripSim Hub HTTP 数据源）。

每个能力对应一个 async 方法，签名固定：接收 params dict，返回 result dict。

统一返回结构：
- 成功：{"ok": True, "data": <TripSim data dict>}
- 业务失败：{"ok": False, "code": <TripSim code>, "message": <用户可见 message>}
"""

import logging
import uuid

from shared.ota.city_codes import normalize_city_code
from shared.ota.error_codes import map_tripsim_code
from shared.ota.tripsim_client import TripSimClient, TripSimError, tripsim_client

logger = logging.getLogger(__name__)


def _error(code: str) -> dict:
    """构造统一失败结构（code + 用户可见 message）。"""
    return {"ok": False, "code": code, "message": map_tripsim_code(code)[1]}


class TrainService:
    """火车票业务能力集合"""

    def __init__(self, client: TripSimClient | None = None):
        self.client = client or tripsim_client

    async def search_trains(self, params: dict) -> dict:
        """按起降车站与日期搜索车次。"""
        origin = normalize_city_code(params.get("from_station"))
        destination = normalize_city_code(params.get("to_station"))
        if origin is None or destination is None:
            return {"ok": False, "code": "CITY_NOT_FOUND", "message": "出发地或目的地无法识别"}
        departure_date = params.get("date")
        seat_class = params.get("seat_class")
        try:
            data = await self.client.search_trains(
                origin=origin,
                destination=destination,
                departure_date=departure_date,
                seat_class=seat_class,
            )
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def get_train_detail(self, params: dict) -> dict:
        """查询车次详情（含座位类型、退改签规则）。"""
        raw = params.get("train_id")
        if raw is None:
            raw = params.get("train_trip_id")
        try:
            train_trip_id = int(raw)
        except (TypeError, ValueError):
            return _error("INVALID_ARGUMENT")
        try:
            data = await self.client.get_train_detail(train_trip_id)
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def reprice_train(self, params: dict) -> dict:
        """验价（重新计算价格与库存）。"""
        raw = params.get("train_id")
        if raw is None:
            raw = params.get("train_trip_id")
        try:
            train_trip_id = int(raw)
        except (TypeError, ValueError):
            return _error("INVALID_ARGUMENT")
        seat_class = params.get("sku")
        if seat_class not in ("SECOND", "FIRST", "BUSINESS"):
            return _error("INVALID_ARGUMENT")
        qty = params.get("passengers") or params.get("qty") or 1
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            qty = 1
        try:
            data = await self.client.reprice_train(train_trip_id, seat_class, qty)
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def create_train_order(self, params: dict) -> dict:
        """创建火车票订单（未支付）。"""
        raw = params.get("train_id")
        if raw is None:
            raw = params.get("train_trip_id")
        try:
            train_trip_id = int(raw)
        except (TypeError, ValueError):
            return _error("INVALID_ARGUMENT")
        seat_class = params.get("sku")
        if seat_class not in ("SECOND", "FIRST", "BUSINESS"):
            return _error("INVALID_ARGUMENT")
        qty = params.get("passengers") or params.get("qty") or 1
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            qty = 1
        # TODO: TripSim 读接口（search/detail/reprice）不返回 inventory_id，但下单 items 契约要求该字段。
        # 暂从 params 透传 inventory_id，默认 0；待 TripSim 补齐读接口字段后移除该缺口。
        inventory_id = params.get("inventory_id", 0)
        client_request_id = params.get("client_request_id") or f"TRAIN-{uuid.uuid4().hex}"
        contact = params.get("contact") or {}
        items = [
            {
                "inventory_id": inventory_id,
                "train_trip_id": train_trip_id,
                "seat_class": seat_class,
                "qty": qty,
            }
        ]
        try:
            data = await self.client.create_order(
                product_type="TRAIN",
                client_request_id=client_request_id,
                contact=contact,
                items=items,
            )
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def pay_train_order(self, params: dict) -> dict:
        """支付火车票订单。"""
        order_no = params.get("order_no")
        if not order_no:
            return _error("INVALID_ARGUMENT")
        channel = params.get("channel", "ALIPAY")
        try:
            data = await self.client.pay_order(order_no, channel=channel)
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def cancel_train_order(self, params: dict) -> dict:
        """取消火车票订单。"""
        order_no = params.get("order_no")
        if not order_no:
            return _error("INVALID_ARGUMENT")
        try:
            data = await self.client.cancel_order(order_no)
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def refund_train_order(self, params: dict) -> dict:
        """退票申请。"""
        order_no = params.get("order_no")
        if not order_no:
            return _error("INVALID_ARGUMENT")
        try:
            data = await self.client.refund_order(order_no)
        except TripSimError as e:
            return _error(e.code)
        return {"ok": True, "data": data}

    async def change_train(self, params: dict) -> dict:
        """改签申请。"""
        # TODO: TripSim 火车票无独立 change 端点（仅 flight-change），暂不支持改签。
        return {"ok": False, "code": "CHANGE_NOT_ALLOWED", "message": "火车票暂不支持改签"}


CAPABILITY_DISPATCH: dict[str, str] = {
    "search_trains": "search_trains",
    "get_train_detail": "get_train_detail",
    "reprice_train": "reprice_train",
    "create_train_order": "create_train_order",
    "pay_train_order": "pay_train_order",
    "cancel_train_order": "cancel_train_order",
    "refund_train_order": "refund_train_order",
    "change_train": "change_train",
}


train_service = TrainService()


def get_capability_methods() -> dict:
    """返回 A2A method name → async handler 的 dispatcher。"""
    from typing import Any
    dispatchers: dict[str, Any] = {}
    for cap_name, method_name in CAPABILITY_DISPATCH.items():
        method = getattr(train_service, method_name)

        async def handler(params, _request, _m=method):
            return await _m(params)

        dispatchers[f"capabilities/{cap_name}"] = handler
    return dispatchers


__all__ = ["CAPABILITY_DISPATCH", "TrainService", "train_service", "get_capability_methods"]
