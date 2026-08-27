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
    """写入/更新用户画像（部分更新，仅更新传入字段）。"""
    sets, params = [], {"tid": tenant_id, "uid": user_id}
    if department is not None:
        sets.append("department = :department")
        params["department"] = department
    if role_name is not None:
        sets.append("role_name = :role_name")
        params["role_name"] = role_name
    if interests is not None:
        sets.append("interests = :interests")
        params["interests"] = json.dumps(interests, ensure_ascii=False)
    if profile is not None:
        sets.append("profile = :profile")
        params["profile"] = json.dumps(profile, ensure_ascii=False)
    if not sets:
        return {"status": "noop"}

    # 先尝试更新，无影响行则插入（避免依赖 MySQL ON DUPLICATE KEY 的具体行为）
    affected = await _execute_write(
        f"UPDATE user_profile SET {', '.join(sets)} WHERE tenant_id = :tid AND user_id = :uid",
        params,
    )
    if affected == 0:
        cols = ["tenant_id", "user_id"] + [s.split(" =")[0] for s in sets]
        vals = [f":{c}" for c in cols]
        insert_params = {"tenant_id": tenant_id, "user_id": user_id}
        for s in sets:
            key = s.split(" =")[0]
            insert_params[key] = params[key]
        await _execute_write(
            f"INSERT INTO user_profile ({', '.join(cols)}) VALUES ({', '.join(vals)})",
            insert_params,
        )
    return {"status": "ok"}
