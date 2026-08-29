"""TripSim Hub Mock OTA 客户端（worker / ota-coordinator 共享）。

封装对 `http://172.177.3.43:8010` 的全部读写端点，统一处理响应包装：
- 成功：HTTP 200 + {"code": "0", "message": "success", "data": {...}}
- 业务失败：HTTP 200 + {"code": "<ERR_CODE>", "message": "..."}
- 校验失败：HTTP 422
- 系统异常：HTTP 500

客户端方法成功时返回 `data` dict；业务失败抛 TripSimError（携带 code/message），
由调用方（worker service）用 map_tripsim_code 转成统一结构。

注意（TripSim Hub 契约缺口）：
- 下单 `POST /api/v1/orders` 的 items 要求 `inventory_id`（integer），
  但 search / detail / rooms / reprice 全部读接口均不返回该字段。
  本客户端如实透传调用方传入的 inventory_id，不自行编造；worker service 层需处理该缺口。
"""

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# 默认 TripSim Hub 地址（env TRIPSIM_BASE_URL 覆盖）
DEFAULT_BASE_URL = "http://172.177.3.43:8010"


class TripSimError(Exception):
    """TripSim 业务错误（code != "0"）。"""

    def __init__(self, code: str, message: str, request_id: str | None = None):
        self.code = code
        self.message = message
        self.request_id = request_id
        super().__init__(f"[{code}] {message}")


