"""阶段 6：跨 saver 实例持久化 + interrupt/resume 端到端测试。

模拟场景：
1. 进程 A 创建 saver，写入 checkpoint + pending writes（中断态）
2. 进程 A 销毁（模拟重启）→ 销毁 saver 引用
4. 进程 B 创建全新 saver（同 redis client / 同 key 前缀）→ 读出 checkpoint + 校验元数据
5. 验证：进程 B 能正确读到进程 A 的所有状态（thread_id 维度隔离）

跳过真实图执行（避免 LLM 节点依赖）；直接验证 saver 层持久化语义。
"""

from __future__ import annotations

import uuid
from typing import AsyncIterator

import pytest
import pytest_asyncio
import redis.asyncio as aioredis

from app.config import settings
from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver


@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    client = aioredis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password,
        decode_responses=False,
    )
    await client.ping()
    yield client
    try:
        async for key in client.scan_iter(match="test:e2e:lg-checkpoint*"):
            await client.delete(key)
    finally:
        await client.close()


def _make_checkpoint(checkpoint_id: str) -> dict:
    return {
        "v": 1,
        "id": checkpoint_id,
        "ts": "2026-09-01T00:00:00.000+00:00",
        "channel_values": {
            "messages": ["用户消息", "助手回复"],
            "interrupt_payload": {"field": "destination", "missing": ["return_date"]},
        },
        "channel_versions": {"messages": 2, "interrupt_payload": 1},
        "versions_seen": {},
        "updated_channels": ["messages", "interrupt_payload"],
    }


def _make_config(thread_id: str, checkpoint_id: str | None = None) -> dict:
    cfg: dict = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    if checkpoint_id:
        cfg["configurable"]["checkpoint_id"] = checkpoint_id
    return cfg


class TestCheckpointPersistenceE2E:
    """跨 saver 实例恢复端到端测试。"""

    @pytest.mark.asyncio
    async def test_simulate_process_restart_preserves_interrupt_state(self, redis_client):
        """模拟进程重启：进程 A 写 interrupt 状态 → 销毁 saver → 进程 B 重建 saver → 读回。

        验证：Redis 持久化让 interrupt/resume 跨进程可恢复。
        """
        thread_id = "e2e-thread-restart-" + uuid.uuid4().hex[:8]
        checkpoint_id = str(uuid.uuid4())

        # ───── 进程 A：创建 saver 并写入 checkpoint + pending writes（interrupt 挂起态）─────
        saver_a = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        ckpt = _make_checkpoint(checkpoint_id)
        await saver_a.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={
                "source": "interrupt",
                "step": 1,
                "run_id": "run-restart",
            },
            new_versions={},
        )
        await saver_a.aput_writes(
            config=_make_config(thread_id, checkpoint_id),
            writes=[("interrupt_payload", {"return_date": "2026-09-05"})],
            task_id="need_input_task",
        )
        # 模拟进程 A 销毁（释放 saver 引用 + 关闭连接不重要，重建就好）
        del saver_a

        # ───── 进程 B：新建 saver 实例，模拟重启后的进程 ─────
        saver_b = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        # 1. aget_tuple 拉最新 checkpoint + pending_writes
        tup = await saver_b.aget_tuple(_make_config(thread_id))
        assert tup is not None
        assert tup.checkpoint["id"] == checkpoint_id
        # 2. channel_values 完全一致
        assert tup.checkpoint["channel_values"] == ckpt["channel_values"]
        # 3. metadata.run_id 一致
        assert tup.metadata.get("run_id") == "run-restart"
        # 4. pending_writes 保留（用户补参上下文）
        assert len(tup.pending_writes) == 1
        task_id, channel, value = tup.pending_writes[0]
        assert task_id == "need_input_task"
        assert channel == "interrupt_payload"
        assert value == {"return_date": "2026-09-05"}

    @pytest.mark.asyncio
    async def test_thread_isolation_across_saver_instances(self, redis_client):
        """多 thread 各自持久化独立，互不干扰。"""
        saver = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        # 3 个 thread 各写 1 个 checkpoint
        thread_ids = [f"e2e-thread-{i}-{uuid.uuid4().hex[:6]}" for i in range(3)]
        for tid in thread_ids:
            cid = str(uuid.uuid4())
            await saver.aput(
                config=_make_config(tid),
                checkpoint=_make_checkpoint(cid),
                metadata={"thread_short": tid.split("-")[2]},
                new_versions={},
            )
        # 重建 saver（模拟重启）
        del saver
        saver2 = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        # 每个 thread 独立可读，且元数据 thread_short 对得上
        for tid in thread_ids:
            tup = await saver2.aget_tuple(_make_config(tid))
            assert tup is not None
            assert tup.metadata.get("thread_short") == tid.split("-")[2]

    @pytest.mark.asyncio
    async def test_alist_after_restart_returns_in_order(self, redis_client):
        """重建 saver 后 alist 仍按 ts 倒序返回历史 checkpoint。"""
        thread_id = "e2e-thread-alist-" + uuid.uuid4().hex[:8]
        saver_a = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        # 写 3 个不同 ts 的 checkpoint
        for i in range(3):
            ckpt = _make_checkpoint(str(uuid.uuid4()))
            ckpt["ts"] = f"2026-09-01T00:00:0{i}.000+00:00"
            await saver_a.aput(
                config=_make_config(thread_id),
                checkpoint=ckpt,
                metadata={"step": i},
                new_versions={},
            )
        del saver_a
        # 重建
        saver_b = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        tuples = []
        async for tup in saver_b.alist(_make_config(thread_id), limit=3):
            tuples.append(tup)
        assert len(tuples) == 3
        # 按 ts 倒序：i=2 在前
        assert tuples[0].checkpoint["ts"] == "2026-09-01T00:00:02.000+00:00"
        assert tuples[1].checkpoint["ts"] == "2026-09-01T00:00:01.000+00:00"
        assert tuples[2].checkpoint["ts"] == "2026-09-01T00:00:00.000+00:00"

    @pytest.mark.asyncio
    async def test_adelete_thread_after_restart_cleans_everything(self, redis_client):
        """重建 saver 后 adelete_thread 仍清干净（多进程统一清理）。"""
        thread_id = "e2e-thread-clean-" + uuid.uuid4().hex[:8]
        saver = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        ckpt = _make_checkpoint(str(uuid.uuid4()))
        await saver.aput(
            config=_make_config(thread_id),
            checkpoint=ckpt,
            metadata={"step": 0},
            new_versions={},
        )
        await saver.aput_writes(
            config=_make_config(thread_id, ckpt["id"]),
            writes=[("c", "v")],
            task_id="t",
        )
        # 确认有 key
        keys_before = []
        async for k in redis_client.scan_iter(
            match=f"test:e2e:lg-checkpoint*{thread_id}*"
        ):
            keys_before.append(k)
        assert len(keys_before) > 0
        # 重建 saver 再清理
        del saver
        saver2 = RedisCheckpointSaver(
            redis_client, ttl_seconds=60, key_prefix="test:e2e:lg-checkpoint",
        )
        await saver2.adelete_thread(thread_id)
        keys_after = []
        async for k in redis_client.scan_iter(
            match=f"test:e2e:lg-checkpoint*{thread_id}*"
        ):
            keys_after.append(k)
        assert keys_after == []