"""TripContext MySQL 仓储测试（mock get_session，不依赖真实 DB）。

策略：
- monkeypatch `app.services.trip_context_repository.get_session`
  使其返回受控的 AsyncSession mock
- 验证 SQL 语句文本 + 参数
- 验证返回值（rowcount / row tuple / 异常时的 None）
"""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

# 本文件所有测试均为 async，统一启用 asyncio 支持
pytestmark = pytest.mark.asyncio

from app.orchestrator.trip_context import (
    TripContext,
    TripLeg,
    TripOrder,
    TripTask,
)
from app.services import trip_context_repository as repo


# ─────────────────────────── mock 工具 ───────────────────────────

class FakeResult:
    def __init__(self, rows=None, rowcount=0):
        # rows 语义：单行 tuple（如 (payload_json,)），非行列表
        self._rows = rows
        self.rowcount = rowcount

    def first(self):
        return self._rows if self._rows else None


class FakeSession:
    """极简 AsyncSession mock，只实现本仓储用到的子集。"""

    def __init__(self, fetch_row=None, rowcount=0, execute_results=None):
        self._fetch_row = fetch_row
        self._rowcount = rowcount
        self._execute_results = execute_results or []
        self.executed: list[tuple] = []  # [(sql_text, params)]
        self.commits = 0
        self.began = 0

    async def execute(self, statement, params=None):
        sql_text = (
            statement.text
            if hasattr(statement, "text")
            else str(statement)
        )
        self.executed.append((sql_text, params))
        if self._execute_results:
            return self._execute_results.pop(0)
        return FakeResult(rows=self._fetch_row, rowcount=self._rowcount)

    async def commit(self):
        self.commits += 1

    def begin(self):
        return _FakeBegin(self)


class _FakeBegin:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        self.session.began += 1
        return self.session

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def fake_session_factory(monkeypatch):
    """把 repo.get_session 替换成受控工厂。"""
    holder: dict = {"session": None}

    @asynccontextmanager
    async def _factory():
        # 走 async with 模式
        s = holder["session"]
        try:
            yield s
        finally:
            pass

    # 改 repo.get_session 为普通 async generator
    async def _gen():
        yield holder["session"]

    monkeypatch.setattr(repo, "get_session", _gen)
    return holder


def _row_tuple(payload_json: str):
    """构造 (context_json,) 形态的 Row。"""
    return (payload_json,)


# ─────────────────────────── save_trip_context ───────────────────────────

class TestSaveTripContext:
    async def test_insert_calls_insert_sql(self, fake_session_factory):
        ctx = TripContext(
            trip_id="TRIP001", user_id=42, session_id="S-1",
            workflow_state="START",
        )
        session = FakeSession(rowcount=1)
        fake_session_factory["session"] = session

        await repo.save_trip_context(ctx)

        assert session.commits == 1
        assert len(session.executed) == 1
        sql, params = session.executed[0]
        assert "INSERT INTO trip_contexts" in sql
        assert "ON DUPLICATE KEY UPDATE" in sql
        assert params["trip_id"] == "TRIP001"
        assert params["user_id"] == 42
        assert params["session_id"] == "S-1"
        assert params["workflow_state"] == "START"
        # context_json 必须是合法 JSON，且 by_alias 让 'return' 字段存在
        payload = json.loads(params["context_json"])
        assert payload["trip_id"] == "TRIP001"
        # 没有 return_ 这种 Python 字段名
        assert "return_" not in payload


# ─────────────────────────── load_trip_context ───────────────────────────

