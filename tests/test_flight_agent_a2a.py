"""flight-agent 服务 A2A 端点集成测试（TestClient + mock TripSimClient）。

验证：
1. /healthz 返回 ok
2. POST /a2a capabilities/search_flights 返回真实搜索结果结构（ok/data，mock client）
3. POST /a2a tasks/send 解析 metadata.skill 并路由到对应 capability
4. POST /a2a tasks/get 返回 task_id 的 stub 状态
5. POST /a2a 方法不存在 → A2AMethodNotFound
6. POST /a2a 非法 JSON → JSONRPC parse error
7. 城市无法识别 → Task.status = input_required
8. TripSim 业务错误 → Task.status = failed

注意：service 已接真实 TripSim，测试统一用 FakeTripSimClient 替换单例 client，避免真实 HTTP。
"""

import pytest
from fastapi.testclient import TestClient

from shared.ota.tripsim_client import TripSimError


class FakeTripSimClient:
    """替身 TripSimClient：返回固定数据，记录调用，可配置抛业务错误。"""

    def __init__(self, search_data=None, detail_data=None, error=None):
        self.search_data = search_data or {
            "items": [{"flight_id": 241, "flight_no": "ZH7518", "min_price": 1746.0}],
        }
        self.detail_data = detail_data or {"flight_id": 241, "cabins": []}
        self.error = error  # (code, message) 元组，非 None 时所有方法抛 TripSimError
        self.calls = []

    async def search_flights(self, *args, **kwargs):
        self.calls.append(("search_flights", args, kwargs))
        if self.error:
            raise TripSimError(*self.error)
        return self.search_data

    async def get_flight_detail(self, flight_id):
        self.calls.append(("get_flight_detail", flight_id))
        if self.error:
            raise TripSimError(*self.error)
        return self.detail_data

    async def reprice_flight(self, *args, **kwargs):
        self.calls.append(("reprice_flight", args, kwargs))
        if self.error:
            raise TripSimError(*self.error)
        return {"flight_id": args[0], "sale_price": 2997.0}


@pytest.fixture
def client(monkeypatch):
    # 跳过 lifespan（避免连真实 ota-coordinator）
    from services.flight_agent.main import app
    from services.flight_agent.flight_service import flight_service
    # 用 fake client 替换单例，避免真实 HTTP 到 TripSim
    monkeypatch.setattr(flight_service, "client", FakeTripSimClient())
    # TestClient 默认触发 lifespan；用 raise_server_exceptions=False 防止 Registrar 启动失败中断
    return TestClient(app, raise_server_exceptions=False)


def test_healthz(client):
    """healthz 探针（lifespan 启动可能失败但 healthz 路由仍可用）"""
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_a2a_capability_search_flights(client):
    """直接调用 capabilities/search_flights，返回 ok/data 结构（真实 TripSim 字段）"""
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {
            "from_city": "BJS",
            "to_city": "SHA",
            "date": "2026-09-01",
        },
        "id": 1,
    }
    resp = client.post("/a2a", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["jsonrpc"] == "2.0"
    assert "result" in body
    assert body["result"]["ok"] is True
    assert body["result"]["data"]["items"][0]["flight_no"] == "ZH7518"


def test_a2a_capability_search_flights_chinese_city(client, monkeypatch):
    """中文城市名「北京」「上海」归一化为三字码后查询"""
    from services.flight_agent.flight_service import flight_service

    captured = {}

    class CapturingClient(FakeTripSimClient):
        async def search_flights(self, *args, **kwargs):
            captured["args"] = args
            return self.search_data

    monkeypatch.setattr(flight_service, "client", CapturingClient())
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {"from_city": "北京", "to_city": "上海", "date": "2026-09-01"},
        "id": 1,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert body["result"]["ok"] is True
    # 归一化后 origin/destination 应为 BJS/SHA
    assert captured["args"][0] == "BJS"
    assert captured["args"][1] == "SHA"


def test_a2a_capability_search_flights_city_not_found(client):
    """无法识别的城市 → result.code=CITY_NOT_FOUND"""
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {"from_city": "未知城市", "to_city": "SHA", "date": "2026-09-01"},
        "id": 1,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert body["result"]["ok"] is False
    assert body["result"]["code"] == "CITY_NOT_FOUND"


def test_a2a_tasks_send_routes_by_metadata_skill(client):
    """tasks/send 解析 metadata.skill 并路由到对应 capability"""
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/send",
        "params": {
            "message": {
                "role": "user",
                "parts": [{"type": "data", "data": {"from_city": "BJS", "to_city": "PVG", "date": "2026-09-01"}}],
            },
            "metadata": {"skill": "search_flights"},
        },
        "id": 2,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert "result" in body
    task = body["result"]
    assert task["status"] == "completed"
    assert task["metadata"]["skill"] == "search_flights"
    artifact = task["artifacts"][0]
    assert artifact["parts"][0]["data"]["ok"] is True


def test_a2a_tasks_send_business_error_marks_failed(client, monkeypatch):
    """TripSim 业务错误（如 FLIGHT_NOT_FOUND）→ Task.status=failed"""
    from services.flight_agent.flight_service import flight_service
    monkeypatch.setattr(flight_service, "client", FakeTripSimClient(error=("FLIGHT_NOT_FOUND", "无航班")))

    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/send",
        "params": {
            "message": {"role": "user", "parts": [{"type": "data", "data": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}}]},
            "metadata": {"skill": "search_flights"},
        },
        "id": 2,
    }
    resp = client.post("/a2a", json=payload)
    task = resp.json()["result"]
    assert task["status"] == "failed"
    assert task["artifacts"][0]["parts"][0]["data"]["code"] == "FLIGHT_NOT_FOUND"


