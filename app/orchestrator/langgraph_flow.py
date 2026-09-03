"""LangGraph 编排流程

将 Orchestrator 的线性 if/elif 流程重写为 LangGraph 图结构。
图节点严格区分「LLM节点」与「确定性代码节点」：

- 确定性节点（零 LLM 成本）：安全检查、消息存储、意图分类（规则）、路由、历史保存、记忆抽取
- LLM 节点：data_node（NL→SQL）、conversation_node（对话/闲聊）、knowledge_node（回答生成）、
  report_node（模板未命中兜底）、write_node（参数抽取）

设计文档 §2.2「确定性优先」：路由/风控/重试判断一律用确定性代码，LLM 只负责
自然语言理解与生成。
"""

import contextvars
import json
import logging
import re
from datetime import datetime
from typing import TypedDict, Any

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from app.security.prompt_guard import prompt_guard
from app.security.circuit_breaker import circuit_breaker_manager
from app.security.audit import audit_logger
from app.memory import session_memory
from app.memory import ota_draft_memory
from app.memory.task_memory import task_memory
from app.memory.extractor import memory_extractor
from app.memory.user_memory import user_memory
from app.agent.llm_client import chat_with_stream
from app.orchestrator.planner import planner, extract_task_title
from app.orchestrator.capability_schema import CapabilityRequest, CapabilityResult
from app.orchestrator.capability_registry import registry
from app.orchestrator.execution_trace import execution_trace_event
from app.tools.follow_up_router import should_reuse_result, compose_reuse_reply
from app.tools.time_tool import TimeTool
from app.tools.weather_tool import WeatherTool
from app.agents.data_agent import DataAgent
from app.agents.write_agent import WriteAgent
from app.agents.knowledge_agent import KnowledgeAgent
from app.agents.report_agent import ReportAgent
from app.tasks.planner import parse_plan_input, split_today, split_month, split_year
from app.tasks.service import get_workday_sets, create_task
from app.policy.engine import evaluate_policy, PolicyDecision
from app.services.permission_snapshot_service import permission_snapshot_service, PermissionSnapshot
from app.orchestrator.trip_orchestrator import TripOrchestrator
from app.services.trip_context_repository import (
    load_trip_context,
    update_workflow_state,
    mark_task_done as repo_mark_task_done,
    record_order as repo_record_order,
    update_trip_context as repo_update_trip_context,
)

logger = logging.getLogger(__name__)

# 进度/流式回调通过 ContextVar 传递（而非塞进 state）。
# 原因：加入 checkpointer 后，state 需可序列化；回调是函数，无法序列化。
# 编排器（orchestrator.process）在 ainvoke 前设置，节点内部读取。
_progress_callback_var: contextvars.ContextVar = contextvars.ContextVar(
    "progress_callback", default=None
)
_stream_callback_var: contextvars.ContextVar = contextvars.ContextVar(
    "stream_callback", default=None
)


def set_callbacks(progress_callback=None, stream_callback=None) -> None:
    """设置本轮编排使用的回调（供节点通过 ContextVar 读取）。"""
    _progress_callback_var.set(progress_callback)
    _stream_callback_var.set(stream_callback)


def _snapshot_to_dict(snapshot) -> dict:
    """把权限快照转成可序列化 dict（checkpointer 要求 state 可 JSON 序列化）。

    显式按字段提取而非 dataclasses.asdict，兼容测试里用 SimpleNamespace 构造的假快照。
    """
    return {
        "user_id": snapshot.user_id,
        "username": snapshot.username,
        "real_name": snapshot.real_name,
        "is_super_admin": snapshot.is_super_admin,
        "roles": snapshot.roles,
        "permission_codes": snapshot.permission_codes,
        "warehouse_ids": snapshot.warehouse_ids,
        "region_ids": snapshot.region_ids,
        "customer_ids": snapshot.customer_ids,
        "product_ids": snapshot.product_ids,
    }


def _snapshot_from_state(state: dict):
    """从 state 取回权限快照；dict 形态重建为 PermissionSnapshot，非 dict 原样返回。"""
    raw = state.get("permission_snapshot")
    if raw is None or not isinstance(raw, dict):
        return raw
    return PermissionSnapshot(**raw)


class AgentState(TypedDict, total=False):
    """LangGraph 全链路状态"""
    user_input: str
    session_id: str
    user_id: int
    tenant_id: int
    intent: str          # 前端直达意图（query/create/...）或规则引擎结果
    capability_request: dict  # 经白名单校验的业务能力请求
    messages: list[dict]
    context: dict
    result: dict
    task_id: str
    trace_id: str
    agent_name: str
    error: str
    user_permissions: dict   # 数据范围权限（ABAC）
    user_info: dict          # 用户完整信息（roles/is_super_admin，供 RBAC 判定）
    permission_snapshot: Any # 能力执行时读取的实时权限快照
    confirm: bool            # 二次确认标记
    confirmation_request_id: str # 待确认差旅预览请求 ID
    selected_option_ids: list[str] # 用户选中的 OTA option_id 列表（confirm 时透传，旧路径）
    selected_options: dict[str, str] # 用户按 leg 分组选中的 option dict（confirm 时透传，新路径）
    requires_planning: bool  # 是否走多任务规划路径
    plan: dict               # Plan IR（任务计划）
    plan_results: list[dict] # 各子任务执行结果


async def _emit_progress(
    state: AgentState, *, node: str, action: str, detail: str = "", status: str = "completed",
    input=None, output=None, target: str | None = None,
    duration_ms: int | None = None, error: dict | None = None,
) -> None:
    """发送真实执行链路事件（如果配置了进度回调）。"""
    callback = _progress_callback_var.get()
    if callback is None:
        return
    try:
        await callback(execution_trace_event(
            node=node, action=action, detail=detail, status=status,
            input=input, output=output, target=target,
            duration_ms=duration_ms, error=error,
        ))
    except Exception as e:
        logger.warning(f"进度事件发送失败: {e}")


def _with_progress(_message: str, node):
    """保留图节点包装入口；事件仅由真实分支在完成后发送。"""
    async def wrapped(state: AgentState) -> dict:
        return await node(state)
    return wrapped


# OTA 业务能力 → 关键词集合（小写匹配）。关键词集合保持极简，避免误命中。
# 主能力（book_trip）先于子能力（book_flight / book_train / book_hotel），确保「出差/行程」优先路由到 trip。
_OTA_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("book_trip",   ("出差", "行程", "差旅", "商务出行")),
    ("book_flight", ("机票", "航班", "订票", "飞机")),
    ("book_train",  ("火车", "高铁", "动车", "列车")),
    ("book_hotel",  ("酒店", "住宿", "宾馆")),
)

# 「差旅申请」与「直接订票」是两个业务方向：差旅申请（create_business_trip_request，
# 需 reason 事由、走审批流）与 OTA 直接订票（book_trip）不应被关键词兜底混为一谈。
# 当 book_trip 关键词命中且同时出现这些申请语义信号词时，不做 OTA 兜底，
# 返回 None 交由 LLM 识别为 create_business_trip_request。
_TRIP_APPLICATION_SIGNALS: tuple[str, ...] = ("申请", "审批", "报批", "事由")


# OTA 业务能力 → 必填字段 → 中文标签。用于把 missing_fields 转成用户可读的中文提示。
# 阶段 4：商旅连续任务的 leg 顺序（per-leg plan 阶段按此顺序循环挂起）
_LEG_PLAN_ORDER: tuple[str, ...] = ("departure", "hotel", "return")


_OTA_REQUIRED_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "book_flight": (("from_city", "出发城市"), ("to_city", "目的地城市"), ("date", "出发日期")),
    "book_train":  (("from_station", "出发站"), ("to_station", "到达站"), ("date", "出发日期")),
    "book_hotel":  (("city", "城市"), ("check_in", "入住日期"), ("check_out", "离店日期")),
    "book_trip":   (("from_city", "出发城市"), ("to_city", "目的地城市"),
                    ("depart_date", "出发日期"), ("return_date", "返程日期")),
}


def _match_ota_keyword(user_input: str) -> str | None:
    """根据用户输入关键词命中 OTA 业务能力；无命中返回 None。

    用于 LLM 不可用/识别失败时的关键词兜底路由，让「北京出差规划行程」
    这类口语化输入仍能进入 ota-coordinator。具体参数（城市/日期）由
    ota-coordinator 的 UserInputExtractor 负责抽取。

    「差旅申请」是独立方向：book_trip 关键词命中但含申请语义信号词时
    （如「我的差旅申请」「出差审批」），不拦截，返回 None 交 LLM 识别为
    create_business_trip_request，避免把申请流程误路由到直接订票。
    """
    if not user_input:
        return None
    text = user_input.lower()
    for capability, keywords in _OTA_KEYWORDS:
        if any(kw in text for kw in keywords):
            if capability == "book_trip" and any(sig in text for sig in _TRIP_APPLICATION_SIGNALS):
                return None
            return capability
    return None


def _missing_fields(capability: str, entities: dict) -> list[dict]:
    """通用：从 registry 计算缺失字段，返回 [{field, label}] 结构化列表。

    Phase 2 通用化：不再依赖 _OTA_REQUIRED_FIELDS 硬编码；OTA 4 能力 + 5 个写单据 +
    未来新增能力（只要声明 required_entities + field_labels）都走这条路径。
    label 来自 CapabilityDefinition.field_labels；缺失时 fallback 到 field 名。
    """
    definition = registry.get(capability)
    if definition is None or not definition.field_labels:
        return []
    return [
        {"field": field, "label": definition.field_labels.get(field, field)}
        for field in definition.required_entities
        if not str(entities.get(field, "") or "").strip()
    ]


# 保留旧名作 alias，向后兼容现有调用方 / 旧测试。新代码请用 _missing_fields。
_ota_missing_fields = _missing_fields


def _looks_like_field_fill(user_input: str) -> bool:
    """判断用户输入是否像「补字段」语义：短、不含 OTA 关键词、不含问号。

    判据（保守优先，避免误吞新需求）：
    - 1 ≤ 字符数 ≤ 30（避免整段文本被误吞）
    - 不命中任何 OTA 关键词
    - 不以「？」/「?」结尾（避免追问）
    """
    text = (user_input or "").strip()
    if not text or len(text) > 30:
        return False
    if text.endswith("？") or text.endswith("?"):
        return False
    return _match_ota_keyword(text) is None


async def _emit_trip_saga_event(trip_id: str, event: dict) -> None:
    """阶段 4：把 LangGraph 节点事件翻译成 Saga 推进事件。

    - 通过 TripOrchestrator.advance(trip_id, event) 推 workflow_state；
    - 失败 / 异常仅记录，不阻塞主流程（与 OTA / 业务执行解耦）。
    """
    try:
        orchestrator = TripOrchestrator(_LangGraphRepoAdapter())
        await orchestrator.advance(trip_id, event)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "_emit_trip_saga_event: 推进失败（非致命） trip_id=%s event=%s err=%s",
            trip_id, event.get("type"), exc,
        )


class _LangGraphRepoAdapter:
    """LangGraph 上下文内的 TripOrchestrator 仓储适配器（模块级函数 → 方法）。"""

    async def load_trip_context(self, trip_id: str):
        return await load_trip_context(trip_id)

    async def update_workflow_state(self, trip_id: str, new_state: str) -> bool:
        return await update_workflow_state(trip_id, new_state)

    async def mark_task_done(self, trip_id: str, task_id: str,
                             status: str, result_data=None) -> bool:
        return await repo_mark_task_done(trip_id, task_id, status, result_data)

    async def record_order(self, trip_id: str, order, detail=None) -> None:
        await repo_record_order(trip_id, order, detail)

    async def update_trip_context(self, trip_id: str, ctx) -> bool:
        return await repo_update_trip_context(trip_id, ctx)


