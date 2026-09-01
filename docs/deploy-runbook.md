# 部署 Runbook：阶段 6（Redis checkpointer）全量上线

> 本文档是「Phase 5 + 6」全量部署的执行手册。覆盖：部署前准备、部署步骤、
> 部署后验证、回滚预案、监控告警。

---

## 1. 部署前 Checklist

### 1.1 运维 / DBA（不可省略）

- [ ] **生产 Redis 版本 ≥ 6.2**（需 `ZADD` / `ZREVRANGE` / `SETEX` / `SCAN`）
- [ ] **生产 Redis 已分配专用 DB**（与 session / ota_pending 隔离；建议 `db=1` 或独立 Redis 实例）
- [ ] **生产 Redis 持久化策略已配置**：AOF（`appendonly yes`）+ 每秒刷盘（`appendfsync everysec`）
- [ ] **生产 Redis 内存容量评估**：
  ```
  预估峰值 key 数 = max_active_sessions × 5（ckpt/meta/idx/writes/run）
  单 session 内存    ≈ 10 KB（10 条消息 × ~2KB）
  预估内存          = max_active_sessions × 50 KB
  例：1000 并发会话 → ~50 MB（远低于 Redis 容量）
  ```
- [ ] **生产 Redis ACL** 已授权 agent-zs 容器的读写权限
- [ ] **生产 Redis 监控** 已接入（连接失败率、key 数、内存、QPS）
- [ ] **生产 agent-zs 容器到 Redis 网络可达**（ping / telnet 验证）

### 1.2 测试（不可省略）

- [ ] **预发环境完整跑通 interrupt/resume 链路**：
  - OTA 行程补参 → 模拟 k8s 滚动重启 → 用户「明天」→ resume 成功
  - 通用 Slot Filling 缺参 → 中断 → 跨实例恢复 → 落库成功
  - Approval 节点 → 中断等审批 → 重启后继续
- [ ] **预发环境 Redis 真实数据验证**：用 `redis-cli --scan --pattern 'a2a:lg-checkpoint:*'` 看到 ckpt/meta/idx/writes key
- [ ] **预发环境降级路径验证**：`DISABLE_REDIS_CHECKPOINTER=true` 启动 → `/health` 返回 `checkpointer.mode=memory_disabled` → interrupt 仍可工作（仅本进程内）
- [ ] **预发环境回滚演练**：回滚代码到 Phase 5 末态 → 服务正常启动 → interrupt 行为符合预期

### 1.3 代码 / 配置（不可省略）

- [ ] **环境变量注入到位**（按部署方式）：
  - `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` / `REDIS_DB` 指向生产
  - 默认 `DISABLE_REDIS_CHECKPOINTER=false`（即默认走 RedisSaver）
- [ ] **`.env.production` 已更新**（与 `.env.example` 对照检查）
- [ ] **最新 commit 已合并到主干**（包含 `7859b85` 阶段 6 + 后续部署就绪资产）

---

## 2. 部署步骤

### 2.1 蓝绿 / 滚动（推荐 k8s）

```bash
# 1. 拉取最新镜像
kubectl -n agent-zs set image deployment/agent-zs agent-zs=registry/agent-zs:$NEW_TAG

# 2. 观察滚动进度（设置 DISABLE_REDIS_CHECKPOINTER 期间为安全期）
kubectl -n agent-zs rollout status deployment/agent-zs --timeout=300s

# 3. 检查所有副本健康
kubectl -n agent-zs get pods -l app=agent-zs -o wide
```

### 2.2 蓝绿切换瞬间的「30 秒回退窗口」

> 阶段 6 的关键是：**任何副本启动时如果 saver 构造失败，会自动降级 MemorySaver**，
> 但降级后中断态跨进程不共享。所以部署期间必须保留所有旧副本在线至少 30 秒。

