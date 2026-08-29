"""worker agent 服务 A2A 端点集成测试（flight / train / hotel 共享模式）。

通过参数化 fixture 加载每个 agent 的 FastAPI app，
验证：healthz、search capability 返回真实结构、tasks/send 路由、tasks/get、错误处理。

注意：worker service 已接真实 TripSim，测试统一用 FakeTripSimClient 替换单例 client，避免真实 HTTP。
"""

import pytest
from fastapi.testclient import TestClient


# ─────────────────────────── 替身 TripSimClient ───────────────────────────

class FakeTripSimClient:
    """通用替身：三个 worker 的 search 方法返回固定 ok 数据。"""

    async def search_flights(self, *args, **kwargs):
        return {"items": [{"flight_id": 241, "flight_no": "ZH7518"}]}

    async def search_trains(self, *args, **kwargs):
        return {"items": [{"train_trip_id": 292, "train_no": "C6956"}]}

    async def search_hotels(self, *args, **kwargs):
        return {"items": [{"hotel_id": 1, "hotel_name": "北京汉庭酒店"}]}

    async def get_flight_detail(self, *args, **kwargs):
        return {"flight_id": 241}

    async def get_train_detail(self, *args, **kwargs):
        return {"train_trip_id": 292}

    async def get_hotel_detail(self, *args, **kwargs):
        return {"hotel_id": 1}


def _mock_all_worker_clients(monkeypatch):
    """把三个 worker 单例的 client 统一替换为 FakeTripSimClient。"""
    from services.flight_agent.flight_service import flight_service
    from services.train_agent.train_service import train_service
    from services.hotel_agent.hotel_service import hotel_service
    fake = FakeTripSimClient()
    monkeypatch.setattr(flight_service, "client", fake)
    monkeypatch.setattr(train_service, "client", fake)
    monkeypatch.setattr(hotel_service, "client", fake)


# 每个 agent 的 search capability 名与参数（用于验证真实数据返回）
SEARCH_CAPABILITY = {
    "flight": ("search_flights", {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"}),
    "train": ("search_trains", {"from_station": "BJS", "to_station": "CAN", "date": "2026-09-01"}),
    "hotel": ("search_hotels", {"city": "BJS", "check_in": "2026-09-01", "check_out": "2026-09-02"}),
}


# ─────────────────────────── 参数化数据 ───────────────────────────

AGENT_MODULES = [
    ("services.flight_agent.main", "flight"),
    ("services.train_agent.main", "train"),
    ("services.hotel_agent.main", "hotel"),
]


@pytest.fixture(params=AGENT_MODULES, ids=lambda v: v[1])
def client(request, monkeypatch):
    """参数化加载 3 个 worker agent 的 FastAPI app，返回 (TestClient, agent_kind)"""
    import importlib
    module_name, kind = request.param
    module = importlib.import_module(module_name)
    _mock_all_worker_clients(monkeypatch)
    return TestClient(module.app, raise_server_exceptions=False), kind


@pytest.fixture(params=AGENT_MODULES, ids=lambda v: v[1])
def client_and_kind(request, monkeypatch):
    import importlib
    module_name, kind = request.param
    module = importlib.import_module(module_name)
    _mock_all_worker_clients(monkeypatch)
    return TestClient(module.app, raise_server_exceptions=False), kind


# ─────────────────────────── 测试 ───────────────────────────

def test_healthz_returns_ok(client):
    client_obj, _ = client
    resp = client_obj.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_search_capability_returns_ok_data(client):
    """每个 worker 的 search capability 返回真实 TripSim 数据结构（ok/data，mock client）"""
    client_obj, kind = client
    cap_name, params = SEARCH_CAPABILITY[kind]
    payload = {
        "jsonrpc": "2.0",
        "method": f"capabilities/{cap_name}",
        "params": params,
        "id": 1,
    }
    resp = client_obj.post("/a2a", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert "result" in body, f"{kind} search 应返回 result，实际: {body}"
    assert body["result"]["ok"] is True
    assert "items" in body["result"]["data"]


def test_tasks_send_with_metadata_skill(client):
    """tasks/send 通过 metadata.skill 路由到对应 capability"""
    client_obj, kind = client
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/send",
        "params": {
            "message": {"role": "user", "parts": []},
            "metadata": {
                "skill": "search_flights",  # flight-agent 有；train/hotel 没有
                "params": {"from_city": "BJS", "to_city": "SHA", "date": "2026-09-01"},
            },
        },
        "id": 2,
    }
    resp = client_obj.post("/a2a", json=payload)
    body = resp.json()
    if kind == "flight":
        # flight-agent 有 search_flights
        assert "result" in body
        assert body["result"]["status"] == "completed"
    else:
        # train/hotel 没有 search_flights → METHOD_NOT_FOUND
        assert body["error"]["code"] == -32601


def test_tasks_get_with_valid_task_id(client):
    client_obj, _ = client
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/get",
        "params": {"task_id": "task-test-001"},
        "id": 3,
    }
    resp = client_obj.post("/a2a", json=payload)
    body = resp.json()
    assert body["result"]["task_id"] == "task-test-001"
    assert body["result"]["status"] == "completed"


def test_tasks_get_missing_task_id_returns_invalid_params(client):
    client_obj, _ = client
    payload = {
        "jsonrpc": "2.0",
        "method": "tasks/get",
        "params": {},
        "id": 4,
    }
    resp = client_obj.post("/a2a", json=payload)
    body = resp.json()
    assert body["error"]["code"] == -32602


def test_unknown_method_returns_method_not_found(client):
    client_obj, _ = client
    payload = {
        "jsonrpc": "2.0",
        "method": "nonsense/foo",
        "params": {},
        "id": 5,
    }
    resp = client_obj.post("/a2a", json=payload)
    body = resp.json()
    assert body["error"]["code"] == -32601


def test_invalid_json_returns_parse_error(client):
    client_obj, _ = client
    resp = client_obj.post(
        "/a2a",
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    body = resp.json()
    assert body["error"]["code"] == -32700


def test_agent_specific_capability_count(client_and_kind):
    """每个 agent 至少暴露 8 个 capability（搜索+详情+改签+退订）"""
    _, kind = client_and_kind
    if kind == "flight":
        from services.flight_agent.flight_service import get_capability_methods
    elif kind == "train":
        from services.train_agent.train_service import get_capability_methods
    else:
        from services.hotel_agent.hotel_service import get_capability_methods
    methods = get_capability_methods()
    assert len(methods) >= 8
