"""ota-coordinator 服务主入口（FastAPI）。

端点：
- GET  /healthz                   存活探针
- GET  /api/v1/capabilities       业务能力白名单
- POST /api/v1/chat               主入口：用户文本 → 路由 → planner → 编排 → 聚合
- POST /api/v1/orchestrate        直接接收 Plan 编排（调试 / 复用）

启动流程（lifespan）：
1. 从 REGISTRY_URL 拉取已注册 agent 列表，灌入 resolver
2. 构造 dispatcher / orchestrator
3. 注册到 Registry（self-register）并启动心跳守护
4. 退出时优雅关闭心跳 + httpx 连接
"""

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from shared.a2a.auth import extract_jwt, extract_trace_id
from shared.a2a.errors import A2AAgentNotFound, A2AError
from shared.a2a.protocol import AgentCard
from shared.a2a.transport import new_trace_id

from services.ota_coordinator.a2a_dispatcher import A2ADispatcher, AgentCardResolver
from services.ota_coordinator.capability_router import (
    FIELD_LABELS,
    capability_router,
    user_input_extractor,
)
from services.ota_coordinator.langgraph_orchestrator import OtaOrchestrator
from services.ota_coordinator.plan_store import (
    STATUS_COMPLETED,
    STATUS_PENDING_CONFIRM,
    PlanStore,
    close_redis_pool,
    get_pool,
    init_redis_pool,
)
from services.planner_agent.plan_ir import Plan, plan_from_dict

logger = logging.getLogger(__name__)

REGISTRY_URL = os.environ.get(
    "A2A_REGISTRY_URL",
    "http://localhost:8000/api/v1/admin/agents",
)
SELF_AGENT_ID = os.environ.get(
    "OTA_COORDINATOR_AGENT_ID", "ota-coordinator-v1",
)
SELF_AGENT_URL = os.environ.get(
    "OTA_COORDINATOR_A2A_URL", "http://ota-coordinator:8000/a2a",
)
SELF_JWT = os.environ.get("A2A_AGENT_JWT", "")


# ─────────────────────────── 请求/响应模型 ───────────────────────────

class ChatRequest(BaseModel):
    user_input: str
    session_id: str | None = None
    user_constraints: dict[str, Any] | None = None
    capability_id: str | None = None  # 上游已识别的业务能力 ID（跳过关键词路由）


class ChatResponse(BaseModel):
    goal: str
    capability_id: str | None
    overall_status: str
    step_results: list[dict]
    trace_id: str
    plan: dict | None = None  # 调通的完整 Plan IR（前端可展示）
    message: str | None = None  # 缺必填信息时的明确补充提示（优先级高于 step_results 聚合文本）
    missing_fields: list[dict] | None = None  # 结构化缺失字段：[{field, label, current_value}]，前端可列表渲染
    extracted_params: dict | None = None  # 已抽取的参数（缺字段时供前端预填表单）


class OrchestrateRequest(BaseModel):
    plan: dict


class PlanRequest(BaseModel):
    """阶段 2：/plan 端点请求（只跑 READ 步骤生成方案预览）。"""
    user_input: str
    session_id: str | None = None
    user_constraints: dict[str, Any] | None = None
    capability_id: str | None = None
    # 阶段 4：per-leg plan 模式只跑该 leg 的 read step（departure/hotel/return）；
    # None 时按旧路径跑全部 read step（向后兼容）。
    leg: Literal["departure", "hotel", "return"] | None = None


class PlanStepView(BaseModel):
    """待确认的 WRITE 步骤预览（前端展示用）。"""
    id: str
    agent_id: str
    action: str
    mode: Literal["read", "write"] = "read"
    params: dict[str, Any] = {}
    after: list[str] = []
    rationale: str | None = None


class PlanResponse(BaseModel):
    """阶段 2：/plan 端点响应（READ 结果 + WRITE 步骤预览 + request_id）。"""
    request_id: str
    goal: str
    capability_id: str | None
    trace_id: str
    plan: dict | None = None
    read_step_results: list[dict] = []
    pending_write_steps: list[PlanStepView] = []
    overall_status: Literal["read_only_completed", "read_only_partial", "rejected"] = "read_only_completed"
    message: str | None = None
    missing_fields: list[dict] | None = None
    extracted_params: dict | None = None
    # 前端 waiting_confirm 卡片所需的候选项（按 leg 分组 + 摘要）。
    # 主服务 ota_coordinator_client 期待这两个字段存在（.get("options", []) / .get("leg_summaries", [])）。
    options: list[dict] = []
    leg_summaries: list[dict] = []


