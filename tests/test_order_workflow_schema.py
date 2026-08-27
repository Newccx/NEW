"""订单审批表映射测试。"""

from app.services.order_workflow_schema import OrderWorkflowTableMap


def test_sales_order_workflow_map_has_real_join_columns():
    """映射缺失真实关联字段时，订单审批查询无法安全执行。"""
    mapping = OrderWorkflowTableMap.load()

    assert mapping.order_no_column
    assert mapping.instance_order_fk
    assert mapping.current_node_column
    assert mapping.assignee_column