def _compose_user_input_from_draft(draft: dict, fallback: str) -> str:
    """把 Redis 草稿里的已填 entities 合成完整自然语言句子。

    给 ota-coordinator 一次抽取到位：避免每轮都丢回「请补充 XX」循环。
    句式：「<业务关键词>：<城市>→<城市>，<出发日期> 出发，<返程日期> 返程」之类。

    Phase 2 通用化：仅 OTA 能力（book_*）有特定拼句模式；其他 capability（5 个写单据 +
    未来新增）直接返回 fallback —— 让下游 handler（如 WriteAgent）从 entities 自行抽取。
    """
    capability = draft.get("capability") or ""
    entities = draft.get("entities") or {}
    # 按 OTA 能力的常见模式拼句；不支持的能力直接返回 fallback（让 ota-coordinator 兜底）。
    label_map = {field: label for field, label in _OTA_REQUIRED_FIELDS.get(capability, ())}
    parts: list[str] = []
    if capability == "book_trip":
        parts.append(f"{entities.get('from_city', '?')}到{entities.get('to_city', '?')}出差")
        if entities.get("depart_date"):
            parts.append(f"{entities['depart_date']} 出发")
        if entities.get("return_date"):
            parts.append(f"{entities['return_date']} 返程")
        text = "，".join(parts)
        return text or fallback
    if capability == "book_flight":
        parts.append(f"{entities.get('from_city', '?')}到{entities.get('to_city', '?')}")
        if entities.get("date"):
            parts.append(f"{entities['date']} 出发")
        text = "，".join(parts)
        return text or fallback
    if capability == "book_train":
        parts.append(f"{entities.get('from_station', '?')}到{entities.get('to_station', '?')}")
        if entities.get("date"):
            parts.append(f"{entities['date']} 出发")
        text = "，".join(parts)
        return text or fallback
    if capability == "book_hotel":
        parts.append(f"{entities.get('city', '?')}酒店")
        if entities.get("check_in"):
            parts.append(f"{entities['check_in']} 入住")
        if entities.get("check_out"):
            parts.append(f"{entities['check_out']} 离店")
        text = "，".join(parts)
        return text or fallback
    # 非 OTA capability（5 个写单据 + 未来新增）：返回 fallback 让下游 handler 处理。
    return fallback


def _is_in_langgraph_context() -> bool:
    """检测当前是否在 LangGraph 图栈内（interrupt() 仅在图栈内合法）。"""
    try:
        from langgraph.config import get_config
        get_config()
        return True
    except RuntimeError:
        return False


def _check_policy(action: str, state: AgentState) -> dict | None:
    """执行前统一权限判定（RBAC / 风险）

    返回 None 表示放行，可继续执行；否则返回拒绝结果，节点直接返回该结果。

    所有能力（读 query/report/knowledge、写 create/update）执行前都必须经此判定，
    杜绝「简单路径绕过 Policy Engine」的漏洞。

    Phase 3：在 LangGraph 图栈内时，命中 REQUIRE_CONFIRMATION 用 interrupt() 挂起等用户确认
    （policy_confirm 协议）；用户确认 → 放行；用户取消 → 返回 denied dict。
    不在图栈内（直接单元测试 / 旧调用方）→ 退回原 waiting_confirm dict 行为，保持向后兼容。
    """
    decision = evaluate_policy(action, state.get("user_info"))
    if decision == PolicyDecision.DENY:
        logger.warning(f"权限拦截: 拒绝执行 {action} (user={state.get('user_id')})")
        return {"status": "denied", "message": f"无权限执行 {action} 操作", "error_code": "PERMISSION_DENIED"}
    if decision == PolicyDecision.REQUIRE_CONFIRMATION:
        if not _is_in_langgraph_context():
            # 不在图栈内：退回原 waiting_confirm dict（旧测试 / 直接调用兼容）
            return {"status": "waiting_confirm",
                    "message": f"{action} 操作需要人工确认后执行",
                    "error_code": "REQUIRE_CONFIRMATION"}
        # 在图栈内：interrupt 挂起等用户确认（policy_confirm 协议）
        from app.services.approval_gateway import (
            build_waiting_payload,
            waiting_payload_to_interrupt_value,
        )
        payload = build_waiting_payload(
            "policy",
            {"action": action, "message": f"{action} 操作需要人工确认后执行"},
            state.get("trace_id"),
        )
        confirmation = interrupt(waiting_payload_to_interrupt_value(payload))
        if not confirmation:
            logger.warning(f"用户取消: {action} 操作被拒 (user={state.get('user_id')})")
            return {"status": "denied", "message": "用户取消操作",
                    "error_code": "POLICY_REJECTED", "trace_id": state.get("trace_id")}
        logger.info(f"用户确认: {action} 操作继续 (user={state.get('user_id')})")
        return None  # resume=True 放行
    return None


# Phase 3：写操作完成后调 approval_tool 建审批实例 → interrupt 等审批。
# 仅对金额敏感单据开审批；其余走 fast-path 不挂起。
_APPROVAL_REQUIRED_DOC_TYPES: dict[str, bool] = {
    "purchase_order": True,
    "sales_order": True,
    "stock_out_order": True,
    "expense_reimbursement": True,
}


async def _maybe_request_approval(state: AgentState, write_result: dict) -> dict:
    """write_node 末尾：写成功后若 doc_type 命中审批配置 → 建审批实例 → interrupt 等审批。

    resume="APPROVED" → approval_tool.approve；resume="REJECTED" → approval_tool.reject。
    不命中审批配置 / 创建失败 / 不在 LangGraph 图栈 → 原样返回 write_result，不阻塞主流程。
    """
    if write_result.get("status") != "ok":
        return write_result
    doc_type = write_result.get("doc_type")
    doc_id = write_result.get("doc_id")
    doc_no = write_result.get("doc_no")
    if not (doc_type and doc_id and doc_no):
        return write_result
    if not _APPROVAL_REQUIRED_DOC_TYPES.get(doc_type):
        return write_result

    from app.tools.approval_tool import approval_tool
    approval_raw = await approval_tool.create_approval(
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no,
        applicant_id=state.get("user_id", 0),
        tenant_id=state.get("tenant_id", 1),
        amount=write_result.get("amount", 0),
    )
    if approval_raw.get("status") != "ok":
        logger.warning(f"审批实例创建失败: {approval_raw.get('message')}")
        return write_result

    from app.services.approval_gateway import (
        build_waiting_payload,
        waiting_payload_to_interrupt_value,
    )
    payload = build_waiting_payload(
        "approval",
        {
            "approval_id": approval_raw.get("approval_id") or doc_id,
            "doc_type": doc_type,
            "doc_no": doc_no,
            "amount": write_result.get("amount", 0),
            "approval_level": approval_raw.get("approval_level"),
            "message": approval_raw.get("message"),
        },
        state.get("trace_id"),
    )
    if not _is_in_langgraph_context():
        # 不在图栈内：原样返回 write_result（兼容直接单元测试）
        return write_result
    resume_value = interrupt(waiting_payload_to_interrupt_value(payload))
    if resume_value == "APPROVED":
        await approval_tool.approve(
            approval_id=payload.approval_id,
            approver_id=state.get("user_id", 0),
        )
    elif resume_value == "REJECTED":
        await approval_tool.reject(
            approval_id=payload.approval_id,
            approver_id=state.get("user_id", 0),
        )
    return write_result


# ─────────────────────────── 确定性节点 ───────────────────────────

async def security_check(state: AgentState) -> dict:
    """安全检查（确定性）：Prompt 注入防护 + 输入清洗"""
    user_input = state["user_input"]
    safety_check = prompt_guard.check_input(user_input)
    if not safety_check["safe"]:
        await _emit_progress(
            state, node="security_check", action="输入安全检查未通过",
            detail=f"检测到风险类型：{'、'.join(safety_check['threats'])}；请求已在执行前拦截。",
            status="failed",
        )
        logger.warning(f"检测到注入威胁: {safety_check['threats']}")
        await audit_logger.log(
            "unsafe_input", str(state.get("user_id", "")),
            str(state.get("tenant_id", "")), {"input": user_input},
            risk_level="high", trace_id=state.get("trace_id"),
        )
        return {
            "result": {"status": "error", "message": "输入包含不安全内容", "error_code": "UNSAFE_INPUT"},
            "error": "unsafe_input",
        }
    sanitized = prompt_guard.sanitize_input(user_input)
    await _emit_progress(
        state, node="security_check", action="输入安全检查通过",
        detail="已完成注入规则检查并清洗输入；请求继续进入业务编排。",
    )
    return {"user_input": sanitized}


async def save_user_message(state: AgentState) -> dict:
    """保存用户消息到 Redis（确定性）"""
    await session_memory.add_message(state["session_id"], "user", state["user_input"])
    await _emit_progress(
        state, node="save_user_message", action="已写入本轮用户消息",
        detail="会话历史已更新，后续能力识别可使用本轮上下文。",
    )
    return {}


