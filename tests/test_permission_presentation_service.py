"""权限码到用户可读功能的展示测试。"""

import pytest


@pytest.mark.asyncio
async def test_falls_back_to_grouped_chinese_features_when_llm_unavailable(monkeypatch):
    """模型不可用也必须返回中文功能，不得把权限码泄露给用户。"""
    from app.services.permission_presentation_service import PermissionPresentationService

    async def unavailable_llm(*args, **kwargs):
        raise RuntimeError("LLM unavailable")

    service = PermissionPresentationService()
    monkeypatch.setattr(service.llm_client, "chat", unavailable_llm)
    presentation = await service.present(["SALES_ORDER_ADD", "SALES_ORDER_VIEW", "USER_EDIT"])

    assert presentation.feature_groups == [
        {"module": "销售订单", "actions": ["新增", "查看"]},
        {"module": "用户管理", "actions": ["编辑"]},
    ]
    assert "新增销售订单" in presentation.summary
    assert "查看销售订单" in presentation.summary
    assert "编辑用户管理" in presentation.summary
    assert "SALES_ORDER_ADD" not in presentation.summary


@pytest.mark.asyncio
async def test_uses_llm_to_turn_chinese_feature_groups_into_natural_reply(monkeypatch):
    """模型只接收中文功能清单，返回的自然语言说明作为用户可见回复。"""
    from app.services.permission_presentation_service import PermissionPresentationService

    observed = {}

    async def friendly_llm(prompt, **kwargs):
        observed["prompt"] = prompt
        return "你可以新增和查看销售订单。"

    service = PermissionPresentationService()
    monkeypatch.setattr(service.llm_client, "chat", friendly_llm)
    presentation = await service.present(["SALES_ORDER_ADD", "SALES_ORDER_VIEW"])

    assert "销售订单：新增、查看" in observed["prompt"]
    assert "SALES_ORDER_ADD" not in observed["prompt"]
    assert presentation.summary == "你可以新增和查看销售订单。"
