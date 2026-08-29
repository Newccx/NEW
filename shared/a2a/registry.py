"""A2A Agent Registry 客户端。

worker agent 启动时调用此 client：
- register(card)：启动时注册 AgentCard 到 ota-coordinator 的 Registry
- heartbeat()：周期性心跳（建议 30s/次，ota-coordinator 心跳 TTL 60s）
- unregister()：优雅下架

依赖 ota-coordinator 暴露的 REST 端点：
- POST /api/v1/admin/agents/register
- POST /api/v1/admin/agents/{agent_id}/heartbeat
- DELETE /api/v1/admin/agents/{agent_id}
"""

import asyncio
import logging
from typing import Optional

import httpx

from shared.a2a.protocol import AgentCard

logger = logging.getLogger(__name__)


class AgentRegistryClient:
    """A2A Agent Registry 客户端（worker agent 视角）"""

    def __init__(
        self,
        registry_base_url: str,
        agent_id: str,
        jwt: Optional[str] = None,
        timeout: float = 10.0,
    ):
        self.registry_base_url = registry_base_url.rstrip("/")
        self.agent_id = agent_id
        self.timeout = timeout
        self._headers: dict[str, str] = {"Content-Type": "application/json"}
        if jwt:
            self._headers["Authorization"] = jwt if jwt.lower().startswith("bearer ") else f"Bearer {jwt}"
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def register(self, card: AgentCard) -> bool:
        """注册或更新 AgentCard。失败仅记录日志，不抛异常（避免阻塞 agent 启动）。"""
        url = f"{self.registry_base_url}/register"
        client = await self._get_client()
        try:
            resp = await client.post(url, json=card.model_dump(exclude_none=True), headers=self._headers)
            if resp.status_code == 200:
                logger.info(f"Agent 已注册到 Registry: {self.agent_id}")
                return True
            logger.warning(f"Agent 注册失败: HTTP {resp.status_code} - {resp.text[:200]}")
            return False
        except Exception as e:
            logger.warning(f"Agent 注册异常（Registry 暂时不可达）: {e}")
            return False

    async def heartbeat(self) -> bool:
        """续期心跳。"""
        url = f"{self.registry_base_url}/{self.agent_id}/heartbeat"
        client = await self._get_client()
        try:
            resp = await client.post(url, headers=self._headers)
            if resp.status_code == 200:
                logger.debug(f"心跳成功: {self.agent_id}")
                return True
            logger.warning(f"心跳失败: HTTP {resp.status_code} - {resp.text[:200]}")
            return False
        except Exception as e:
            logger.warning(f"心跳异常（Registry 暂时不可达）: {e}")
            return False

    async def unregister(self) -> bool:
        """优雅下架（status → inactive）。"""
        url = f"{self.registry_base_url}/{self.agent_id}"
        client = await self._get_client()
        try:
            resp = await client.delete(url, headers=self._headers)
            if resp.status_code == 200:
                logger.info(f"Agent 已下架: {self.agent_id}")
                return True
            logger.warning(f"Agent 下架失败: HTTP {resp.status_code}")
            return False
        except Exception as e:
            logger.warning(f"Agent 下架异常: {e}")
            return False


# ─────────────────────────── 周期心跳守护 ───────────────────────────

class HeartbeatDaemon:
    """周期心跳守护（后台 asyncio task）。

    使用方式：
        daemon = HeartbeatDaemon(client, card, interval=30)
        await daemon.start()
        # ... 服务运行 ...
        await daemon.stop()
    """

    def __init__(self, client: AgentRegistryClient, card: AgentCard, interval: int = 30):
        self.client = client
        self.card = card
        self.interval = interval
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=self.interval + 5)
            except asyncio.TimeoutError:
                self._task.cancel()
            self._task = None

    async def _run(self) -> None:
        """首次立即注册，后续按 interval 续期心跳。"""
        await self.client.register(self.card)
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval)
                break  # stop_event 被 set
            except asyncio.TimeoutError:
                pass
            await self.client.heartbeat()


__all__ = [
    "AgentRegistryClient",
    "HeartbeatDaemon",
]