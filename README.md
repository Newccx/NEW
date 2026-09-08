<p align="center">
  <h1 align="center">Agent-Zs · 企业级 ERP 自然语言智能操作层</h1>
  <p align="center">
    用自然语言替代复杂 ERP 操作 — 查询数据、创建单据、知识检索、报表生成、A2A 多智能体差旅
  </p>
  <p align="center">
    <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
    <img src="https://img.shields.io/badge/FastAPI-0.115-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
    <img src="https://img.shields.io/badge/LangGraph-orchestration-7C3AED?style=flat-square" alt="LangGraph">
    <img src="https://img.shields.io/badge/MySQL-8.0-4479A1?style=flat-square&logo=mysql&logoColor=white" alt="MySQL">
    <img src="https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis">
    <img src="https://img.shields.io/badge/A2A-multi--agent-0EA5E9?style=flat-square" alt="A2A">
  </p>
</p>

> Agent-Zs 是面向企业 ERP 的自然语言智能操作层：用户用一句话即可完成数据查询、单据创建、知识检索、报表生成，并通过 A2A 多智能体协议编排差旅等复杂任务。系统采用「确定性优先」设计，列名校验、SQL 沙箱、权限注入全部在代码层完成，大模型只负责语义理解，行级权限按用户角色自动注入。

---

## 演示地址与账号

| 项目 | 内容 |
|------|------|
| 演示地址 | <http://47.94.112.63:8001> |
| 演示账号 | `POC` |
| 演示密码 | `123qwe` |

> 登录后直接在对话框输入自然语言问题即可使用。

---

## 功能特性

| 功能 | 说明 | 示例 |
|------|------|------|
| 自然语言查询 | NL→SQL，智能查询业务数据 | 「查询北京仓库存不足的商品」 |
| 创建单据 | 支持采购 / 销售 / 出入库 / 报销单 | 「创建采购订单，供应商华为，金额 50000」 |
| 知识检索 | 语义搜索企业知识库 | 「采购订单审批流程是什么」 |
| 报表生成 | 智能数据可视化 | 「统计本月各部门销售额」 |
| 行级权限 | 基于用户角色的数据隔离 | 仓管只能看自己仓库的数据 |
| 配置中心 | Web 后台管理模型 / 策略 / 数据源 | 可视化管理所有配置 |
| A2A 差旅 | OTA 关键词兜底 → 两阶段 /plan + /confirm | 「下周二去上海出差」 |

业务请求先由大模型提取为白名单能力，再由服务端实时读取权限并执行专用处理器，不会把审批流或权限查询降级为通用 SQL。SSE 最终 `result` 事件会携带 `capability` 与 `trace_id`；认证失败才返回 HTTP 401，业务拒绝、缺参或无权限均通过 `result` 事件返回结构化结果。

**支持的单据类型**

| 单据 | 必填字段 |
|------|----------|
| 采购订单 | 供应商名称、仓库名称、订单日期 |
| 销售订单 | 客户名称、仓库名称、订单日期 |
| 报销单 | 报销类型、金额、费用日期 |
| 入库单 | 仓库名称、入库类型 |
| 出库单 | 仓库名称、出库类型 |

---

## 系统架构

主服务 + A2A 多智能体集群 + 数据 / 模型 / Mock OTA 全景图，覆盖 178 表 ERP、双 Redis（主库 + A2A 集群）、TripSim Hub Mock OTA、A2A Registry 心跳注册链路。

![系统架构全景](docs/screenshots/system-architecture.png)

- **确定性优先**：列名校验、SQL 沙箱、权限注入均在代码层完成，大模型仅负责语义理解
- **行级权限隔离**：基于用户角色自动注入数据过滤条件
- **配置热更新**：模型、策略、数据源配置实时生效，无需重启
- **A2A 多智能体**：5 个独立服务经 Registry 端点向主服务注册心跳；OTA 关键词兜底路由到差旅集群
- **双 Redis 隔离**：主库（会话 / 限流 / 配置 / FAQ）与 A2A 集群（限流 / 幂等 / 计划缓存）通过 env 注入隔离

---

## 执行链路

从浏览器发起 SSE 流式请求，到编排器、鉴权、能力识别、权限快照、NL→SQL、Redis 上下文、MySQL 持久化、OTA 二次确认的完整时序。

![查询问答执行链路](docs/screenshots/query-sequence.png)

时序覆盖：浏览器 → `/query/stream` → JWT 校验与限流 → orchestrator 启动并加载会话记忆 → 能力识别 `classify_capability` → 实时读取权限快照 → NL→SQL 生成并执行 → Redis 写助手消息与上下文、MySQL 持久化 → SSE `progress / token / result` 流返回 → OTA 行程二次确认（`confirm=true + option_id` → TripOrchestrator Saga `advance` → 写 `workflow_state` 与审计）。

---

## 系统界面

![知识库管理控制台](docs/screenshots/knowledge-admin.png)

知识库管理控制台包含文档管理、FAQ 管理、图片管理、知识库设置四大模块，支持批量上传、按标题 / 内容关键字搜索、状态徽标显示。

