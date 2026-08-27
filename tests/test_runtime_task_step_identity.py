"""任务步骤在任务命名空间内唯一的回归测试。"""

import asyncio

from app.runtime import engine as engine_module
from app.runtime.engine import RuntimeEngine, StepStatus, step_storage_key


def test_step_storage_key_scopes_the_same_logical_step_to_its_task():
    """不同任务中的逻辑步骤 s1 必须映射为不同的持久化主键。"""
    assert step_storage_key("task-a", "s1") == ("task-a", "s1")
    assert step_storage_key("task-a", "s1") != step_storage_key("task-b", "s1")


class _Result:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class _Session:
    def __init__(self, row=None):
        self.row = row
        self.calls = []

    async def execute(self, statement, params=None):
        self.calls.append((str(statement), params or {}))
        return _Result(self.row)

    async def commit(self):
        return None


def _session_source(session):
    async def source():
        yield session
    return source


def test_step_status_update_is_scoped_to_task_id(monkeypatch):
    """更新 task-a/s1 时不得影响 task-b/s1。"""
    session = _Session()
    monkeypatch.setattr(engine_module, "get_session", _session_source(session))

    asyncio.run(RuntimeEngine()._update_step_status("task-a", "s1", StepStatus.SUCCEEDED))

    sql, params = session.calls[0]
    assert "task_id = :task_id AND step_id = :step_id" in sql
    assert params["task_id"] == "task-a"
    assert params["step_id"] == "s1"


def test_confirmation_is_scoped_to_its_task_id(monkeypatch):
    """确认 task-a/s1 只能读取和更新 task-a 中的步骤。"""
    session = _Session(("task-a", StepStatus.WAITING_CONFIRM.value))
    monkeypatch.setattr(engine_module, "get_session", _session_source(session))
    runtime = RuntimeEngine()

    async def fake_execute(task_id):
        return {"status": "ok", "task_id": task_id}

    monkeypatch.setattr(runtime, "execute_task", fake_execute)
    result = asyncio.run(runtime.confirm_step("task-a", "s1", "user-12"))

    assert result == {"status": "ok", "task_id": "task-a"}
    assert all(call[1]["task_id"] == "task-a" for call in session.calls)
