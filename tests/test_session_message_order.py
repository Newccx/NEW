"""会话历史消息排序回归测试。"""

import pytest

from app.services import session_service


@pytest.mark.asyncio
async def test_session_messages_use_sequence_id_to_preserve_insert_order(monkeypatch):
    """同一秒写入的消息必须按数据库生成的顺序键返回。"""
    captured = {}

    async def fake_execute_read(sql, params):
        captured["sql"] = sql
        captured["params"] = params
        return []

    monkeypatch.setattr(session_service, "_execute_read", fake_execute_read)

    await session_service.get_session_messages("session-1")

    assert "ORDER BY sequence_id ASC" in captured["sql"]
    assert captured["params"] == {"sid": "session-1", "lim": 200}
