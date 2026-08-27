"""查询回复持久化格式测试。"""

from app.routers.query import _build_reply_text


def test_structured_capability_result_persists_its_message_without_table_error():
    """权限、差旅等对象型结果不能按列表表格处理，必须可保存助手回复。"""
    result = {
        "status": "need_input",
        "capability": "get_my_orders",
        "message": "订单查询能力暂未接入，请补充需求或稍后再试",
        "data": {"missing_fields": []},
    }

    assert _build_reply_text(result) == "订单查询能力暂未接入，请补充需求或稍后再试"