async def classify_intent(state: AgentState) -> dict:
    """识别业务能力；仅显式传入的兼容意图可绕过该协议。"""
    user_input = state.get("user_input", "") or ""
    session_id = state.get("session_id", "")
    logger.info("classify_intent: input=%r session=%r", user_input[:50], session_id)

    # OTA 关键词兜底：命中 OTA 关键词后，capability 用确定性命中值（更准）；
    # 但实体参数（城市/日期/相对日期"明天"等）仍由 planner.classify_capability 走 LLM 抽取。
    # Bug 3 修复：旧逻辑直接 entities={} 触发 need_input_node 4 字段全缺，
    # 因为 _ota_fill_loop 用空 entities 计算 missing_fields，永远 4 个全报缺。
    ota_capability = _match_ota_keyword(user_input)
    if ota_capability:
        # 新需求或显式 OTA 关键词：清旧草稿，避免串台
        if session_id:
            await ota_draft_memory.clear_draft(session_id)
        llm_request = await planner.classify_capability(
            user_input, state.get("messages"),
        )
        # LLM 抽取失败时降级为空 entities（_ota_fill_loop 多轮补参兜底）；
        # capability 仍用关键词命中值（不因 LLM 失败被覆盖为 need_input）。
        extracted = llm_request.entities if llm_request.capability != "need_input" else {}
        request = CapabilityRequest(capability=ota_capability, entities=extracted)
        await _emit_progress(
            state, node="classify_intent", action="OTA 关键词路由命中",
            detail=(
                f"用户输入命中 OTA 关键词 {ota_capability}，"
                f"LLM 已抽实体 {len(extracted)} 个字段。"
            ),
            input={"user_input": user_input, "session_id": session_id,
                   "session_has_draft": bool(await ota_draft_memory.load_draft(session_id)) if session_id else False},
            output={"capability": ota_capability, "entities": extracted,
                    "route": "ota_node", "draft_cleared": bool(session_id)},
        )
        return {"intent": "capability", "capability_request": request.model_dump()}

    # OTA 多轮补字段：用户输入很短且不含 OTA 关键词时，尝试把当前输入
    # 填到上一轮草稿的 missing_fields[0]。这样「明天去北京出差」→「深圳」→
    # 「北京」→「2026-09-01」→「2026-09-03」的多轮填空能被正确累积。
    if session_id and _looks_like_field_fill(user_input):
        merged = await ota_draft_memory.merge_field(session_id, user_input)
        if merged is not None:
            remaining = merged.get("missing_fields") or []
            if remaining:
                # 还有字段要填：直接 need_input_node，保留草稿供下轮继续
                request = CapabilityRequest(
                    capability=merged["capability"], entities=merged["entities"],
                )
                req_data = request.model_dump()
                # missing_fields 是 property，model_dump 不输出；手动注入让 need_input_node 用
                req_data["missing_fields"] = [item["field"] for item in remaining]
                await _emit_progress(
                    state, node="classify_intent", action="OTA 草稿补字段（未完成）",
                    detail=(
                        f"会话 {session_id} 草稿已填字段：{list(merged['entities'].keys())}；"
                        f"剩余待填：{'、'.join(item['label'] for item in remaining)}。"
                    ),
                    input={"user_input": user_input, "session_id": session_id},
                    output={"capability": merged["capability"],
                            "filled_fields": list(merged["entities"].keys()),
                            "filled_values": merged["entities"],
                            "remaining": [item["field"] for item in remaining],
                            "remaining_labels": [item["label"] for item in remaining]},
                )
                return {"intent": "need_input", "capability_request": req_data}
            # 草稿填满：合成完整 user_input，按草稿能力直接进 ota_node，
            # ota-coordinator 一次抽取到位，不再触发补充提示循环。
            composed = _compose_user_input_from_draft(merged, user_input)
            request = CapabilityRequest(capability=merged["capability"], entities=merged["entities"])
            await ota_draft_memory.clear_draft(session_id)
            await _emit_progress(
                state, node="classify_intent", action="OTA 草稿补字段完成",
                detail=f"会话 {session_id} 草稿已填齐，合成 user_input='{composed[:80]}' 并清空草稿。",
                input={"user_input": user_input, "session_id": session_id},
                output={"capability": merged["capability"],
                        "entities": merged["entities"],
                        "composed_user_input": composed,
                        "draft_cleared": True},
            )
            return {
                "intent": "capability",
                "capability_request": request.model_dump(),
                "user_input": composed,
            }

    # 二次确认是受路由参数约束的确定性操作，不能依赖 LLM 再识别原始差旅字段。
    if state.get("confirm") and state.get("confirmation_request_id"):
        # 阶段 2 OTA 行程确认：若前端显式传 capability（如 book_flight），按指定能力路由到 ota_node
        explicit_capability = state.get("capability")
        if explicit_capability and explicit_capability in _OTA_REQUIRED_FIELDS:
            request = CapabilityRequest(capability=explicit_capability, entities={})
            await _emit_progress(
                state, node="classify_intent", action="识别为 OTA 行程确认请求",
                detail=(
                    f"前端显式指定 capability={explicit_capability}；使用确认请求 ID "
                    f"恢复已生成的方案；未重新解析用户原始输入。"
                ),
                input={"confirmation_request_id": state.get("confirmation_request_id"),
                       "explicit_capability": explicit_capability,
                       "selected_option_ids": state.get("selected_option_ids") or [],
                       "selected_options": state.get("selected_options") or {}},
                output={"capability": explicit_capability, "route": "ota_node"},
            )
            return {"intent": "capability", "capability_request": request.model_dump()}
        request = CapabilityRequest(
            capability="create_business_trip_request", entities={},
        )
        await _emit_progress(
            state, node="classify_intent", action="识别为已确认的差旅创建请求",
            detail="使用确认请求 ID 恢复已预览的差旅申请；未重新解析用户原始输入。",
            input={"confirmation_request_id": state.get("confirmation_request_id")},
            output={"capability": "create_business_trip_request", "route": "business_trip_node"},
        )
        return {"intent": "capability", "capability_request": request.model_dump()}

    # 前端兼容入口显式携带旧意图时，保留原有路由。
    if state.get("intent"):
        logger.info(f"前端直达意图: {state['intent']} (输入: {state['user_input'][:50]})")
        await _emit_progress(
            state, node="classify_intent", action="使用前端指定的意图路由",
            detail=f"前端明确传入 intent={state['intent']}；跳过业务能力分类。",
            input={"frontend_intent": state.get("intent")},
            output={"route": state.get("intent")},
        )
        return {}

    request = await planner.classify_capability(
        state["user_input"], state.get("messages"), state.get("context"),
    )
    if (
        request.capability == "need_input"
        or (request.missing_fields and not _is_trip_confirmation(state, request))
    ):
        request_data = request.model_dump()
        request_data["missing_fields"] = request.missing_fields
        await _emit_progress(
            state, node="classify_intent", action="业务能力识别需要补充信息",
            detail=f"识别结果：{request.capability}；缺少字段：{'、'.join(request.missing_fields) or '未提供有效能力'}。",
            status="failed",
            input={"user_input": user_input, "llm_called": True},
            output={"capability": request.capability,
                    "missing_fields": list(request.missing_fields),
                    "llm_reply": request.model_dump()},
        )
        return {
            "intent": "need_input",
            "capability_request": request_data,
        }

    await _emit_progress(
        state, node="classify_intent", action="业务能力识别完成（LLM）",
        detail=f"识别结果：{request.capability}；已通过白名单校验，等待权限和处理器路由。",
        input={"user_input": user_input, "llm_called": True},
        output={"capability": request.capability, "entities": request.entities,
                "llm_reply": request.model_dump()},
    )
    return {
        "intent": "capability",
        "capability_request": request.model_dump(),
    }


async def need_input_node(state: AgentState) -> dict:
    """缺参节点：registry 有 field_labels 的能力都走 interrupt() 挂起补参。

    Phase 2 通用化：不再依赖 _OTA_REQUIRED_FIELDS 白名单。
    - 有 field_labels 定义的能力（OTA 4 + 5 个写单据 + 未来新增）→ 走 _ota_fill_loop 挂起
    - 无 field_labels 的能力（如 query_knowledge）→ 退回 _need_input_result 旧行为
    """
    request = _capability_request(state)
    if request is None:
        return _need_input_result(state)
    definition = registry.get(request.capability)
    if definition is None or not definition.field_labels:
        return _need_input_result(state)
    return await _ota_fill_loop(state, request)


def _need_input_result(state: AgentState) -> dict:
    """非 OTA 缺参的结构化 need_input 结果（旧行为）。"""
    request = state.get("capability_request") or {}
    capability = request.get("capability", "need_input")
    missing_fields = request.get("missing_fields", [])
    result = CapabilityResult(
        status="need_input",
        capability=capability,
        message="请补充必要的业务信息后再试",
        data={"missing_fields": missing_fields},
        trace_id=state.get("trace_id"),
    )
    return {"result": result.model_dump(), "agent_name": "capability_router"}


async def _ota_fill_loop(state: AgentState, request: CapabilityRequest) -> dict:
    """OTA 多轮补参：缺字段则 interrupt() 挂起，补全后合成完整请求交给 ota_node。

    用 interrupt/resume 替代「返回 need_input + 下一轮重跑整图」：
    resume 时在节点内原地继续填空，不再重跑 classify_intent / security_check / capability_permission。
    """
    capability = request.capability
    entities = dict(request.entities)
    session_id = state.get("session_id", "")

    while True:
        missing = _ota_missing_fields(capability, entities)
        if not missing:
            # 字段已补齐：合成完整 user_input 交 ota_node 一次抽取到位
            composed = _compose_user_input_from_draft(
                {"capability": capability, "entities": entities},
                state.get("user_input", ""),
            )
            if session_id:
                await ota_draft_memory.clear_draft(session_id)
            full_request = CapabilityRequest(capability=capability, entities=entities)
            await _emit_progress(
                state, node="need_input_node", action="OTA 参数补齐完成",
                detail=f"能力 {capability} 必填字段已补齐：{list(entities.keys())}。",
                output={"entities": entities, "composed_user_input": composed},
            )
            return {
                "intent": "capability",
                "capability_request": full_request.model_dump(),
                "user_input": composed,
            }

        labels = "、".join(item["label"] for item in missing) or "必要业务信息"
        result = CapabilityResult(
            status="need_input",
            capability=capability,
            message=f"请补充：{labels}",
            data={"missing_fields": missing},
            trace_id=state.get("trace_id"),
        )
        if session_id:
            await ota_draft_memory.save_draft(session_id, capability, entities, missing)
        await _emit_progress(
            state, node="need_input_node", action="等待用户补充信息",
            detail=f"能力：{capability}；缺少字段：{labels}。",
            output={"missing_fields": missing, "current_entities": entities},
            status="failed",
        )
        # 挂起：等用户补参；resume 后返回本轮补充的文本，填入第一个缺失字段。
        fill = interrupt(result.model_dump())
        entities[missing[0]["field"]] = str(fill).strip() if fill else ""


def _capability_request(state: AgentState) -> CapabilityRequest | None:
    """从图状态安全恢复能力请求，非法状态不进入任何业务处理器。"""
    raw_request = state.get("capability_request")
    if not isinstance(raw_request, dict):
        return None
    try:
        request = CapabilityRequest.model_validate(raw_request)
    except (TypeError, ValueError):
        return None
    return request if request.is_registered else None


def _is_trip_confirmation(state: AgentState, request: CapabilityRequest) -> bool:
    """确认差旅预览时允许只携带确认请求 ID，不重复要求原始字段。"""
    return (
        request.capability == "create_business_trip_request"
        and bool(state.get("confirm"))
        and bool(state.get("confirmation_request_id"))
    )


async def capability_permission_node(state: AgentState) -> dict:
    """在每次能力执行前读取实时权限快照，JWT 仅保留认证用途。"""
    request = _capability_request(state)
    if request is None or request.missing_fields:
        await _emit_progress(
            state, node="capability_permission", action="跳过权限快照读取",
            detail="当前能力请求无效或字段不完整，不能进入业务处理器。",
            status="failed",
        )
        return {}
    if request.capability == "describe_assistant":
        await _emit_progress(
            state, node="capability_permission", action="无需读取业务权限",
            detail="助手介绍不访问用户、订单、库存或其他业务数据。",
        )
        return {}
    try:
        snapshot = await permission_snapshot_service.get(state.get("user_id", 0))
    except Exception as exc:
        await _emit_progress(
            state, node="capability_permission", action="读取实时权限快照失败",
            detail="权限服务未返回可用快照；已停止业务处理，避免在未知权限下访问数据。",
            status="failed",
        )
        logger.warning("读取实时权限快照失败: %s", exc)
        result = CapabilityResult(status="error", capability=request.capability,
            message="权限校验暂时不可用，请稍后再试", trace_id=state.get("trace_id"))
        return {"result": result.model_dump(), "error": "capability_permission_failed"}
    await _emit_progress(
        state, node="capability_permission", action="实时权限快照读取完成",
        detail=(
            f"角色 {len(snapshot.roles)} 个；功能权限 "
            f"{len(snapshot.permission_codes) if snapshot.permission_codes is not None else '无限制'} 项；"
            f"数据范围：仓库 {len(snapshot.warehouse_ids)}、区域 {len(snapshot.region_ids)}、"
            f"客户 {len(snapshot.customer_ids)}、商品 {len(snapshot.product_ids)}。"
        ),
    )
    return {"user_permissions": {"warehouse_ids": snapshot.warehouse_ids,
            "region_ids": snapshot.region_ids, "customer_ids": snapshot.customer_ids,
            "product_ids": snapshot.product_ids, "is_super_admin": snapshot.is_super_admin,
            "perm_codes": snapshot.permission_codes},
        "user_info": {"user_id": snapshot.user_id, "username": snapshot.username,
            "real_name": snapshot.real_name, "is_super_admin": snapshot.is_super_admin,
            "roles": snapshot.roles},
        "permission_snapshot": _snapshot_to_dict(snapshot)}


async def _unimplemented_capability_node(state: AgentState, message: str) -> dict:
    """尚未注册真实处理器的能力一律安全返回，不得回退到通用 SQL。"""
    request = _capability_request(state)
    result = _unimplemented_capability_result(request, state.get("trace_id"), message)
    return {"result": result.model_dump(), "agent_name": "capability_router"}


def _unimplemented_capability_result(
    request: CapabilityRequest | None, trace_id: str | None, message: str,
) -> CapabilityResult:
    """为未接入处理器或缺参的能力构造统一的安全结果。"""
    return CapabilityResult(
        status="need_input", capability=request.capability if request else "need_input",
        message=message, data={"missing_fields": request.missing_fields if request else []},
        trace_id=trace_id,
    )


async def order_workflow_node(state: AgentState) -> dict:
    """执行订单审批流程专用查询。"""
    request = _capability_request(state)
    snapshot = _snapshot_from_state(state)
    if request is None or snapshot is None:
        return await _unimplemented_capability_node(state, "订单审批流程权限信息不完整，请稍后再试")
    from app.orchestrator.capability_handlers import handle_order_workflow
    result = await handle_order_workflow(request, snapshot, state.get("trace_id"))
    await _emit_progress(
        state, node="order_workflow_node", action="订单审批流程查询完成",
        detail=f"执行器：OrderWorkflowService；能力：{request.capability}；结果：{result.status}；未使用通用 SQL 兜底。",
        status="completed" if result.status == "ok" else "failed",
    )
    return {"result": result.model_dump(), "agent_name": "order_workflow"}