# ─────────────────────────── 候选项聚合 ───────────────────────────

# 每个 leg 最多保留多少候选项（避免一次返回太多让前端渲染卡顿）
_MAX_OPTIONS_PER_LEG = 5


class _LegFiller:
    """plan.steps 缺 leg 字段时的兜底推断器。

    触发场景：planner-agent LLM 没按 prompt 填 `leg`，导致 _aggregate_options 中
    `s.leg or ""` 全空、read_step_results 被全部跳过、前端看到「无可选方案」。

    兜底策略：
    1. 从 plan.goal 中提取嵌入的 `[skill: book_xxx]` 标记，定位 capability。
    2. 按 capability 定义 read step 的 leg 推断顺序：
       - book_trip：search_flights(去程) → search_hotels(酒店) → search_flights/trains(回程)
       - book_flight：单腿 search_flights → departure
       - book_train：单腿 search_trains → departure
       - book_hotel：单腿 search_hotels → hotel
    3. 每次 next_leg(action) 按出现顺序返回下一个 leg 名，耗尽返回空串。
    """

    # capability → (read action 序列, leg 序列)
    _SEQ: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
        "book_trip":  (("search_flights", "search_hotels", "search_flights"),
                       ("departure", "hotel", "return")),
        "book_trip_return_train": (
            # 兼容性：若 depart_transport=flight + return_transport=train，s3 是 search_trains
            ("search_flights", "search_hotels", "search_trains"),
            ("departure", "hotel", "return"),
        ),
        "book_flight": (("search_flights",), ("departure",)),
        "book_train":  (("search_trains",),  ("departure",)),
        "book_hotel":  (("search_hotels",),  ("hotel",)),
    }

    def __init__(self, goal: str):
        # 从 goal 嵌入的 [skill: book_xxx] 标记里提取 capability；找不到默认 book_trip
        m = re.search(r"\[skill:\s*([a-z_]+)\]", goal or "")
        cap = (m.group(1) if m else "book_trip")
        # 兼容旧版本（plan_generator 早期用的是 book_trip）；保持向后兼容
        actions, legs = self._SEQ.get(cap, self._SEQ["book_trip"])
        self._actions = actions
        self._legs = legs
        self._idx = 0

    def next_leg(self, action: str) -> str:
        """返回当前 step 应有的 leg 名；耗尽或未匹配返回空串。"""
        if self._idx >= len(self._actions):
            return ""
        if action == self._actions[self._idx]:
            leg = self._legs[self._idx]
            self._idx += 1
            return leg
        return ""


def _summarize_leg(leg_name: str, item_count: int) -> str:
    """生成 leg 摘要文本（前端 plan 卡片顶部展示）。"""
    leg_label = {"departure": "去程", "hotel": "酒店", "return": "回程"}.get(leg_name, leg_name)
    return f"{leg_label}（{item_count} 个候选项）"


def _summarize_empty_leg(leg_name: str) -> str:
    """空 leg 摘要：让用户明确知道「这条 leg 没数据」而不是「系统漏了」。

    用户反馈：TripSim 当天 0 数据时，旧实现静默隐藏 leg，agent-zs 看起来像漏了
    去程。新行为：即使 items=[] 也必须写一条 leg_summary（status=empty）。
    """
    leg_label = {"departure": "去程", "hotel": "酒店", "return": "回程"}.get(leg_name, leg_name)
    return f"{leg_label}（当天无方案，请确认日期或起点终点是否正确）"


def _flight_item_to_option(leg: str, item: dict, idx: int) -> dict:
    """把 TripSim search_flights 返回的 item 转成 option dict。

    修 #4a：summary 增强包含日期 + 起降机场 code（如 PEK/SHA），让用户一眼分辨
    PEK vs PKX、SHA vs PVG。完整机场名（"北京首都国际机场"等）保留在 raw 字段，
    前端按需展示。date_short 形如 "09/04"。
    """
    flight_id = item.get("flight_id")
    flight_no = item.get("flight_no", "")
    airline = item.get("airline_name", "")
    dep_time = item.get("departure_time", "")
    arr_time = item.get("arrival_time", "")
    price = item.get("min_price")
    # dep_time 形如 "2026-09-01T08:00:00"，拆出日期（MM/DD）和时间（HH:MM）
    date_short = dep_time.split("T")[0][5:].replace("-", "/") if "T" in dep_time else ""
    dep_short = dep_time.split("T")[1][:5] if "T" in dep_time else dep_time
    arr_short = arr_time.split("T")[1][:5] if "T" in arr_time else arr_time
    dep_ap = item.get("departure_airport", "")
    arr_ap = item.get("arrival_airport", "")
    # summary: ZH8198 深圳航空 09/04 PEK→SHA 08:00-10:37 ¥2055
    parts: list[str] = [flight_no, airline]
    if date_short:
        parts.append(date_short)
    if dep_ap and arr_ap:
        parts.append(f"{dep_ap}→{arr_ap}")
    parts.append(f"{dep_short}-{arr_short}")
    if price is not None:
        parts.append(f"¥{price}")
    summary = " ".join(parts)
    return {
        "option_id": f"{leg}:flight:{flight_id}",
        "leg": leg,
        "item_type": "flight",
        "summary": summary,
        "flight_id": flight_id,
        "departure_airport": dep_ap,
        "arrival_airport": arr_ap,
        "price": price,
        "raw": item,
    }


