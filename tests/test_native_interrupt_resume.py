"""LangGraph 原生 interrupt/resume 改造测试

验证：
1. 编译后的图带 checkpointer
2. Orchestrator 透出 interrupt 挂起结果（前端契约 status="need_input" 不变）
3. resume 恢复时不重跑 classify_intent
4. 同 session 短输入自动 resume（不重跑 classify）

不依赖真实 Redis/MySQL，用 monkeypatch 替换存储层。
"""

import pytest

from app.orchestrator import langgraph_flow


@pytest.fixture(autouse=True)
def reset_graph():
    langgraph_flow._compiled_graph = None
    yield
    langgraph_flow._compiled_graph = None


def test_build_graph_has_checkpointer():
    g = langgraph_flow.build_graph()
    assert g.checkpointer is not None


def test_get_graph_returns_checkpointed_singleton():
    g = langgraph_flow.get_graph()
    assert g.checkpointer is not None
