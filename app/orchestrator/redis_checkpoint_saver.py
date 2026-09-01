"""LangGraph checkpointer 的 Redis 实现（阶段 6）。

把 LangGraph 图的 checkpoint / metadata / pending_writes 持久化到 Redis，
让 interrupt/resume 跨进程可恢复。Redis 不可用时上层 [get_graph](app/orchestrator/langgraph_flow.py)
降级为 MemorySaver，不阻塞主流程。

Redis key 命名（统一 `a2a:lg-checkpoint` 前缀）：

- ``a2a:lg-checkpoint:{thread_id}:{ns}:{checkpoint_id}``        → checkpoint blob（JsonPlusSerializer）
- ``a2a:lg-checkpoint-meta:{thread_id}:{ns}:{checkpoint_id}``   → metadata blob
- ``a2a:lg-checkpoint-idx:{thread_id}:{ns}``                    → ZSET（member=checkpoint_id, score=ts 字符串）
- ``a2a:lg-checkpoint-writes:{thread_id}:{ns}:{checkpoint_id}:{task_id}:{idx}``  → pending write blob
- ``a2a:lg-checkpoint-run:{run_id}:{checkpoint_id}``            → run_id ↔ checkpoint 索引（adelete_for_runs 用）

TTL：默认 3600s（1 小时）。
设计权衡：只对最新 checkpoint（ZSET 倒序第一个）+ ZSET 索引设 TTL；旧 checkpoint 不单独
SETEX（避免 parent chain 过期断裂，参见 plan 风险点 #3）。过期由 Redis 自动清理或
[delete_thread](app/orchestrator/redis_checkpoint_saver.py) 显式调用。

serde：复用 langgraph 内置 JsonPlusSerializer（与 InMemorySaver 同款），避免重写
datetime / Decimal / TypedDict 序列化逻辑。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    PendingWrite,
    RunnableConfig,
    get_checkpoint_id,
)
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

logger = logging.getLogger(__name__)


_KEY_PREFIX = "a2a:lg-checkpoint"
_DEFAULT_TTL = 3600  # 1 小时


def _encode_typed(typed: tuple[str, bytes]) -> bytes:
    """把 serde.dumps_typed 输出的 (type_tag, bytes) tuple 打包为单段 bytes。

    格式：4 字节大端长度 + utf-8 type_tag + 原 bytes。Redis SET 只接受 bytes/str/int/float，
    不能直接存 tuple；本封装保证反序列化后 type_tag 与 blob 完全一致。
    """
    tag, blob = typed
    tag_bytes = tag.encode("utf-8")
    return len(tag_bytes).to_bytes(4, "big") + tag_bytes + blob


def _decode_typed(raw: bytes) -> tuple[str, bytes]:
    """[_encode_typed](app/orchestrator/redis_checkpoint_saver.py) 的逆操作。"""
    tag_len = int.from_bytes(raw[:4], "big")
    tag = raw[4:4 + tag_len].decode("utf-8")
    blob = raw[4 + tag_len:]
    return tag, blob


def _ts_to_score(ts: str) -> float:
    """把 Checkpoint.ts（ISO8601）转成 Redis ZSET 用的 float score（unix 毫秒时间戳）。

    解析失败 → 当前时间毫秒（保证 score 单调递增；alist 倒序语义仍正确）。
    """
    from datetime import datetime, timezone
    try:
        # LangGraph 默认 ISO8601 形式：2026-09-01T00:00:00.000+00:00
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() * 1000.0
    except Exception:  # noqa: BLE001
        return _now_ms()


def _now_ms() -> float:
    """当前时间的 unix 毫秒时间戳（score 兜底用）。"""
    from time import time
    return time() * 1000.0


class RedisCheckpointSaver(BaseCheckpointSaver):
    """LangGraph checkpointer 的 Redis 实现。

    用法::

        from app.memory.session_memory import _get_redis
        from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver
        saver = RedisCheckpointSaver(_get_redis())

        graph = builder.compile(checkpointer=saver)

    Args:
        redis_client: 已初始化的 redis.asyncio.Redis 客户端
            （[app.memory.session_memory._get_redis](app/memory/session_memory.py) 单例）。
        ttl_seconds: checkpoint / metadata / writes key TTL（秒），默认 3600。
        key_prefix: Redis key 前缀，默认 `a2a:lg-checkpoint`，便于命名空间隔离。
    """

    def __init__(
        self,
        redis_client,
        *,
        ttl_seconds: int = _DEFAULT_TTL,
        key_prefix: str = _KEY_PREFIX,
    ) -> None:
        super().__init__(serde=JsonPlusSerializer())
        self._redis = redis_client
        self._ttl = ttl_seconds
        self._prefix = key_prefix

    # ────────────────────────── 核心 6 个抽象方法 ──────────────────────────

    async def aget(self, config: RunnableConfig) -> Checkpoint | None:
        """拉取最新 checkpoint（按 ZSET 倒序第一个）。"""
        thread_id, ns = self._extract_ns(config)
        latest = await self._latest_checkpoint_id(thread_id, ns)
        if latest is None:
            return None
        return await self._load_checkpoint(thread_id, ns, latest)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: dict,
    ) -> RunnableConfig:
        """持久化 checkpoint + metadata + ZSET 索引。"""
        thread_id, ns = self._extract_ns(config)
        checkpoint_id = checkpoint["id"]
        # dumps_typed 返回 (type_tag, bytes)，打包为单段 bytes 才能存 Redis
        ckpt_blob = _encode_typed(self.serde.dumps_typed(checkpoint))
        meta_blob = _encode_typed(self.serde.dumps_typed(metadata))
        ckpt_key = self._ckpt_key(thread_id, ns, checkpoint_id)
        meta_key = self._meta_key(thread_id, ns, checkpoint_id)
        idx_key = self._idx_key(thread_id, ns)
        # ZSET score 必须 float：用 unix 毫秒时间戳（保证按写时序倒序可还原）
        score = _ts_to_score(checkpoint.get("ts", ""))
        # 写最新数据 + ZSET 索引；TTL 仅作用于最新一对 key + ZSET
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(ckpt_key, ckpt_blob, ex=self._ttl)
            pipe.set(meta_key, meta_blob, ex=self._ttl)
            pipe.zadd(idx_key, {checkpoint_id: score})
            pipe.expire(idx_key, self._ttl)
            await pipe.execute()
        # 记录 run_id → checkpoint 反向索引（adelete_for_runs 用）
        run_id = metadata.get("run_id") if isinstance(metadata, dict) else None
        if run_id:
            try:
                await self._redis.set(
                    self._run_key(run_id, checkpoint_id), thread_id, ex=self._ttl,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("checkpoint run_id 索引失败 run_id=%s err=%s", run_id, exc)
        return config

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """返回 CheckpointTuple（含 checkpoint / metadata / pending_writes）。"""
        thread_id, ns = self._extract_ns(config)
        checkpoint_id = get_checkpoint_id(config)
        if checkpoint_id is None:
            latest = await self._latest_checkpoint_id(thread_id, ns)
            if latest is None:
                return None
            checkpoint_id = latest
        return await self._load_tuple(thread_id, ns, checkpoint_id)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """持久化 pending writes（interrupt 挂起时记录用户补参上下文）。"""
        thread_id, ns = self._extract_ns(config)
        checkpoint_id = get_checkpoint_id(config)
        if checkpoint_id is None:
            logger.warning("aput_writes 缺 checkpoint_id，跳过 task_id=%s", task_id)
            return
        for idx, write in enumerate(writes):
            key = self._write_key(thread_id, ns, checkpoint_id, task_id, idx)
            blob = _encode_typed(self.serde.dumps_typed(write))
            await self._redis.set(key, blob, ex=self._ttl)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        """列出某 thread 的 checkpoint（按 ts 倒序）。"""
        thread_id, ns = self._extract_ns(config or {"configurable": {}})
        end_index = (limit - 1) if limit else -1
        ids = await self._redis.zrevrange(self._idx_key(thread_id, ns), 0, end_index)
        for raw_cid in ids:
            # decode_responses=False 时 ZSET member 是 bytes；必须解码避免 f-string 拼 repr
            cid = raw_cid.decode("utf-8") if isinstance(raw_cid, bytes) else raw_cid
            tup = await self._load_tuple(thread_id, ns, cid)
            if tup is not None:
                yield tup

    async def adelete_thread(self, thread_id: str) -> None:
        """删除 thread 所有 checkpoint / writes（清理会话时用）。"""
        patterns = [
            f"{self._prefix}:{thread_id}:*",
            f"{self._prefix}-meta:{thread_id}:*",
            f"{self._prefix}-idx:{thread_id}:*",
            f"{self._prefix}-writes:{thread_id}:*",
        ]
        for pattern in patterns:
            async for key in self._redis.scan_iter(match=pattern):
                try:
                    await self._redis.delete(key)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("删除 checkpoint key 失败 key=%s err=%s", key, exc)

    # ────────────────────────── adelete_for_runs 最小实现 ──────────────────────────

    async def adelete_for_runs(self, run_ids: Sequence[str]) -> None:
        """按 run_id 删除 checkpoint（基类默认 NotImplementedError；提供基础实现）。"""
        for run_id in run_ids:
            async for key in self._redis.scan_iter(match=f"{self._prefix}-run:{run_id}:*"):
                try:
                    key_str = key.decode("utf-8") if isinstance(key, bytes) else key
                    checkpoint_id = key_str.rsplit(":", 1)[-1]
                    thread_id_bytes = await self._redis.get(key)
                    if thread_id_bytes:
                        thread_id = thread_id_bytes.decode("utf-8") if isinstance(thread_id_bytes, bytes) else thread_id_bytes
                        for ns in ("", "default"):
                            await self._redis.delete(self._ckpt_key(thread_id, ns, checkpoint_id))
                            await self._redis.delete(self._meta_key(thread_id, ns, checkpoint_id))
                            await self._redis.zrem(self._idx_key(thread_id, ns), checkpoint_id)
                    await self._redis.delete(key_str)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("adelete_for_runs 单 key 失败 run_id=%s err=%s", run_id, exc)

    # ────────────────────────── 辅助方法 ──────────────────────────

    def _extract_ns(self, config: RunnableConfig) -> tuple[str, str]:
        """从 RunnableConfig 抽 thread_id + checkpoint_ns。"""
        configurable = (config or {}).get("configurable", {}) or {}
        thread_id = configurable.get("thread_id") or ""
        ns = configurable.get("checkpoint_ns", "") or ""
        return thread_id, ns

    def _ckpt_key(self, thread_id: str, ns: str, checkpoint_id: str) -> str:
        return f"{self._prefix}:{thread_id}:{ns}:{checkpoint_id}"

    def _meta_key(self, thread_id: str, ns: str, checkpoint_id: str) -> str:
        return f"{self._prefix}-meta:{thread_id}:{ns}:{checkpoint_id}"

    def _idx_key(self, thread_id: str, ns: str) -> str:
        return f"{self._prefix}-idx:{thread_id}:{ns}"

    def _write_key(
        self, thread_id: str, ns: str, checkpoint_id: str, task_id: str, idx: int,
    ) -> str:
        return f"{self._prefix}-writes:{thread_id}:{ns}:{checkpoint_id}:{task_id}:{idx}"

    def _run_key(self, run_id: str, checkpoint_id: str) -> str:
        return f"{self._prefix}-run:{run_id}:{checkpoint_id}"

    async def _latest_checkpoint_id(self, thread_id: str, ns: str) -> str | None:
        ids = await self._redis.zrevrange(self._idx_key(thread_id, ns), 0, 0)
        if not ids:
            return None
        # decode_responses=False 时 ZSET member 是 bytes；必须解码避免后续 f-string 拼 repr
        cid = ids[0]
        return cid.decode("utf-8") if isinstance(cid, bytes) else cid

    async def _load_checkpoint(
        self, thread_id: str, ns: str, checkpoint_id: str,
    ) -> Checkpoint | None:
        raw = await self._redis.get(self._ckpt_key(thread_id, ns, checkpoint_id))
        if not raw:
            return None
        try:
            typed = _decode_typed(raw)
            return self.serde.loads_typed(typed)
        except Exception as exc:  # noqa: BLE001
            logger.warning("checkpoint 反序列化失败 thread=%s checkpoint=%s err=%s",
                           thread_id, checkpoint_id, exc)
            return None

    async def _load_tuple(
        self, thread_id: str, ns: str, checkpoint_id: str,
    ) -> CheckpointTuple | None:
        ckpt = await self._load_checkpoint(thread_id, ns, checkpoint_id)
        if ckpt is None:
            return None
        meta_raw = await self._redis.get(self._meta_key(thread_id, ns, checkpoint_id))
        metadata: CheckpointMetadata = {}
        if meta_raw:
            try:
                metadata = self.serde.loads_typed(_decode_typed(meta_raw))
            except Exception as exc:  # noqa: BLE001
                logger.warning("metadata 反序列化失败 thread=%s checkpoint=%s err=%s",
                               thread_id, checkpoint_id, exc)
        pending_writes = await self._load_pending_writes(thread_id, ns, checkpoint_id)
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": ns,
                    "checkpoint_id": checkpoint_id,
                },
            },
            checkpoint=ckpt,
            metadata=metadata,
            parent_config=None,
            pending_writes=pending_writes,
        )

    async def _load_pending_writes(
        self, thread_id: str, ns: str, checkpoint_id: str,
    ) -> list[PendingWrite]:
        """加载 checkpoint 下所有 pending writes；返回 List[(task_id, idx, (channel, value))]。

        注：LangGraph PendingWrite 形式为 ``(task_id, channel, value)``；idx 是写入序号，
        用于同 task 多次写入时排序。本实现把 idx 放在第二位（channel 之前），仅供内部排序用。
        """
        pattern = (
            f"{self._prefix}-writes:{thread_id}:{ns}:{checkpoint_id}:*"
        )
        results: list[tuple[str, int, tuple[str, Any]]] = []
        async for key in self._redis.scan_iter(match=pattern):
            raw = await self._redis.get(key)
            if not raw:
                continue
            try:
                write = self.serde.loads_typed(_decode_typed(raw))
            except Exception as exc:  # noqa: BLE001
                logger.warning("pending write 反序列化失败 key=%s err=%s", key, exc)
                continue
            # key 末段格式：{task_id}:{idx}
            tail = key.decode() if isinstance(key, bytes) else key
            parts = tail.rsplit(":", 2)
            # rsplit(2) 保留最后 3 段：[..., task_id, idx]；倒着取
            task_id = parts[-2] if len(parts) >= 2 else ""
            idx = int(parts[-1]) if len(parts) >= 2 and parts[-1].isdigit() else 0
            results.append((task_id, idx, write))
        # 按 (task_id, idx) 排序，保持 LangGraph 期望顺序
        results.sort(key=lambda x: (x[0], x[1]))
        # 转 LangGraph 期望的 PendingWrite 形态：(task_id, channel, value)
        return [
            (task_id, write[0], write[1])
            for task_id, _, write in results
        ]


__all__ = ["RedisCheckpointSaver", "_KEY_PREFIX", "_DEFAULT_TTL"]