class TripSimClient:
    """TripSim Hub HTTP 客户端。单例复用 AsyncClient。"""

    def __init__(self, base_url: str | None = None, timeout: float = 15.0):
        import os
        self.base_url = (base_url or os.environ.get("TRIPSIM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _client_ensure(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        """发请求并解包响应：code==0 返回 data，否则抛 TripSimError。"""
        client = await self._client_ensure()
        try:
            resp = await client.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            # 网络/超时等系统异常，统一为 SYSTEM_BUSY 语义
            raise TripSimError("SYSTEM_BUSY", f"OTA 服务不可达: {e}") from e

        if resp.status_code >= 500:
            raise TripSimError("SYSTEM_BUSY", f"OTA 系统异常 HTTP {resp.status_code}")
        if resp.status_code == 422:
            raise TripSimError("INVALID_ARGUMENT", f"OTA 校验失败: {resp.text[:200]}")

        try:
            body = resp.json()
        except ValueError as e:
            raise TripSimError("SYSTEM_BUSY", f"OTA 返回非 JSON: {resp.text[:200]}") from e

        code = str(body.get("code", ""))
        if code != "0":
            raise TripSimError(code, body.get("message", "未知错误"), body.get("request_id"))

        return body.get("data") or {}

    async def _get(self, path: str, params: dict | None = None) -> dict:
        return await self._request("GET", path, params=params)

    async def _post(self, path: str, json_body: dict | None = None) -> dict:
        return await self._request("POST", path, json=json_body)

    # ─────────────────────────── 机票 ───────────────────────────

    async def search_flights(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        cabin_class: str | None = None,
        sort: str = "DEPARTURE_ASC",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        params: dict[str, Any] = {
            "origin": origin,
            "destination": destination,
            "departure_date": departure_date,
            "sort": sort,
            "page": page,
            "page_size": page_size,
        }
        if cabin_class:
            params["cabin_class"] = cabin_class
        return await self._get("/api/v1/flights/search", params=params)

    async def get_flight_detail(self, flight_id: int) -> dict:
        return await self._get(f"/api/v1/flights/{flight_id}")

    async def reprice_flight(self, flight_id: int, cabin_class: str, booking_class: str, qty: int = 1) -> dict:
        return await self._post(
            "/api/v1/flights/reprice",
            {"flight_id": flight_id, "cabin_class": cabin_class, "booking_class": booking_class, "qty": qty},
        )

    # ─────────────────────────── 火车票 ───────────────────────────

    async def search_trains(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        seat_class: str | None = None,
        sort: str = "DEPARTURE_ASC",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        params: dict[str, Any] = {
            "origin": origin,
            "destination": destination,
            "departure_date": departure_date,
            "sort": sort,
            "page": page,
            "page_size": page_size,
        }
        if seat_class:
            params["seat_class"] = seat_class
        return await self._get("/api/v1/trains/search", params=params)

    async def get_train_detail(self, train_trip_id: int) -> dict:
        return await self._get(f"/api/v1/trains/{train_trip_id}")

    async def reprice_train(self, train_trip_id: int, seat_class: str, qty: int = 1) -> dict:
        return await self._post(
            "/api/v1/trains/reprice",
            {"train_trip_id": train_trip_id, "seat_class": seat_class, "qty": qty},
        )

    # ─────────────────────────── 酒店 ───────────────────────────

    async def search_hotels(
        self,
        city_code: str,
        checkin_date: str | None = None,
        checkout_date: str | None = None,
        star_rating: int | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        params: dict[str, Any] = {"city_code": city_code, "page": page, "page_size": page_size}
        if checkin_date:
            params["checkin_date"] = checkin_date
        if checkout_date:
            params["checkout_date"] = checkout_date
        if star_rating is not None:
            params["star_rating"] = star_rating
        if min_price is not None:
            params["min_price"] = min_price
        if max_price is not None:
            params["max_price"] = max_price
        return await self._get("/api/v1/hotels/search", params=params)

    async def get_hotel_detail(self, hotel_id: int) -> dict:
        return await self._get(f"/api/v1/hotels/{hotel_id}")

    async def get_hotel_rooms(self, hotel_id: int, checkin_date: str, checkout_date: str) -> dict:
        return await self._get(
            f"/api/v1/hotels/{hotel_id}/rooms",
            params={"checkin_date": checkin_date, "checkout_date": checkout_date},
        )

    async def reprice_hotel(
        self,
        hotel_id: int,
        room_type_id: int,
        rate_plan_id: int,
        checkin_date: str,
        checkout_date: str,
        room_count: int = 1,
    ) -> dict:
        return await self._post(
            "/api/v1/hotels/reprice",
            {
                "hotel_id": hotel_id,
                "room_type_id": room_type_id,
                "rate_plan_id": rate_plan_id,
                "checkin_date": checkin_date,
                "checkout_date": checkout_date,
                "room_count": room_count,
            },
        )

    # ─────────────────────────── 订单（写操作） ───────────────────────────

    async def create_order(self, product_type: str, client_request_id: str, contact: dict, items: list[dict]) -> dict:
        return await self._post(
            "/api/v1/orders",
            {
                "product_type": product_type,
                "client_request_id": client_request_id,
                "contact": contact,
                "items": items,
            },
        )

    async def get_order(self, order_no: str) -> dict:
        return await self._get(f"/api/v1/orders/{order_no}")

    async def pay_order(self, order_no: str, channel: str, simulate: str = "success") -> dict:
        return await self._post(
            f"/api/v1/orders/{order_no}/pay", {"channel": channel, "simulate": simulate}
        )

    async def cancel_order(self, order_no: str) -> dict:
        return await self._post(f"/api/v1/orders/{order_no}/cancel")

    async def refund_order(self, order_no: str) -> dict:
        return await self._post(f"/api/v1/orders/{order_no}/refund")

    async def refund_quote(self, order_no: str) -> dict:
        return await self._post(f"/api/v1/orders/{order_no}/refund-quote")

    async def change_quote(self, order_no: str, new_inventory_id: int) -> dict:
        return await self._post(
            f"/api/v1/orders/{order_no}/change-quote", {"new_inventory_id": new_inventory_id}
        )

    async def flight_change(self, order_no: str, new_flight_id: int, new_inventory_id: int) -> dict:
        return await self._post(
            f"/api/v1/orders/{order_no}/flight-change",
            {"new_flight_id": new_flight_id, "new_inventory_id": new_inventory_id},
        )


# 全局单例（惰性创建 httpx.AsyncClient）
tripsim_client = TripSimClient()


__all__ = [
    "TripSimClient",
    "TripSimError",
    "DEFAULT_BASE_URL",
    "tripsim_client",
]
