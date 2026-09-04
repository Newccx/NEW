"""机票 agent 业务能力：接真实 TripSim Hub 数据源。

每个能力对应一个 async 方法，签名固定：接收 params dict，返回 result dict。
统一返回结构：
- 成功：{"ok": True, "data": <TripSim data dict>}
- 业务失败（TripSimError）：{"ok": False, "code": e.code, "message": 错误码映射}
- 参数错误：{"ok": False, "code": "INVALID_ARGUMENT", "message": ...}
"""

import logging
import uuid
from typing import Any

from shared.ota.city_codes import normalize_city_code
from shared.ota.error_codes import map_tripsim_code
from shared.ota.tripsim_client import TripSimClient, TripSimError, tripsim_client

logger = logging.getLogger(__name__)


def _fail(code: str, message: str | None = None) -> dict:
    """构造统一业务失败结果；message 缺省取自错误码映射表。"""
    return {"ok": False, "code": code, "message": message or map_tripsim_code(code)[1]}


# booking_class 码 → cabin_class
_BOOKING_CLASS_TO_CABIN = {
    "Y": "ECONOMY",
    "B": "BUSINESS",
    "F": "FIRST",
}


def _cabin_from_booking_class(booking_class: str | None) -> str | None:
    """由 booking_class 码推导 cabin_class：Y→ECONOMY、B→BUSINESS、F→FIRST；无法识别返回 None。"""
    if not booking_class:
        return None
    return _BOOKING_CLASS_TO_CABIN.get(str(booking_class).upper())