def test_a2a_tasks_get_returns_stub(client):
    """tasks/get 返回 completed 占位"""
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/get",
        "params": {"task_id": "task-xyz-001"},
        "id": 3,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert body["result"]["task_id"] == "task-xyz-001"
    assert body["result"]["status"] == "completed"


def test_a2a_tasks_get_missing_task_id_returns_error(client):
    """tasks/get 缺 task_id 返回 INVALID_PARAMS"""
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/get",
        "params": {},
        "id": 4,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert "error" in body
    assert body["error"]["code"] == -32602


def test_a2a_unknown_method_returns_error(client):
    """未知 method 返回 METHOD_NOT_FOUND"""
    payload = {
        "jsonrpc": "2.0",
        "method": "nonsense/method",
        "params": {},
        "id": 5,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert "error" in body
    assert body["error"]["code"] == -32601


def test_a2a_invalid_json_returns_parse_error(client):
    """非法 JSON 返回 PARSE_ERROR"""
    resp = client.post(
        "/a2a",
        content=b"not json at all",
        headers={"content-type": "application/json"},
    )
    body = resp.json()
    assert "error" in body
    assert body["error"]["code"] == -32700


# ── Phase 4 #4b：多机场 UX —— search_flights 接受 from_airport / to_airport 覆盖 ──


def test_search_flights_from_airport_overrides_origin(client):
    """修 #4b：params 含 from_airport=PEK 时，应透传给 TripSim 覆盖 from_city=BJS。"""
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {
            "from_city": "BJS",
            "to_city": "SHA",
            "date": "2026-09-10",
            "from_airport": "PEK",
        },
        "id": 100,
    }
    resp = client.post("/a2a", json=payload)
    body = resp.json()
    assert "result" in body, body
    fake = client.app.dependency_overrides if False else None  # 无 override，fake 在 fixture monkeypatch
    # 直接通过 flight_service.client（fixture 里 monkeypatch 设的 fake）拿到 calls
    from services.flight_agent.flight_service import flight_service
    search_calls = [c for c in flight_service.client.calls if c[0] == "search_flights"]
    assert search_calls, "TripSim search_flights 未被调用"
    last_call = search_calls[-1]
    # args = (origin, destination, date)，origin 应该是 PEK（机场码），不是 BJS
    assert last_call[1][0] == "PEK", f"origin 应为 PEK，实际 {last_call[1][0]}"
    assert last_call[1][1] == "SHA"


def test_search_flights_to_airport_overrides_destination(client):
    """修 #4b：params 含 to_airport=PKX 时，应透传给 TripSim 覆盖 to_city=BJS。"""
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {
            "from_city": "SHA",
            "to_city": "BJS",
            "date": "2026-09-10",
            "to_airport": "PKX",
        },
        "id": 101,
    }
    client.post("/a2a", json=payload)
    from services.flight_agent.flight_service import flight_service
    search_calls = [c for c in flight_service.client.calls if c[0] == "search_flights"]
    last_call = search_calls[-1]
    assert last_call[1][0] == "SHA"
    assert last_call[1][1] == "PKX", f"destination 应为 PKX，实际 {last_call[1][1]}"


def test_search_flights_no_airport_falls_back_to_city(client):
    """修 #4b：未传 airport 时退回城市码（向后兼容）。"""
    payload = {
        "jsonrpc": "2.0",
        "method": "capabilities/search_flights",
        "params": {
            "from_city": "BJS",
            "to_city": "SHA",
            "date": "2026-09-10",
        },
        "id": 102,
    }
    client.post("/a2a", json=payload)
    from services.flight_agent.flight_service import flight_service
    search_calls = [c for c in flight_service.client.calls if c[0] == "search_flights"]
    last_call = search_calls[-1]
    assert last_call[1][0] == "BJS"
    assert last_call[1][1] == "SHA"
