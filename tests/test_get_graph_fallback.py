"""阶段 6：get_graph() 工厂降级测试。

验证：
- (a) 显式传入 checkpointer → 跳过工厂逻辑
- (b) Redis 可用 → RedisCheckpointSaver（实际不连 Redis，靠 saver 类型判断）
- (c) Redis 不可用 → 降级 MemorySaver
- (d) 同一进程内 get_graph() 单例复用
"""

from __future__ import annotations

import importlib
from unittest.mock import MagicMock, patch

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver


def _reload_flow():
    """重载 langgraph_flow 以清掉单例 _compiled_graph。"""
    import app.orchestrator.langgraph_flow as flow
    importlib.reload(flow)
    return flow


def _reset_singleton(flow):
    """手动清掉 _compiled_graph（避免测试间状态污染）。"""
    flow._compiled_graph = None


class TestGetGraphFallback:
    """测试 get_graph() 工厂的选择逻辑。"""

    def setup_method(self):
        # 每个测试重载模块以清掉单例
        self.flow = _reload_flow()
        _reset_singleton(self.flow)

    def teardown_method(self):
        _reset_singleton(self.flow)

    def test_explicit_checkpointer_wins(self):
        """显式传入 MemorySaver → 跳过工厂逻辑。"""
        explicit = InMemorySaver()
        graph = self.flow.get_graph(checkpointer=explicit)
        assert graph is not None
        # 编译后的图持有传入的 checkpointer
        assert graph.checkpointer is explicit

    def test_redis_unavailable_falls_back_to_memory(self):
        """Redis 不可用 → MemorySaver 降级。"""
        # mock _get_redis 不需要；get_graph 直接构造 client。让 redis_client import 抛错即可
        with patch(
            "app.orchestrator.redis_checkpoint_saver.RedisCheckpointSaver",
            side_effect=RuntimeError("Redis 未初始化"),
        ):
            graph = self.flow.get_graph()
        assert graph is not None
        # 检查是 InMemorySaver
        assert isinstance(graph.checkpointer, InMemorySaver)

    def test_redis_unavailable_via_init_error(self):
        """RedisCheckpointSaver 构造抛通用异常 → 也降级。"""
        with patch(
            "app.orchestrator.redis_checkpoint_saver.RedisCheckpointSaver",
            side_effect=Exception("boom"),
        ):
            graph = self.flow.get_graph()
        assert isinstance(graph.checkpointer, InMemorySaver)

    def test_singleton_reuse(self):
        """同一进程内 get_graph() 多次调用返回同一编译图。"""
        fake_saver = MagicMock(spec=BaseCheckpointSaver)
        with patch(
            "app.orchestrator.redis_checkpoint_saver.RedisCheckpointSaver",
            return_value=fake_saver,
        ):
            g1 = self.flow.get_graph()
            g2 = self.flow.get_graph()
        # 单例：同一对象
        assert g1 is g2
        # checkpointer 是 mock
        assert g1.checkpointer is fake_saver

    def test_redis_available_uses_redis_saver(self):
        """Redis 可用（mock 创建成功）→ 使用 RedisCheckpointSaver。"""
        fake_saver = MagicMock(spec=BaseCheckpointSaver)
        with patch(
            "app.orchestrator.redis_checkpoint_saver.RedisCheckpointSaver",
            return_value=fake_saver,
        ) as mock_saver_cls:
            graph = self.flow.get_graph()
        assert isinstance(graph.checkpointer, BaseCheckpointSaver)
        assert mock_saver_cls.called

    def test_disable_redis_checkpointer_forces_memory(self):
        """环境变量 DISABLE_REDIS_CHECKPOINTER=true → 强制 MemorySaver（线上回滚开关）。

        验证：即使 RedisCheckpointSaver mock 可用，禁用开关也强制走 MemorySaver。
        """
        from app.config import settings
        fake_saver = MagicMock(spec=BaseCheckpointSaver)
        original = settings.disable_redis_checkpointer
        settings.disable_redis_checkpointer = True
        try:
            with patch(
                "app.orchestrator.redis_checkpoint_saver.RedisCheckpointSaver",
                return_value=fake_saver,
            ) as mock_saver_cls:
                graph = self.flow.get_graph()
            # 强制 MemorySaver，未调用 Redis 工厂
            assert isinstance(graph.checkpointer, InMemorySaver)
            assert not mock_saver_cls.called
        finally:
            settings.disable_redis_checkpointer = original