def _detect_multi_airports(items: list[dict]) -> list[dict]:
    """修 #4a：检测 items 里出现的多机场城市。

    TripSim 只返回 city_name（"北京"）不返回 city_code（"BJS"），
    所以按 city_name 聚合：同一 city_name 下出现 ≥2 个 airport_code 时
    算多机场（如"北京"下有 PEK + PKX）。

    Args:
        items: TripSim search_flights 返回的航班 items。

    Returns:
        多机场城市列表，每项含 city_name + airports：[{"code", "name"}]。
        无多机场时返回空列表（不是 None）。
    """
    if not items:
        return []
    by_city: dict[str, dict] = {}
    for it in items:
        for prefix in ("departure", "arrival"):
            city_name = it.get(f"{prefix}_city_name", "")
            ap_code = it.get(f"{prefix}_airport", "")
            ap_name = it.get(f"{prefix}_airport_name", "")
            if not city_name or not ap_code:
                continue
            if city_name not in by_city:
                by_city[city_name] = {"city_name": city_name, "airports": {}}
            if ap_code not in by_city[city_name]["airports"]:
                by_city[city_name]["airports"][ap_code] = ap_name
    return [
        {"city_name": c["city_name"], "airports": [
            {"code": code, "name": name} for code, name in c["airports"].items()
        ]}
        for c in by_city.values() if len(c["airports"]) > 1
    ]


def _train_item_to_option(leg: str, item: dict, idx: int) -> dict:
    """把 TripSim search_trains 返回的 item 转成 option dict。

    字段名容错：TripSim mock 可能返回 `train_trip_id` 或 `train_id`，价格字段可能
    叫 `min_price` 或 `price`。train_no 优先取顶层字段，缺失则用 train_type + id。
    """
    train_id = item.get("train_trip_id") or item.get("train_id") or item.get("id")
    train_no = item.get("train_no", "")
    train_type = item.get("train_type", "")
    dep_station = item.get("departure_station_name") or item.get("departure_station", "")
    arr_station = item.get("arrival_station_name") or item.get("arrival_station", "")
    dep_time = item.get("departure_time", "")
    arr_time = item.get("arrival_time", "")
    price = item.get("min_price") or item.get("price")
    dep_short = dep_time.split("T")[1][:5] if "T" in dep_time else dep_time
    arr_short = arr_time.split("T")[1][:5] if "T" in arr_time else arr_time
    head = f"{train_type}{train_no}".strip() or f"车次{train_id}"
    summary = f"{head} {dep_station}-{arr_station} {dep_short}-{arr_short} ¥{price}" if price else (
        f"{head} {dep_station}-{arr_station} {dep_short}-{arr_short}"
    )
    return {
        "option_id": f"{leg}:train:{train_id}",
        "leg": leg,
        "item_type": "train",
        "summary": summary,
        "train_id": train_id,
        "price": price,
        "raw": item,
    }


def _hotel_item_to_option(leg: str, item: dict, idx: int) -> dict:
    """把 TripSim search_hotels 返回的 item 转成 option dict。"""
    hotel_id = item.get("hotel_id")
    name = item.get("hotel_name", "")
    star = item.get("star_rating")
    score = item.get("rating_score")
    price = item.get("min_price")
    summary = f"{name} {star}★ 评分{score} ¥{price}" if price else f"{name} {star}★ 评分{score}"
    return {
        "option_id": f"{leg}:hotel:{hotel_id}",
        "leg": leg,
        "item_type": "hotel",
        "summary": summary,
        "hotel_id": hotel_id,
        "price": price,
        "raw": item,
    }


