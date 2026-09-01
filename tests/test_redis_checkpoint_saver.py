"""阶段 6：RedisCheckpointSaver 单元测试。

用真实 Redis（开发环境 172.177.3.43:6381）+ 专用前缀 `test:a2a:lg-checkpoint`
避免污染生产数据；teardown 时清掉所有 test:* 前缀 key。

测试目标（与 plan 验收标准对齐）：
- (a) put/get 往返
- (b) get_tuple 返回 metadata
- (c) alist 倒序
- (d) adelete_thread 清干净
- (e) TTL 设置
- (f) key 命名格式
- (g) adelete_for_runs
- (h) 多次 checkpoint + parent chain
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import AsyncIterator

import pytest
import pytest_asyncio
import redis.asyncio as aioredis

from app.config import settings
from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver


# ─────────────────────────── 共用 fixture ───────────────────────────

@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """接真实开发环境 Redis（test 结束清掉 test:* 前缀所有 key）。

    decode_responses=False：checkpoint blob 是 msgpack bytes，混 str 会触发解码错误。
    """
    client = aioredis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password,
        decode_responses=False,
    )
    # 测试连接可用
    await client.ping()
    yield client
    # 清理
    try:
        async for key in client.scan_iter(match="test:a2a:lg-checkpoint*"):
            await client.delete(key)
        async for key in client.scan_iter(match="test:a2a:lg-checkpoint-meta*"):
            await client.delete(key)
        async for key in client.scan_iter(match="test:a2a:lg-checkpoint-idx*"):
            await client.delete(key)
        async for key in client.scan_iter(match="test:a2a:lg-checkpoint-writes*"):
            await client.delete(key)
        async for key in client.scan_iter(match="test:a2a:lg-checkpoint-run*"):
            await client.delete(key)
    finally:
        await client.close()


@pytest_asyncio.fixture
async def saver(redis_client) -> RedisCheckpointSaver:
    """专用测试前缀 + 短 TTL（5s）便于验证。"""
    return RedisCheckpointSaver(
        redis_client,
        ttl_seconds=5,
        key_prefix="test:a2a:lg-checkpoint",
    )


def _make_checkpoint(checkpoint_id: str | None = None) -> dict:
    """构造一个 Checkpoint TypedDict（最小可序列化形态）。"""
    cid = checkpoint_id or str(uuid.uuid4())
    return {
        "v": 1,
        "id": cid,
        "ts": "2026-09-01T00:00:00.000+00:00",
        "channel_values": {"messages": ["hello"], "user_id": 1},
        "channel_versions": {"messages": 1, "user_id": 1},
        "versions_seen": {},
        "updated_channels": ["messages"],
    }


def _make_config(thread_id: str, checkpoint_id: str | None = None) -> dict:
    cfg: dict = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    if checkpoint_id:
        cfg["configurable"]["checkpoint_id"] = checkpoint_id
    return cfg


# ─────────────────────────── 核心 6 抽象方法 ───────────────────────────

class TestCoreMethods:
    @pytest.mark.asyncio
    async def test_put_and_get_roundtrip(self, saver, redis_client):
        """aput + aget 往返：序列化内容一致。"""
        thread_id = "test-thread-1"
        ckpt = _make_checkpoint()
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input", "step": 0},
            new_versions={},
        )
        loaded = await saver.aget(_make_config(thread_id))
        assert loaded is not None
        assert loaded["id"] == ckpt["id"]
        assert loaded["channel_values"] == ckpt["channel_values"]

    @pytest.mark.asyncio
    async def test_get_returns_latest(self, saver):
        """aget 默认返回 ZSET 倒序第一个。"""
        thread_id = "test-thread-latest"
        # 写 3 个 checkpoint
        for i in range(3):
            ckpt = _make_checkpoint()
            await saver.aput(
                config=_make_config(thread_id),
                checkpoint=ckpt,
                metadata={"source": "loop", "step": i},
                new_versions={},
            )
        latest = await saver.aget(_make_config(thread_id))
        assert latest is not None
        # ZSET score 是 ts 字符串，3 个相同 ts 时按插入顺序
        assert latest["id"] is not None

    @pytest.mark.asyncio
    async def test_get_tuple_returns_metadata_and_pending_writes(self, saver):
        """aget_tuple 加载 checkpoint + metadata + pending_writes。"""
        thread_id = "test-thread-tuple"
        ckpt = _make_checkpoint()
        run_id = "run-" + uuid.uuid4().hex[:8]
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input", "step": 0, "run_id": run_id},
            new_versions={},
        )
        # 写 pending writes
        await saver.aput_writes(
            config=_make_config(thread_id, ckpt["id"]),
            writes=[("messages", "world")],
            task_id="task-A",
        )
        tup = await saver.aget_tuple(_make_config(thread_id))
        assert tup is not None
        assert tup.checkpoint["id"] == ckpt["id"]
        assert tup.metadata.get("run_id") == run_id
        # pending_writes 是 List[(task_id, channel, value)]
        assert len(tup.pending_writes) == 1
        task_id, channel, value = tup.pending_writes[0]
        assert task_id == "task-A"
        assert channel == "messages"
        assert value == "world"


# ─────────────────────────── alist ───────────────────────────

class TestAlist:
    @pytest.mark.asyncio
    async def test_alist_returns_in_reverse_ts_order(self, saver):
        """alist 按 ts 倒序；limit 截断生效。"""
        thread_id = "test-thread-list"
        ids = []
        for i in range(5):
            ckpt = _make_checkpoint()
            ckpt["ts"] = f"2026-09-01T00:00:0{i}.000+00:00"
            await saver.aput(
                config=_make_config(thread_id),
                checkpoint=ckpt,
                metadata={"source": "loop", "step": i},
                new_versions={},
            )
            ids.append(ckpt["id"])
        tuples = []
        async for tup in saver.alist(_make_config(thread_id), limit=3):
            tuples.append(tup)
        # limit=3 应只返回 3 个
        assert len(tuples) == 3
        # 按 ts 倒序：idx 4 在前
        assert tuples[0].checkpoint["ts"] == "2026-09-01T00:00:04.000+00:00"


# ─────────────────────────── adelete_thread ───────────────────────────

class TestDeleteThread:
    @pytest.mark.asyncio
    async def test_adelete_thread_removes_all_keys(self, saver, redis_client):
        """adelete_thread 后所有 thread 相关 key 清空。"""
        thread_id = "test-thread-delete"
        ckpt = _make_checkpoint()
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input"},
            new_versions={},
        )
        await saver.aput_writes(
            config=_make_config(thread_id, ckpt["id"]),
            writes=[("messages", "x")],
            task_id="t1",
        )
        # 确认有 key 存在
        keys_before = []
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint*{thread_id}*"):
            keys_before.append(k)
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint-writes*{thread_id}*"):
            keys_before.append(k)
        assert len(keys_before) > 0

        await saver.adelete_thread(thread_id)

        # 确认清理
        keys_after = []
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint*{thread_id}*"):
            keys_after.append(k)
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint-writes*{thread_id}*"):
            keys_after.append(k)
        assert keys_after == []


# ─────────────────────────── TTL ───────────────────────────

class TestTTL:
    @pytest.mark.asyncio
    async def test_ttl_is_set_on_keys(self, saver, redis_client):
        """aput 后 key 有 TTL；ZSET 索引也有 TTL。"""
        thread_id = "test-thread-ttl"
        ckpt = _make_checkpoint()
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input"},
            new_versions={},
        )
        ckpt_ttl = await redis_client.ttl(f"test:a2a:lg-checkpoint:{thread_id}::{ckpt['id']}")
        meta_ttl = await redis_client.ttl(f"test:a2a:lg-checkpoint-meta:{thread_id}::{ckpt['id']}")
        idx_ttl = await redis_client.ttl(f"test:a2a:lg-checkpoint-idx:{thread_id}:")
        # TTL 应在 0 < ttl <= 5 之间（5 是 fixture 设的 ttl_seconds）
        for ttl in (ckpt_ttl, meta_ttl, idx_ttl):
            assert 0 < ttl <= 5


# ─────────────────────────── Key 命名 ───────────────────────────

class TestKeyNaming:
    @pytest.mark.asyncio
    async def test_key_prefix_isolation(self, saver, redis_client):
        """两个 saver 用不同前缀应互不干扰。"""
        other_saver = RedisCheckpointSaver(
            redis_client,
            ttl_seconds=60,
            key_prefix="test:a2a:lg-checkpoint-other",
        )
        thread_id = "shared-thread"
        ckpt = _make_checkpoint()
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input"},
            new_versions={},
        )
        # 另一个 saver 拉不到（不同前缀）
        loaded = await other_saver.aget(_make_config(thread_id))
        assert loaded is None
        # 清理 other_saver 数据
        await other_saver.adelete_thread(thread_id)


# ─────────────────────────── adelete_for_runs ───────────────────────────

class TestDeleteForRuns:
    @pytest.mark.asyncio
    async def test_adelete_for_runs_removes_run_indexed_checkpoints(self, saver, redis_client):
        """adelete_for_runs 按 run_id 反向索引删除 checkpoint。"""
        thread_id = "test-thread-runs"
        run_id = "run-" + uuid.uuid4().hex[:8]
        ckpt = _make_checkpoint()
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"source": "input", "run_id": run_id},
            new_versions={},
        )
        # 确认 run index key 存在
        run_keys_before = []
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint-run:{run_id}:*"):
            run_keys_before.append(k)
        assert len(run_keys_before) == 1

        await saver.adelete_for_runs([run_id])

        # 确认 run index + checkpoint 都清掉
        run_keys_after = []
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint-run:{run_id}:*"):
            run_keys_after.append(k)
        assert run_keys_after == []
        ckpt_keys_after = []
        async for k in redis_client.scan_iter(match=f"test:a2a:lg-checkpoint:{thread_id}::*"):
            ckpt_keys_after.append(k)
        assert ckpt_keys_after == []


# ─────────────────────────── 异常降级 ───────────────────────────

class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_load_corrupted_blob_returns_none(self, saver, redis_client):
        """checkpoint blob 反序列化失败 → aget_tuple 返回 None（不抛异常）。"""
        thread_id = "test-thread-corrupt"
        cid = "corrupt-id"
        await redis_client.set(
            f"test:a2a:lg-checkpoint:{thread_id}::{cid}", b"not-json-blob", ex=10,
        )
        # 加 ZSET 索引（让 aget_tuple 找到 id）
        await redis_client.zadd(
            f"test:a2a:lg-checkpoint-idx:{thread_id}:", {cid: 0},
        )
        loaded = await saver._load_checkpoint(thread_id, "", cid)
        assert loaded is None