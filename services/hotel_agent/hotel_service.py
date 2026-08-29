"""酒店 agent 业务能力（接 TripSim Hub 真实数据源）。

每个能力对应一个 async 方法，签名固定：接收 params dict，返回统一 result dict：
- 成功：{"ok": True, "data": <TripSim data dict>}
- 业务失败：{"ok": False, "code": <TripSim code>, "message": <用户可见 message>}
"""

import logging
import uuid

from shared.ota.city_codes import normalize_city_code
from shared.ota.error_codes import map_tripsim_code
from shared.ota.tripsim_client import TripSimClient, TripSimError, tripsim_client

logger = logging.getLogger(__name__)


def _fail(code: str) -> dict:
    """构造统一业务失败返回结构（message 走错误码映射）。"""
    return {"ok": False, "code": code, "message": map_tripsim_code(code)[1]}


def _parse_sku(sku) -> tuple[int | None, int | None]:
    """解析 sku 字符串 "room_type_id:rate_plan_id" 为两个 int；解析失败返回 (None, None)。"""
    if not sku or not isinstance(sku, str):
        return None, None
    parts = sku.split(":")
    if len(parts) != 2:
        return None, None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None, None


class HotelService:
    """酒店业务能力集合"""

    def __init__(self, client: TripSimClient | None = None):
        self.client = client or tripsim_client

    async def search_hotels(self, params: dict) -> dict:
        """按城市/入住离店日期搜索酒店。"""
        logger.info(f"search_hotels: {params}")
        city_code = normalize_city_code(params.get("city"))
        if city_code is None:
            return {"ok": False, "code": "CITY_NOT_FOUND", "message": "城市无法识别"}

        # star_rating 可选，转 int 失败时忽略（透传 None）
        star_rating = None
        raw_star = params.get("star_rating")
        if raw_star is not None:
            try:
                star_rating = int(raw_star)
            except (ValueError, TypeError):
                star_rating = None

        try:
            data = await self.client.search_hotels(
                city_code=city_code,
                checkin_date=params.get("check_in"),
                checkout_date=params.get("check_out"),
                star_rating=star_rating,
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def get_hotel_detail(self, params: dict) -> dict:
        """查询酒店详情。"""
        try:
            hotel_id = int(params.get("hotel_id"))
        except (ValueError, TypeError):
            return _fail("INVALID_ARGUMENT")
        try:
            data = await self.client.get_hotel_detail(hotel_id)
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def reprice_hotel(self, params: dict) -> dict:
        """按酒店与房型/价格计划（sku）重新核价。"""
        try:
            hotel_id = int(params.get("hotel_id"))
        except (ValueError, TypeError):
            return _fail("INVALID_ARGUMENT")
        room_type_id, rate_plan_id = _parse_sku(params.get("sku"))
        if room_type_id is None or rate_plan_id is None:
            return _fail("INVALID_ARGUMENT")

        room_count = params.get("room_count") or params.get("rooms") or 1
        try:
            room_count = int(room_count)
        except (ValueError, TypeError):
            room_count = 1

        try:
            data = await self.client.reprice_hotel(
                hotel_id=hotel_id,
                room_type_id=room_type_id,
                rate_plan_id=rate_plan_id,
                checkin_date=params.get("check_in"),
                checkout_date=params.get("check_out"),
                room_count=room_count,
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def create_hotel_order(self, params: dict) -> dict:
        """创建酒店订单。

        TripSim 下单 items 契约要求 inventory_id（integer），但读接口均不返回该字段，
        故酒店 items 用 room_type_id/rate_plan_id/checkin/checkout/room_count 替代，不填 inventory_id。
        """
        try:
            hotel_id = int(params.get("hotel_id"))
        except (ValueError, TypeError):
            return _fail("INVALID_ARGUMENT")
        room_type_id, rate_plan_id = _parse_sku(params.get("sku"))
        if room_type_id is None or rate_plan_id is None:
            return _fail("INVALID_ARGUMENT")

        room_count = params.get("room_count") or params.get("rooms") or 1
        try:
            room_count = int(room_count)
        except (ValueError, TypeError):
            room_count = 1

        items = [{
            "hotel_id": hotel_id,
            "room_type_id": room_type_id,
            "rate_plan_id": rate_plan_id,
            "checkin": params.get("check_in"),
            "checkout": params.get("check_out"),
            "room_count": room_count,
        }]
        try:
            data = await self.client.create_order(
                product_type="HOTEL",
                client_request_id=params.get("client_request_id") or f"hotel-{uuid.uuid4().hex}",
                contact=params.get("contact") or {},
                items=items,
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def pay_hotel_order(self, params: dict) -> dict:
        """支付酒店订单。"""
        try:
            data = await self.client.pay_order(
                order_no=params.get("order_no"),
                channel=params.get("channel") or "ALIPAY",
                simulate=params.get("simulate") or "success",
            )
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def cancel_hotel_order(self, params: dict) -> dict:
        """取消酒店订单。"""
        try:
            data = await self.client.cancel_order(order_no=params.get("order_no"))
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def refund_hotel_order(self, params: dict) -> dict:
        """申请酒店订单退款。"""
        try:
            data = await self.client.refund_order(order_no=params.get("order_no"))
        except TripSimError as e:
            return _fail(e.code)
        return {"ok": True, "data": data}

    async def change_hotel(self, params: dict) -> dict:
        """酒店改单（当前不支持）。"""
        # TODO: TripSim 酒店改单接口依赖 new_inventory_id，而读接口不返回该字段，暂不支持改单。
        return {"ok": False, "code": "CHANGE_NOT_ALLOWED", "message": "酒店暂不支持改单"}


CAPABILITY_DISPATCH: dict[str, str] = {
    "search_hotels": "search_hotels",
    "get_hotel_detail": "get_hotel_detail",
    "reprice_hotel": "reprice_hotel",
    "create_hotel_order": "create_hotel_order",
    "pay_hotel_order": "pay_hotel_order",
    "cancel_hotel_order": "cancel_hotel_order",
    "refund_hotel_order": "refund_hotel_order",
    "change_hotel": "change_hotel",
}


hotel_service = HotelService()


def get_capability_methods() -> dict:
    from typing import Any
    dispatchers: dict[str, Any] = {}
    for cap_name, method_name in CAPABILITY_DISPATCH.items():
        method = getattr(hotel_service, method_name)

        async def handler(params, _request, _m=method):
            return await _m(params)

        dispatchers[f"capabilities/{cap_name}"] = handler
    return dispatchers


__all__ = ["CAPABILITY_DISPATCH", "HotelService", "hotel_service", "get_capability_methods"]