class FlightService:
    """机票业务能力集合"""

    def __init__(self, client: TripSimClient | None = None):
        self.client = client or tripsim_client

    async def search_flights(self, params: dict) -> dict:
        """按起降地/日期搜索航班（参数来源：from_city→origin、to_city→destination、date→departure_date）。

        修 #4b：支持 from_airport / to_airport 覆盖默认城市码搜索。
        用户口语指定具体机场时（如「从首都机场出发」「到虹桥」），TripSim 接受 airport code
        作为 origin/destination；该覆盖让用户在多机场城市里精确定位。
        """
        logger.info(f"search_flights: {params}")
        # 优先级：from_airport/to_airport（具体机场）> from_city/to_city（城市码）
        # TripSim 已支持 airport code 作为 origin/destination，故无需 normalize_city_code。
        origin = params.get("from_airport") or normalize_city_code(params.get("from_city"))
        destination = params.get("to_airport") or normalize_city_code(params.get("to_city"))
        if origin is None or destination is None:
            return _fail("CITY_NOT_FOUND", "城市无法识别")
        try:
            data = await self.client.search_flights(
                origin,
                destination,
                params.get("date"),
                cabin_class=params.get("cabin_class"),
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def get_flight_detail(self, params: dict) -> dict:
        """查询航班详情（参数来源：flight_id，转 int）。"""
        logger.info(f"get_flight_detail: {params}")
        try:
            flight_id = int(params["flight_id"])
        except (ValueError, KeyError, TypeError):
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.get_flight_detail(flight_id)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def reprice_flight(self, params: dict) -> dict:
        """验价（参数来源：flight_id 转 int；sku 为 booking_class 码，推导 cabin_class）。"""
        logger.info(f"reprice_flight: {params}")
        try:
            flight_id = int(params["flight_id"])
        except (ValueError, KeyError, TypeError):
            return _fail("INVALID_ARGUMENT")
        sku = params.get("sku")
        cabin_class = _cabin_from_booking_class(sku)
        if cabin_class is None:
            return _fail("INVALID_ARGUMENT")
        qty = params.get("passengers") or params.get("qty") or 1
        try:
            data = await self.client.reprice_flight(flight_id, cabin_class, sku, qty)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def create_flight_order(self, params: dict) -> dict:
        """创建机票订单（参数来源：flight_id/sku/passenger/contact/inventory_id）。"""
        logger.info(f"create_flight_order: {params}")
        client_request_id = params.get("client_request_id") or f"flight-{uuid.uuid4().hex}"
        contact = params.get("contact") or {}
        items = [{
            # TODO: TripSim 读接口（search/detail/reprice）均不返回 inventory_id，下单 items 却要求该字段，
            # 属契约缺口；此处从 params 透传，缺省 0。
            "inventory_id": params.get("inventory_id", 0),
            "flight_id": params.get("flight_id"),
            "booking_class": params.get("sku"),
            "passenger": params.get("passenger"),
        }]
        try:
            data = await self.client.create_order(
                product_type="FLIGHT",
                client_request_id=client_request_id,
                contact=contact,
                items=items,
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def pay_flight_order(self, params: dict) -> dict:
        """支付机票订单（参数来源：order_no；channel/simulate 可选）。"""
        logger.info(f"pay_flight_order: {params}")
        try:
            data = await self.client.pay_order(
                params["order_no"],
                channel=params.get("channel", "ALIPAY"),
                simulate=params.get("simulate", "success"),
            )
        except TripSimError as e:
            return _fail(e.code)
        except KeyError:
            return _fail("INVALID_ARGUMENT")
        return {"ok": True, "data": data}

    async def cancel_flight_order(self, params: dict) -> dict:
        """取消机票订单（参数来源：order_no）。"""
        logger.info(f"cancel_flight_order: {params}")
        try:
            data = await self.client.cancel_order(params["order_no"])
        except TripSimError as e:
            return _fail(e.code)
        except KeyError:
            return _fail("INVALID_ARGUMENT")
        return {"ok": True, "data": data}

    async def refund_flight_order(self, params: dict) -> dict:
        """退票申请（参数来源：order_no）。"""
        logger.info(f"refund_flight_order: {params}")
        try:
            data = await self.client.refund_order(params["order_no"])
        except TripSimError as e:
            return _fail(e.code)
        except KeyError:
            return _fail("INVALID_ARGUMENT")
        return {"ok": True, "data": data}

    async def change_flight(self, params: dict) -> dict:
        """改签申请（参数来源：order_no、new_flight_id 转 int、new_inventory_id）。"""
        logger.info(f"change_flight: {params}")
        try:
            new_flight_id = int(params["new_flight_id"])
        except (ValueError, KeyError, TypeError):
            return _fail("INVALID_ARGUMENT")
        new_inventory_id = params.get("new_inventory_id", 0)
        try:
            data = await self.client.flight_change(params["order_no"], new_flight_id, new_inventory_id)
        except TripSimError as e:
            return _fail(e.code)
        except KeyError:
            return _fail("INVALID_ARGUMENT")
        return {"ok": True, "data": data}


# ─────────────────────────── 能力路由表 ───────────────────────────

# A2A capability name → service method
CAPABILITY_DISPATCH: dict[str, str] = {
    "search_flights": "search_flights",
    "get_flight_detail": "get_flight_detail",
    "reprice_flight": "reprice_flight",
    "create_flight_order": "create_flight_order",
    "pay_flight_order": "pay_flight_order",
    "cancel_flight_order": "cancel_flight_order",
    "refund_flight_order": "refund_flight_order",
    "change_flight": "change_flight",
}


# 全局单例
flight_service = FlightService()


def get_capability_methods() -> dict[str, Any]:
    """返回 A2A method name → async handler 的 dispatcher。

    Handler 签名固定为 (params: dict, request) → result。
    service method 仅接收 params；此处用 async wrapper 适配。
    """
    dispatchers: dict[str, Any] = {}
    for cap_name, method_name in CAPABILITY_DISPATCH.items():
        method = getattr(flight_service, method_name)

        async def handler(params, _request, _m=method):
            return await _m(params)

        dispatchers[f"capabilities/{cap_name}"] = handler
    return dispatchers


__all__ = [
    "CAPABILITY_DISPATCH",
    "FlightService",
    "flight_service",
    "get_capability_methods",
]