def _aggregate_options(plan: Plan, read_step_results: list[dict]) -> tuple[list[dict], list[dict]]:
    """从 plan.steps + read_step_results 提取候选项，按 leg 分组。

    返回 (options, leg_summaries)：
    - options: 扁平候选项列表，每项含 option_id/leg/item_type/summary/raw
    - leg_summaries: 每个 leg 一行摘要（按 plan.steps 中 leg 出现顺序）

    兜底：当 plan.steps[i].leg 缺失时（如 LLM 未按 prompt 填 leg），
    按 capability + action 顺序推断 leg 名，避免 read_step_results 被全部跳过、
    前端拿到空 options 显示「无可选方案」。
    """
    options: list[dict] = []
    legs_order: list[str] = []
    legs_count: dict[str, int] = {}
    legs_empty: dict[str, bool] = {}
    # 修 #4a：记录每个 leg 的所有 items（仅 completed 且 items 非空），
    # 用于 leg_summary 末尾检测 multi_airports（同一 city 下出现 ≥2 个 airport）
    legs_items: dict[str, list[dict]] = {}

    # 用 step_id 索引 → step.leg + step.action（StepResult 不含 action，需回查 plan）
    step_meta: dict[str, tuple[str, str]] = {
        s.id: ((s.leg or ""), s.action) for s in plan.steps
    }

    # 兜底：plan.steps[i].leg 为空时，按 capability + action 顺序推断 leg 名。
    # 解析 plan.goal 中嵌入的 [skill: book_xxx] 标记（ota-coordinator chat/plan 端点构造）。
    # LEG_ORDER_BY_CAPABILITY 定义各 capability 下 read step 的 leg 推断顺序：
    # - book_trip：search_flights(去程) + search_hotels(酒店) + search_flights/trains(回程)
    # - book_flight / book_train：单腿 search
    # - book_hotel：单腿 search_hotels
    leg_filler = _LegFiller(plan.goal or "")
    for s in plan.steps:
        if s.mode == "read" and not s.leg:
            inferred = leg_filler.next_leg(s.action)
            if inferred:
                step_meta[s.id] = (inferred, s.action)

    for r in read_step_results:
        leg, action = step_meta.get(r.step_id, ("", ""))
        if not leg:
            continue
        # 只取真正成功的 read 步骤；failed / input_required / skipped 都跳过
        if r.status != "completed":
            continue
        data = (r.data or {}).get("data") if isinstance(r.data, dict) else None
        if not isinstance(data, dict):
            continue
        items = data.get("items") or []

        if leg not in legs_order:
            legs_order.append(leg)

        if not items:
            # 空 leg 也写入 leg_summary（status=empty），让用户看到「该 leg 无数据」
            # 而不是「系统漏了这条 leg」。
            legs_empty[leg] = True
            continue

        legs_empty[leg] = False
        legs_count[leg] = legs_count.get(leg, 0) + len(items[:_MAX_OPTIONS_PER_LEG])
        # 修 #4a：仅 flight leg 收集 items 用于 multi_airport 检测
        if action == "search_flights":
            legs_items.setdefault(leg, []).extend(items)

        # 决定 item 转换器（按 A2A action 分派）
        if action == "search_flights":
            converter = _flight_item_to_option
        elif action == "search_trains":
            converter = _train_item_to_option
        elif action == "search_hotels":
            converter = _hotel_item_to_option
        else:
            converter = None
        if converter is None:
            continue

        for i, item in enumerate(items[:_MAX_OPTIONS_PER_LEG]):
            options.append(converter(leg, item, i))

    leg_summaries = []
    for leg in legs_order:
        if legs_empty.get(leg, False):
            leg_summaries.append({
                "leg": leg,
                "summary": _summarize_empty_leg(leg),
                "status": "empty",
                # 修 #4a：空 leg 也填 multi_airports（保持字段一致），前端按 status 决定是否渲染
                "multi_airports": [],
            })
        else:
            leg_summaries.append({
                "leg": leg,
                "summary": _summarize_leg(leg, legs_count.get(leg, 0)),
                "status": "ok",
                # 修 #4a：仅 flight leg 有 multi_airports（hotel/train 永远是空 list）
                "multi_airports": _detect_multi_airports(legs_items.get(leg, [])),
            })
    return options, leg_summaries


class ConfirmRequest(BaseModel):
    """阶段 2：/confirm 端点请求（按 request_id 执行 WRITE 步骤）。"""
    request_id: str
    # 客户端 overrides（按 step.id 覆盖 params）
    overrides: dict[str, dict] | None = None
    # per-leg option_id 选择（{leg: option_id}）——前端新路径，
    # 与 overrides 同时存在时 selected_options 优先；解析后回填到 create_*_order 的 params。
    selected_options: dict[str, str] | None = None
    # 旧路径：option_id 列表（向后兼容）
    selected_option_ids: list[str] | None = None


