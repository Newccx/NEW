# Phase 6：LangGraph checkpointer 持久化

> 阶段 6 文档：把 LangGraph 图的 checkpoint / metadata / pending_writes 从进程内
> MemorySaver 迁到 Redis，让 interrupt/resume **跨进程可恢复**，Redis 不可用时
> 静默降级为 MemorySaver。

---

## 1. 背景与目标

阶段 1（commit cdaf38b）已实现 interrupt/resume + MemorySaver，但 **checkpoint 存
进程内存**：

- 进程重启即丢 → 用户在补参阶段（OTA 行程 / 通用 Slot Filling / Approval）的
  interrupt 跨进程不可恢复
- 多实例部署 / k8s 滚动时中断态丢失
- 单点故障无降级路径

阶段 5 已把订单 capability 通用化（OrderTableRegistry + DocTypeRegistry），
interrupted 链路在 need_input_node / OTA / Approval 都会触发 —— 中断态依赖进程
内存是 P2 关键风险。

**目标**：自实现 LangGraph `BaseCheckpointSaver` 协议，把 checkpoint 存到现有
Redis（[app/memory/session_memory.py](../app/memory/session_memory.py) 已在用），
让 interrupt/resume 跨进程可恢复、Redis 不可用时降级到 MemorySaver。

---

## 2. 关键设计决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 存储后端 | Redis（复用现有连接） | 与 ota_pending_store / session_memory 同款基础设施，运维一致 |
| serde | 复用 LangGraph 内置 `JsonPlusSerializer` | 已处理 TypedDict / datetime / Decimal，避免重写 |
| 降级策略 | Redis 不可用 → 静默降级 MemorySaver | 不阻塞主流程；logger.warning 留痕，对接告警 |
| TTL | 默认 3600s（1 小时） | interrupt/resume 用户补参典型 < 30 分钟 |
| 客户端 | 独立 `decode_responses=False` 客户端 | msgpack 含非 UTF-8 字节，与 session_memory 的 str 客户端不兼容 |

---

## 3. Redis schema

### 3.1 Key 命名（统一 `a2a:lg-checkpoint` 前缀）

| Key | 类型 | 内容 | TTL |
|---|---|---|---|
| `a2a:lg-checkpoint:{thread_id}:{ns}:{checkpoint_id}` | STRING | Checkpoint blob（msgpack） | 3600s |
| `a2a:lg-checkpoint-meta:{thread_id}:{ns}:{checkpoint_id}` | STRING | metadata blob（msgpack） | 3600s |
| `a2a:lg-checkpoint-idx:{thread_id}:{ns}` | ZSET | member=checkpoint_id, score=unix ms | 3600s |
| `a2a:lg-checkpoint-writes:{thread_id}:{ns}:{checkpoint_id}:{task_id}:{idx}` | STRING | pending write blob | 3600s |
| `a2a:lg-checkpoint-run:{run_id}:{checkpoint_id}` | STRING | thread_id（adelete_for_runs 反向索引用） | 3600s |

> **ns**：LangGraph 的 `checkpoint_ns`，默认空串；用于 sub-graph 隔离。本项目
> 图结构无 sub-graph，全部用空串。

### 3.2 serde 打包格式

JsonPlusSerializer 的 `dumps_typed(obj) -> (type_tag: str, bytes: bytes)` 返回
tuple，但 Redis SET 只接受 bytes/str/int/float。saver 用 `_encode_typed` 把
tuple 打包为单段 bytes：

```
[ 4 bytes big-endian: tag_len ][ tag_len bytes utf-8 type_tag ][ blob bytes ]
```

解码时反向 `_decode_typed` 还原 tuple 给 `loads_typed`。

### 3.3 ZSET score 用 unix 毫秒时间戳

LangGraph `Checkpoint.ts` 是 ISO8601 字符串，Redis ZSET 要求 float。saver 用
`_ts_to_score(ts)` 转 unix 毫秒（保证按写时序倒序可还原）。解析失败时 fallback
到 `_now_ms()`（保证 score 单调递增）。

---

## 4. 集成方式

### 4.1 `get_graph()` 工厂优先级

