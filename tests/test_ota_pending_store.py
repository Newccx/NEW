"""OTA 待确认行程 Redis 存储测试。

不依赖真实 Redis：fake redis setex/get/delete；monkeypatch _get_redis。
"""

import pytest

from app.services import ota_pending_store


class FakeRedis:
    """最小 Redis 替身：仅实现 pending store 用到的 setex / get / delete。"""

    def __init__(self):
        self.store: dict[str, tuple[str, int]] = {}

    async def setex(self, key, ttl, value):
        self.store[key] = (value, ttl)

    async def get(self, key):
        item = self.store.get(key)
        return item[0] if item else None

    async def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def fake_redis(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(ota_pending_store, "_get_redis", lambda: redis)
    return redis


# ─────────────────────────── 基础存取 ───────────────────────────

@pytest.mark.asyncio
async def test_save_and_load_roundtrip(fake_redis):
    plan = {"plan": {"goal": "订机票"}, "options": [{"option_id": "o1"}]}
    await ota_pending_store.save_pending_plan("req-1", 42, plan)
    loaded = await ota_pending_store.load_pending_plan("req-1")
    assert loaded["user_id"] == 42
    assert loaded["plan_payload"] == plan


@pytest.mark.asyncio
async def test_load_missing_returns_none(fake_redis):
    assert await ota_pending_store.load_pending_plan("req-unknown") is None


@pytest.mark.asyncio
async def test_consume_removes_key(fake_redis):
    await ota_pending_store.save_pending_plan("req-1", 1, {"plan": {}})
    assert await ota_pending_store.load_pending_plan("req-1") is not None
    await ota_pending_store.consume_pending_plan("req-1")
    assert await ota_pending_store.load_pending_plan("req-1") is None


@pytest.mark.asyncio
async def test_save_sets_ttl(fake_redis):
    await ota_pending_store.save_pending_plan("req-1", 1, {"plan": {}})
    key = ota_pending_store._key("req-1")
    assert fake_redis.store[key][1] == 900  # 15 分钟，与原内存表 TTL 一致


# ─────────────────────────── 降级（Redis 不可用） ───────────────────────────

def _raising_redis():
    raise RuntimeError("Redis 未初始化，请先调用 init_redis()")


@pytest.mark.asyncio
async def test_save_degrades_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(ota_pending_store, "_get_redis", _raising_redis)
    # 不抛异常即视为降级成功
    await ota_pending_store.save_pending_plan("req-1", 1, {"plan": {}})


@pytest.mark.asyncio
async def test_load_returns_none_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(ota_pending_store, "_get_redis", _raising_redis)
    assert await ota_pending_store.load_pending_plan("req-1") is None


@pytest.mark.asyncio
async def test_consume_degrades_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(ota_pending_store, "_get_redis", _raising_redis)
    await ota_pending_store.consume_pending_plan("req-1")


# ─────────────────────────── 反序列化容错 ───────────────────────────

@pytest.mark.asyncio
async def test_load_corrupt_json_returns_none(fake_redis):
    fake_redis.store[ota_pending_store._key("req-1")] = ("not-json", 900)
    assert await ota_pending_store.load_pending_plan("req-1") is None
