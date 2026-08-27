"""权限快照从当前 ERP 授权数据实时加载。"""

from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_limited_admin_snapshot_preserves_current_role_and_scopes(monkeypatch):
    """非超级管理员 ROLE_ADMIN 仍仅能访问显式授权的仓库。"""
    from app.services import permission_snapshot_service as snapshot_module

    monkeypatch.setattr(
        snapshot_module,
        "execute_query",
        AsyncMock(return_value=[{
            "id": 5,
            "username": "admin5",
            "real_name": "Admin Five",
            "is_super_admin": 0,
        }]),
    )
    monkeypatch.setattr(snapshot_module.auth_service, "get_user_roles", AsyncMock(return_value=["ROLE_ADMIN"]))
    monkeypatch.setattr(
        snapshot_module.auth_service,
        "get_user_permission_codes",
        AsyncMock(return_value=["WAREHOUSE_VIEW"]),
    )
    monkeypatch.setattr(
        snapshot_module.auth_service,
        "get_user_permissions",
        AsyncMock(return_value={
            "warehouse_ids": [5, 6],
            "region_ids": [],
            "customer_ids": [],
            "product_ids": [],
        }),
    )

    snapshot = await snapshot_module.PermissionSnapshotService().get(5)

    assert snapshot.user_id == 5
    assert snapshot.username == "admin5"
    assert snapshot.real_name == "Admin Five"
    assert snapshot.is_super_admin is False
    assert snapshot.roles == ["ROLE_ADMIN"]
    assert snapshot.permission_codes == ["WAREHOUSE_VIEW"]
    assert snapshot.warehouse_ids == [5, 6]
    assert snapshot.region_ids == []
    assert snapshot.customer_ids == []
    assert snapshot.product_ids == []


@pytest.mark.asyncio
async def test_root_snapshot_is_unrestricted(monkeypatch):
    """当前超级管理员记录生成不受限的权限码快照。"""
    from app.services import permission_snapshot_service as snapshot_module

    monkeypatch.setattr(
        snapshot_module,
        "execute_query",
        AsyncMock(return_value=[{
            "id": 1,
            "username": "root",
            "real_name": "Root User",
            "is_super_admin": 1,
        }]),
    )
    monkeypatch.setattr(snapshot_module.auth_service, "get_user_roles", AsyncMock(return_value=["ROLE_SUPER_ADMIN"]))
    monkeypatch.setattr(snapshot_module.auth_service, "get_user_permission_codes", AsyncMock(return_value=None))
    monkeypatch.setattr(
        snapshot_module.auth_service,
        "get_user_permissions",
        AsyncMock(return_value={
            "warehouse_ids": [], "region_ids": [], "customer_ids": [], "product_ids": [],
        }),
    )

    snapshot = await snapshot_module.PermissionSnapshotService().get(1)

    assert snapshot.is_super_admin is True
    assert snapshot.permission_codes is None
    assert snapshot.roles == ["ROLE_SUPER_ADMIN"]


@pytest.mark.asyncio
async def test_missing_active_user_raises_clear_error(monkeypatch):
    """已删除或不存在的用户不能获得权限快照。"""
    from app.services import permission_snapshot_service as snapshot_module

    monkeypatch.setattr(snapshot_module, "execute_query", AsyncMock(return_value=[]))

    with pytest.raises(ValueError, match="未找到有效用户：99"):
        await snapshot_module.PermissionSnapshotService().get(99)
