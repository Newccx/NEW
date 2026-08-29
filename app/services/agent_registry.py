"""A2A Agent Registry 服务。

职责：
- 管理 A2A 协议 agent 注册、心跳、下架
- MySQL agent_registry 表：Agent Card 永久记录（description / version / url / agent_card JSON）
- Redis a2a:agent:{agent_id}:heartbeat key：TTL 60s 心跳
- 读路径：聚合 MySQL metadata 与 Redis 心跳，派生实时状态

状态派生：
- active：MySQL status='active' 且 Redis 心跳存在
- stale：MySQL status='active' 但 Redis 心跳缺失（> 60s 未续期）
- inactive：MySQL status='inactive'（管理员手动下架）
"""

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text

from app.db.session import get_session
from app.memory.session_memory import _get_redis
from shared.a2a.protocol import AgentCard

logger = logging.getLogger(__name__)


# ─────────────────────────── 状态常量 ───────────────────────────

STATUS_ACTIVE = "active"
STATUS_INACTIVE = "inactive"
# 派生状态（不入库，list 时聚合）
DERIVED_STALE = "stale"


# ─────────────────────────── 异常 ───────────────────────────

class AgentNotFoundError(Exception):
    """目标 agent 未在 Registry 注册"""


# ─────────────────────────── 服务 ───────────────────────────