```bash
# 步骤 A：先扩容到 2 倍副本数（让新旧副本共存）
kubectl -n agent-zs scale deployment/agent-zs --replicas=$DOUBLE_REPLICAS

# 步骤 B：滚动更新（maxSurge=1, maxUnavailable=0）
# 已通过 kubectl set image 触发，yaml 配置确保 maxUnavailable=0

# 步骤 C：观察 /health（每个副本）
for pod in $(kubectl -n agent-zs get pods -l app=agent-zs -o name); do
  echo "$pod:"
  kubectl -n agent-zs exec $pod -- curl -s http://localhost:8000/health | jq '.checkpointer'
done

# 步骤 D：所有副本 checkpointer.mode=redis → 缩容回正常副本数
kubectl -n agent-zs scale deployment/agent-zs --replicas=$NORMAL_REPLICAS
```

### 2.3 直连 docker-compose

```bash
# 1. 备份 .env
cp .env .env.backup-$(date +%Y%m%d)

# 2. 拉取新镜像 / 重新构建
docker compose -f docker-compose.a2a.yml pull  # 或 build

# 3. 滚动重启
docker compose -f docker-compose.a2a.yml up -d --no-deps --scale agent-zs=2 agent-zs
sleep 30  # 等待旧副本上的会话 drain
docker compose -f docker-compose.a2a.yml up -d --no-deps --scale agent-zs=1 agent-zs
```

---

## 3. 部署后 Smoke Test

### 3.1 健康检查

```bash
# 1. 主服务 /health
curl -s https://api.example.com/health | jq .

# 期望：
# {
#   "status": "ok",
#   "database": { "status": "ok", "latency_ms": <50 },
#   "redis": { "status": "ok", "latency_ms": <10 },
#   "checkpointer": { "mode": "redis", "disable_redis_checkpointer": false }
# }

# 2. 各副本独立健康
for h in api-1 api-2 api-3; do
  curl -s https://$h.example.com/health | jq '.checkpointer'
done
# 期望全部 mode = "redis"
```

### 3.2 Redis key 验证

```bash
# 连生产 Redis（用专用 agent-zs DB）
REDIS_HOST=... REDIS_PORT=... redis-cli

# 检查 key 命名空间 + TTL
> KEYS 'a2a:lg-checkpoint:*' | head -10
> TTL 'a2a:lg-checkpoint:test-thread:ns:cid'  # 应在 0 < ttl <= 3600

# 触发一次真实中断链路（curl POST 触发 interrupt）
curl -X POST https://api.example.com/agent/chat \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{"session_id":"smoke-test-001", "message":"出差去北京"}'

# 等待 5 秒后查 Redis 应看到 checkpoint 写入
> ZCARD 'a2a:lg-checkpoint-idx:smoke-test-001:'
# 期望 1（首次写入）

# 完成 interrupt（用户补参）
curl -X POST https://api.example.com/agent/chat \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{"session_id":"smoke-test-001", "message":"明天回来"}'

# 再查 ZCARD 仍为 1（resume 后覆盖 checkpoint；旧 version 进入 history）
```

### 3.3 跨副本恢复验证

```bash
# 1. 在副本 A 触发 interrupt
curl -X POST https://api-1.example.com/agent/chat -d '{"session_id":"restore-test", "message":"..."}'

# 2. 立即滚动重启（强制副本 A 离线，让请求路由到副本 B）
kubectl -n agent-zs delete pod -l app=agent-zs --field-selector=spec.nodeName=...

# 3. 副本 B 处理同一 session_id 的 resume
curl -X POST https://api-2.example.com/agent/chat \
  -d '{"session_id":"restore-test", "message":"补参内容"}'

# 期望：副本 B 能 resume（从 Redis 读到副本 A 留下的 checkpoint）
```

### 3.4 自动化 smoke 脚本

见 [`scripts/post_deploy_smoke.py`](../scripts/post_deploy_smoke.py)：

```bash
python scripts/post_deploy_smoke.py --env production
```