async def my_orders_node(state: AgentState) -> dict:
    """执行当前用户可访问订单的专用查询。"""
    snapshot = _snapshot_from_state(state)
    if snapshot is None:
        return await _unimplemented_capability_node(state, "订单查询权限信息不完整，请稍后再试")
    from app.services.my_orders_service import my_orders_service
    result = await my_orders_service.get(snapshot, state.get("trace_id"))
    await _emit_progress(
        state, node="my_orders_node", action="可访问销售订单查询完成",
        detail=f"执行器：MyOrdersService；结果：{result.status}；仅返回当前权限范围内的订单。",
        status="completed" if result.status == "ok" else "failed",
    )
    return {"result": result.model_dump(), "agent_name": "my_orders"}


async def profile_capability_node(state: AgentState) -> dict:
    """执行实时个人资料与权限能力。"""
    request = _capability_request(state)
    if request is None:
        return await _unimplemented_capability_node(state, "个人资料能力请求无效，请稍后再试")
    from app.orchestrator.capability_handlers import profile_capability_handler
    if request.capability == "describe_assistant":
        result = await profile_capability_handler.describe_assistant(state.get("trace_id"))
    elif request.capability == "set_preferred_name":
        result = await profile_capability_handler.set_preferred_name(
            state.get("user_id", 0), request.entities["preferred_name"], state.get("trace_id"),
        )
    elif request.capability == "get_my_profile":
        result = await profile_capability_handler.get_my_profile(
            state.get("user_id", 0), state.get("trace_id"),
        )
    else:
        result = await profile_capability_handler.get_my_permissions(
            state.get("user_id", 0), state.get("trace_id"),
        )
    await _emit_progress(
        state, node="profile_capability", action="专用能力处理完成",
        detail=(
            f"执行器：ProfileCapabilityHandler；能力：{request.capability}；"
            f"结果：{result.status}；未调用通用 SQL 查询。"
        ),
        status="completed" if result.status == "ok" else "failed",
    )
    return {"result": result.model_dump(), "agent_name": "profile_capability"}


async def business_trip_node(state: AgentState) -> dict:
    """预览或确认内部差旅申请。"""
    request = _capability_request(state)
    if request is None:
        return await _unimplemented_capability_node(state, "内部差旅申请请求无效，请稍后再试")
    from app.orchestrator.capability_handlers import handle_business_trip
    result = await handle_business_trip(
        request, state.get("user_id", 0), state.get("trace_id"),
        bool(state.get("confirm")), str(state.get("confirmation_request_id") or ""),
    )
    # 阶段 4：内部差旅预览 / 确认完成后推 Saga 事件。
    # 预览（waiting_confirm）不推进；确认成功时推 step_completed 让 workflow_state 反映进度。
    if result.status == "ok" and state.get("confirm"):
        trip_id = (result.data or {}).get("trip_id") or (result.data or {}).get("id")
        if trip_id:
            await _emit_trip_saga_event(
                trip_id=str(trip_id),
                event={"type": "step_completed", "task_id": "business_trip_submit",
                       "leg": None, "result": {"status": "submitted"}},
            )
    await _emit_progress(
        state, node="business_trip_node", action="差旅申请处理完成",
        detail=(
            f"执行器：BusinessTripService；{'已执行确认创建。' if state.get('confirm') else '仅生成预览，尚未创建。'}"
            f"结果：{result.status}。"
        ),
        status="completed" if result.status == "ok" else "failed",
    )
    # Phase 3：预览（waiting_confirm）时 interrupt 挂起（business_trip_confirm 协议）；
    # 不在 LangGraph 图栈内（直接单元测试）→ 跳过 interrupt，保持旧契约。
    if (not state.get("confirm") and result.status == "waiting_confirm"
            and (result.data or {}).get("request_id") and _is_in_langgraph_context()):
        from app.services.approval_gateway import (
            build_waiting_payload,
            waiting_payload_to_interrupt_value,
        )
        payload = build_waiting_payload("business_trip_preview", result.data, state.get("trace_id"))
        interrupt(waiting_payload_to_interrupt_value(payload))
    return {"result": result.model_dump(), "agent_name": "business_trip"}


async def ota_node(state: AgentState) -> dict:
    """转发订票/查票请求到 ota-coordinator，支持两阶段 plan/confirm。

    阶段 2 改造：
    - 第一阶段（confirm=False 或无 confirmation_request_id）：
      调 handle_ota_trip(confirm=False) → ota_coordinator_client.plan()
      返回 waiting_confirm 结果（前端渲染 option 卡片）
    - 第二阶段（confirm=True + confirmation_request_id）：
      调 handle_ota_trip(confirm=True, request_id, selected_option_ids)
      → ota_coordinator_client.confirm() 真正下单

    阶段 4 改造：per-leg WAIT 状态机
    - plan 阶段：每次 invoke 处理一个 leg（departure → hotel → return）；
      interrupt() 挂起等用户选；resume 后写回 draft.selected_options + 推 Saga user_confirmed。
      下次 invoke 入口从 draft 读已完成 leg，找下一个 leg 继续。
    - confirm 阶段：单次调 ota_coordinator_client.confirm(selected_options={3 leg dict})。

    progress_callback 在第一阶段会触发 need_confirm 事件推送。
    """
    request = _capability_request(state)
    if request is None:
        return await _unimplemented_capability_node(state, "订票请求无效，请稍后再试")
    is_confirm = bool(state.get("confirm")) and bool(state.get("confirmation_request_id"))
    if is_confirm:
        return await _ota_node_per_leg_confirm(state, request)
    return await _ota_node_per_leg_plan(state, request)


async def _ota_node_per_leg_plan(state: AgentState, request) -> dict:
    """阶段 4：per-leg plan 节点（每次 invoke 处理一个 leg）。

    流程：
    1. 读 draft.selected_options → 计算 next_leg（已完成 leg 在 _LEG_PLAN_ORDER 里跳过）
    2. 调 handle_ota_trip(leg=next_leg) 搜该 leg（ota-coordinator 按 leg 过滤 read step）
    3. waiting_confirm → interrupt() 挂起等用户选
    4. resume 后写回 selected_options + 推 Saga user_confirmed(leg=next_leg)
    5. 返回 pending_leg + 已完成 leg 列表；下次 invoke 继续下一个 leg
    """
    from app.orchestrator.capability_handlers import handle_ota_trip
    session_id = state.get("session_id", "") or ""
    draft = (await ota_draft_memory.load_draft(session_id)) if session_id else None
    if not isinstance(draft, dict):
        draft = {}
    selected_options: dict[str, str] = dict(draft.get("selected_options") or {})

    completed_legs = sorted(
        (k for k in selected_options if k in _LEG_PLAN_ORDER),
        key=lambda leg: _LEG_PLAN_ORDER.index(leg),
    )
    next_leg = next(
        (leg for leg in _LEG_PLAN_ORDER if leg not in completed_legs),
        None,
    )

    # 全部 leg 已选 → 不再 interrupt，等用户整体确认（前端触发 confirm 阶段）
    if next_leg is None:
        logger.info(
            "ota_node: per-leg plan 全部完成 session=%s 已选 leg=%s 等待整体确认",
            session_id, completed_legs,
        )
        return {
            "result": {"status": "ok", "data": {"all_legs_confirmed": True}},
            "agent_name": "ota",
            "all_legs_confirmed": True,
        }

    # 把 user_input 注入 entities（handle_ota_trip 第一阶段需要原文）
    enriched_request = request.model_copy(deep=True)
    if not enriched_request.entities.get("_user_input"):
        enriched_request.entities["_user_input"] = state.get("user_input", "")
    result = await handle_ota_trip(
        enriched_request,
        state.get("user_id", 0),
        state.get("trace_id"),
        confirm=False,
        leg=next_leg,
        progress_callback=_progress_callback_var.get(),
    )

    # ota-coordinator 也可能返回缺字段（rejected + missing_fields）；
    # 主服务拿到 data.missing_fields 时保存草稿，让用户下一轮继续填空。
    logger.info("ota_node: per-leg plan leg=%s status=%s cap=%s session=%s",
                next_leg, result.status, request.capability, session_id)
    if session_id and result.data and result.data.get("missing_fields"):
        await ota_draft_memory.save_draft(
            session_id, request.capability,
            result.data.get("extracted_params") or {},
            result.data["missing_fields"],
            selected_options=selected_options,
        )

    # 阶段 4：waiting_confirm → interrupt 挂起（仅当前 leg）
    user_choice = None
    if (result.status == "waiting_confirm"
            and (result.data or {}).get("request_id") and _is_in_langgraph_context()):
        from app.services.approval_gateway import (
            build_waiting_payload,
            waiting_payload_to_interrupt_value,
        )
        payload = build_waiting_payload("ota_plan", result.data, state.get("trace_id"))
        user_choice = interrupt(waiting_payload_to_interrupt_value(payload))
    else:
        # 单测 / 无 interrupt 上下文兜底：从 state.user_input 取
        user_choice = state.get("user_input", "")

    # 写回选择 + 推 Saga user_confirmed(leg)
    if user_choice and result.data:
        selected_options[next_leg] = str(user_choice)
        if session_id:
            await ota_draft_memory.save_draft(
                session_id, request.capability,
                result.data.get("extracted_params") or {},
                [],
                selected_options=selected_options,
            )
        trip_id = result.data.get("trip_id") or draft.get("trip_id")
        if trip_id:
            await _emit_trip_saga_event(
                trip_id=str(trip_id),
                event={
                    "type": "user_confirmed",
                    "task_id": f"ota_select_{next_leg}",
                    "leg": next_leg,
                    "option_id": str(user_choice),
                },
            )

    await _emit_progress(
        state,
        node="ota_node",
        action=f"ota-coordinator per-leg plan 完成 leg={next_leg}",
        detail=(
            f"执行器：OtaCoordinatorClient；阶段：per-leg plan；leg={next_leg}；"
            f"结果：{result.status}；已选 leg={completed_legs + [next_leg]}。"
        ),
        input={"capability": request.capability, "leg": next_leg,
               "user_input": state.get("user_input", "")[:120]},
        output={"status": result.status, "pending_leg": next_leg,
                "completed_legs": completed_legs + [next_leg],
                "waiting_confirm": result.status == "waiting_confirm"},
        status="completed" if result.status in {"ok", "waiting_confirm"} else "failed",
    )
    return {
        "result": result.model_dump(),
        "agent_name": "ota",
        "pending_leg": next_leg,
        "completed_legs": completed_legs + [next_leg],
    }


