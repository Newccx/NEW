"""Live permission snapshots derived from the current authorization tables."""

from dataclasses import dataclass

from app.db.session import execute_query
from app.security.auth_service import auth_service


@dataclass(frozen=True)
class PermissionSnapshot:
    """Authorization state for one active user at the time it is requested."""

    user_id: int
    username: str
    real_name: str
    is_super_admin: bool
    roles: list[str]
    permission_codes: list[str] | None
    warehouse_ids: list[int]
    region_ids: list[int]
    customer_ids: list[int]
    product_ids: list[int]


class PermissionSnapshotService:
    """Loads request-time authorization without relying on a login JWT."""

    async def get(self, user_id: int) -> PermissionSnapshot:
        rows = await execute_query(
            "SELECT id, username, real_name, is_super_admin "
            "FROM sys_user WHERE id = :uid AND deleted = 0 AND status = 1",
            {"uid": user_id},
        )
        if not rows:
            raise ValueError(f"Active user {user_id} was not found")

        user = rows[0]
        roles = await auth_service.get_user_roles(user_id)
        permission_codes = await auth_service.get_user_permission_codes(user_id)
        scopes = await auth_service.get_user_permissions(user_id)

        return PermissionSnapshot(
            user_id=user["id"],
            username=user["username"],
            real_name=user.get("real_name") or user["username"],
            is_super_admin=bool(user.get("is_super_admin", 0)),
            roles=roles,
            permission_codes=permission_codes,
            warehouse_ids=scopes.get("warehouse_ids", []),
            region_ids=scopes.get("region_ids", []),
            customer_ids=scopes.get("customer_ids", []),
            product_ids=scopes.get("product_ids", []),
        )


permission_snapshot_service = PermissionSnapshotService()