class AgentRegistryService:
    """A2A Agent Registry 服务（单例）"""

    HEARTBEAT_KEY_PREFIX = "a2a:agent"
    HEARTBEAT_TTL = 60  # Redis 心跳 TTL 秒

    # ---------- 注册 ----------

    async def register(self, card: AgentCard) -> dict:
        """注册或更新 agent（upsert）。

        - MySQL 写入：name / description / version / url / agent_card JSON / status
        - Redis 写入心跳 key：a2a:agent:{agent_id}:heartbeat，TTL 60s
        - 返回写入后的完整行（含 last_heartbeat_at）
        """
        card_json = card.model_dump(exclude_none=True)
        async for session in get_session():
            await session.execute(
                text("""
                    INSERT INTO agent_registry
                        (agent_id, name, description, version, url, agent_card, status, last_heartbeat_at)
                    VALUES
                        (:agent_id, :name, :description, :version, :url, :card_json, :status, NOW())
                    ON DUPLICATE KEY UPDATE
                        name = VALUES(name),
                        description = VALUES(description),
                        version = VALUES(version),
                        url = VALUES(url),
                        agent_card = VALUES(agent_card),
                        status = VALUES(status),
                        last_heartbeat_at = NOW(),
                        updated_at = CURRENT_TIMESTAMP
                """),
                {
                    "agent_id": card.agent_id,
                    "name": card.name,
                    "description": card.description,
                    "version": card.version,
                    "url": card.url,
                    "card_json": json.dumps(card_json, ensure_ascii=False),
                    "status": STATUS_ACTIVE,
                },
            )
            await session.commit()

        # 同步写 Redis 心跳
        await self._set_heartbeat(card.agent_id)

        logger.info(f"Agent 已注册: {card.agent_id} @ {card.url}")
        return await self.get(card.agent_id)  # type: ignore[return-value]

    # ---------- 心跳 ----------

    async def heartbeat(self, agent_id: str) -> bool:
        """续期心跳。

        - Redis SETEX（60s）
        - MySQL 更新 last_heartbeat_at
        - 若 agent 未注册，自动抛 AgentNotFoundError
        """
        # 先确认 agent 已注册
        async for session in get_session():
            result = await session.execute(
                text("SELECT 1 FROM agent_registry WHERE agent_id = :agent_id"),
                {"agent_id": agent_id},
            )
            if result.fetchone() is None:
                raise AgentNotFoundError(f"agent 未注册: {agent_id}")

            await session.execute(
                text("""
                    UPDATE agent_registry
                    SET last_heartbeat_at = NOW()
                    WHERE agent_id = :agent_id
                """),
                {"agent_id": agent_id},
            )
            await session.commit()

        await self._set_heartbeat(agent_id)
        return True

    async def _set_heartbeat(self, agent_id: str) -> None:
        """Redis SETEX 心跳 key"""
        r = _get_redis()
        await r.setex(
            f"{self.HEARTBEAT_KEY_PREFIX}:{agent_id}:heartbeat",
            self.HEARTBEAT_TTL,
            datetime.now(timezone.utc).isoformat(),
        )

    async def _is_heartbeat_alive(self, agent_id: str) -> bool:
        """检查 Redis 心跳是否在 TTL 内（不存在 → 已过期）"""
        try:
            r = _get_redis()
            return bool(await r.exists(f"{self.HEARTBEAT_KEY_PREFIX}:{agent_id}:heartbeat"))
        except Exception as e:
            # Redis 不可用 → 保守认为心跳失效（status 降级为 stale）
            logger.warning(f"Redis 心跳检查失败: {e}")
            return False

    # ---------- 下架 ----------

    async def unregister(self, agent_id: str) -> bool:
        """下架 agent（status 置 inactive + 删 Redis 心跳）。

        - 保留 MySQL 行（审计用），status 改为 inactive
        - 不物理删除
        """
        async for session in get_session():
            result = await session.execute(
                text("""
                    UPDATE agent_registry
                    SET status = :status, updated_at = CURRENT_TIMESTAMP
                    WHERE agent_id = :agent_id
                """),
                {"agent_id": agent_id, "status": STATUS_INACTIVE},
            )
            await session.commit()
            if result.rowcount == 0:
                return False

        try:
            r = _get_redis()
            await r.delete(f"{self.HEARTBEAT_KEY_PREFIX}:{agent_id}:heartbeat")
        except Exception as e:
            logger.warning(f"Redis 心跳清理失败（忽略）: {e}")

        logger.info(f"Agent 已下架: {agent_id}")
        return True

    # ---------- 读 ----------

    async def get(self, agent_id: str) -> Optional[dict]:
        """查询单个 agent（含派生状态）"""
        async for session in get_session():
            result = await session.execute(
                text("""
                    SELECT agent_id, name, description, version, url, agent_card,
                           status, last_heartbeat_at, registered_at, updated_at
                    FROM agent_registry
                    WHERE agent_id = :agent_id
                """),
                {"agent_id": agent_id},
            )
            row = result.mappings().first()
            if not row:
                return None
            return await self._decorate_with_status(dict(row))
        return None

    async def list_agents(self, status_filter: Optional[str] = None) -> list[dict]:
        """列出 agents（含派生状态）。

        status_filter：
            None / "all"：所有
            "active"：仅活跃（Redis 心跳未过期）
            "stale"：仅心跳过期
            "inactive"：仅手动下架
        """
        async for session in get_session():
            result = await session.execute(
                text("""
                    SELECT agent_id, name, description, version, url, agent_card,
                           status, last_heartbeat_at, registered_at, updated_at
                    FROM agent_registry
                    ORDER BY registered_at DESC
                """)
            )
            rows = [dict(r) for r in result.mappings().all()]

        # 派生状态 + 过滤
        decorated = []
        for row in rows:
            decorated.append(await self._decorate_with_status(row))

        if status_filter in (None, "all"):
            return decorated
        return [a for a in decorated if a["effective_status"] == status_filter]

    async def _decorate_with_status(self, row: dict) -> dict:
        """为 MySQL 行追加 effective_status（聚合 MySQL + Redis），并展开 agent_card 到顶层。"""
        # agent_card 列从 string 解码为 dict（SQLAlchemy JSON 列自动解码）
        card = row.get("agent_card")
        if isinstance(card, str):
            try:
                card = json.loads(card)
            except json.JSONDecodeError:
                card = {}

        # 展开 AgentCard 字段到顶层（capabilities / skills / input_modes / output_modes /
        # authentication / metadata），供 consumer 直接用 c["capabilities"] 读取；
        # setdefault 不覆盖已存在的 MySQL 表字段（agent_id / name / description / version / url / status 等）。
        if isinstance(card, dict):
            for k, v in card.items():
                row.setdefault(k, v)
        row["agent_card"] = card

        # 时间戳 → ISO 字符串
        for k in ("last_heartbeat_at", "registered_at", "updated_at"):
            v = row.get(k)
            if hasattr(v, "isoformat"):
                row[k] = v.isoformat()

        # 派生 effective_status
        if row["status"] == STATUS_INACTIVE:
            row["effective_status"] = STATUS_INACTIVE
            row["heartbeat_alive"] = False
        else:
            alive = await self._is_heartbeat_alive(row["agent_id"])
            row["heartbeat_alive"] = alive
            row["effective_status"] = STATUS_ACTIVE if alive else DERIVED_STALE
        return row


# 全局单例
agent_registry_service = AgentRegistryService()


__all__ = [
    "AgentNotFoundError",
    "AgentRegistryService",
    "STATUS_ACTIVE",
    "STATUS_INACTIVE",
    "DERIVED_STALE",
    "agent_registry_service",
]