async def _ota_node_per_leg_confirm(state: AgentState, request) -> dict:
    """阶段 4：confirm 阶段节点（单次调 ota_coordinator_client.confirm）。

    与旧逻辑一致：从 draft.selected_options 取 per-leg dict，调 confirm() 真下单；
    阶段 4 增量：handle_ota_trip 内部 _sync_trip_after_confirm 把 selected_options
    写回 TripContext.departure/hotel/return_.selected_option。
    """
    from app.orchestrator.capability_handlers import handle_ota_trip
    session_id = state.get("session_id", "") or ""
    draft = (await ota_draft_memory.load_draft(session_id)) if session_id else None
    if not isinstance(draft, dict):
        draft = {}
    # 优先用 state.selected_options，否则从 draft 拿
    selected_options: dict[str, str] = dict(
        state.get("selected_options") or draft.get("selected_options") or {},
    )

    # 把 user_input 注入 entities（handle_ota_trip 第二阶段不需要原文，但保持一致）
    enriched_request = request.model_copy(deep=True)
    if not enriched_request.entities.get("_user_input"):
        enriched_request.entities["_user_input"] = state.get("user_input", "")

    result = await handle_ota_trip(
        enriched_request,
        state.get("user_id", 0),
        state.get("trace_id"),
        confirm=True,
        request_id=str(state.get("confirmation_request_id") or ""),
        selected_option_ids=state.get("selected_option_ids") or [],
        selected_options=selected_options,
        progress_callback=_progress_callback_var.get(),
    )

    logger.info("ota_node: confirm stage status=%s cap=%s session=%s orders=%d",
                result.status, request.capability, session_id,
                len((result.data or {}).get("orders") or []))
    if session_id and result.status == "ok":
        # 真正完成：清草稿，避免下个 OTA 需求误读旧草稿
        await ota_draft_memory.clear_draft(session_id)
    # 阶段 4：Saga 推进（OTA confirm 成功或失败时推事件）。
    if result.data:
        trip_id = result.data.get("trip_id") or str(state.get("confirmation_request_id") or "")
        if trip_id:
            if result.status == "ok":
                await _emit_trip_saga_event(
                    trip_id=str(trip_id),
                    event={"type": "step_completed", "task_id": "ota_confirm",
                           "leg": result.data.get("leg"), "result": dict(result.data)},
                )
            elif result.status == "partial_failure":
                failed_task_id = str(result.data.get("failed_task_id") or "ota_confirm")
                await _emit_trip_saga_event(
                    trip_id=str(trip_id),
                    event={"type": "step_failed", "task_id": failed_task_id,
                           "leg": result.data.get("leg"), "error": result.data.get("error")},
                )
    # 输出 items 摘要给前端 trace
    items_preview: list[dict] = []
    if result.data and result.data.get("step_results"):
        for sr in result.data["step_results"]:
            inner = ((sr.get("data") or {}).get("data") or {})
            items = inner.get("items") or []
            for it in items[:3]:
                preview = {k: it.get(k) for k in (
                    "flight_no", "train_no", "hotel_name", "airline_name",
                    "departure_airport", "arrival_airport", "departure_station",
                    "arrival_station", "min_price", "rating_score", "star_rating",
                ) if k in it}
                if preview:
                    items_preview.append(preview)
    await _emit_progress(
        state,
        node="ota_node",
        action="ota-coordinator 确认下单完成",
        detail=(
            f"执行器：OtaCoordinatorClient → ota-coordinator 容器；"
            f"阶段：确认下单；能力：{request.capability}；结果：{result.status}；"
            f"已选 leg={list(selected_options.keys())}。"
        ),
        input={"capability": request.capability,
               "user_input": state.get("user_input", "")[:120],
               "selected_options": selected_options},
        output={"status": result.status, "items_preview": items_preview,
                "has_plan": bool(result.data and result.data.get("plan")),
                "order_count": len((result.data or {}).get("orders") or [])},
        status="completed" if result.status in {"ok"} else "failed",
    )
    return {"result": result.model_dump(), "agent_name": "ota"}


async def unavailable_capability_node(state: AgentState) -> dict:
    """第一期尚未接入处理器的白名单能力的统一安全占位。"""
    return await _unimplemented_capability_node(state, "该业务能力暂未接入，请补充需求或稍后再试")


async def _dispatch_validated_capability(
    state: AgentState, request: CapabilityRequest,
) -> CapabilityResult:
    """仅按注册表分发已校验能力；不会重新理解用户输入或创建 SQL 能力。"""
    if request.missing_fields and not _is_trip_confirmation(state, request):
        # Phase 2 通用化：registry 有 field_labels 即用中文 label 拼提示；其他能力保留兜底文案
        definition = registry.get(request.capability)
        if definition is not None and definition.field_labels:
            labels = "、".join(
                item["label"] for item in _missing_fields(request.capability, request.entities)
            ) or "必要业务信息"
            msg = f"请补充：{labels}"
        else:
            msg = "请补充必要的业务信息后再试"
        return _unimplemented_capability_result(request, state.get("trace_id"), msg)

    definition = registry.get(request.capability)
    if definition is None:
        return _unimplemented_capability_result(request, state.get("trace_id"), "该业务能力未登记，请补充需求后再试")

    if definition.handler == "order_workflow":
        snapshot = _snapshot_from_state(state)
        if snapshot is None:
            return _unimplemented_capability_result(request, state.get("trace_id"), "订单审批流程权限信息不完整，请稍后再试")
        from app.orchestrator.capability_handlers import handle_order_workflow
        return await handle_order_workflow(request, snapshot, state.get("trace_id"))
    if definition.handler == "my_orders":
        snapshot = _snapshot_from_state(state)
        if snapshot is None:
            return _unimplemented_capability_result(request, state.get("trace_id"), "订单查询权限信息不完整，请稍后再试")
        from app.orchestrator.capability_handlers import handle_my_orders
        return await handle_my_orders(request, snapshot, state.get("trace_id"))
    if definition.handler in {"profile", "permissions"}:
        from app.orchestrator.capability_handlers import profile_capability_handler
        if request.capability == "get_my_profile":
            return await profile_capability_handler.get_my_profile(
                state.get("user_id", 0), state.get("trace_id"),
            )
        return await profile_capability_handler.get_my_permissions(
            state.get("user_id", 0), state.get("trace_id"),
        )
    if definition.handler == "business_trip":
        from app.orchestrator.capability_handlers import handle_business_trip
        return await handle_business_trip(
            request, state.get("user_id", 0), state.get("trace_id"),
            bool(state.get("confirm")), str(state.get("confirmation_request_id") or ""),
        )

    # 通用数据与知识能力保留既有安全 Agent；其余登记能力待对应任务接入处理器。
    child_state = dict(state)
    child_state["capability_request"] = request.model_dump()
    if definition.handler == "database":
        child_state["user_input"] = request.entities["question"]
        node_result = await data_node(child_state)
    elif definition.handler == "knowledge":
        child_state["user_input"] = request.entities["question"]
        node_result = await knowledge_node(child_state)
    else:
        return _unimplemented_capability_result(request, state.get("trace_id"), "该业务能力暂未接入，请补充需求或稍后再试")

    raw_result = node_result.get("result") or {}
    status = raw_result.get("status")
    if status not in {"ok", "need_input", "waiting_confirm", "denied", "not_found", "error"}:
        status = "error"
    raw_data = raw_result.get("data")
    return CapabilityResult(
        status=status, capability=request.capability,
        message=raw_result.get("message") or "业务能力执行未返回结果",
        data=raw_data if isinstance(raw_data, dict) else {"result": raw_data},
        trace_id=state.get("trace_id"),
    )


async def plan_capabilities_node(state: AgentState) -> dict:
    """执行协议内的多能力请求，禁止调用 LLM 重新生成旧计划。"""
    request = _capability_request(state)
    capabilities = request.capabilities if request is not None else []
    results = [
        (await _dispatch_validated_capability(state, capability)).model_dump()
        for capability in capabilities
    ]
    status = "ok" if results and all(item["status"] == "ok" for item in results) else "need_input"
    result = CapabilityResult(
        status=status, capability=request.capability if request else "need_input",
        message="已完成全部业务能力" if status == "ok" else "部分业务能力需要补充信息或等待接入",
        data={"results": results}, trace_id=state.get("trace_id"),
    )
    return {"result": result.model_dump(), "agent_name": "capability_planner"}


async def save_history(state: AgentState) -> dict:
    """保存任务历史 + 助手消息（确定性）"""
    task_id = state.get("task_id") or f"task-{datetime.now().strftime('%H%M%S%f')}"
    result = state.get("result", {})
    await task_memory.save_task(
        task_id=task_id,
        session_id=state["session_id"],
        user_id=state.get("user_id", 0),
        tenant_id=state.get("tenant_id", 1),
        task_type=state.get("intent", "unknown"),
        agent_name=state.get("agent_name", ""),
        input_data={"user_input": state["user_input"], "context": state.get("context", {})},
        output_data=result,
        status="completed" if result.get("status") == "ok" else "failed",
    )
    await session_memory.add_message(state["session_id"], "assistant", result.get("message", ""))
    await _emit_progress(
        state, node="save_history", action="已保存本轮执行结果",
        detail=(
            f"任务记录 {task_id} 已落库；助手回复已写入会话；最终状态：{result.get('status', 'unknown')}。"
        ),
        status="completed" if result.get("status") == "ok" else "failed",
    )
    return {"task_id": task_id}


async def memory_extract(state: AgentState) -> dict:
    """记忆抽取（确定性正则，每10条触发）"""
    try:
        messages = state.get("messages") or []
        if await memory_extractor.should_extract(messages):
            conversation = "\n".join([f"{m['role']}: {m['content']}" for m in messages[-10:]])
            await memory_extractor.extract_and_save(
                conversation, str(state.get("user_id", "")),
                str(state.get("tenant_id", "")), state["session_id"],
            )
    except Exception as e:
        logger.warning(f"记忆抽取失败: {e}")
    return {}


# ─────────────────────────── LLM 节点 ───────────────────────────

async def data_node(state: AgentState) -> dict:
    """数据查询节点（LLM NL→SQL + 确定性校验）

    多轮追问一致性（设计文档 §5.3）：
    - 追问可复用上次结果时，直接基于 last_result 组织回复，不重新查询
    - 涉及新查询条件时，强制重新触发真实查询，禁止凭记忆推测
    """
    # 权限判定（RBAC）：读操作默认放行，命中禁用角色则拒绝
    denied = _check_policy("query", state)
    if denied is not None:
        await _emit_progress(
            state, node="data_node", action="数据查询被权限策略拦截",
            detail=f"策略结果：{denied.get('error_code', 'PERMISSION_DENIED')}；未调用 DataAgent 或数据库。",
            status="failed",
        )
        return {"result": denied, "agent_name": "data_agent"}

    user_input = state["user_input"]
    context = state.get("context") or {}

    # 追问复用判断（确定性规则，零 LLM）
    if should_reuse_result(user_input, context):
        logger.info(f"追问复用上次查询结果: {user_input[:50]}")
        result = compose_reuse_reply(user_input, context)
        # 如果复用结果有效（非 error 且有数据），直接返回
        if result.get("status") == "ok" and result.get("data"):
            await _emit_progress(
                state, node="data_node", action="复用上一轮查询结果",
                detail=(
                    f"命中会话查询「{context.get('last_query', '未记录')}」；"
                    f"直接返回 {len(result['data'])} 条已缓存结构化结果，未调用 DataAgent 或数据库。"
                ),
            )
            return {"result": result, "agent_name": "data_agent"}
        # 否则 fall through 到正常查询
        logger.info(f"复用结果无效（{result.get('message')}），改为重新查询")
        await _emit_progress(
            state, node="data_node", action="放弃复用上一轮结果",
            detail="会话中没有可用行数据；将执行新的受权限约束的数据查询。",
        )

    # 正常查询（先做查询改写：把省略追问补全为自包含查询）
    from app.orchestrator.query_rewriter import rewrite_if_needed
    resolved_query = await rewrite_if_needed(
        user_input, state.get("messages") or [], context,
    )
    rewrite_detail = "查询语句无需补全，直接执行用户本轮请求。" if resolved_query == user_input else "已补全省略的上下文条件后执行查询。"
    await _emit_progress(
        state, node="data_node", action="准备执行新的业务数据查询",
        detail=f"执行器：DataAgent → DatabaseTool；{rewrite_detail}",
    )
    agent = DataAgent()
    agent_args = (
        resolved_query, state.get("messages") or [], context,
        state["session_id"], state.get("user_id", 0), state.get("tenant_id", 1),
        state.get("user_permissions"),
    )
    if _stream_callback_var.get() is not None:
        agent_args += (_stream_callback_var.get(),)
    result = await agent.execute(*agent_args)
    data_rows = result.get("data") if isinstance(result.get("data"), list) else []
    await _emit_progress(
        state, node="data_node", action="业务数据查询已返回",
        detail=(
            f"执行器：DataAgent → DatabaseTool；状态：{result.get('status', 'unknown')}；"
            f"返回 {len(data_rows)} 条记录；SQL 仅在服务端校验和执行，未向界面暴露。"
        ),
        status="completed" if result.get("status") == "ok" else "failed",
    )

    # 查询成功时，把完整结构化结果写入 context（供后续追问复用）
    if result.get("status") == "ok":
        try:
            await session_memory.update_context(state["session_id"], {
                "last_result": {
                    "data": result.get("data") or [],
                    "sql": result.get("sql"),
                    "count": len(result.get("data") or []),
                },
                "last_query": resolved_query,
            })
            await _emit_progress(
                state, node="data_node", action="已更新可追问的数据上下文",
                detail=f"已保存本轮查询和 {len(result.get('data') or [])} 条结构化结果，供明确追问时复用。",
            )
        except Exception as e:
            logger.warning(f"保存追问上下文失败: {e}")

    return {"result": result, "agent_name": "data_agent"}


