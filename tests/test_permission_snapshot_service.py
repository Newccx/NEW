"""Permission snapshots are loaded from current ERP authorization data."""

from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_limited_admin_snapshot_preserves_current_role_and_scopes(monkeypatch):
    """A non-super ROLE_ADMIN remains constrained to explicitly assigned warehouses."""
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
    """A current super-admin record produces an unrestricted permission-code snapshot."""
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
    """Deleted or nonexistent users cannot obtain a permission snapshot."""
    from app.services import permission_snapshot_service as snapshot_module

    monkeypatch.setattr(snapshot_module, "execute_query", AsyncMock(return_value=[]))

    with pytest.raises(ValueError, match="Active user 99 was not found"):
        await snapshot_module.PermissionSnapshotService().get(99)