[app/orchestrator/langgraph_flow.py:2211](../app/orchestrator/langgraph_flow.py#L2211)：

```
1. 调用方显式传入 checkpointer → 强制重建（测试 / 多实例共享）
2. 已编译过的单例 → 直接返回（避免重复 build_graph）
3. Redis 可用 → RedisCheckpointSaver（持久化跨进程）
5. 异常 → 降级 MemorySaver（保留旧行为）
```

### 4.2 与 orchestrator 集成

[app/orchestrator/orchestrator.py:66](../app/orchestrator/orchestrator.py#L66)
保持原状：`self.graph = get_graph()`。**无需改动调用方**——`get_graph()` 内
部已自动选 Redis / MemorySaver。

### 4.3 为什么 saver 必须用独立 redis client

[app/memory/session_memory.py:31](../app/memory/session_memory.py#L31) 的连接池是
`decode_responses=True`（给 session / ota_pending 用）。saver 内部序列化输出是
msgpack bytes（含非 UTF-8 字节），str-mode client 会触发 UnicodeDecodeError。

故 `get_graph()` 独立创建 `decode_responses=False` 的 client，复用同一 host /
port / db / password，不共享连接池（decode_responses 不同不能共用）。

---

## 5. 接口实现

### 5.1 核心 6 个抽象方法

| 方法 | 行为 |
|---|---|
| `aget(config)` | 拉最新 checkpoint（ZSET 倒序第一个） |
| `aput(config, ckpt, meta, new_versions)` | 持久化 checkpoint + metadata + ZSET 索引（pipeline 原子写） |
| `aget_tuple(config)` | 加载 checkpoint + metadata + pending_writes 完整元组 |
| `aput_writes(config, writes, task_id, task_path='')` | 持久化 pending writes（interrupt 挂起时记录用户补参上下文） |
| `alist(config, *, filter, before, limit)` | 按 ts 倒序列出某 thread 的 checkpoint |
| `adelete_thread(thread_id)` | 删除 thread 所有 checkpoint / writes（清理会话时用） |

### 5.2 adelete_for_runs 最小实现

基类默认 NotImplementedError；saver 提供按 `run_id` 反向索引的删除实现：
1. scan `a2a:lg-checkpoint-run:{run_id}:*` 拿 checkpoint_id
2. 读 run_id key 拿 thread_id
3. 删除 ckpt + meta + ZSET 移除 member + 删除 run_id key

### 5.3 不实现的方法

| 方法 | 状态 |
|---|---|
| `acopy_thread` | 走基类默认（NotImplementedError）；阶段 6 不需要 |
| `aprune` | 走基类默认；旧 checkpoint 由 TTL + adelete_thread 清理 |
| `get_next_version` | 用父类默认 int 递增 |

---

## 6. 降级路径

### 6.1 启动期

`get_graph()` 检测到 saver 构造抛异常 → logger.warning → 降级 MemorySaver。
不阻塞主流程，告警由日志层兜底。

### 6.2 运行期

Redis 运行中宕机：saver 的 `aput` / `aget` 会抛 `redis.exceptions.ConnectionError`，
由 LangGraph 内部冒泡到调用方（orchestrator 异常路径）。建议：
- FastAPI 层捕获 → 标记会话失效 → 让用户重新发起会话
- 告警：redis 连接失败率 > 1% 触发 P3 工单

---

## 7. 运维手册

### 7.1 监控 key 命名空间

```bash
# 当前 checkpoint 总量
redis-cli --scan --pattern 'a2a:lg-checkpoint:*' | wc -l

# 当前 pending writes 总量
redis-cli --scan --pattern 'a2a:lg-checkpoint-writes:*' | wc -l

# 内存占用
redis-cli --memkeys --pattern 'a2a:lg-checkpoint*'
```

### 7.2 手动清理（紧急）

```bash
# 清空所有 checkpoint（保留 run_id 索引，便于回溯）
redis-cli --scan --pattern 'a2a:lg-checkpoint:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-meta:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-idx:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-writes:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-run:*' | xargs redis-cli del
```

### 7.3 按 thread 清理（用户主动结束会话）

```python
from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver
from app.memory.session_memory import _get_redis

saver = RedisCheckpointSaver(_get_redis())
await saver.adelete_thread(thread_id)  # 清该 thread 全部 checkpoint + writes
```

### 7.4 TTL 监控

```bash
# 即将过期的 checkpoint（< 60s）
for k in $(redis-cli --scan --pattern 'a2a:lg-checkpoint:*'); do
  ttl=$(redis-cli ttl "$k")
  if [ "$ttl" -lt 60 ] && [ "$ttl" -gt -1 ]; then echo "$k: ${ttl}s"; fi
done
```

---

## 8. 风险点

| 风险 | 缓解 |
|---|---|
| JsonPlusSerializer 兼容性 | AgentState 字段已在 _snapshot_to_dict 统一转 dict，无需额外处理 |
| 启动期 Redis 不可用 | 静默降级 MemorySaver + logger.warning |
| TTL 与 parent chain 冲突 | 只对 latest + ZSET 设 TTL；旧 checkpoint 由 Redis 自动过期或 adelete_thread 清理 |
| checkpoint 体积 | AgentState.messages 10 条内 ≈ 2KB；Redis 单 key 上限 512MB |
| scan_iter 性能 | thread 数 = session 数（用户级），规模可控；规模爆炸时切 Redis Cluster |
| 多进程同 thread_id 竞态 | 阶段 6 不处理（业务罕见）；阶段 7+ 引入 SETNX 锁或 Redis Lua |
| msgpack bytes 编码 | 独立 decode_responses=False 客户端（与 session_memory 隔离） |

---

## 9. 验收标准

| # | 场景 | 验证测试 |
|---|---|---|
| 1 | interrupt 状态 → 模拟进程重启 → resume 成功 | `test_checkpoint_persistence_e2e.py::test_simulate_process_restart_preserves_interrupt_state` |
| 2 | 多 thread 各自持久化独立 | `test_checkpoint_persistence_e2e.py::test_thread_isolation_across_saver_instances` |
| 3 | 重建 saver 后 alist 仍按 ts 倒序 | `test_checkpoint_persistence_e2e.py::test_alist_after_restart_returns_in_order` |
| 4 | 重建 saver 后 adelete_thread 清干净 | `test_checkpoint_persistence_e2e.py::test_adelete_thread_after_restart_cleans_everything` |
| 5 | Redis 可用 → get_graph() 用 RedisCheckpointSaver | `test_get_graph_fallback.py::test_redis_available_uses_redis_saver` |
| 6 | Redis 不可用 → 降级 MemorySaver | `test_get_graph_fallback.py::test_redis_unavailable_*` |
| 7 | 显式传入 checkpointer → 跳过工厂 | `test_get_graph_fallback.py::test_explicit_checkpointer_wins` |
| 8 | 单例复用（多次 get_graph 返回同一对象） | `test_get_graph_fallback.py::test_singleton_reuse` |
| 9 | put/get 往返 + metadata + pending_writes | `test_redis_checkpoint_saver.py::TestCoreMethods` |
| 10 | alist 倒序 + limit 截断 | `test_redis_checkpoint_saver.py::TestAlist` |
| 11 | adelete_thread 清干净 | `test_redis_checkpoint_saver.py::TestDeleteThread` |
| 12 | TTL 设置 | `test_redis_checkpoint_saver.py::TestTTL` |
| 13 | key 前缀隔离 | `test_redis_checkpoint_saver.py::TestKeyNaming` |
| 14 | adelete_for_runs 反向索引 | `test_redis_checkpoint_saver.py::TestDeleteForRuns` |
| 15 | 损坏 blob 容忍（反序列化失败返回 None） | `test_redis_checkpoint_saver.py::TestErrorHandling` |

---

## 10. 不做的事（明确边界）

- ❌ 替换 LangGraph checkpointer 内置实现（自实现而非 fork）
- ❌ 改 AgentState 字段（已可序列化）
- ❌ 改 interrupt/resume 业务协议
- ❌ Redis Cluster / 多 Redis 实例（单 Redis 已够）
- ❌ checkpoint 加密（Redis 自身 TLS 已够）
- ❌ 集成 Celery / 后台任务（阶段 7+）
- ❌ approval_tool.py 整文件退役（阶段 7+ 单独评估）
- ❌ 多进程并发同 thread_id 锁（阶段 7+ 引入 SETNX / Lua）

---

## 11. 参考

- 阶段 1：interrupt/resume + MemorySaver（commit cdaf38b）
- 阶段 2：通用 Slot Filling（commit 001a02e）
- 阶段 3：统一 Approval（commit 72f5440）
- 阶段 4：per-leg WAIT 状态机细化（commit caae317）
- 阶段 5：订单/ERP/WMS 通用化（注册表驱动，commit 27d5292）
- OTA 待确认行程迁至 Redis（commit f6a59bb）—— 直接参考模式
- LangGraph `BaseCheckpointSaver` 协议：https://langchain-ai.github.io/langgraph/reference/checkpoints/#langgraph.checkpoint.base.BaseCheckpointSaver