async def knowledge_node(state: AgentState) -> dict:
    """知识检索节点（确定性检索 + LLM 回答生成）"""
    denied = _check_policy("knowledge", state)
    if denied is not None:
        await _emit_progress(
            state, node="knowledge_node", action="知识检索被权限策略拦截",
            detail=f"策略结果：{denied.get('error_code', 'PERMISSION_DENIED')}；未检索知识库。",
            status="failed",
        )
        return {"result": denied, "agent_name": "knowledge_agent"}
    agent = KnowledgeAgent()
    agent_args = (
        state["user_input"], state.get("messages") or [], state.get("context") or {},
        state["session_id"], state.get("user_id", 0), state.get("tenant_id", 1),
    )
    if _stream_callback_var.get() is not None:
        agent_args += (_stream_callback_var.get(),)
    result = await agent.execute(*agent_args)
    await _emit_progress(
        state, node="knowledge_node", action="知识库处理完成",
        detail=f"执行器：KnowledgeAgent；结果：{result.get('status', 'unknown')}；已生成基于检索内容的回复。",
        status="completed" if result.get("status") == "ok" else "failed",
    )
    return {"result": result, "agent_name": "knowledge_agent"}


async def report_node(state: AgentState) -> dict:
    """报表节点（模板优先，未命中 LLM 兜底）"""
    denied = _check_policy("report", state)
    if denied is not None:
        await _emit_progress(
            state, node="report_node", action="报表生成被权限策略拦截",
            detail=f"策略结果：{denied.get('error_code', 'PERMISSION_DENIED')}；未生成报表。",
            status="failed",
        )
        return {"result": denied, "agent_name": "report_agent"}
    agent = ReportAgent()
    result = await agent.execute(
        state["user_input"], state.get("messages") or [], state.get("context") or {},
        state["session_id"], state.get("user_id", 0), state.get("tenant_id", 1),
    )
    await _emit_progress(
        state, node="report_node", action="报表处理完成",
        detail=f"执行器：ReportAgent；结果：{result.get('status', 'unknown')}。",
        status="completed" if result.get("status") == "ok" else "failed",
    )
    return {"result": result, "agent_name": "report_agent"}


async def write_node(state: AgentState) -> dict:
    """写操作节点（LLM 参数抽取 + ERP 调用）"""
    # 权限判定：create 校验写权限，update 额外强制人工确认
    action = "update" if state.get("intent") == "update" else "create"
    denied = _check_policy(action, state)
    if denied is not None:
        await _emit_progress(
            state, node="write_node", action="写操作被权限策略拦截",
            detail=f"策略结果：{denied.get('error_code', 'PERMISSION_DENIED')}；未调用 ERP 写入。",
            status="failed",
        )
        return {"result": denied, "agent_name": "write_agent"}
    agent = WriteAgent()
    result = await agent.execute(
        state["user_input"], state.get("messages") or [], state.get("context") or {},
        state["session_id"], state.get("user_id", 0), state.get("tenant_id", 1),
        state.get("user_permissions"),
    )
    await _emit_progress(
        state, node="write_node", action="单据写操作处理完成",
        detail=f"执行器：WriteAgent；结果：{result.get('status', 'unknown')}。",
        status="completed" if result.get("status") == "ok" else "failed",
    )
    # Phase 3：写成功后若 doc_type 命中审批配置 → 建审批实例 → interrupt 等审批
    final = await _maybe_request_approval(state, result)
    return {"result": final, "agent_name": "write_agent"}


async def conversation_node(state: AgentState) -> dict:
    """对话/闲聊/记忆节点（LLM 生成）

    上下文感知：即使意图分类误判为 chat，本节点也会参考上一轮查询结果，
    避免"刚查到数据，追问却完全失忆"的情况。
    """
    user_input = state["user_input"]
    messages = state.get("messages") or []
    recent = messages[-20:] if len(messages) > 20 else messages
    history_text = "\n".join([
        f"{'用户' if m['role'] == 'user' else 'AI'}: {m['content'][:500]}"
        for m in recent
    ])

    # 构建上一轮数据查询上下文（如果存在）
    context = state.get("context") or {}
    last_result = context.get("last_result")
    data_context_text = ""
    if last_result and isinstance(last_result, dict):
        last_query = context.get("last_query", "")
        data = last_result.get("data") or []
        sql = last_result.get("sql", "")
        data_context_text = f"\n## 上一轮数据查询上下文\n- 上一轮问题: {last_query}\n- SQL: {sql}\n- 结果({len(data)}条): {str(data[:5])[:1000]}"

    # 加载用户长期记忆（偏好、习惯、事实等）
    user_memory_text = ""
    try:
        from app.memory.user_memory import user_memory
        user_id = state.get("user_id", 0)
        if user_id:
            prefs = await user_memory.get_user_preferences(user_id)
            if prefs:
                # 提取记忆内容（排除 recent_queries 和 default_filters）
                memory_items = []
                for k, v in prefs.items():
                    if k in ("recent_queries", "default_filters"):
                        continue
                    if isinstance(v, dict):
                        content = v.get("content", "")
                        mtype = v.get("memory_type", "")
                        if content:
                            memory_items.append(f"- [{mtype}] {content}")
                    elif isinstance(v, str):
                        memory_items.append(f"- {v}")
                if memory_items:
                    user_memory_text = "\n## 用户长期记忆\n" + "\n".join(memory_items[-10:])
    except Exception:
        pass

    prompt = f"""你是一个企业 AI 助手，具有对话记忆能力。根据对话历史回答用户问题。

## 对话历史
{history_text if history_text else "（无历史对话）"}
{data_context_text}
{user_memory_text}

## 用户问题
{user_input}

## 回答要求
- 如果对话历史中有查询结果数据，优先根据那些数据回答用户的追问
- 如果用户质疑数据结果（如"只有这些？""什么意思？"），根据实际数据解释
- 如果历史中没有相关信息，诚实回答"不记得"
- 如果是闲聊/问候，友好自然地回应
- 简洁回答，不要过度展开
- 如果用户想查询数据但本节点无法处理，建议具体查询方式"""
    response = await chat_with_stream(prompt, _stream_callback_var.get())
    await _emit_progress(
        state, node="conversation_node", action="对话回复生成完成",
        detail=(
            f"执行器：LLM 对话生成；读取最近 {len(recent)} 条会话消息；"
            f"{'参考了上一轮数据查询结果。' if data_context_text else '未读取上一轮数据查询结果。'}"
        ),
    )
    return {
        "result": {"status": "ok", "data": None, "sql": None, "message": response.strip()},
        "agent_name": "memory_handler",
    }


async def profile_node(state: AgentState) -> dict:
    """处理用户身份、权限说明及长期称呼偏好。"""
    user_id = state.get("user_id", 0)
    user_info = state.get("user_info") or {}
    permissions = state.get("user_permissions") or {}
    preferred_name = await user_memory.get_preferred_name(user_id) if user_id else ""

    prompt = f"""你是企业 AI 助手，负责回答当前登录用户的个人信息问题。

只能基于下列已验证信息回答，绝不能虚构用户名、权限或数据范围。若用户问“我是谁”，自然简短地说明其用户名；如已保存称呼则优先使用，否则可邀请用户告诉你希望的称呼。
若用户表达了希望被如何称呼，action 必须为 set_preferred_name 并提取 preferred_name。除这种情况外不要修改称呼。

当前登录用户信息：
- 用户名：{user_info.get('username') or '未提供'}
- 姓名：{user_info.get('real_name') or '未提供'}
- 已保存称呼：{preferred_name or '未设置'}
- 功能权限代码：{permissions.get('perm_codes') or []}
- 仓库数据范围：{permissions.get('warehouse_ids') or []}
- 区域数据范围：{permissions.get('region_ids') or []}
- 客户数据范围：{permissions.get('customer_ids') or []}
- 商品数据范围：{permissions.get('product_ids') or []}

用户输入：{state['user_input']}

只输出 JSON，不要代码块：
{{"action":"identity|permissions|set_preferred_name","preferred_name":"","reply":"给用户的自然语言回复"}}"""
    raw = await chat_with_stream(prompt, _stream_callback_var.get())
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        payload = {}

    action = payload.get("action") if isinstance(payload, dict) else ""
    new_name = str(payload.get("preferred_name") or "").strip() if isinstance(payload, dict) else ""
    if action == "set_preferred_name" and new_name and user_id:
        await user_memory.set_preferred_name(user_id, new_name)

    reply = str(payload.get("reply") or "").strip() if isinstance(payload, dict) else ""
    if not reply:
        display_name = preferred_name or user_info.get("real_name") or user_info.get("username") or "当前用户"
        reply = f"你是{display_name}。如果你希望我用其他称呼，请告诉我。"

    return {
        "result": {"status": "ok", "data": None, "sql": None, "message": reply},
        "agent_name": "profile_agent",
    }


async def time_node(state: AgentState) -> dict:
    """时间查询节点（确定性，零 LLM）"""
    tool = TimeTool()
    result = await tool.execute()
    if result["status"] == "ok":
        msg = f"现在是 {result['datetime']}（{result['weekday_cn']}，{result['timezone']}）"
        result["message"] = msg
    return {"result": result, "agent_name": "time_tool"}


async def _extract_city(user_input: str) -> str:
    """从用户输入抽取城市名（LLM 一次调用）

    抽不到具体城市时返回空字符串。
    """
    from app.agent.llm_client import llm_client

    prompt = (
        "从下面的用户输入中提取城市名，只输出城市名（如「北京」「上海」）。"
        "如果输入中没有提到具体城市，只输出「无」。\n\n"
        f"用户输入：{user_input}\n\n城市名："
    )
    try:
        raw = (await llm_client.chat(prompt)).strip()
    except Exception as e:
        logger.warning(f"城市抽取 LLM 调用失败: {e}")
        return ""

    if not raw or raw in ("无", "None", "没有", "不知道"):
        return ""
    return raw


# 日期语义识别（确定性正则，零 LLM）。专门解析 LLM 改写后的标准时间标记：
#   "今天" / "今日" / 默认 → 0（实时）
#   "未来N天"             → N（上限 7）
#   "N天后"               → N（上限 7）
#   "明天/后天/大后天"      → 1/2/3（仅作兜底，LLM 失败时回退原文仍能识别）
#
# 数字驱动的匹配（最精确）必须放在字面量匹配之前，
# 否则字面量「后天」会误匹配 `3天后` 中的子串。
_WEATHER_DAYS_LITERAL: tuple[tuple[str, int], ...] = (
    ("大后天", 3),
    ("后天", 2),
    ("明天", 1),
    ("今天", 0),
    ("今日", 0),
)
_WEATHER_DAYS_N_RE = re.compile(r"未来\s*(\d{1,2})\s*天(?!后)")
_WEATHER_DAYS_AFTER_RE = re.compile(r"(\d{1,2})\s*天后")


def _extract_weather_days(user_input: str) -> int:
    """抽取天气查询的日期语义，返回距今天数（0 = 今天/实时）。

    输入通常是 _normalize_weather_time 的 LLM 改写结果（如「未来7天」「2天后」「今天」），
    少数情况下（LLM 调用失败）会收到用户原文，此时字面量兜底匹配仍能识别「明天/后天/大后天」。
    """
    match = _WEATHER_DAYS_N_RE.search(user_input)
    if match:
        n = int(match.group(1))
        return max(1, min(7, n))
    match = _WEATHER_DAYS_AFTER_RE.search(user_input)
    if match:
        n = int(match.group(1))
        return max(1, min(7, n))
    for keyword, days in _WEATHER_DAYS_LITERAL:
        if keyword in user_input:
            return days
    return 0