---

## 4. 回滚预案

### 4.1 第一优先级：环境变量回滚（30 秒生效）

```bash
# 方式 A：k8s ConfigMap
kubectl -n agent-zs set env deployment/agent-zs DISABLE_REDIS_CHECKPOINTER=true
kubectl -n agent-zs rollout status deployment/agent-zs --timeout=60s
# 重启后所有副本强制走 MemorySaver，保留旧行为

# 方式 B：docker-compose
# 编辑 .env 加 DISABLE_REDIS_CHECKPOINTER=true
docker compose -f docker-compose.a2a.yml up -d --force-recreate agent-zs
```

**回滚代价**：进程内 interrupt 状态丢失（不跨副本），但服务整体可用。
**回滚时机**：发现以下任一情况立即回滚：
- /health 显示 `checkpointer.mode != redis`（自动降级到 MemorySaver）
- `a2a:lg-checkpoint:*` 写入失败率 > 5%
- 真实用户报「补参丢失」类工单

### 4.2 第二优先级：代码回滚（5 分钟）

```bash
# 回滚到 Phase 5 末态（27d5292）
kubectl -n agent-zs set image deployment/agent-zs \
  agent-zs=registry/agent-zs:$PRE_PHASE6_TAG
# 配合 DISABLE_REDIS_CHECKPOINTER=true（防 redis_checkpoint_saver 缺包报错）
```

### 4.3 紧急清理（如 Redis 累积异常）

```bash
# 清空所有阶段 6 命名空间 key（不影响 session / ota_pending）
redis-cli --scan --pattern 'a2a:lg-checkpoint:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-meta:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-idx:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-writes:*' | xargs redis-cli del
redis-cli --scan --pattern 'a2a:lg-checkpoint-run:*' | xargs redis-cli del
```

---

## 5. 监控告警

### 5.1 Prometheus 指标建议

```promql
# Redis 连接失败率（应 < 1%）
rate(redis_connection_errors_total[5m]) / rate(redis_commands_total[5m])

# checkpointer 降级次数（应 ≈ 0）
rate(checkpointer_memory_fallback_total[5m])

# a2a:lg-checkpoint:* key 总数（> 1M 触发告警）
redis_db_keys{db="agent_zs", key_pattern="a2a:lg-checkpoint:*"}
```

### 5.2 日志告警关键词

```bash
# 任何 WARNING 级别以下日志都应进告警：
grep "RedisCheckpointSaver 初始化失败" /var/log/agent-zs/*.log
grep "DISABLE_REDIS_CHECKPOINTER" /var/log/agent-zs/*.log  # 仅回滚时出现
grep "Redis 不可用" /var/log/agent-zs/*.log
```

### 5.3 业务指标

- **真实用户 interrupt 链路成功率**：OTA / Slot Filling / Approval 中断后 resume 成功率
- **重启后中断态保留率**：> 99%（Redis 持久化收益验证）

---

## 6. 上线后第一周观察清单

| 天 | 关注点 |
|---|---|
| Day 1 | /health 全部 `mode=redis`；无降级日志；真实用户补参链路通畅 |
| Day 2-3 | Redis 内存增长趋势（决定后续是否调 TTL） |
| Day 4-5 | 滚动重启演练（验证跨副本 resume） |
| Day 6-7 | 评估是否需要从「保留 MemorySaver 兜底」改为「完全 RedisSaver」 |

---

## 7. 参考

- [docs/langgraph-checkpoint-persistence.md](langgraph-checkpoint-persistence.md) — 阶段 6 设计 + schema + 运维手册
- [docs/capability-table-registry-mapping.md](capability-table-registry-mapping.md) — 阶段 5 注册表驱动手册
- [docker-compose.a2a.yml](../docker-compose.a2a.yml) — 多服务部署（含 Redis 环境变量注入）
- Phase 5 commit: `27d5292`
- Phase 6 commit: `7859b85`