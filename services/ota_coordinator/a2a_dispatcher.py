"""ota-coordinator A2A 客户端封装。

封装 shared.a2a.transport.A2AClient，对外暴露两个高阶方法：
- call_planner(skill, params) → Task：调 planner-agent（8001）
- call_worker(agent_id, action, params) → Task：调指定 worker agent

设计：
- 每个远端 agent 维护一个 A2AClient 实例（同一目标 URL + JWT 复用连接）
- Registry 找不到目标 agent 时抛 A2AAgentNotFound
- 调用结果统一返回 Task（status: completed / failed / input_required）
"""

import logging
from typing import Any, Optional

from shared.a2a.errors import A2AAgentNotFound
from shared.a2a.protocol import (
    AgentCard,
    DataPart,
    Message,
    Task,
)
from shared.a2a.transport import A2AClient

logger = logging.getLogger(__name__)


# ─────────────────────────── AgentCard 客户端缓存 ───────────────────────────

class AgentCardResolver:
    """根据 agent_id 查找对应 agent 的 URL（查本地缓存的 AgentCard 列表）。

    ota-coordinator 启动时从 /admin/agents 拉一次；
    每隔 heartbeat_interval 秒自动刷新（worker agent 注册/下架后能感知）。
    """

    def __init__(self):
        self._cards: dict[str, AgentCard] = {}

    def load(self, cards: list[dict]) -> int:
        """灌入 AgentCard 列表（来自 /admin/agents）。"""
        self._cards.clear()
        for c in cards or []:
            try:
                card = AgentCard.model_validate(c)
                self._cards[card.agent_id] = card
            except Exception as e:
                logger.warning(f"AgentCard 解析失败: {e} - {c.get('agent_id', '?')}")
        return len(self._cards)

    def get(self, agent_id: str) -> AgentCard:
        if agent_id not in self._cards:
            raise A2AAgentNotFound(agent_id=agent_id)
        return self._cards[agent_id]

    def list_ids(self) -> list[str]:
        return list(self._cards.keys())

    def __len__(self) -> int:
        return len(self._cards)


# ─────────────────────────── A2A Dispatcher ───────────────────────────

class A2ADispatcher:
    """ota-coordinator 视角的 A2A 客户端。

    使用方式：
        dispatcher = A2ADispatcher(jwt="...", trace_id="...")
        await dispatcher.bind_resolver(resolver)
        task = await dispatcher.call_worker("flight-agent-v1", "search_flights", {...})
    """

    def __init__(
        self,
        jwt: Optional[str] = None,
        trace_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        user_agent: str = "ota-coordinator",
        timeout: float = 30.0,
    ):
        self.jwt = jwt
        self.trace_id = trace_id
        self.correlation_id = correlation_id
        self.user_agent = user_agent
        self.timeout = timeout
        self._clients: dict[str, A2AClient] = {}
        self.resolver: AgentCardResolver | None = None

    def bind_resolver(self, resolver: AgentCardResolver) -> None:
        self.resolver = resolver

    def set_trace_context(self, trace_id: str, correlation_id: str | None = None) -> None:
        """更新 trace_id（每次新请求前调用）。"""
        self.trace_id = trace_id
        if correlation_id:
            self.correlation_id = correlation_id
        # 已有客户端的 header 也要更新
        for client in self._clients.values():
            client._headers["X-Trace-Id"] = trace_id
            if correlation_id:
                client._headers["X-Correlation-Id"] = correlation_id

    def _get_client(self, base_url: str) -> A2AClient:
        """按 base_url 缓存 A2AClient 实例。"""
        if base_url not in self._clients:
            self._clients[base_url] = A2AClient(
                base_url=base_url,
                jwt=self.jwt,
                trace_id=self.trace_id,
                correlation_id=self.correlation_id,
                user_agent=self.user_agent,
                timeout=self.timeout,
            )
        return self._clients[base_url]

    async def close(self) -> None:
        """关闭所有底层 httpx 连接。"""
        for client in self._clients.values():
            await client.close()
        self._clients.clear()

    async def call_planner(
        self,
        skill: str,
        params: dict[str, Any],
        task_id: str | None = None,
    ) -> Task:
        """调 planner-agent（capabilities/{skill}）。

        Args:
            skill: planner-agent 的 skill（如 "generate_plan" / "validate_plan"）
            params: skill 参数
            task_id: 可选 task_id（用于追踪）
        """
        if self.resolver is None:
            raise RuntimeError("resolver 未绑定，请先调用 bind_resolver()")

        card = self.resolver.get("planner-agent-v1")
        client = self._get_client(card.url)
        message = Message(
            role="user",
            parts=[
                DataPart(
                    type="data",
                    data={"skill": skill, "params": params},
                    schema_uri=f"planner/{skill}",
                ),
            ],
        )
        metadata: dict[str, Any] = {"skill": skill, "params": params}
        if task_id:
            metadata["task_id"] = task_id

        try:
            return await client.send(message, metadata=metadata)
        except A2AAgentNotFound:
            raise  # 透传

    async def call_worker(
        self,
        agent_id: str,
        action: str,
        params: dict[str, Any],
        task_id: str | None = None,
    ) -> Task:
        """调指定 worker agent（tasks/send）。

        Args:
            agent_id: worker agent 的 agent_id（如 "flight-agent-v1"）
            action: A2A capability name（如 "search_flights"）
            params: capability 参数
            task_id: 可选 task_id（用于追踪）
        """
        if self.resolver is None:
            raise RuntimeError("resolver 未绑定，请先调用 bind_resolver()")

        card = self.resolver.get(agent_id)
        client = self._get_client(card.url)

        message = Message(
            role="user",
            parts=[
                DataPart(
                    type="data",
                    data={"action": action, "params": params},
                    schema_uri=f"agent/{agent_id}/{action}",
                ),
            ],
        )
        metadata: dict[str, Any] = {
            "skill": action,  # worker 以 skill 路由到 capabilities/{action}
            "action": action,
            "params": params,
            "user_agent": self.user_agent,
        }
        if task_id:
            metadata["task_id"] = task_id

        return await client.send(message, metadata=metadata)


__all__ = ["A2ADispatcher", "AgentCardResolver"]