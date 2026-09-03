"""部署后 smoke test：阶段 6 Redis checkpointer 全量上线验证。

执行：
    python scripts/post_deploy_smoke.py [--env production|--env staging] [--api-url URL]

验证项：
1. /health 返回 200 + checkpointer.mode == "redis" + redis.status == "ok"
2. Redis 可达 + a2a:lg-checkpoint:* 命名空间可写
3. RedisCheckpointSaver 写入 + 重建 saver 读取（模拟进程重启）
4. 清理测试数据（teardown）

退出码：0 全部通过；非 0 有失败项。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from typing import Any

import redis.asyncio as aioredis

from app.config import settings
from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver

# httpx 仅在 --health 检查时需要（lazy import，--skip-health 不强制依赖）
_httpx = None


def _get_httpx():
    global _httpx
    if _httpx is None:
        import httpx as _mod
        _httpx = _mod
    return _httpx


# ─────────────────────────── 测试配置 ───────────────────────────

DEFAULT_API_URLS = {
    "production": "https://api.example.com",
    "staging": "https://staging-api.example.com",
    "local": "http://localhost:8001",
}


def _result(name: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail}


async def check_health(api_url: str) -> dict[str, Any]:
    """1. /health 端点验证。"""
    try:
        httpx = _get_httpx()
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{api_url}/health")
        if r.status_code != 200:
            return _result("health_endpoint", False, f"status={r.status_code}")
        body = r.json()
        # DB
        if body.get("database", {}).get("status") != "ok":
            return _result(
                "health_endpoint", False,
                f"database.status={body.get('database', {}).get('status')}",
            )
        # Redis
        if body.get("redis", {}).get("status") != "ok":
            return _result(
                "health_endpoint", False,
                f"redis.status={body.get('redis', {}).get('status')}",
            )
        # Checkpointer mode
        mode = body.get("checkpointer", {}).get("mode")
        if mode != "redis":
            return _result(
                "health_endpoint", False,
                f"checkpointer.mode={mode}（期望 'redis'，降级 → memory_fallback）",
            )
        return _result(
            "health_endpoint", True,
            f"db={body['database']['latency_ms']}ms "
            f"redis={body['redis']['latency_ms']}ms mode={mode}",
        )
    except Exception as exc:  # noqa: BLE001
        return _result("health_endpoint", False, f"异常: {exc}")


async def check_redis_writable() -> dict[str, Any]:
    """2. Redis 可达 + 命名空间可写。"""
    client = aioredis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password,
        decode_responses=False,
    )
    try:
        await client.ping()
        # 写一个测试 key
        test_key = f"a2a:lg-checkpoint-smoke:{uuid.uuid4().hex[:8]}"
        await client.set(test_key, b"smoke-test", ex=60)
        v = await client.get(test_key)
        if v != b"smoke-test":
            return _result("redis_writable", False, "写入值不匹配")
        await client.delete(test_key)
        return _result("redis_writable", True, f"host={settings.redis_host}:{settings.redis_port}")
    except Exception as exc:  # noqa: BLE001
        return _result("redis_writable", False, f"异常: {exc}")
    finally:
        await client.close()


async def check_saver_persistence() -> dict[str, Any]:
    """3. RedisCheckpointSaver 跨实例持久化（模拟进程重启）。"""
    client = aioredis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password,
        decode_responses=False,
    )
    saver_a = RedisCheckpointSaver(
        client, ttl_seconds=60, key_prefix="a2a:lg-checkpoint-smoke",
    )
    thread_id = f"smoke-{uuid.uuid4().hex[:8]}"
    checkpoint_id = str(uuid.uuid4())
    try:
        ckpt = {
            "v": 1,
            "id": checkpoint_id,
            "ts": "2026-09-01T00:00:00.000+00:00",
            "channel_values": {"messages": ["smoke"], "interrupt": None},
            "channel_versions": {"messages": 1, "interrupt": 1},
            "versions_seen": {},
            "updated_channels": ["messages"],
        }
        await saver_a.aput(
            config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            checkpoint=ckpt,
            metadata={"source": "smoke"},
            new_versions={},
        )
        # 模拟重启：重建 saver
        del saver_a
        saver_b = RedisCheckpointSaver(
            client, ttl_seconds=60, key_prefix="a2a:lg-checkpoint-smoke",
        )
        tup = await saver_b.aget_tuple(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        )
        if tup is None:
            return _result("saver_persistence", False, "aget_tuple 返回 None")
        if tup.checkpoint["id"] != checkpoint_id:
            return _result(
                "saver_persistence", False,
                f"id mismatch: {tup.checkpoint['id']} != {checkpoint_id}",
            )
        return _result(
            "saver_persistence", True,
            f"thread={thread_id} 写入→重建→读取一致",
        )
    except Exception as exc:  # noqa: BLE001
        return _result("saver_persistence", False, f"异常: {exc}")
    finally:
        # 清理测试数据
        try:
            async for key in client.scan_iter(match=f"a2a:lg-checkpoint-smoke*{thread_id}*"):
                await client.delete(key)
        finally:
            await client.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description="阶段 6 部署后 smoke test")
    parser.add_argument("--env", choices=list(DEFAULT_API_URLS.keys()), default="local")
    parser.add_argument("--api-url", help="覆盖默认 API URL")
    parser.add_argument("--skip-health", action="store_true", help="跳过 /health 检查（仅 Redis 验证）")
    args = parser.parse_args()

    api_url = args.api_url or DEFAULT_API_URLS[args.env]
    print(f"[smoke] env={args.env} api_url={api_url}")
    print(f"[smoke] redis={settings.redis_host}:{settings.redis_port} db={settings.redis_db}")
    print("─" * 60)

    results: list[dict[str, Any]] = []
    if not args.skip_health:
        results.append(await check_health(api_url))
    results.append(await check_redis_writable())
    results.append(await check_saver_persistence())

    print()
    for r in results:
        status = "✅" if r["ok"] else "❌"
        print(f"  {status} {r['name']}: {r['detail']}")

    print("─" * 60)
    failed = [r for r in results if not r["ok"]]
    if failed:
        print(f"[smoke] 失败 {len(failed)}/{len(results)}")
        return 1
    print(f"[smoke] 全部通过 {len(results)}/{len(results)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))