class TestLoadTripContext:
    async def test_returns_none_when_missing(self, fake_session_factory):
        session = FakeSession(fetch_row=None)
        fake_session_factory["session"] = session

        result = await repo.load_trip_context("MISSING")

        assert result is None

    async def test_deserializes_context(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP002", user_id=1, origin="SHA")
        payload = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(fetch_row=_row_tuple(payload))
        fake_session_factory["session"] = session

        loaded = await repo.load_trip_context("TRIP002")

        assert loaded is not None
        assert loaded.trip_id == "TRIP002"
        assert loaded.origin == "SHA"
        assert loaded.workflow_state == "START"

    async def test_returns_none_on_corrupt_json(self, fake_session_factory):
        session = FakeSession(fetch_row=("{not-json}",))
        fake_session_factory["session"] = session

        result = await repo.load_trip_context("TRIP003")

        assert result is None


# ─────────────────────────── update_workflow_state ───────────────────────────

class TestUpdateWorkflowState:
    async def test_returns_true_when_rowcount_positive(self, fake_session_factory):
        session = FakeSession(rowcount=1)
        fake_session_factory["session"] = session

        ok = await repo.update_workflow_state("TRIP004", "WAIT_USER_CONFIRM")

        assert ok is True
        sql, params = session.executed[0]
        assert "UPDATE trip_contexts" in sql
        assert params["new_state"] == "WAIT_USER_CONFIRM"
        assert params["trip_id"] == "TRIP004"

    async def test_returns_false_when_no_rows(self, fake_session_factory):
        session = FakeSession(rowcount=0)
        fake_session_factory["session"] = session

        ok = await repo.update_workflow_state("TRIP005", "COMPLETED")

        assert ok is False


# ─────────────────────────── append_task ───────────────────────────

class TestAppendTask:
    async def test_appends_when_not_exists(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP006", user_id=1)
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        # _load_in_session 走 SELECT，update 走 UPDATE
        session = FakeSession(
            execute_results=[
                FakeResult(rows=_row_tuple(ctx_json)),  # SELECT
                FakeResult(rowcount=1),                # UPDATE
            ]
        )
        fake_session_factory["session"] = session

        task = TripTask(task_id="T1", agent_id="flight-agent-v1", action="search_flights")
        ok = await repo.append_task("TRIP006", task)

        assert ok is True
        assert len(session.executed) == 2
        update_params = session.executed[1][1]
        updated_ctx = json.loads(update_params["ctx"])
        assert any(t["task_id"] == "T1" for t in updated_ctx["pending_tasks"])

    async def test_returns_false_when_duplicate(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP007", user_id=1)
        ctx.pending_tasks.append(TripTask(task_id="T1", agent_id="x", action="a"))
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(execute_results=[FakeResult(rows=_row_tuple(ctx_json))])
        fake_session_factory["session"] = session

        task = TripTask(task_id="T1", agent_id="x", action="a")
        ok = await repo.append_task("TRIP007", task)

        assert ok is False
        # 只有一次 SELECT（无 UPDATE）
        assert len(session.executed) == 1

    async def test_returns_false_when_trip_missing(self, fake_session_factory):
        session = FakeSession(execute_results=[FakeResult(rows=None)])
        fake_session_factory["session"] = session

        task = TripTask(task_id="T1", agent_id="x", action="a")
        ok = await repo.append_task("MISSING", task)

        assert ok is False


# ─────────────────────────── mark_task_done ───────────────────────────

class TestMarkTaskDone:
    async def test_moves_to_completed(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP008", user_id=1)
        ctx.pending_tasks.append(TripTask(task_id="T1", agent_id="x", action="a"))
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(
            execute_results=[
                FakeResult(rows=_row_tuple(ctx_json)),  # SELECT
                FakeResult(rowcount=1),                # UPDATE
            ]
        )
        fake_session_factory["session"] = session

        ok = await repo.mark_task_done("TRIP008", "T1", "completed")

        assert ok is True
        updated_ctx = json.loads(session.executed[1][1]["ctx"])
        assert updated_ctx["pending_tasks"] == []
        assert any(t["task_id"] == "T1" for t in updated_ctx["completed_tasks"])

    async def test_moves_to_failed(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP009", user_id=1)
        ctx.pending_tasks.append(TripTask(task_id="T1", agent_id="x", action="a"))
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(
            execute_results=[
                FakeResult(rows=_row_tuple(ctx_json)),
                FakeResult(rowcount=1),
            ]
        )
        fake_session_factory["session"] = session

        ok = await repo.mark_task_done("TRIP009", "T1", "failed")

        assert ok is True
        updated_ctx = json.loads(session.executed[1][1]["ctx"])
        assert updated_ctx["pending_tasks"] == []
        assert any(t["task_id"] == "T1" for t in updated_ctx["failed_tasks"])

    async def test_returns_false_when_task_not_found(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP010", user_id=1)
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(execute_results=[FakeResult(rows=_row_tuple(ctx_json))])
        fake_session_factory["session"] = session

        ok = await repo.mark_task_done("TRIP010", "NOT_EXISTS", "completed")

        assert ok is False


# ─────────────────────────── record_order ───────────────────────────

class TestRecordOrder:
    async def test_inserts_order_row_and_updates_context(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP011", user_id=1)
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(
            execute_results=[
                FakeResult(rowcount=1),                # INSERT
                FakeResult(rows=_row_tuple(ctx_json)), # _load_in_session
                FakeResult(rowcount=1),                # UPDATE
            ]
        )
        fake_session_factory["session"] = session

        order = TripOrder(
            order_id="ORD001", task_id="T1",
            capability="booking.reserve", leg="departure",
            status="RESERVED", provider_order_id="TRIPSIM-X",
            amount=888.0,
        )
        await repo.record_order("TRIP011", order, detail={"ticket_no": "T-123"})

        assert len(session.executed) == 3
        insert_sql, insert_params = session.executed[0]
        assert "INSERT INTO trip_orders" in insert_sql
        assert insert_params["order_id"] == "ORD001"
        assert insert_params["trip_id"] == "TRIP011"
        assert insert_params["leg"] == "departure"
        assert json.loads(insert_params["detail_json"]) == {"ticket_no": "T-123"}
        # 上下文里也有这个订单
        updated_ctx = json.loads(session.executed[2][1]["ctx"])
        assert any(o["order_id"] == "ORD001" for o in updated_ctx["orders"])

    async def test_skips_duplicate_order(self, fake_session_factory):
        """订单已存在时不应再次加入 orders 列表。"""
        ctx = TripContext(trip_id="TRIP012", user_id=1)
        existing = TripOrder(
            order_id="ORD001", task_id="T1",
            capability="booking.reserve", leg="departure", status="RESERVED",
        )
        ctx.orders.append(existing)
        ctx_json = json.dumps(ctx.model_dump(by_alias=True), ensure_ascii=False)
        session = FakeSession(
            execute_results=[
                FakeResult(rowcount=1),                # INSERT ON DUPLICATE
                FakeResult(rows=_row_tuple(ctx_json)), # _load_in_session（已存在）
            ]
        )
        fake_session_factory["session"] = session

        order = TripOrder(
            order_id="ORD001", task_id="T1",
            capability="booking.reserve", leg="departure", status="RESERVED",
        )
        await repo.record_order("TRIP012", order)

        # INSERT 一次，无 UPDATE（已存在 orders 列表里）
        assert len(session.executed) == 2


# ─────────────────────────── idempotency_keys ───────────────────────────

class TestIdempotency:
    async def test_get_returns_none_when_missing(self, fake_session_factory):
        session = FakeSession(fetch_row=None)
        fake_session_factory["session"] = session

        result = await repo.get_idempotency_result("KEY-X")

        assert result is None
        sql = session.executed[0][0]
        assert "expires_at > NOW()" in sql  # TTL 过滤

    async def test_get_returns_parsed_payload_with_status(self, fake_session_factory):
        session = FakeSession(
            fetch_row=('{"order_id":"ORD1","status":"RESERVED"}', "completed"),
        )
        fake_session_factory["session"] = session

        result = await repo.get_idempotency_result("KEY-Y")

        assert result is not None
        assert result["order_id"] == "ORD1"
        assert result["_idempotent_status"] == "completed"

    async def test_save_inserts_with_ttl(self, fake_session_factory):
        session = FakeSession(rowcount=1)
        fake_session_factory["session"] = session

        await repo.save_idempotency_result(
            "KEY-Z", trip_id="TRIP013", task_id="T1",
            action="booking.reserve",
            result={"order_id": "ORD1", "status": "RESERVED"},
            ttl=timedelta(hours=1),
        )

        assert session.commits == 1
        sql, params = session.executed[0]
        assert "INSERT INTO trip_idempotency_keys" in sql
        assert "ON DUPLICATE KEY UPDATE" in sql
        assert params["key"] == "KEY-Z"
        assert params["ttl_seconds"] == 3600
        assert params["status"] == "RESERVED"  # 取 result["status"]
        payload = json.loads(params["result_json"])
        assert payload["order_id"] == "ORD1"


# ─────────────────────────── update_session_binding ───────────────────────────

class TestUpdateSessionBinding:
    async def test_updates_session_id(self, fake_session_factory):
        session = FakeSession(rowcount=1)
        fake_session_factory["session"] = session

        await repo.update_session_binding("TRIP014", "SESSION-XYZ")

        sql, params = session.executed[0]
        assert "UPDATE trip_contexts" in sql
        assert "session_id = :sid" in sql
        assert params["sid"] == "SESSION-XYZ"
        assert params["trip_id"] == "TRIP014"


# ─────────────────────────── update_trip_context ───────────────────────────

class TestUpdateTripContext:
    async def test_overwrites_context_and_state(self, fake_session_factory):
        ctx = TripContext(
            trip_id="TRIP015", user_id=7, workflow_state="CONFIRM_BOOKINGS",
        )
        session = FakeSession(rowcount=1)
        fake_session_factory["session"] = session

        ok = await repo.update_trip_context("TRIP015", ctx)

        assert ok is True
        sql, params = session.executed[0]
        assert "UPDATE trip_contexts" in sql
        assert params["state"] == "CONFIRM_BOOKINGS"
        assert params["user_id"] == 7
        payload = json.loads(params["ctx"])
        assert payload["trip_id"] == "TRIP015"

    async def test_returns_false_when_no_rows(self, fake_session_factory):
        ctx = TripContext(trip_id="TRIP016", user_id=1)
        session = FakeSession(rowcount=0)
        fake_session_factory["session"] = session

        ok = await repo.update_trip_context("TRIP016", ctx)

        assert ok is False