"""用户画像服务

用户画像（结构化事实：部门/角色/关注领域）与 user_preferences（行为偏好）区分，
本模块只负责 user_profile 表的读写。复用 knowledge_service 的通用 DB 辅助函数，
避免重复实现连接管理。
"""

import json
import logging

from app.services.knowledge_service import _execute_read, _execute_write

logger = logging.getLogger(__name__)


async def get_profile(tenant_id: int, user_id: int) -> dict | None:
    """读取用户画像；不存在返回 None。"""
    rows = await _execute_read(
        "SELECT tenant_id, user_id, department, role_name, interests, profile "
        "FROM user_profile WHERE tenant_id = :tid AND user_id = :uid LIMIT 1",
        {"tid": tenant_id, "uid": user_id},
    )
    if not rows:
        return None
    row = rows[0]
    # JSON 字段反序列化，失败时返回空结构
    for key in ("interests", "profile"):
        raw = row.get(key)
        if raw and isinstance(raw, str):
            try:
                row[key] = json.loads(raw)
            except json.JSONDecodeError:
                row[key] = [] if key == "interests" else {}
    return row


async def upsert_profile(tenant_id: int, user_id: int, department: str | None = None,
                         role_name: str | None = None, interests: list | None = None,
                         profile: dict | None = None) -> dict:
    """写入/更新用户画像（部分更新，仅更新传入字段）。

    单语句 INSERT ... ON DUPLICATE KEY UPDATE，原子且不依赖 rowcount 语义。
    """
    updates = {}
    if department is not None:
        updates["department"] = department
    if role_name is not None:
        updates["role_name"] = role_name
    if interests is not None:
        updates["interests"] = json.dumps(interests, ensure_ascii=False)
    if profile is not None:
        updates["profile"] = json.dumps(profile, ensure_ascii=False)
    if not updates:
        return {"status": "noop"}

    cols = ["tenant_id", "user_id"] + list(updates.keys())
    placeholders = [f":{c}" for c in cols]
    on_dup = ", ".join([f"{c} = VALUES({c})" for c in updates.keys()])
    sql = (
        f"INSERT INTO user_profile ({', '.join(cols)}) "
        f"VALUES ({', '.join(placeholders)}) "
        f"ON DUPLICATE KEY UPDATE {on_dup}"
    )
    params = {"tenant_id": tenant_id, "user_id": user_id, **updates}
    await _execute_write(sql, params)
    return {"status": "ok"}


async def sync_from_login(tenant_id: int, user_id: int, dept_id=None,
                          roles: list[str] | None = None) -> None:
    """ERP 登录时同步用户画像：部门（dept_id → 名称）+ 角色（roles[0]）。

    失败静默降级，绝不中断登录主链路。department 查 sys_dept 失败时退回 dept_id 字符串。
    """
    try:
        department = ""
        if dept_id:
            try:
                # sys_dept 是 ERP 全局部门主数据表（与 sys_role/sys_permission 同为全局字典，
                # 不带 tenant_id 隔离）；dept_id 来自本租户用户的 sys_user 行，无跨租户泄漏，故豁免 tenant_id 过滤。
                rows = await _execute_read(
                    "SELECT name FROM sys_dept WHERE id = :did LIMIT 1", {"did": dept_id},
                )
                department = rows[0]["name"] if rows else str(dept_id)
            except Exception:
                department = str(dept_id)
        role_name = (roles or [""])[0] or ""
        if department or role_name:
            await upsert_profile(tenant_id, user_id, department=department, role_name=role_name)
    except Exception as e:
        logger.warning(f"用户画像同步失败（user={user_id}）: {e}")
