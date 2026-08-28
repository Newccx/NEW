"""将数据权限范围中的内部 ID 解析为主数据名称。"""

from app.db.session import execute_query


class ScopeNameService:
    """只查询固定主数据表，且始终以名称而非内部 ID 对外展示。"""

    _SCOPE_TABLES = {
        "warehouse": ("warehouse", "warehouse_name"),
        "region": ("sys_region", "region_name"),
        "customer": ("customer", "customer_name"),
        "product": ("product", "product_name"),
    }

    async def resolve(self, snapshot) -> dict[str, list[str]]:
        return await self.resolve_ids(
            warehouse_ids=snapshot.warehouse_ids,
            region_ids=snapshot.region_ids,
            customer_ids=snapshot.customer_ids,
            product_ids=snapshot.product_ids,
        )

    async def resolve_ids(
        self, *, warehouse_ids: list[int], region_ids: list[int],
        customer_ids: list[int], product_ids: list[int],
    ) -> dict[str, list[str]]:
        return {
            "warehouse_names": await self._resolve_many("warehouse", warehouse_ids),
            "region_names": await self._resolve_many("region", region_ids),
            "customer_names": await self._resolve_many("customer", customer_ids),
            "product_names": await self._resolve_many("product", product_ids),
        }

    async def _resolve_many(self, scope_type: str, ids: list[int]) -> list[str]:
        normalized_ids = [int(value) for value in ids]
        if not normalized_ids:
            return []
        table, name_column = self._SCOPE_TABLES[scope_type]
        params = {f"id_{index}": value for index, value in enumerate(normalized_ids)}
        placeholders = ", ".join(f":id_{index}" for index in range(len(normalized_ids)))
        rows = await execute_query(
            f"SELECT id, {name_column} AS name FROM {table} "
            f"WHERE id IN ({placeholders}) AND (deleted = 0 OR deleted IS NULL)",
            params,
        )
        names_by_id = {row["id"]: str(row.get("name") or "已删除或不可用") for row in rows}
        return [names_by_id.get(value, "已删除或不可用") for value in normalized_ids]


scope_name_service = ScopeNameService()
