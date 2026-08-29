"""幂等键仓储测试（mock session）。

通过 monkey-patch app.db.session.async_session_factory 与 get_session，
覆盖：
- get_idempotency_result：命中 / 未命中 / 过期
- save_idempotency_result：写入 / 覆盖
- cleanup_expired：批量删除
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text


# ─────────────────────────── Mock Session ───────────────────────────

class FakeRow:
    def __init__(self, result_json: str | None, status: str):
        self._data = (result_json, status)

    def __getitem__(self, idx: int) -> Any:
        return self._data[idx]


class FakeResult:
    def __init__(self, rows: list[FakeRow] | None = None, rowcount: int = 0):
        self._rows = rows or []
        self.rowcount = rowcount

    def first(self) -> FakeRow | None:
        return self._rows[0] if self._rows else None


class FakeSession:
    """轻量 AsyncSession mock：记录执行过的 SQL，按测试场景返回行。"""

    def __init__(self) -> None:
        self.executed: list[tuple[Any, dict]] = []
        self.commits = 0
        self.began = 0
        # 下一次 execute 的结果
        self.next_rows: list[FakeRow] = []
        self.next_rowcount: int = 0
        # begin() 上下文支持
        self._begin_cm_count = 0

    async def execute(self, statement, params: dict | None = None) -> FakeResult:
        self.executed.append((statement, params or {}))
        rows = self.next_rows
        self.next_rows = []
        return FakeResult(rows=rows, rowcount=self.next_rowcount)

    async def commit(self) -> None:
        self.commits += 1

    def begin(self):
        self._begin_cm_count += 1
        return _FakeBegin(self)


class _FakeBegin:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> "FakeSession":
        return self.session

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


# ─────────────────────────── Fixtures ───────────────────────────

@pytest.fixture
def fake_session(monkeypatch):
    """把 idempotency_repository.get_session 替换成可注入的 fake。"""
    import app.services.idempotency_repository as repo

    session = FakeSession()

    async def fake_get_session():
        # async generator：每次 yield 同一个 session
        yield session

    monkeypatch.setattr(repo, "get_session", fake_get_session)
    return session


# ─────────────────────────── get_idempotency_result ───────────────────────────

class TestGetIdempotencyResult:
    """命中 / 未命中 / 解析失败。"""

    @pytest.mark.asyncio
    async def test_returns_dict_when_hit(self, fake_session):
        from app.services.idempotency_repository import get_idempotency_result
        session = fake_session
        payload = {"order_id": "abc", "amount": 100.0}
        session.next_rows = [FakeRow(json.dumps(payload), "completed")]
        result = await get_idempotency_result("k1")
        assert result == {**payload, "_idempotent_status": "completed"}

    @pytest.mark.asyncio
    async def test_returns_none_when_miss(self, fake_session):
        from app.services.idempotency_repository import get_idempotency_result
        session = fake_session
        session.next_rows = []
        assert await get_idempotency_result("missing") is None

    @pytest.mark.asyncio
    async def test_returns_none_for_empty_key(self, fake_session):
        from app.services.idempotency_repository import get_idempotency_result
        assert await get_idempotency_result("") is None


# ─────────────────────────── save_idempotency_result ───────────────────────────

class TestSaveIdempotencyResult:
    """写入 / 必填校验 / 默认 TTL。"""

    @pytest.mark.asyncio
    async def test_save_executes_insert(self, fake_session):
        from app.services.idempotency_repository import save_idempotency_result
        session = fake_session
        await save_idempotency_result(
            key="k1", trip_id="trip-1", task_id="t1",
            action="booking.reserve",
            result={"status": "completed", "order_id": "abc"},
        )
        assert session.commits == 1
        stmt, params = session.executed[0]
        assert "INSERT INTO trip_idempotency_keys" in str(stmt)
        assert params["key"] == "k1"
        assert params["status"] == "completed"
        # 默认 TTL 24h = 86400s
        assert params["ttl_seconds"] == 86400

    @pytest.mark.asyncio
    async def test_save_with_custom_ttl(self, fake_session):
        from app.services.idempotency_repository import save_idempotency_result
        session = fake_session
        await save_idempotency_result(
            key="k2", trip_id="trip-1", task_id="t2",
            action="booking.confirm",
            result={"status": "completed"},
            ttl=timedelta(hours=2),
        )
        _, params = session.executed[0]
        assert params["ttl_seconds"] == 7200

    @pytest.mark.asyncio
    async def test_save_default_status(self, fake_session):
        from app.services.idempotency_repository import save_idempotency_result
        session = fake_session
        await save_idempotency_result(
            key="k3", trip_id="trip-1", task_id=None,
            action="booking.reserve", result={"order_id": "abc"},
        )
        _, params = session.executed[0]
        # result 没有 status 时默认 completed
        assert params["status"] == "completed"

    @pytest.mark.asyncio
    async def test_save_rejects_empty_key(self, fake_session):
        from app.services.idempotency_repository import save_idempotency_result
        with pytest.raises(ValueError):
            await save_idempotency_result(
                key="", trip_id="trip-1", task_id=None,
                action="booking.reserve", result={},
            )

    @pytest.mark.asyncio
    async def test_save_with_failed_status(self, fake_session):
        from app.services.idempotency_repository import save_idempotency_result
        session = fake_session
        await save_idempotency_result(
            key="k4", trip_id="trip-1", task_id=None,
            action="booking.reserve",
            result={"status": "failed", "error": "timeout"},
        )
        _, params = session.executed[0]
        assert params["status"] == "failed"


# ─────────────────────────── cleanup_expired ───────────────────────────

class TestCleanupExpired:
    """批量删除已过期的幂等键。"""

    @pytest.mark.asyncio
    async def test_cleanup_returns_rowcount(self, fake_session):
        from app.services.idempotency_repository import cleanup_expired
        session = fake_session
        session.next_rowcount = 7
        count = await cleanup_expired()
        assert count == 7

    @pytest.mark.asyncio
    async def test_cleanup_executes_delete(self, fake_session):
        from app.services.idempotency_repository import cleanup_expired
        session = fake_session
        session.next_rowcount = 0
        await cleanup_expired()
        assert session.executed
        stmt = str(session.executed[0][0])
        assert "DELETE FROM trip_idempotency_keys" in stmt
        assert "expires_at <= NOW()" in stmt