"""个人资料和实时权限能力测试。"""

from types import SimpleNamespace

import pytest

from app.orchestrator.capability_handlers import ProfileCapabilityHandler


def snapshot(**overrides):
    values = {
        "user_id": 12,
        "username": "admin5",
        "real_name": "管理员五",
        "is_super_admin": False,
        "roles": ["ROLE_ADMIN"],
        "permission_codes": ["SALES_ORDER_VIEW"],
        "warehouse_ids": [5, 6],
        "region_ids": [3],
        "customer_ids": [8],
        "product_ids": [11],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.asyncio
async def test_admin5_permission_reply_includes_real_scopes(monkeypatch):
    """受限管理员只能获得真实名称的范围摘要，不能被称为全量权限。"""
    from app.orchestrator import capability_handlers as module

    async def get_snapshot(user_id):
        assert user_id == 12
        return snapshot()

    async def resolve_names(snapshot):
        return {
            "warehouse_names": ["北京一号仓", "上海中心仓"], "region_names": ["华北区"],
            "customer_names": ["客户甲"], "product_names": ["产品A"],
        }

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    monkeypatch.setattr(module.scope_name_service, "resolve", resolve_names)
    result = await ProfileCapabilityHandler().get_my_permissions(user_id=12)

    assert result.data["is_super_admin"] is False
    assert result.data["warehouse_ids"] == [5, 6]
    assert "全部数据权限" not in result.message
    assert "仓库范围：北京一号仓、上海中心仓" in result.message
    assert "仓库范围：5、6" not in result.message
    assert result.data["warehouse_names"] == ["北京一号仓", "上海中心仓"]


@pytest.mark.asyncio
async def test_root_permission_reply_is_unrestricted(monkeypatch):
    """超级管理员的结构化数据必须明确为不受限。"""
    from app.orchestrator import capability_handlers as module

    async def get_snapshot(user_id):
        return snapshot(user_id=user_id, is_super_admin=True, roles=["ROLE_ROOT"], permission_codes=None,
                        warehouse_ids=[], region_ids=[], customer_ids=[], product_ids=[])

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    result = await ProfileCapabilityHandler().get_my_permissions(user_id=1)

    assert result.data["is_super_admin"] is True
    assert result.data["permission_codes"] is None
    assert "超级管理员：是" in result.message
    assert "仓库范围：不受限" in result.message
    assert "区域范围：不受限" in result.message
    assert "客户范围：不受限" in result.message
    assert "商品范围：不受限" in result.message


@pytest.mark.asyncio
async def test_system_admin_role_is_shown_without_claiming_super_admin(monkeypatch):
    """ROLE_ADMIN 是系统管理员角色，但不能被展示成数据库超级管理员。"""
    from app.orchestrator import capability_handlers as module

    async def get_snapshot(user_id):
        return snapshot(user_id=user_id, is_super_admin=False, roles=["ROLE_ADMIN"],
                        permission_codes=["SALES_ORDER_VIEW"])

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    async def resolve_names(snapshot):
        return {"warehouse_names": [], "region_names": [], "customer_names": [], "product_names": []}
    monkeypatch.setattr(module.scope_name_service, "resolve", resolve_names)
    result = await ProfileCapabilityHandler().get_my_permissions(user_id=12)

    assert "系统管理员：是" in result.message
    assert "超级管理员：否" in result.message
    assert "系统管理员：是" in result.message
    assert "查看销售订单" in result.message
    assert "SALES_ORDER_VIEW" not in result.message
    assert result.data["feature_groups"] == [{"module": "销售订单", "actions": ["查看"]}]


@pytest.mark.asyncio
async def test_permission_reply_groups_database_codes_into_user_features(monkeypatch):
    """权限码从数据库读取后只能以中文业务功能返回，不能裸露内部代码。"""
    from app.orchestrator import capability_handlers as module

    async def get_snapshot(user_id):
        return snapshot(
            user_id=user_id,
            permission_codes=["SALES_ORDER_ADD", "SALES_ORDER_VIEW", "INVENTORY_VIEW"],
        )

    async def unavailable_llm(*args, **kwargs):
        raise RuntimeError("LLM unavailable")

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    async def resolve_names(snapshot):
        return {"warehouse_names": [], "region_names": [], "customer_names": [], "product_names": []}
    monkeypatch.setattr(module.scope_name_service, "resolve", resolve_names)
    monkeypatch.setattr(module.permission_presentation_service.llm_client, "chat", unavailable_llm)
    result = await ProfileCapabilityHandler().get_my_permissions(user_id=12)

    assert result.data["feature_groups"] == [
        {"module": "销售订单", "actions": ["新增", "查看"]},
        {"module": "库存", "actions": ["查看"]},
    ]
    assert "新增销售订单" in result.message
    assert "查看库存" in result.message
    assert "SALES_ORDER_ADD" not in result.message


@pytest.mark.asyncio
async def test_profile_returns_saved_preferred_name(monkeypatch):
    """身份能力应返回持久保存的称呼及经过验证的身份字段。"""
    from app.orchestrator import capability_handlers as module

    async def get_snapshot(user_id):
        return snapshot(user_id=user_id)

    class FakeMemory:
        async def get_preferred_name(self, user_id):
            assert user_id == 12
            return "小王"

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    monkeypatch.setattr(module, "user_memory", FakeMemory())
    result = await ProfileCapabilityHandler().get_my_profile(user_id=12)

    assert result.data == {"username": "admin5", "real_name": "管理员五", "preferred_name": "小王"}
    assert result.message == "你是小王。如果你希望我用其他称呼，请告诉我。"


@pytest.mark.asyncio
async def test_set_preferred_name_persists_and_confirms(monkeypatch):
    """设置称呼必须写入用户记忆，随后身份查询才能读取到它。"""
    from app.orchestrator import capability_handlers as module

    saved = {}

    class FakeMemory:
        async def set_preferred_name(self, user_id, preferred_name):
            saved["value"] = (user_id, preferred_name)
            return True

    monkeypatch.setattr(module, "user_memory", FakeMemory())
    result = await ProfileCapabilityHandler().set_preferred_name(user_id=12, preferred_name="洪哥")

    assert saved["value"] == (12, "洪哥")
    assert result.data == {"preferred_name": "洪哥"}
    assert result.message == "好的，之后我叫你洪哥。"


@pytest.mark.asyncio
async def test_assistant_identity_does_not_read_user_profile(monkeypatch):
    """“你是谁”只说明助手自身，不能查询当前登录用户。"""
    from app.orchestrator import capability_handlers as module

    async def unexpected_snapshot(user_id):
        raise AssertionError("AI 自我介绍不得读取用户资料")

    monkeypatch.setattr(module.permission_snapshot_service, "get", unexpected_snapshot)
    result = await ProfileCapabilityHandler().describe_assistant()
    assert result.capability == "describe_assistant"
    assert "企业 AI 助手" in result.message


@pytest.mark.asyncio
async def test_permission_change_is_visible_without_reissuing_jwt(monkeypatch):
    """每次能力调用重新读取快照，范围变化无需重新签发 JWT。"""
    from app.orchestrator import capability_handlers as module

    ranges = [[5], [5, 6]]

    async def get_snapshot(user_id):
        return snapshot(user_id=user_id, warehouse_ids=ranges.pop(0))

    monkeypatch.setattr(module.permission_snapshot_service, "get", get_snapshot)
    handler = ProfileCapabilityHandler()
    first = await handler.get_my_permissions(user_id=12)
    second = await handler.get_my_permissions(user_id=12)

    assert first.data["warehouse_ids"] == [5]
    assert second.data["warehouse_ids"] == [5, 6]