class ConfirmResponse(BaseModel):
    """阶段 2：/confirm 端点响应（WRITE 执行结果，合并 read 步骤）。"""
    request_id: str
    trace_id: str
    overall_status: Literal["completed", "partial", "failed", "replayed"] = "completed"
    step_results: list[dict] = []
    plan: dict | None = None
    message: str | None = None


# ─────────────────────────── Registry 客户端 ───────────────────────────

class RegistryClient:
    """精简 Registry 客户端：仅查询与 self-register/heartbeat。"""

    def __init__(self, base_url: str, jwt: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self._headers: dict[str, str] = {"Content-Type": "application/json"}
        if jwt:
            self._headers["Authorization"] = jwt if jwt.lower().startswith("bearer ") else f"Bearer {jwt}"

    async def list(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.get(self.base_url, headers=self._headers)
            if resp.status_code != 200:
                raise RuntimeError(f"Registry list 失败: HTTP {resp.status_code}")
            body = resp.json()
            return (body or {}).get("data") or []

    async def register(self, card: AgentCard) -> bool:
        # admin 端点是 /register（POST body 是 AgentCard）
        url = f"{self.base_url}/register"
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.post(url, json=card.model_dump(exclude_none=True), headers=self._headers)
            return resp.status_code == 200

    async def heartbeat(self, agent_id: str) -> bool:
        url = f"{self.base_url}/{agent_id}/heartbeat"
        async with httpx.AsyncClient(timeout=10) as c:
            resp = await c.post(url, headers=self._headers)
            return resp.status_code == 200


# ─────────────────────────── 自注册 AgentCard ───────────────────────────

def _self_agent_card() -> AgentCard:
    """ota-coordinator 自身的 AgentCard（注册到 Registry）"""
    return AgentCard(
        agent_id=SELF_AGENT_ID,
        name="OTA Coordinator",
        description="差旅申请 / 行程规划 / 订票订酒店统一入口，调用 planner-agent 拆解为 A2A 任务序列并串行 dispatch 到 worker agent。",
        version="1.0.0",
        url=SELF_AGENT_URL,
        capabilities=[
            {"name": "capabilities/list_ota_capabilities",
             "description": "列出 ota-coordinator 业务能力白名单",
             "required_params": []},
            {"name": "capabilities/chat",
             "description": "主入口：用户文本 → 业务路由 → planner-agent → 编排",
             "required_params": ["user_input"]},
        ],
        skills=["ota-orchestration", "trip-planning", "langgraph"],
        authentication={"type": "jwt", "scopes": ["user"]},
        metadata={"role": "coordinator"},
    )


async def _heartbeat_loop(registry: RegistryClient, agent_id: str, interval: int = 30) -> None:
    """周期心跳守护：每 interval 秒向 Registry 续期一次，保持 active。"""
    while True:
        await asyncio.sleep(interval)
        try:
            await registry.heartbeat(agent_id)
        except Exception as e:
            logger.warning(f"心跳失败（忽略）: {e}")


# ─────────────────────────── Lifespan ───────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动 / 关闭钩子"""
    registry = RegistryClient(REGISTRY_URL, jwt=SELF_JWT or None)
    resolver = AgentCardResolver()
    dispatcher = A2ADispatcher(jwt=None, trace_id=new_trace_id(), user_agent=SELF_AGENT_ID)
    orchestrator = OtaOrchestrator(dispatcher)

    # 1. 从 Registry 加载 agent 列表
    try:
        cards = await registry.list()
        n = resolver.load(cards)
        logger.info(f"已加载 Registry: {n} 个 agent")
    except Exception as e:
        logger.warning(f"Registry 加载失败（继续启动）: {e}")

    dispatcher.bind_resolver(resolver)
    app.state.resolver = resolver
    app.state.dispatcher = dispatcher
    app.state.orchestrator = orchestrator
    app.state.registry = registry

    # 1.5 初始化 Redis plan store（阶段 2：/plan /confirm 中间态）
    # 失败时降级：/plan /confirm 返回 503，/chat 仍可用
    try:
        await init_redis_pool()
        app.state.plan_store = PlanStore(get_pool())
    except RuntimeError as e:
        logger.warning(f"Redis 初始化失败（/plan /confirm 降级）: {e}")
        app.state.plan_store = None

    # 2. 自注册 + 周期心跳守护（保持 effective_status=active）
    try:
        ok = await registry.register(_self_agent_card())
        logger.info(f"自注册结果: {ok}")
    except Exception as e:
        logger.warning(f"自注册失败（继续运行）: {e}")

    heartbeat_task = asyncio.create_task(_heartbeat_loop(registry, SELF_AGENT_ID))

    try:
        yield
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        await close_redis_pool()
        await dispatcher.close()


# ─────────────────────────── FastAPI app ───────────────────────────

app = FastAPI(title="ota-coordinator", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "ota-coordinator"}


@app.get("/api/v1/capabilities")
async def list_capabilities():
    """业务能力白名单（前端展示 / 调试）"""
    return {"status": "ok", "data": capability_router.list_capabilities()}


@app.post("/api/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request):
    """主入口：用户文本 → 业务路由 → planner-agent generate_plan → 编排 → 聚合。"""
    trace_id = extract_trace_id(request) or new_trace_id()
    jwt = extract_jwt(request)
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    dispatcher.set_trace_context(trace_id, correlation_id=req.session_id)

    # 1. 业务能力路由（上游已识别能力时按 ID 直取，否则关键词路由）
    cap = capability_router.get(req.capability_id) if req.capability_id else None
    if cap is None:
        cap = capability_router.route(req.user_input)
    if cap is None:
        return ChatResponse(
            goal=req.user_input,
            capability_id=None,
            overall_status="rejected",
            step_results=[],
            trace_id=trace_id,
            plan=None,
        )

    # 2. 构造传给 planner-agent 的 goal（带 planner_skill + 用户上下文）
    extracted_params = user_input_extractor.extract(cap, req.user_input)

    # 2.5 必填信息校验：城市/站点等无法缺省的字段缺失时，直接返回结构化补充提示，
    #     前端用 missing_fields 列表渲染「还缺什么」并用 extracted_params 预填表单。
    missing = user_input_extractor.missing_required_inputs(cap, extracted_params)
    if missing:
        missing_fields = [
            {
                "field": f,
                "label": FIELD_LABELS.get(f, f),
                "current_value": extracted_params.get(f),
            }
            for f in missing
        ]
        labels = "、".join(item["label"] for item in missing_fields)
        return ChatResponse(
            goal=req.user_input,
            capability_id=cap.capability_id,
            overall_status="rejected",
            step_results=[],
            trace_id=trace_id,
            plan=None,
            message=f"请补充：{labels}",
            missing_fields=missing_fields,
            extracted_params=extracted_params,
        )

    user_input = req.user_input
    goal = (
        f"{req.user_input}\n"
        f"[capability: {cap.capability_id}]\n"
        f"[skill: {cap.planner_skill}]\n"
        f"[extracted_params: {extracted_params}]"
    )

    # 3. 调 planner-agent generate_plan
    try:
        plan_task = await dispatcher.call_planner(
            skill="generate_plan",
            params={
                "goal": goal,
                "context": {"user_input": user_input, "extracted_params": extracted_params},
                "user_constraints": req.user_constraints or {},
            },
            task_id=f"chat-{trace_id[:8]}",
        )
    except A2AAgentNotFound as e:
        raise HTTPException(status_code=503, detail=f"planner-agent 不可达: {e}")
    except A2AError as e:
        raise HTTPException(status_code=502, detail=f"planner-agent 错误: {e.message}")

    # 4. 从 planner-agent artifact 提取 Plan
    plan_dict = _extract_plan_from_task(plan_task)
    if not plan_dict:
        raise HTTPException(status_code=502, detail="planner-agent 返回的 Task 不含 Plan")
    plan: Plan = plan_from_dict(plan_dict)

    # 5. 编排：拓扑序 dispatch 到 worker agent
    result = await orchestrator.run_plan(plan)

    return ChatResponse(
        goal=plan.goal,
        capability_id=cap.capability_id,
        overall_status=result.overall_status,
        step_results=[r.to_dict() for r in result.step_results],
        trace_id=trace_id,
        plan=plan.model_dump(exclude_none=True),
    )


@app.post("/api/v1/orchestrate")
async def orchestrate(req: OrchestrateRequest, request: Request):
    """直接接收 Plan（绕过 planner-agent），用于调试 / 复用编排器。"""
    trace_id = extract_trace_id(request) or new_trace_id()
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    dispatcher.set_trace_context(trace_id)
    plan: Plan = plan_from_dict(req.plan)
    result = await orchestrator.run_plan(plan)
    return {"status": "ok", "data": result.to_dict(), "trace_id": trace_id}


@app.post("/api/v1/plan", response_model=PlanResponse)
async def create_plan(req: PlanRequest, request: Request):
    """阶段 2：只跑 READ 步骤，生成行程方案预览，返回 request_id 供 confirm 使用。

    与 /chat 的区别：/chat 全量执行（含 WRITE），本端点只执行 read（search/compare），
    把 WRITE 步骤作为 pending_write_steps 返回，等用户确认后再调 /confirm。
    """
    trace_id = extract_trace_id(request) or new_trace_id()
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    plan_store: PlanStore | None = request.app.state.plan_store
    dispatcher.set_trace_context(trace_id, correlation_id=req.session_id)

    # 1. 业务能力路由
    cap = capability_router.get(req.capability_id) if req.capability_id else None
    if cap is None:
        cap = capability_router.route(req.user_input)
    if cap is None:
        return PlanResponse(
            request_id="", goal=req.user_input, capability_id=None,
            trace_id=trace_id, overall_status="rejected",
        )

    # 2. 参数抽取 + 必填校验
    extracted_params = user_input_extractor.extract(cap, req.user_input)
    missing = user_input_extractor.missing_required_inputs(cap, extracted_params)
    if missing:
        missing_fields = [
            {"field": f, "label": FIELD_LABELS.get(f, f), "current_value": extracted_params.get(f)}
            for f in missing
        ]
        labels = "、".join(item["label"] for item in missing_fields)
        return PlanResponse(
            request_id="", goal=req.user_input, capability_id=cap.capability_id,
            trace_id=trace_id, overall_status="rejected",
            message=f"请补充：{labels}", missing_fields=missing_fields,
            extracted_params=extracted_params,
        )

    # 3. 调 planner-agent generate_plan
    goal = (
        f"{req.user_input}\n"
        f"[capability: {cap.capability_id}]\n"
        f"[skill: {cap.planner_skill}]\n"
        f"[extracted_params: {extracted_params}]"
    )
    try:
        plan_task = await dispatcher.call_planner(
            skill="generate_plan",
            params={
                "goal": goal,
                "context": {"user_input": req.user_input, "extracted_params": extracted_params},
                "user_constraints": req.user_constraints or {},
            },
            task_id=f"plan-{trace_id[:8]}",
        )
    except A2AAgentNotFound as e:
        raise HTTPException(status_code=503, detail=f"planner-agent 不可达: {e}")
    except A2AError as e:
        raise HTTPException(status_code=502, detail=f"planner-agent 错误: {e.message}")

    plan_dict = _extract_plan_from_task(plan_task)
    if not plan_dict:
        raise HTTPException(status_code=502, detail="planner-agent 返回的 Task 不含 Plan")
    plan: Plan = plan_from_dict(plan_dict)

    # 阶段 4：per-leg plan 模式只跑该 leg 的 read step，其他 leg 的 read step 过滤掉。
    # write 步骤保留（mode_filter="read" 会跳过）；不修改 plan 引用以避免污染调用方。
    if req.leg:
        filtered_steps = [
            s for s in plan.steps
            if s.mode != "read" or s.leg == req.leg
        ]
        plan = Plan(goal=plan.goal, steps=filtered_steps)
        logger.info(
            "plan 阶段 per-leg 过滤: capability=%s leg=%s steps=%d→%d",
            cap.capability_id, req.leg, len(plan_dict.get("steps") or []), len(filtered_steps),
        )

    # 4. 只跑 READ 步骤（search/compare）
    result = await orchestrator.run_plan(plan, mode_filter="read")

    # 4.5 从 READ 结果聚合候选项（按 leg 分组）+ 段摘要，前端确认卡片用
    options, leg_summaries = _aggregate_options(plan, result.step_results)

    # 5. 落 Redis（pending_confirm）
    if plan_store is None:
        raise HTTPException(status_code=503, detail="plan store 不可用（Redis 未就绪）")
    request_id = new_trace_id()
    payload = {
        "request_id": request_id,
        "trace_id": trace_id,
        "capability_id": cap.capability_id,
        "plan": plan.model_dump(exclude_none=True),
        "read_step_results": [r.to_dict() for r in result.step_results],
        "extracted_params": extracted_params,
        "user_constraints": req.user_constraints or {},
        "options": options,
        "leg_summaries": leg_summaries,
        "status": STATUS_PENDING_CONFIRM,
    }
    await plan_store.save(request_id, payload)

    # 6. 返回
    pending = [
        PlanStepView(
            id=s.id, agent_id=s.agent_id, action=s.action, mode=s.mode,
            params=s.params, after=s.after, rationale=s.rationale,
        )
        for s in plan.steps if s.mode == "write"
    ]
    overall = {
        "completed": "read_only_completed",
        "partial": "read_only_partial",
        "failed": "rejected",
    }.get(result.overall_status, "rejected")
    return PlanResponse(
        request_id=request_id,
        goal=plan.goal,
        capability_id=cap.capability_id,
        trace_id=trace_id,
        plan=plan.model_dump(exclude_none=True),
        read_step_results=[r.to_dict() for r in result.step_results],
        pending_write_steps=pending,
        overall_status=overall,
        options=options,
        leg_summaries=leg_summaries,
    )


@app.post("/api/v1/confirm", response_model=ConfirmResponse)
async def confirm_plan(req: ConfirmRequest, request: Request):
    """阶段 2：按 request_id 取回 Plan，仅执行 WRITE 步骤（真正下单）。

    幂等：同 request_id 已完成时直接返回原结果（replayed），不重复下单。
    """
    trace_id = extract_trace_id(request) or new_trace_id()
    dispatcher: A2ADispatcher = request.app.state.dispatcher
    orchestrator: OtaOrchestrator = request.app.state.orchestrator
    plan_store: PlanStore | None = request.app.state.plan_store

    if plan_store is None:
        raise HTTPException(status_code=503, detail="plan store 不可用（Redis 未就绪）")

    # 1. 读 Redis
    payload = await plan_store.load(req.request_id)
    if payload is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "TASK_NOT_FOUND", "message": "request_id 不存在或已过期", "request_id": req.request_id},
        )

    # 2. 幂等重放
    if payload.get("status") == STATUS_COMPLETED:
        replay = payload.get("result") or {}
        return ConfirmResponse(
            request_id=req.request_id,
            trace_id=payload.get("trace_id") or trace_id,
            overall_status="replayed",
            step_results=replay.get("step_results", []),
            plan=payload.get("plan"),
            message="request_id 已完成，返回原结果（幂等重放）",
        )

    # 3. 还原 Plan + 应用 overrides
    plan: Plan = plan_from_dict(payload["plan"])

    # 3.1 把 per-leg selected_options 翻译成 step.overrides
    # 语义：option_id 形如 "{leg}:{item_type}:{item_id}"（_aggregate_options 生成的格式）；
    #       把 leg 对应 create_*_order step 的 params 回填 flight_id / hotel_id / train_id。
    effective_overrides: dict[str, dict] = dict(req.overrides or {})
    if req.selected_options:
        for leg, option_id in req.selected_options.items():
            if not option_id or ":" not in option_id:
                continue
            parts = option_id.split(":")
            if len(parts) < 3:
                continue
            _, item_type, item_id = parts[0], parts[1], parts[2]
            # item_type → create step 的 product id 字段
            id_field = {
                "flight": "flight_id",
                "train": "train_id",
                "hotel": "hotel_id",
            }.get(item_type)
            if id_field is None:
                continue
            # 找到该 leg 对应的 create_*_order step（mode=write 且 leg=leg）
            for step in plan.steps:
                if step.mode == "write" and step.leg == leg and "create_" in step.action:
                    existing = effective_overrides.get(step.id, {})
                    existing[id_field] = item_id
                    effective_overrides[step.id] = existing

    if effective_overrides:
        for step in plan.steps:
            if step.id in effective_overrides:
                step.params = {**step.params, **effective_overrides[step.id]}

    # 4. 续上原 trace_id，保持审计可追溯
    dispatcher.set_trace_context(payload.get("trace_id") or trace_id, correlation_id=req.request_id)

    # 5. 只跑 WRITE 步骤
    result = await orchestrator.run_plan(plan, mode_filter="write")

    # 6. 标记完成（短 TTL，仅用于幂等重放）
    await plan_store.mark_completed(req.request_id, {
        "step_results": [r.to_dict() for r in result.step_results],
        "overall_status": result.overall_status,
    })

    # 7. 合并 read + write 结果完整返回
    all_steps = (payload.get("read_step_results") or []) + [r.to_dict() for r in result.step_results]
    return ConfirmResponse(
        request_id=req.request_id,
        trace_id=payload.get("trace_id") or trace_id,
        overall_status=result.overall_status,
        step_results=all_steps,
        plan=plan.model_dump(exclude_none=True),
    )


# ─────────────────────────── 工具方法 ───────────────────────────

def _extract_plan_from_task(task) -> dict | None:
    """从 planner-agent 返回的 Task 中提取 Plan dict（artifacts[0].parts[0].data）"""
    for art in task.artifacts or []:
        for part in art.parts or []:
            data = getattr(part, "data", None) if hasattr(part, "type") else part.get("data")
            if data:
                return data
    return None


__all__ = ["app", "lifespan"]