# LLM 改写 prompt：把口语化时间表达（"未来一周/下周/半个月/这周末"）归一化为
#   `今天` / `未来N天` / `N天后` 三种标准形式，供 _extract_weather_days 解析。
WEATHER_TIME_NORMALIZE_PROMPT = """你是天气查询的时间语义规范化器。

把用户输入里的口语化时间表达改写成下面三种标准形式之一，
**只输出标准时间标记本身，不要输出其他任何内容（不带城市名、不带"天气"字、不要引号、不要解释）**：

- `今天` —— 实时/今天天气
- `未来N天` —— 未来 N 天预报（N ∈ [1, 7]）
- `N天后` —— 未来第 N 天天气（N ∈ [1, 7]）

## 转换规则
- 默认/无时间词 → `今天`
- 「明天/明日」→ `1天后`
- 「后天」→ `2天后`
- 「大后天」→ `3天后`
- 「今天/今日」→ `今天`
- 「未来N天/N天天气/N天天气」→ `未来N天`（N ∈ [1, 7]）
- 「下周/这周/本周/这周末/未来一周/未来两周」→ `未来7天`（上限 7 天）
- 「半个月/下个月/下季度/明年」→ `未来7天`（超过上限，clamp 到 7）

## 示例
- "北京未来一周的天气" → `未来7天`
- "北京下周天气怎么样" → `未来7天`
- "北京这周末" → `未来3天`
- "北京未来半个月" → `未来7天`
- "北京后天天气" → `2天后`
- "北京今天的天气" → `今天`
- "北京天气怎么样" → `今天`

## 用户输入
{user_input}

## 标准时间标记（只输出标记本身）
"""


async def _normalize_weather_time(user_input: str) -> str:
    """用 LLM 把口语化时间表达改写为标准时间标记（今天/未来N天/N天后）。

    任何「下周/这周末/半个月/未来一周」之类表达都由 LLM 理解并归一化，
    _extract_weather_days 只负责解析数字，避免在代码里写死中文数字与周单位映射。

    LLM 调用失败或输出异常时回退原文，让 _extract_weather_days 的字面量兜底
    （「明天/后天/大后天」仍能识别）；其它极端口语化表达无法识别时返回 0 = 实时。
    """
    from app.agent.llm_client import llm_client

    try:
        raw = (await llm_client.chat(
            WEATHER_TIME_NORMALIZE_PROMPT.format(user_input=user_input)
        )).strip()
    except Exception as e:
        logger.warning(f"天气时间规范化 LLM 调用失败，回退原文: {e}")
        return user_input

    if not raw:
        return user_input

    # LLM 可能顺带输出多余文字（"标准时间标记：未来7天"），用正则取核心标记
    match_n = re.search(r"未来\s*(\d{1,2})\s*天", raw)
    if match_n:
        return f"未来{match_n.group(1)}天"
    match_after = re.search(r"(\d{1,2})\s*天后", raw)
    if match_after:
        return f"{match_after.group(1)}天后"
    if "今天" in raw or "今日" in raw:
        return "今天"
    # 无法解析则回退原文（让字面量兜底匹配明天/后天/大后天）
    return user_input


async def weather_node(state: AgentState) -> dict:
    """天气查询节点（LLM 抽取城市 + 确定性 API 调用）

    支持实时天气与未来 1-7 天预报；当用户输入未提及城市但本会话上一轮查过天气时，
    自动复用上轮城市（context.last_weather_city）。
    """
    user_input = state["user_input"]
    context = state.get("context") or {}
    city = await _extract_city(user_input)
    if not city:
        # 复用上轮天气查询的城市（追问场景）
        city = context.get("last_weather_city", "")
    if not city:
        return {
            "result": {
                "status": "error",
                "message": "请告诉我你想查询哪个城市的天气，例如：北京今天天气怎么样",
                "error_code": "MISSING_CITY",
            },
            "agent_name": "weather_tool",
        }

    tool = WeatherTool()
    # 时间语义 LLM 改写：把"未来一周/下周/半个月"等口语化表达归一化为
    # 标准形式，再交给 _extract_weather_days 解析数字，避免在代码里写死中文数字映射。
    normalized_time = await _normalize_weather_time(user_input)
    days = _extract_weather_days(normalized_time)
    if days > 0:
        result = await tool.forecast(city, days)
        if result["status"] == "ok":
            forecast_lines = [
                f"{item['date']}：{item['text_day']}，{item['temp_min']}~{item['temp_max']}°C"
                for item in result["forecast"]
            ]
            result["message"] = (
                f"{result['city']}未来 {days} 天天气：\n" + "\n".join(forecast_lines)
            )
    else:
        result = await tool.execute(city)
        if result["status"] == "ok":
            result["message"] = (
                f"{result['city']}当前天气：{result['weather']}，气温{result['temp']}°C，"
                f"体感{result['feels_like']}°C，{result['wind_dir']}{result['wind_scale']}级，"
                f"湿度{result['humidity']}%"
            )

    # 抽到城市后写回 context，用于下一轮追问（如「后天呢？」）
    if result["status"] == "ok" and result.get("city"):
        try:
            await session_memory.update_context(state["session_id"], {
                "last_weather_city": result["city"],
            })
        except Exception as e:
            logger.warning(f"写入 last_weather_city 失败: {e}")

    return {"result": result, "agent_name": "weather_tool"}


async def task_plan_node(state: AgentState) -> dict:
    """任务规划节点（确定性切分，零 LLM）

    设计文档 §7：LLM 已在 classify_intent 判定 task_plan 意图，
    此处用纯函数按粒度切分，返回预览（不落库）。
    """
    user_input = state["user_input"]
    granularity, goal = parse_plan_input(user_input)
    goal = goal or "待规划任务"
    today = datetime.now().date()
    user_id = state.get("user_id", 0)

    if granularity == "today":
        items = split_today(goal, today)
    else:
        holidays, workdays, leaves = await get_workday_sets(user_id, today.year)
        if granularity == "month":
            items = split_month(goal, today.year, today.month, holidays, workdays, leaves)
        else:  # year
            items = split_year(goal, today.year, holidays, workdays, leaves)

    gran_cn = {"today": "今日", "month": "本月", "year": "本年"}[granularity]
    message = (
        f"【{gran_cn}任务规划预览】已将「{goal}」切分为 {len(items)} 个子任务，"
        f"确认后落库（目前为预览，未写入任务表）。"
    )
    return {
        "result": {
            "status": "ok",
            "data": items,
            "sql": None,
            "message": message,
            "preview": True,
        },
        "agent_name": "task_planner",
    }


async def task_create_node(state: AgentState) -> dict:
    """创建任务节点（确定性，零 LLM）

    意图已由 classify_intent 判定为 task_create，此处用正则提取标题，
    直接落库 user_tasks，返回创建结果（前端据此刷新任务列表）。
    """
    user_input = state["user_input"]
    title = extract_task_title(user_input)
    user_id = state.get("user_id", 0)
    await create_task(user_id, title)
    return {
        "result": {
            "status": "ok",
            "data": None,
            "sql": None,
            "message": f"✅ 已创建任务「{title}」",
            "task_created": True,
        },
        "agent_name": "task_creator",
    }


# ─────────────────────────── 多任务编排节点 ───────────────────────────

async def query_understanding_node(state: AgentState) -> dict:
    """仅按能力请求数量判断是否需要计划，旧意图保留原有兼容逻辑。"""
    request = _capability_request(state)
    if request is not None:
        return {"requires_planning": len(request.capabilities) > 1}
    if state.get("intent") in {"profile", "need_input", "capability"}:
        return {"requires_planning": False}
    from app.orchestrator.query_understanding import query_understanding
    analysis = await query_understanding.analyze(
        state["user_input"], state.get("messages"),
    )
    return {"requires_planning": analysis["requires_planning"]}


async def planning_node(state: AgentState) -> dict:
    """任务规划：LLM 把用户请求拆解为 Plan IR（多任务 + 依赖）"""
    plan = await planner.plan_task(state["user_input"], state.get("messages"))
    return {"plan": plan.model_dump()}


async def plan_validate_node(state: AgentState) -> dict:
    """计划校验（确定性）：action 合法 / 依赖存在 / 环检测"""
    from app.orchestrator.plan_schema import Plan
    from app.orchestrator.plan_validator import validate_plan
    plan = Plan.model_validate(state["plan"])
    check = validate_plan(plan)
    if not check["valid"]:
        logger.error(f"计划校验失败: {check['errors']}")
        return {
            "result": {"status": "error", "message": "任务规划失败：" + "；".join(check["errors"])},
            "error": "invalid_plan",
        }
    return {}


async def execute_plan_node(state: AgentState) -> dict:
    """执行计划：DAG 拓扑分层并行调度（设计文档 §11「DAG Scheduler」）

    按拓扑分层，每层内无依赖步骤用 asyncio.gather 并行执行；
    层间串行（下一层依赖上一层的输出，通过步骤间传参 $step_id.output 注入）。
    """
    import asyncio
    from app.orchestrator.plan_schema import Plan
    from app.orchestrator.plan_validator import topological_layers
    from app.orchestrator.task_executor import task_executor, resolve_params
    from app.policy.engine import evaluate_policy, PolicyDecision

    plan = Plan.model_validate(state["plan"])
    layers = topological_layers(plan)
    steps_by_id = {s.id: s for s in plan.steps}

    results_by_step: dict[str, dict] = {}
    plan_results: list[dict] = []

    messages = state.get("messages") or []
    context = state.get("context") or {}
    session_id = state["session_id"]
    user_id = state.get("user_id", 0)
    tenant_id = state.get("tenant_id", 1)
    user_permissions = state.get("user_permissions") or {}
    user_info = state.get("user_info") or {}

    # 落库：复用 RuntimeEngine 持久化任务/步骤快照（Phase 2 持久化恢复数据源）
    # 失败不阻塞主流程（仅审计/恢复用途，非致命）
    from app.runtime.engine import runtime, Step as RuntimeStep, StepStatus as RuntimeStepStatus
    task_id = None
    try:
        task_id = await runtime.create_task(
            str(session_id), str(user_id), str(tenant_id), plan.goal,
            [
                RuntimeStep(
                    step_id=s.id,
                    step_index=i,
                    tool_name=s.action,  # action 即能力标识（query/create/...）
                    input_params=s.params,
                    depends_on=s.after,
                )
                for i, s in enumerate(plan.steps)
            ],
        )
    except Exception as e:
        logger.warning(f"计划落库失败（非致命，继续执行）: {e}")

    async def persist_step(step_id: str, result: dict) -> None:
        """步骤结果落库（非致命，失败仅记录日志）"""
        if not task_id:
            return
        try:
            status = result.get("status")
            if status == "ok":
                await runtime._update_step_status(task_id, step_id, RuntimeStepStatus.SUCCEEDED, output_result=result)
            elif status == "waiting_confirm":
                await runtime._update_step_status(task_id, step_id, RuntimeStepStatus.WAITING_CONFIRM)
            else:
                await runtime._update_step_status(task_id, step_id, RuntimeStepStatus.FAILED, last_error=result.get("message", ""))
        except Exception as e:
            logger.warning(f"步骤状态落库失败（非致命）: {e}")

    for layer in layers:
        async def run_one(step_id: str):
            step = steps_by_id[step_id]
            # 1. Policy 判定（RBAC / 风险）
            decision = evaluate_policy(step.action, user_info)
            if decision == PolicyDecision.DENY:
                result = {"status": "denied", "message": f"无权限执行 {step.action}"}
            elif decision == PolicyDecision.REQUIRE_CONFIRMATION:
                result = {"status": "waiting_confirm", "message": f"{step.action} 需要人工确认后执行"}
            else:
                # 2. 步骤间传参（注入上游输出）
                resolved = resolve_params(step.params, results_by_step)
                # 3. 执行步骤
                result = await task_executor.execute_step(
                    step, resolved, messages, context,
                    session_id, user_id, tenant_id, user_permissions,
                )
            await persist_step(step_id, result)
            return step_id, result

        layer_results = await asyncio.gather(*[run_one(sid) for sid in layer])
        for step_id, result in layer_results:
            results_by_step[step_id] = result
            plan_results.append({
                "step_id": step_id,
                "action": steps_by_id[step_id].action,
                "result": result,
            })

    return {"plan_results": plan_results, "task_id": task_id}


