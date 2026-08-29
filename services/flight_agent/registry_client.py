"""flight-agent AgentRegistry 客户端封装。

启动时读 agent_card.json + 启动 HeartbeatDaemon；关闭时优雅 stop。
"""

import json
import logging
import os
from pathlib import Path
from typing import Optional

from shared.a2a.protocol import AgentCard
from shared.a2a.registry import AgentRegistryClient, HeartbeatDaemon

logger = logging.getLogger(__name__)

# 默认配置（env 覆盖）
DEFAULT_REGISTRY_URL = os.environ.get("A2A_REGISTRY_URL", "http://ota-coordinator:8000/api/v1/admin/agents")
DEFAULT_HEARTBEAT_INTERVAL = int(os.environ.get("A2A_HEARTBEAT_INTERVAL", "30"))


class FlightAgentRegistrar:
    """封装 flight-agent 的注册 + 心跳生命周期"""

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
        """读 AgentCard + 启动心跳守护（首次注册 + 周期续期）"""
        # 1. 加载 AgentCard
        with open(self.agent_card_path, encoding="utf-8") as f:
            card_data = json.load(f)
        self.card = AgentCard.model_validate(card_data)
        logger.info(f"已加载 AgentCard: {self.card.agent_id} @ {self.card.url}")

        # 2. 实例化 client
        self.client = AgentRegistryClient(
            registry_base_url=self.registry_url,
            agent_id=self.card.agent_id,
            jwt=self.jwt,
        )

        # 3. 启动守护（首次注册 + 周期心跳）
        self.daemon = HeartbeatDaemon(
            client=self.client,
            card=self.card,
            interval=self.heartbeat_interval,
        )
        await self.daemon.start()
        logger.info(f"心跳守护已启动: interval={self.heartbeat_interval}s")

    async def shutdown(self) -> None:
        """优雅停止：先停心跳 + 主动下架"""
        if self.daemon:
            await self.daemon.stop()
            logger.info("心跳守护已停止")
        if self.client:
            # 主动 unregister（status → inactive），便于 Registry 端立即感知
            try:
                await asyncio_wait_for_unregister(self.client)
            except Exception as e:
                logger.warning(f"主动下架失败（忽略）: {e}")
            await self.client.close()


async def asyncio_wait_for_unregister(client: AgentRegistryClient) -> None:
    """带超时的 unregister（最多 5s）"""
    import asyncio
    try:
        await asyncio.wait_for(client.unregister(), timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning("unregister 超时（忽略）")


__all__ = ["FlightAgentRegistrar"]