"""任务步骤在任务命名空间内唯一的回归测试。"""

from app.runtime.engine import step_storage_key


def test_step_storage_key_scopes_the_same_logical_step_to_its_task():
    """不同任务中的逻辑步骤 s1 必须映射为不同的持久化主键。"""
    assert step_storage_key("task-a", "s1") == ("task-a", "s1")
    assert step_storage_key("task-a", "s1") != step_storage_key("task-b", "s1")