async def aggregate_node(state: AgentState) -> dict:
    """结果聚合：把多个子任务结果汇总成一段连贯回答"""
    from app.orchestrator.aggregator import aggregator
    plan_results = state.get("plan_results") or []
    message = await aggregator.aggregate(
        state["user_input"], plan_results, _stream_callback_var.get()
    )
    return {
        "result": {"status": "ok", "data": None, "sql": None, "message": message},
        "agent_name": "planner",
    }


# ─────────────────────────── 路由（确定性条件边） ───────────────────────────

def route_by_intent(state: AgentState) -> str:
    """按意图路由到对应执行节点（纯 Python 条件边，零 LLM）"""
    intent = state.get("intent", "unknown")
    mapping = {
        "query": "data_node",
        "report": "report_node",
        "knowledge": "knowledge_node",
        "create": "write_node",
        "update": "write_node",
        "memory": "conversation_node",
        "chat": "conversation_node",
        "profile": "profile_node",
        "time": "time_node",
        "weather": "weather_node",
        "task_plan": "task_plan_node",
        "task_create": "task_create_node",
        "need_input": "need_input_node",
    }
    return mapping.get(intent, "need_input_node")


def route_after_capability_understanding(state: AgentState) -> str:
    """按白名单能力路由；仅多个显式能力进入规划。"""
    request = _capability_request(state)
    if request is None:
        return route_after_understanding(state)
    if request.missing_fields and not _is_trip_confirmation(state, request):
        return "need_input_node"
    if len(request.capabilities) > 1:
        return "plan_capabilities"
    definition = registry.get(request.capability)
    handlers = {
        "conversation": "conversation_node",
        "order_workflow": "order_workflow_node",
        "my_orders": "my_orders_node",
        "profile": "profile_capability_node", "assistant": "profile_capability_node",
        "permissions": "profile_capability_node",
        "business_trip": "business_trip_node",
        "ota": "ota_node",
        "database": "data_node",
        "knowledge": "knowledge_node",
        "time": "time_node",
        "weather": "weather_node",
    }
    return handlers.get(definition.handler if definition else "", "unavailable_capability_node")


def route_after_understanding(state: AgentState) -> str:
    """旧兼容意图的复杂度路由。"""
    if state.get("requires_planning"):
        return "planning"
    return route_by_intent(state)


def route_after_capability_permission(state: AgentState) -> str:
    """权限快照失败也必须通过 SSE 结果事件返回。"""
    if state.get("error") == "capability_permission_failed":
        return "save_history"
    # OTA 补字段轮：classify_intent 判定为「填空」时置 intent="need_input"，
    # 直接进 need_input_node 挂起等补参，不再进入 ota_node 反复调远程抽取。
    if state.get("intent") == "need_input":
        return "need_input_node"
    if _capability_request(state) is None:
        return "query_understanding"
    return route_after_capability_understanding(state)


def route_after_need_input(state: AgentState) -> str:
    """need_input_node 之后：通用能力补参完成（不再缺字段）→ ota_node；否则落库返回。

    Phase 2 通用化：判定条件改为「能力有 field_labels」而非白名单匹配。
    当前只有 handler=="ota" 的能力会进 ota_node，其他写单据走 _maybe_request_approval。
    """
    request = _capability_request(state)
    if request is not None and not _missing_fields(request.capability, request.entities):
        definition = registry.get(request.capability)
        if definition is not None and definition.handler == "ota":
            return "ota_node"
    return "save_history"


def route_after_validate(state: AgentState) -> str:
    """计划校验失败直接落库结束，否则执行计划"""
    if state.get("error") == "invalid_plan":
        return "save_history"
    return "execute_plan"


def should_skip_after_security(state: AgentState) -> str:
    """安全检查失败则终止，否则继续"""
    if state.get("error") == "unsafe_input":
        return "end"
    return "continue"


# ─────────────────────────── 图构建 ───────────────────────────

def build_graph(checkpointer=None):
    """构建 LangGraph 图

    checkpointer 缺省用 MemorySaver（进程内存）；生产可传入 AsyncPostgresSaver 等持久化实现。
    """
    g = StateGraph(AgentState)

    # 节点注册（包一层进度事件，节点自身逻辑不变）
    g.add_node("security_check", security_check)
    g.add_node("save_user_message", save_user_message)
    g.add_node("classify_intent", _with_progress("正在识别业务能力", classify_intent))
    g.add_node("capability_permission", _with_progress("正在校验权限", capability_permission_node))
    g.add_node("need_input_node", _with_progress("正在等待补充信息...", need_input_node))
    g.add_node("order_workflow_node", _with_progress("正在查询订单审批流程", order_workflow_node))
    g.add_node("my_orders_node", _with_progress("正在查询可访问订单", my_orders_node))
    g.add_node("profile_capability_node", _with_progress("正在读取实时个人资料", profile_capability_node))
    g.add_node("business_trip_node", _with_progress("正在等待确认", business_trip_node))
    g.add_node("ota_node", _with_progress("正在查询票务...", ota_node))
    g.add_node("unavailable_capability_node", unavailable_capability_node)
    g.add_node("plan_capabilities", _with_progress("正在按业务能力执行", plan_capabilities_node))
    g.add_node("data_node", _with_progress("正在生成 SQL 并查询数据库...", data_node))
    g.add_node("knowledge_node", _with_progress("正在检索知识库...", knowledge_node))
    g.add_node("report_node", _with_progress("正在生成报表...", report_node))
    g.add_node("write_node", _with_progress("正在执行写操作...", write_node))
    g.add_node("conversation_node", _with_progress("正在生成回答...", conversation_node))
    g.add_node("profile_node", _with_progress("正在读取个人信息...", profile_node))
    g.add_node("time_node", _with_progress("正在获取时间...", time_node))
    g.add_node("weather_node", _with_progress("正在查询天气...", weather_node))
    g.add_node("task_plan_node", _with_progress("正在规划任务...", task_plan_node))
    g.add_node("task_create_node", _with_progress("正在创建任务...", task_create_node))
    g.add_node("query_understanding", _with_progress("正在分析请求...", query_understanding_node))
    g.add_node("planning", _with_progress("正在拆解任务...", planning_node))
    g.add_node("plan_validate", plan_validate_node)
    g.add_node("execute_plan", _with_progress("正在并行执行任务...", execute_plan_node))
    g.add_node("aggregate", _with_progress("正在汇总结果...", aggregate_node))
    g.add_node("save_history", _with_progress("正在整理查询结果...", save_history))
    g.add_node("memory_extract", memory_extract)

    # 边：安全 → 存储 → 分类 → 路由
    g.add_edge(START, "security_check")
    g.add_conditional_edges(
        "security_check",
        should_skip_after_security,
        {"continue": "save_user_message", "end": END},
    )
    g.add_edge("save_user_message", "classify_intent")
    g.add_edge("classify_intent", "capability_permission")
    g.add_conditional_edges(
        "capability_permission",
        route_after_capability_permission,
        {
            "query_understanding": "query_understanding",
            "planning": "planning",
            "plan_capabilities": "plan_capabilities",
            "conversation_node": "conversation_node",
            "data_node": "data_node",
            "knowledge_node": "knowledge_node",
            "order_workflow_node": "order_workflow_node",
            "my_orders_node": "my_orders_node",
            "profile_capability_node": "profile_capability_node",
            "business_trip_node": "business_trip_node",
            "ota_node": "ota_node",
            "time_node": "time_node",
            "weather_node": "weather_node",
            "unavailable_capability_node": "unavailable_capability_node",
            "need_input_node": "need_input_node",
            "save_history": "save_history",
        },
    )

    # 复杂度路由：复杂请求走规划，简单请求走原单意图路由（零回归）
    g.add_conditional_edges(
        "query_understanding",
        route_after_understanding,
        {
            "planning": "planning",
            "data_node": "data_node",
            "knowledge_node": "knowledge_node",
            "report_node": "report_node",
            "write_node": "write_node",
            "conversation_node": "conversation_node",
            "profile_node": "profile_node",
            "time_node": "time_node",
            "weather_node": "weather_node",
            "task_plan_node": "task_plan_node",
            "task_create_node": "task_create_node",
            "need_input_node": "need_input_node",
        },
    )

    # 规划路径：规划 → 校验 → (执行计划 → 聚合) / (失败 → 落库)
    g.add_edge("planning", "plan_validate")
    g.add_conditional_edges(
        "plan_validate",
        route_after_validate,
        {"execute_plan": "execute_plan", "save_history": "save_history"},
    )
    g.add_edge("execute_plan", "aggregate")
    g.add_edge("aggregate", "save_history")

    # 执行节点 → 保存历史 → 记忆抽取 → 结束
    for node in ("data_node", "knowledge_node", "report_node", "write_node", "conversation_node", "profile_node", "profile_capability_node", "time_node", "weather_node", "task_plan_node", "task_create_node", "order_workflow_node", "my_orders_node", "business_trip_node", "ota_node", "unavailable_capability_node", "plan_capabilities"):
        g.add_edge(node, "save_history")
    # need_input_node：OTA 补参完成 → ota_node；否则落库返回（不能进固定 save_history 边）
    g.add_conditional_edges(
        "need_input_node",
        route_after_need_input,
        {"ota_node": "ota_node", "save_history": "save_history"},
    )
    g.add_edge("save_history", "memory_extract")
    g.add_edge("memory_extract", END)

    return g.compile(checkpointer=checkpointer)


# 编译后的图（惰性初始化）
_compiled_graph = None


def get_graph(checkpointer=None):
    """获取编译后的图（单例）。

    checkpointer 优先级（阶段 6）：
    1. 调用方显式传入 → 强制重建并缓存（测试 / 多实例共享场景）
    2. 已编译过的单例 → 直接返回，避免重复 build_graph
    3. Redis 可用 → RedisCheckpointSaver（持久化跨进程可恢复）
    4. Redis 不可用 → 降级 MemorySaver（保留旧行为，不阻塞主流程）

    生产可显式注入 AsyncPostgresSaver / SqliteSaver 等持久化实现。

    注意：saver 内部序列化 checkpoint 为 msgpack bytes（含非 UTF-8 字节），
    因此 saver 必须用 ``decode_responses=False`` 的 Redis 客户端；项目默认
    [app/memory/session_memory.py](app/memory/session_memory.py) 的连接池是
    ``decode_responses=True``（给 session / ota_pending 用），与 saver 不兼容，
    故此处独立创建一个 bytes-mode 客户端。**不做启动时 ping**：失败由 LangGraph
    运行时自然抛错（fastapi lifespan 的 init_redis 已 ping 过一次，运行时失败
    即视为 Redis 整体故障）。
    """
    global _compiled_graph
    if checkpointer is not None:
        # 调用方显式注入：重建并覆盖单例（幂等依赖调用方）
        _compiled_graph = build_graph(checkpointer=checkpointer)
        return _compiled_graph
    if _compiled_graph is not None:
        # 已编译过：直接返回单例，避免重复 build_graph + 重建 saver 客户端
        return _compiled_graph
    # 显式回滚开关：DISABLE_REDIS_CHECKPOINTER=true → 强制 MemorySaver
    # 用于线上 Redis 故障 / saver 异常时秒级回退（无需改代码）
    from app.config import settings
    if settings.disable_redis_checkpointer:
        logger.warning("DISABLE_REDIS_CHECKPOINTER=true，强制走 MemorySaver（process 内）")
        saver = MemorySaver()
        _compiled_graph = build_graph(checkpointer=saver)
        return _compiled_graph
    try:
        import redis.asyncio as redis_async
        from app.orchestrator.redis_checkpoint_saver import RedisCheckpointSaver

        # 注意：decode_responses=False 是 saver 的硬性要求（msgpack 含非 UTF-8 字节）
        saver_client = redis_async.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            db=settings.redis_db,
            password=settings.redis_password,
            decode_responses=False,
        )
        saver = RedisCheckpointSaver(saver_client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("RedisCheckpointSaver 初始化失败，降级 MemorySaver: %s", exc)
        saver = MemorySaver()
    _compiled_graph = build_graph(checkpointer=saver)
    return _compiled_graph
