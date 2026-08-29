"""A2A Agent Registry service 测试。

通过 monkeypatch 隔离 MySQL/Redis 依赖，验证：
1. register：upsert MySQL + Redis 心跳 key 写入
2. heartbeat：续期 Redis + 更新 last_heartbeat_at
3. unregister：status→inactive + 清理 Redis
4. get：返回单条详情
5. list_agents：返回全部 + effective_status 派生
6. list_agents(status_filter)：按 active/stale/inactive 过滤
7. 错误路径：heartbeat 未注册 agent 抛 AgentNotFoundError
"""

import pytest

from app.services import agent_registry
from app.services.agent_registry import (
    AgentNotFoundError,
    AgentRegistryService,
    DERIVED_STALE,
    STATUS_ACTIVE,
    STATUS_INACTIVE,
    agent_registry_service,
)
from shared.a2a.protocol import AgentCard, AgentCapability


# ─────────────────────────── Fake 存储层 ───────────────────────────

class FakeResult:
    def __init__(self, rows=None, rowcount=0):
        self._rows = rows or []
        self.rowcount = rowcount

    def mappings(self):
        """链式调用 result.mappings().all() / .first()——返回 self 即可"""
        return self

    def all(self):
        return self._rows

    def fetchall(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeSession:
    """内存版 SQLAlchemy session（仅支持 AgentRegistryService 用到的语句）"""

    def __init__(self):
        self._table: dict[str, dict] = {}     # agent_id → row
        self.executed: list[tuple] = []        # (sql, params)
        self.committed = False

    async def execute(self, statement, params=None):
        sql = str(statement).lower()
        self.executed.append((sql, params or {}))
        # INSERT/UPDATE agent_registry
        if "insert into agent_registry" in sql:
            row = {
                "agent_id": params["agent_id"],
                "name": params["name"],
                "description": params.get("description"),
                "version": params.get("version"),
                "url": params["url"],
                "agent_card": params.get("card_json", "{}"),
                "status": params.get("status", STATUS_ACTIVE),
                "last_heartbeat_at": None,
                "registered_at": None,
                "updated_at": None,
            }
            self._table[params["agent_id"]] = row
            return FakeResult(rowcount=1)
        if "update agent_registry" in sql and "last_heartbeat_at = now()" in sql:
            aid = params["agent_id"]
            if aid not in self._table:
                return FakeResult(rowcount=0)
            self._table[aid]["last_heartbeat_at"] = "2026-01-01T00:00:00"
            return FakeResult(rowcount=1)
        if "update agent_registry" in sql and "status = :status" in sql:
            aid = params["agent_id"]
            if aid not in self._table:
                return FakeResult(rowcount=0)
            self._table[aid]["status"] = params["status"]
            return FakeResult(rowcount=1)
        if "select 1 from agent_registry" in sql:
            aid = params["agent_id"]
            return FakeResult([(1,)] if aid in self._table else [])
        if "select agent_id" in sql and "where agent_id = :agent_id" in sql:
            aid = params["agent_id"]
            row = self._table.get(aid)
            return FakeResult([_row_to_mapping(row)] if row else [])
        if "select agent_id" in sql and "order by registered_at" in sql:
            return FakeResult([_row_to_mapping(r) for r in self._table.values()])
        return FakeResult([])

    async def commit(self):
        self.committed = True


def _row_to_mapping(row: dict | None) -> dict:
    """FakeSession 行 → mappings() 风格（fake._rows 元素直接是 dict 即可）"""
    return row


class FakeRedis:
    """内存版 Redis（仅支持 setex / exists / delete）"""

    def __init__(self):
        self.kv: dict[str, str] = {}

    async def setex(self, key, ttl, value):
        self.kv[key] = value

    async def exists(self, key):
        return 1 if key in self.kv else 0

    async def delete(self, key):
        self.kv.pop(key, None)

    async def close(self):
        pass


# ─────────────────────────── Fixtures ───────────────────────────

@pytest.fixture
def fake_session():
    return FakeSession()


@pytest.fixture
def fake_redis():
    return FakeRedis()


@pytest.fixture
def svc(fake_session, fake_redis, monkeypatch):
    """替换 get_session() 与 _get_redis()，返回 service 实例。"""
    # 替换 session
    async def fake_get_session():
        yield fake_session

    monkeypatch.setattr(agent_registry, "get_session", fake_get_session)
    # 替换 redis getter
    monkeypatch.setattr(agent_registry, "_get_redis", lambda: fake_redis)

    return AgentRegistryService()


def _make_card(agent_id: str = "flight-agent-v1") -> AgentCard:
    return AgentCard(
        agent_id=agent_id,
        name="机票 agent",
        description="提供机票搜索/详情/改签/退订",
        version="1.0.0",
        url=f"http://flight-agent:8002/a2a",
        capabilities=[
            AgentCapability(
                name="search_flights",
                description="按起降地/日期搜索航班",
                required_params=["from_city", "to_city", "date"],
            ),
        ],
        skills=["flight_search", "booking"],
    )


# ─────────────────────────── 测试 ───────────────────────────

@pytest.mark.asyncio
async def test_register_writes_mysql_and_redis(svc, fake_session, fake_redis):
    """register：upsert MySQL + 写 Redis 心跳 key"""
    card = _make_card()
    result = await svc.register(card)

    # MySQL 行存在
    assert card.agent_id in fake_session._table
    row = fake_session._table[card.agent_id]
    assert row["name"] == "机票 agent"
    assert row["status"] == STATUS_ACTIVE
    assert fake_session.committed

    # Redis 心跳 key 存在
    key = f"a2a:agent:{card.agent_id}:heartbeat"
    assert key in fake_redis.kv

    # 返回值含派生字段
    assert result["effective_status"] == STATUS_ACTIVE
    assert result["agent_card"]["agent_id"] == card.agent_id


@pytest.mark.asyncio
async def test_heartbeat_updates_mysql_and_redis(svc, fake_session, fake_redis):
    """heartbeat：续期 Redis + 更新 MySQL last_heartbeat_at"""
    card = _make_card()
    await svc.register(card)

    # 模拟 Redis 过期
    key = f"a2a:agent:{card.agent_id}:heartbeat"
    fake_redis.kv.pop(key)

    ok = await svc.heartbeat(card.agent_id)
    assert ok
    assert key in fake_redis.kv

    # MySQL last_heartbeat_at 已更新
    row = fake_session._table[card.agent_id]
    assert row["last_heartbeat_at"] == "2026-01-01T00:00:00"


@pytest.mark.asyncio
async def test_heartbeat_unknown_agent_raises(svc):
    """heartbeat 未注册 agent 抛 AgentNotFoundError"""
    with pytest.raises(AgentNotFoundError):
        await svc.heartbeat("never-registered")


@pytest.mark.asyncio
async def test_unregister_clears_status_and_redis(svc, fake_session, fake_redis):
    """unregister：status → inactive + 清理 Redis"""
    card = _make_card()
    await svc.register(card)

    ok = await svc.unregister(card.agent_id)
    assert ok
    assert fake_session._table[card.agent_id]["status"] == STATUS_INACTIVE
    assert f"a2a:agent:{card.agent_id}:heartbeat" not in fake_redis.kv


@pytest.mark.asyncio
async def test_unregister_unknown_agent_returns_false(svc):
    """unregister 不存在的 agent 返回 False（不抛异常）"""
    ok = await svc.unregister("never-registered")
    assert ok is False


@pytest.mark.asyncio
async def test_get_returns_none_for_unknown(svc):
    result = await svc.get("never-registered")
    assert result is None


@pytest.mark.asyncio
async def test_list_agents_derives_status_stale_when_redis_expired(svc, fake_session, fake_redis):
    """list_agents：Redis 心跳过期 → effective_status=stale"""
    card = _make_card()
    await svc.register(card)
    # 模拟心跳过期
    fake_redis.kv.clear()

    agents = await svc.list_agents()
    assert len(agents) == 1
    assert agents[0]["effective_status"] == DERIVED_STALE
    assert agents[0]["heartbeat_alive"] is False


@pytest.mark.asyncio
async def test_list_agents_filters_by_status(svc, fake_session, fake_redis):
    """list_agents(status_filter='active'|'stale'|'inactive') 过滤"""
    a1 = _make_card("flight-agent-v1")
    a2 = _make_card("hotel-agent-v1")
    await svc.register(a1)
    await svc.register(a2)

    # a1 活跃，a2 stale（清掉 a2 心跳）
    fake_redis.kv.pop(f"a2a:agent:{a2.agent_id}:heartbeat")

    # 不传 filter
    all_agents = await svc.list_agents()
    assert len(all_agents) == 2

    active = await svc.list_agents(status_filter="active")
    assert {a["agent_id"] for a in active} == {a1.agent_id}

    stale = await svc.list_agents(status_filter="stale")
    assert {a["agent_id"] for a in stale} == {a2.agent_id}

    inactive = await svc.list_agents(status_filter="inactive")
    assert inactive == []


@pytest.mark.asyncio
async def test_inactive_status_overrides_redis(svc, fake_session, fake_redis):
    """inactive 是 MySQL 硬状态：即使 Redis 有心跳也显示 inactive"""
    card = _make_card()
    await svc.register(card)
    await svc.unregister(card.agent_id)

    # Redis 已被 unregister 清掉；但即便手动加回，也应保持 inactive
    fake_redis.kv[f"a2a:agent:{card.agent_id}:heartbeat"] = "fake"

    result = await svc.get(card.agent_id)
    assert result is not None
    assert result["status"] == "inactive"
    assert result["effective_status"] == STATUS_INACTIVE


def test_global_singleton_exists():
    """全局单例 agent_registry_service 已导出"""
    assert isinstance(agent_registry_service, AgentRegistryService)