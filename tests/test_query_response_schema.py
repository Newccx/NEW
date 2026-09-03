"""QueryResponse.data 类型兼容测试。

修复：need_input 路径返回 {"missing_fields": [...]}（dict），
而 query 成功路径返回 list[dict]。两种类型都需被 QueryResponse 接受。
回归保护：未来修改 schema 不能打破这个兼容性。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.schemas import QueryResponse


def test_query_response_data_accepts_list_of_dicts():
    """query 成功路径：data 是 list[dict]。"""
    resp = QueryResponse(
        status="ok",
        data=[{"col_a": 1, "col_b": "x"}, {"col_a": 2, "col_b": "y"}],
    )
    assert resp.status == "ok"
    assert isinstance(resp.data, list)
    assert resp.data[0]["col_a"] == 1


def test_query_response_data_accepts_dict_for_missing_fields():
    """need_input 路径：data 是 dict（含 missing_fields / labels）。

    Bug 触发：4 字段全缺时 orchestrator 返回 data={...}，原 schema 不接受。
    """
    resp = QueryResponse(
        status="clarify",
        data={"missing_fields": [{"field": "from_city", "label": "出发城市"}]},
    )
    assert resp.status == "clarify"
    assert isinstance(resp.data, dict)
    assert resp.data["missing_fields"][0]["field"] == "from_city"


def test_query_response_data_accepts_none():
    """data 缺省时为 None。"""
    resp = QueryResponse(status="ok")
    assert resp.data is None


def test_query_response_data_rejects_non_dict_non_list():
    """data 必须是 list / dict / None 之一。"""
    with pytest.raises(ValidationError):
        QueryResponse(status="ok", data="invalid string")
