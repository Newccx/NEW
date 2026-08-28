"""数据范围 ID 到业务名称的解析测试。"""

import pytest


@pytest.mark.asyncio
async def test_resolves_scope_ids_to_master_data_names_without_exposing_ids(monkeypatch):
    """权限快照中的范围 ID 必须批量解析为真实主数据名称。"""
    from app.services import scope_name_service as module

    async def fake_query(sql, params):
        if "warehouse" in sql:
            assert set(params.values()) == {5, 6}
            return [{"id": 5, "name": "北京一号仓"}, {"id": 6, "name": "上海中心仓"}]
        if "sys_region" in sql:
            assert set(params.values()) == {33}
            return [{"id": 33, "name": "华北区"}]
        if "customer" in sql:
            assert set(params.values()) == {4}
            return [{"id": 4, "name": "客户甲"}]
        assert set(params.values()) == {5, 6}
        return [{"id": 5, "name": "产品A"}, {"id": 6, "name": "产品B"}]

    monkeypatch.setattr(module, "execute_query", fake_query)
    names = await module.ScopeNameService().resolve_ids(
        warehouse_ids=[5, 6], region_ids=[33], customer_ids=[4], product_ids=[5, 6],
    )

    assert names == {
        "warehouse_names": ["北京一号仓", "上海中心仓"],
        "region_names": ["华北区"],
        "customer_names": ["客户甲"],
        "product_names": ["产品A", "产品B"],
    }


@pytest.mark.asyncio
async def test_uses_non_numeric_placeholder_when_scope_master_data_is_missing(monkeypatch):
    """失效范围记录不能回退展示内部 ID。"""
    from app.services import scope_name_service as module

    async def empty_query(sql, params):
        return []

    monkeypatch.setattr(module, "execute_query", empty_query)
    names = await module.ScopeNameService().resolve_ids(
        warehouse_ids=[5], region_ids=[], customer_ids=[], product_ids=[],
    )

    assert names["warehouse_names"] == ["已删除或不可用"]
    assert "5" not in names["warehouse_names"][0]
