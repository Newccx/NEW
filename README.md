<div align="center">

# Agent-Zs

**企业级 ERP 自然语言智能操作层**

用自然语言替代复杂 ERP 操作 — 查询数据、创建单据、知识检索、报表生成、A2A 多智能体差旅

<img src="https://img.shields.io/badge/python-3.12-blue.svg" alt="Python 3.12">
<img src="https://img.shields.io/badge/fastapi-0.115-green.svg" alt="FastAPI">
<img src="https://img.shields.io/badge/mysql-8.0-orange.svg" alt="MySQL 8.0">
<img src="https://img.shields.io/badge/langgraph-orchestration-purple.svg" alt="LangGraph">
<img src="https://img.shields.io/badge/a2a-multi--agent-teal.svg" alt="A2A Multi-Agent">
<img src="https://img.shields.io/badge/license-internal-lightgrey.svg" alt="License">

</div>

---

## 目录

- [系统截图](#系统截图)
- [功能特性](#功能特性)
- [架构设计](#架构设计)
- [执行链路](#执行链路)
- [快速开始](#快速开始)
- [API 文档](#api-文档)
- [项目结构](#项目结构)
- [技术栈](#技术栈)
- [本地开发](#本地开发)
- [部署](#部署)
- [相关文档](#相关文档)

---

## 系统截图

> 以下三张截图均由 Edge headless 渲染本仓库 HTML 资产得到，反映系统真实面貌。

### 1. Agent-Zs 系统架构全景

主服务 + A2A 多智能体集群 + 数据 / 模型 / Mock OTA 全景图，覆盖 178 表 ERP、双 Redis（主库 + A2A 集群）、TripSim Hub Mock OTA、A2A Registry 心跳注册链路。

![系统架构](docs/screenshots/system-architecture.png)

### 2. 查询问答执行链路

从浏览器发起 SSE 流式请求到编排器、鉴权、能力识别、权限快照、NL→SQL、Redis 上下文、MySQL 持久化、OTA 二次确认的完整时序。

![查询链路](docs/screenshots/query-sequence.png)

### 3. 知识库管理控制台（UI 预览）

企业级文档/FAQ/图片知识库管理界面，文档管理、FAQ 管理、图片管理、知识库设置四大模块，支持批量上传、按标题/内容关键字搜索、状态徽标显示。

![知识库管理控制台](docs/screenshots/knowledge-admin.png)

---

## 功能特性

| 功能 | 说明 | 示例 |
|------|------|------|
| 自然语言查询 | NL→SQL，智能查询业务数据 | "查询北京仓库存不足的商品" |
| 创建单据 | 支持采购/销售/出入库/报销单 | "创建采购订单，供应商华为，金额50000" |
| 知识检索 | 语义搜索企业知识库 | "采购订单审批流程是什么" |
| 报表生成 | 智能数据可视化 | "统计本月各部门销售额" |
| 行级权限 | 基于用户角色的数据隔离 | 仓管只能看自己仓库的数据 |
| 配置中心 | Web 后台管理模型/策略/数据源 | 可视化管理所有配置 |
| A2A 差旅 | OTA 关键词兜底 → ota-coordinator 两阶段 `/plan` + `/confirm` | "下周二去上海出差" |

### 业务能力验收场景

业务请求先由 LLM 提取为白名单能力，再由服务端实时读取权限、执行专用处理器；不会把审批流或权限查询降级为通用 SQL。

| 用户输入 | 能力 | 预期结果 |
|---|---|---|
| `查询我的权限` | `get_my_permissions` | 返回当前数据库中的功能权限和仓库、区域、客户、商品数据范围 |
| `查询DFSDF4444的审批流程，当前流程是谁？` | `get_order_workflow` | 根据订单号查询审批实例、当前节点和待处理人，并按数据范围校验 |
| `我要到北京出差` | `create_business_trip_request` | 缺少日期或事由时请求补充；信息完整后先给预览，用户确认才创建内部差旅申请 |
| `下周二去上海出差` | A2A 差旅兜底 | OTA 关键词路由到 ota-coordinator，生成两阶段行程方案，用户确认后驱动 worker agents 完成创建/支付 |

SSE 最终 `result` 事件会携带 `capability` 和 `trace_id`。认证失败才返回 HTTP 401；业务拒绝、缺参或无权限均通过 `result` 事件返回结构化结果。

### 支持的单据类型

| 单据 | 必填字段 |
|------|----------|
| 采购订单 | 供应商名称、仓库名称、订单日期 |
| 销售订单 | 客户名称、仓库名称、订单日期 |
| 报销单 | 报销类型、金额、费用日期 |
| 入库单 | 仓库名称、入库类型 |
| 出库单 | 仓库名称、出库类型 |

---

## 架构设计

### 系统架构全景图

![系统架构全景](docs/screenshots/system-architecture.png)

- **确定性优先**：列名校验、SQL 沙箱、权限注入均在代码层完成，LLM 仅负责语义理解
- **行级权限隔离**：基于用户角色自动注入数据过滤条件
- **配置热更新**：模型、策略、数据源配置实时生效，无需重启
- **A2A 多智能体**：5 个独立服务经 Registry 端点向主服务注册心跳；OTA 关键词兜底路由到差旅集群
- **双 Redis 隔离**：主库（会话/限流/配置/FAQ）与 A2A 集群（限流/幂等/计划缓存）通过 env 注入隔离

### 完整可交互架构图

> GitHub Markdown 沙箱会阻止 `<iframe>` 内 HTML 中的 JS 执行，因此下方用静态截图展示。
> 想要拖拽、缩放、切换 Light/Dark 主题，请在本地浏览器打开下方 HTML 源文件。

- [docs/agent-zs-architecture.html](docs/agent-zs-architecture.html) — 系统架构全景（archify 渲染，支持交互）
- 对应数据源：[docs/agent-zs-architecture.json](docs/agent-zs-architecture.json)

---

## 执行链路

### 查询问答执行时序图

![查询链路时序](docs/screenshots/query-sequence.png)

完整可交互时序图：[docs/agent-zs-query-sequence.html](docs/agent-zs-query-sequence.html)（archify 渲染）
对应数据源：[docs/agent-zs-query-sequence.json](docs/agent-zs-query-sequence.json)

时序图覆盖：

- **打开 · 鉴权**：浏览器 → `/query/stream` → JWT 校验 + 限流
- **编排 · 识别**：orchestrator 启动，trace_id 贯穿全链路，加载 session_memory，能力识别 `classify_capability`
- **权限 · 查询**：实时读取权限快照 → NL→SQL 生成（DataAgent）→ 执行 SQL 查询
- **回写 · 流式返回**：Redis 写助手消息 + 上下文、MySQL `save_message` 持久化、SSE `progress/token/result` 流
- **OTA 行程二次确认**：用户选方案 → `confirm=true + option_id` → TripOrchestrator Saga `advance(step_completed)` → MySQL 写 `workflow_state` + 审计

---

## 快速开始

### 访问前端

```
http://172.177.3.43:8001/
```

直接在对话框输入问题即可使用。

### API 调用

接口文档详见 [API 文档](#api-文档)，支持数据查询、创建单据、知识检索等能力。

---

## API 文档

### 对话接口

| 端点 | 方法 | 说明 | 认证 |
|------|------|------|------|
| `/api/v1/query` | POST | 自然语言查询/创建单据 | Bearer Token |
| `/api/v1/query/stream` | GET | SSE 流式查询 | Bearer Token |

### 认证接口

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/v1/auth/login` | POST | 用户登录 |
| `/api/v1/auth/me` | GET | 获取当前用户信息 |
| `/api/v1/auth/logout` | POST | 退出登录 |

### 管理接口

| 端点 | 方法 | 说明 | 认证 |
|------|------|------|------|
| `/api/v1/admin/config` | GET | 配置管理中心页面 | 管理员 |
| `/api/v1/admin/config/llm` | GET/PUT | LLM 配置管理 | 管理员 |
| `/api/v1/admin/config/model-routes` | GET | 模型路由配置 | 管理员 |
| `/api/v1/admin/config/tools/{name}` | PUT | 工具策略配置 | 管理员 |
| `/api/v1/admin/config/datasources` | GET | 数据源管理 | 管理员 |
| `/api/v1/admin/agents` | GET | A2A Registry 端点（A2A worker 上报心跳） | 内部 |

### 基础接口

| 端点 | 方法 | 说明 | 认证 |
|------|------|------|------|
| `/` | GET | 前端对话页面 | 否 |
| `/health` | GET | 健康检查 | 否 |
| `/api/v1/workflow/list` | GET | 工作流列表 | 否 |

### A2A 多智能体集群接口

| 端点 | 方法 | 说明 |
|------|------|------|
| `http://host:8005/api/v1/chat` | POST | ota-coordinator 对话入口（两阶段 `/plan` + `/confirm`） |
| `http://host:8005/healthz` | GET | ota-coordinator 健康检查 |
| `http://host:8001-8006/healthz` | GET | 各 worker agent 健康检查 |

---

## 项目结构

```
agent-zs/
├── app/                          # 主服务（FastAPI :8001）
│   ├── main.py                   # FastAPI 应用入口 + 路由注册
│   ├── config.py                 # 配置管理 (pydantic-settings)
│   ├── middleware.py             # 请求日志 + 异常处理中间件
│   ├── adapter/                  # ERP 适配层（幂等性、订单映射）
│   ├── agent/                    # LLM 客户端、提示词模板
│   ├── agents/                   # Agent 层
│   │   ├── data_agent.py         #   数据查询 Agent（NL→SQL）
│   │   ├── write_agent.py        #   单据创建 Agent
│   │   ├── knowledge_agent.py    #   知识检索 Agent
│   │   └── report_agent.py       #   报表生成 Agent
│   ├── config_center/            # 配置中心（DB 持久化 + 缓存 + 热更新）
│   ├── db/                       # 数据库会话、表结构自省
│   ├── evaluation/               # 离线评估与回归
│   ├── gateway/                  # 认证、限流、模型网关、Agent Registry
│   ├── memory/                   # 会话记忆（Redis）+ 用户偏好（MySQL）
│   ├── models/                   # Pydantic 数据模型
│   ├── orchestrator/             # LangGraph 编排层
│   │   ├── orchestrator.py       #   主流程编排器
│   │   ├── langgraph_flow.py     #   LangGraph 状态图
│   │   ├── trip_orchestrator.py  #   OTA 行程五阶段 Saga
│   │   ├── trip_context.py       #   行程上下文与引用解析
│   │   ├── capability_*.py       #   能力识别 / 注册 / 处理器
│   │   └── plan_*.py             #   多意图计划与校验
│   ├── policy/                   # 确定性策略引擎（列名校验、SQL 沙箱）
│   ├── routers/                  # FastAPI 路由（query/write/admin_config/...）
│   ├── runtime/                  # 运行时引擎、状态机
│   ├── security/                 # 安全模块（加密、审计、脱敏、prompt_guard）
│   ├── services/                 # 业务服务（会话持久化、FAQ、knowledge）
│   ├── tasks/                    # 异步任务与调度器
│   ├── tools/                    # 工具层（database / time / weather / report）
│   ├── worker/                   # 后台任务 Worker
│   └── workflow/                 # 工作流引擎
│
├── services/                     # A2A 多智能体集群（独立容器，共享 agent_zs_net）
│   ├── ota_coordinator/          #   ota-coordinator :8005 · LangGraph + 两阶段 /plan + /confirm
│   ├── planner_agent/            #   planner-agent      · 行程计划生成（LLM + 模板降级）
│   ├── flight_agent/             #   flight-agent       · 机票搜索/创建/支付 worker
│   ├── train_agent/              #   train-agent        · 火车票搜索/创建/支付 worker
│   ├── hotel_agent/              #   hotel-agent        · 酒店搜索/创建/支付 worker
│   └── booking_service/          #   booking-service :8006 · 下单幂等与事务编排
│
├── shared/                       # A2A 公共代码（plan_ir、agent_card 等）
│
├── scripts/                      # SQL 初始化脚本 + 部署/诊断脚本
├── tests/                        # 单元测试与集成测试
├── docs/                         # 设计文档 + 架构/时序图 + 截图
│   ├── agent-zs-architecture.html/.json
│   ├── agent-zs-query-sequence.html/.json
│   └── screenshots/              # README 引用的 PNG 截图
│
├── Dockerfile
├── docker-compose.yml            # 主服务编排
├── docker-compose.a2a.yml        # 5 服务 A2A 集群编排
└── requirements.txt
```

---

## 技术栈

| 层次 | 技术 | 说明 |
|------|------|------|
| **后端框架** | FastAPI 0.115 | 异步 Web 框架 |
| **编排引擎** | LangGraph | 状态图编排，主流程 + OTA TripOrchestrator 五阶段 Saga |
| **A2A 协议** | 自研 Agent Card + Registry | worker agent 心跳注册，主服务 `/api/v1/admin/agents` 提供发现 |
| **数据库** | MySQL 8.0 | ERP 业务数据（178 张表）+ 会话持久化 |
| **ORM** | SQLAlchemy 2.0 (async) | 异步数据库操作 |
| **缓存** | Redis 7（双实例） | 主库（会话/限流/配置/FAQ）+ A2A 集群（限流/幂等/计划缓存），env 注入隔离 |
| **向量数据库** | Milvus | 知识库语义检索 |
| **Embedding** | bge-m3 | 向量化与精排 |
| **LLM** | DeepSeek / Anthropic | 自然语言理解与生成，可热切换 |
| **第三方 API** | 和风天气 QWeather | 实时天气 |
| **认证** | JWT (HMAC-SHA256) | 无状态认证，行级权限；A2A Agent JWT 共享 secret |
| **加密** | bcrypt + Fernet | 密码哈希 + 配置加密 |
| **部署** | Docker + Docker Compose | 容器化部署；主服务 + A2A 5 服务共享 `agent_zs_net` 网络 |
| **图表渲染** | archify 2.15 | docs/agent-zs-architecture.html 与 docs/agent-zs-query-sequence.html 由 archify 自动生成 |

---

## 本地开发

### 环境要求

- Python 3.12+
- MySQL 8.0
- Redis 7
- Milvus
- Node.js 20+（仅在需要重新生成 docs HTML/截图时）

### 安装步骤

```bash
# 克隆仓库
git clone git@github.com:Caleb-Mitchell-hub/agent-zs.git
cd agent-zs

# 安装依赖
pip install -r requirements.txt

# 配置环境变量
cp .env.example .env
# 编辑 .env 填入数据库、Redis、LLM 密钥、A2A 配置等

# 初始化数据库
mysql -u root -p < scripts/init_full_schema.sql
mysql -u root -p < scripts/init_config_center.sql

# 启动主服务
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 启动 A2A 集群（可选）

```bash
# 创建共享网络（首次）
docker network create agent_zs_net || true

# 启动 5 个 A2A 服务容器
docker compose -f docker-compose.a2a.yml up -d --build

# 验证
curl http://localhost:8001/api/v1/admin/agents       # 期望 5 个 agent 已注册
curl http://localhost:8005/healthz                    # ota-coordinator
```

### 重新生成 README 引用的截图

```bash
# 使用 Edge headless 重新渲染 docs/ 下的 HTML 为 PNG
"${EDGE_PATH}" --headless=new --disable-gpu --no-sandbox --hide-scrollbars \
  --window-size=2048,1320 \
  --screenshot=docs/screenshots/system-architecture.png \
  "file://$(pwd)/docs/agent-zs-architecture.html"
# 其余两张同理（见 commit 历史）
```

### 运行测试

```bash
pytest tests/ -v
```

---

## 部署

```bash
# 仅主服务
docker compose up -d --build

# 主服务 + A2A 集群（生产推荐）
docker compose up -d --build
docker network connect agent_zs_net agent-zs || true
docker compose -f docker-compose.a2a.yml up -d --build

# 或使用部署脚本
chmod +x deploy.sh && ./deploy.sh
```

部署目标服务器配置详见 [ENVIRONMENT.md](ENVIRONMENT.md)。

---

## 相关文档

- [设计方案](docs/企业级Agent系统设计方案from%20claude%20code.md)
- [A2A 多智能体架构设计](docs/superpowers/specs/2026-08-28-a2a-multi-agent-architecture.md)
- [出差多智能体规划](docs/出差多智能体规划.md)
- [知识库管理集成方案](docs/ERP_KNOWLEDGE_MANAGEMENT_INTEGRATION.md)
- [环境配置](ENVIRONMENT.md)
- [CLAUDE.md](CLAUDE.md) — 开发规范

### 架构图与时序图源文件

- [docs/agent-zs-architecture.html](docs/agent-zs-architecture.html) — 系统架构（archify 渲染，可交互）
- [docs/agent-zs-architecture.json](docs/agent-zs-architecture.json) — 架构图数据源
- [docs/agent-zs-query-sequence.html](docs/agent-zs-query-sequence.html) — 查询问答执行时序（archify 渲染，可交互）
- [docs/agent-zs-query-sequence.json](docs/agent-zs-query-sequence.json) — 时序图数据源

---

<div align="center">
<sub>Agent-Zs Team</sub>
</div>
