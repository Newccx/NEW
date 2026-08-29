"""planner-agent AgentRegistry 客户端封装。"""

import asyncio
import json
import logging
import os
from typing import Optional

from shared.a2a.protocol import AgentCard
from shared.a2a.registry import AgentRegistryClient, HeartbeatDaemon

logger = logging.getLogger(__name__)

DEFAULT_REGISTRY_URL = os.environ.get("A2A_REGISTRY_URL", "http://ota-coordinator:8000/api/v1/admin/agents")
DEFAULT_HEARTBEAT_INTERVAL = int(os.environ.get("A2A_HEARTBEAT_INTERVAL", "30"))


class PlannerAgentRegistrar:
    def __init__(
        self,
        agent_card_path: str,
        registry_url: Optional[str] = None,
        heartbeat_interval: Optional[int] = None,
        jwt: Optional[str] = None,
    ):
        self.agent_card_path = agent_card_path
        self.registry_url = registry_url or DEFAULT_REGISTRY_URL
        self.heartbeat_interval = heartbeat_interval or DEFAULT_HEARTBEAT_INTERVAL
        self.jwt = jwt
        self.card: Optional[AgentCard] = None
        self.client: Optional[AgentRegistryClient] = None
        self.daemon: Optional[HeartbeatDaemon] = None

    async def startup(self) -> None:
        with open(self.agent_card_path, encoding="utf-8") as f:
            card_data = json.load(f)
        self.card = AgentCard.model_validate(card_data)
        logger.info(f"已加载 AgentCard: {self.card.agent_id} @ {self.card.url}")

        self.client = AgentRegistryClient(
            registry_base_url=self.registry_url,
            agent_id=self.card.agent_id,
            jwt=self.jwt,
        )
        self.daemon = HeartbeatDaemon(
            client=self.client, card=self.card, interval=self.heartbeat_interval,
        )
        await self.daemon.start()

    async def shutdown(self) -> None:
        if self.daemon:
            await self.daemon.stop()
        if self.client:
            try:
                await asyncio.wait_for(self.client.unregister(), timeout=5.0)
            except Exception as e:
                logger.warning(f"主动下架失败（忽略）: {e}")
            await self.client.close()


__all__ = ["PlannerAgentRegistrar"]