---

## 技术栈

| 层次 | 技术 | 说明 |
|------|------|------|
| 后端框架 | FastAPI 0.115 | 异步 Web 框架 |
| 编排引擎 | LangGraph | 状态图编排，主流程 + OTA TripOrchestrator 五阶段 Saga |
| A2A 协议 | 自研 Agent Card + Registry | worker agent 心跳注册，主服务 /api/v1/admin/agents 提供发现 |
| 数据库 | MySQL 8.0 | ERP 业务数据（178 张表）+ 会话持久化 |
| ORM | SQLAlchemy 2.0 (async) | 异步数据库操作 |
| 缓存 | Redis 7（双实例） | 主库（会话 / 限流 / 配置 / FAQ）+ A2A 集群（限流 / 幂等 / 计划缓存） |
| 向量数据库 | Milvus | 知识库语义检索 |
| Embedding | bge-m3 | 向量化与精排 |
| 大模型 | DeepSeek / Anthropic | 自然语言理解与生成，可热切换 |
| 第三方 API | 和风天气 QWeather | 实时天气 |
| 认证 | JWT (HMAC-SHA256) | 无状态认证，行级权限；A2A Agent JWT 共享 secret |
| 加密 | bcrypt + Fernet | 密码哈希 + 配置加密 |
| 部署 | Docker + Docker Compose | 主服务 + A2A 5 服务共享 agent_zs_net 网络 |

---

## 项目结构

`BT`
agent-zs/
├── app/                          # 主服务（FastAPI :8001）
│   ├── main.py                   # 应用入口 + 路由注册
│   ├── config.py                 # 配置管理 (pydantic-settings)
│   ├── gateway/ orchestrator/    # 网关、编排层
│   ├── agent/ agents/            # LLM 客户端、数据/写单/知识/报表 Agent
│   ├── config_center/            # 配置中心（DB 持久化 + 缓存 + 热更新）
│   ├── db/ policy/ security/     # 数据库、确定性策略、安全模块
│   ├── memory/ services/ tasks/  # 会话记忆、业务服务、异步任务
│   ├── routers/ tools/ workflow/ # 路由、工具层、工作流引擎
│   └── worker/                   # 后台任务 Worker
├── services/                     # A2A 多智能体集群（独立容器）
│   ├── ota_coordinator/          #   :8005 两阶段 /plan + /confirm
│   ├── planner_agent/            #   行程计划生成
│   ├── flight_agent/ train_agent/ hotel_agent/  # 机票/火车票/酒店 worker
│   └── booking_service/          #   :8006 下单幂等与事务编排
├── shared/                       # A2A 公共代码（plan_ir、agent_card 等）
├── scripts/                      # SQL 初始化 + 部署/诊断脚本
├── tests/                        # 单元测试与集成测试
├── docs/                         # 设计文档 + 架构/时序图 + 截图
├── Dockerfile
├── docker-compose.yml            # 主服务编排
├── docker-compose.a2a.yml        # 5 服务 A2A 集群编排
└── requirements.txt
`BT`

---

## 快速开始

### 环境要求

- Python 3.12+
- MySQL 8.0
- Redis 7
- Milvus

### 本地运行

`BT`bash
git clone git@github.com:Caleb-Mitchell-hub/agent-zs.git
cd agent-zs

pip install -r requirements.txt
cp .env.example .env
# 编辑 .env 填入数据库、Redis、LLM 密钥、A2A 配置

mysql -u root -p < scripts/init_full_schema.sql
mysql -u root -p < scripts/init_config_center.sql

uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
`BT`

### 启动 A2A 集群（可选）

`BT`bash
docker network create agent_zs_net || true
docker compose -f docker-compose.a2a.yml up -d --build
curl http://localhost:8001/api/v1/admin/agents   # 期望 5 个 agent 已注册
curl http://localhost:8005/healthz
`BT`

---

## 部署

`BT`bash
docker compose up -d --build
docker network connect agent_zs_net agent-zs || true
docker compose -f docker-compose.a2a.yml up -d --build
`BT`

或使用部署脚本：`chmod +x deploy.sh && ./deploy.sh`。部署目标服务器配置详见 [ENVIRONMENT.md](ENVIRONMENT.md)。

---

## API 文档

| 端点 | 方法 | 说明 | 认证 |
|------|------|------|------|
| /api/v1/query | POST | 自然语言查询 / 创建单据 | Bearer Token |
| /api/v1/query/stream | GET | SSE 流式查询 | Bearer Token |
| /api/v1/auth/login | POST | 用户登录 | 否 |
| /api/v1/auth/me | GET | 当前用户信息 | Bearer Token |
| /api/v1/admin/config | GET | 配置管理中心 | 管理员 |
| /api/v1/admin/config/llm | GET/PUT | LLM 配置管理 | 管理员 |
| /api/v1/admin/agents | GET | A2A Registry 端点（worker 上报心跳） | 内部 |
| /health | GET | 健康检查 | 否 |

---

## License

内部项目，版权归 Agent-Zs Team 所有。
