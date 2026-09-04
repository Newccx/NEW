"""ota-coordinator 客户端：主服务转发订票/查票请求到 OTA 多智能体子系统。

主服务识别到 book_flight / book_train / book_hotel / book_trip 能力后，
把用户原文 + 能力 ID 转发给 ota-coordinator 的 /api/v1/plan，
由其编排 planner-agent → worker agent 查询真实 TripSim 数据，再聚合成 CapabilityResult。

两阶段流程（阶段 2 改造）：
- plan()：POST /api/v1/plan → 返回 waiting_confirm 状态（含 plan/options/leg_summaries）
- confirm()：POST /api/v1/confirm → 用户从 option 卡片选定后真正出票/预订
- chat()：保留为薄包装，直接调 plan()，向后兼容旧调用方

设计：
- 只做转发 + 结果聚合，不做参数抽取（由 ota-coordinator 负责）
- 网络不可达 / 超时 → status=error，绝不回退到通用 SQL 或编造数据
- 待确认行程存 Redis（a2a:ota-pending:{request_id}），TTL 15 分钟自动过期
"""

import logging
import os
import time as _time
from uuid import uuid4

import httpx

from app.orchestrator.capability_schema import CapabilityResult
from app.services.ota_pending_store import (
    consume_pending_plan,
    load_pending_plan,
    save_pending_plan,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://ota-coordinator:8000"

# ota-coordinator overall_status → 主服务 CapabilityResult.status
_STATUS_MAP = {
    "completed": "ok",
    "partial": "ok",
    "failed": "error",
    "rejected": "not_found",
}

def _short_time(value) -> str:
    """把 ISO 时间串截取为 HH:MM。"""
    text = str(value or "")
    return text.split("T")[1][:5] if "T" in text else text


class OtaCoordinatorClient:
    """转发订票请求到 ota-coordinator 并聚合结果。

    两阶段流程：
    - plan()  → 返回 waiting_confirm 状态（含 plan/options/leg_summaries）
    - confirm() → 提交用户选定的 option，真正下单/出票
    """

    def __init__(self, base_url: str | None = None, timeout: float = 30.0):
        self.base_url = (base_url or os.environ.get("OTA_COORDINATOR_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.timeout = timeout

    async def plan(
        self,
        *,
        user_input: str,
        capability_id: str | None = None,
        user_id: int,
        session_id: str | None = None,
        trace_id: str | None = None,
        leg: str | None = None,  # 阶段 4：per-leg plan（departure / hotel / return）
        progress_callback: callable = None,
    ) -> CapabilityResult:
        """调用 ota-coordinator 生成行程方案，返回 waiting_confirm 状态。

        流程：
        1. POST {base_url}/api/v1/plan（user_input + capability_id + user_id）
        2. 拿到 plan/options/leg_summaries 后生成 request_id = uuid4()
        3. 把 (user_id, plan_payload) 写入 Redis 待确认表，供 confirm 校验
        4. 如传 progress_callback，附加推送 need_confirm 事件（前端据此渲染确认 UI）
        5. 返回 status="waiting_confirm" 的 CapabilityResult，data 内含 request_id/plan/options

        Args:
            user_input: 用户原始输入（如"明天去北京出差"）
            capability_id: 能力 ID（book_flight/book_train/book_hotel/book_trip）
            user_id: 当前用户 ID（用于 confirm 阶段身份校验）
            session_id: 会话 ID（可选，透传 ota-coordinator）
            trace_id: 链路追踪 ID（可选，X-Trace-Id header）
            leg: 阶段 4 新增——单 leg plan 时只搜该 leg（departure/hotel/return）；
                 None 时按旧路径搜全部 leg（向后兼容）。
            progress_callback: 可选 SSE 进度回调；非 None 时推送 need_confirm 事件
        """
        payload = {"user_input": user_input, "user_id": user_id}
        if capability_id:
            payload["capability_id"] = capability_id
        if session_id:
            payload["session_id"] = session_id
        if leg:
            payload["leg"] = leg  # 阶段 4：透传到 /plan 端点
        headers = {"Content-Type": "application/json"}
        if trace_id:
            headers["X-Trace-Id"] = trace_id

        target_url = f"{self.base_url}/api/v1/plan"

        async def _emit(node: str, action: str, detail: str, status: str = "completed",
                          *, input=None, output=None, error=None, duration_ms=None):
            if progress_callback is None:
                return
            try:
                from app.orchestrator.execution_trace import execution_trace_event
                await progress_callback(execution_trace_event(
                    node=node, action=action, detail=detail, status=status,
                    input=input, output=output, target=self.base_url,
                    duration_ms=duration_ms, error=error,
                ))
            except Exception:
                logger.warning("ota-coordinator plan trace 推送失败", exc_info=True)

        t0 = _time.monotonic()
        await _emit(
            node="ota_coordinator_client",
            action="调用 ota-coordinator 生成行程方案",
            detail=f"能力 {capability_id or 'unknown'} → {target_url}",
            input={"user_input": user_input, "capability_id": capability_id,
                   "user_id": user_id, "session_id": session_id},
        )

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(target_url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator plan 超时: %s", self.base_url)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator plan 调用超时",
                detail=f"已等待 {elapsed}ms 超过 {self.timeout}s。",
                status="failed",
                error={"type": "TimeoutException", "message": str(exc),
                       "hint": "可能是 ota-coordinator planner-agent 链路阻塞，去 ota-coordinator 日志查"},
                duration_ms=elapsed,
            )
            return self._error(capability_id, trace_id, "行程生成超时，请稍后再试")
        except httpx.HTTPError as exc:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator plan 不可达: %s (%s)", self.base_url, exc)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator plan 不可达",
                detail=f"{self.base_url} 连接失败（{type(exc).__name__}）。",
                status="failed",
                error={"type": type(exc).__name__, "message": str(exc),
                       "hint": "检查 ota-coordinator 容器状态与 agent_zs_net 网络连通性"},
                duration_ms=elapsed,
            )
            return self._error(capability_id, trace_id, "票务服务暂不可用，请稍后再试")

        if resp.status_code != 200:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator plan 返回异常状态: %s", resp.status_code)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator plan 返回非 200",
                detail=f"HTTP {resp.status_code}（body: {resp.text[:200] if resp.text else '空'}）",
                status="failed",
                output={"http_status": resp.status_code, "body_preview": resp.text[:200] if resp.text else None},
                error={"type": "HTTPStatusError", "message": f"HTTP {resp.status_code}",
                       "hint": "ota-coordinator 返回非 200，检查 planner-agent 与 worker 链路日志"},
                duration_ms=elapsed,
            )
            return self._error(capability_id, trace_id, "票务服务处理失败，请稍后再试")

        try:
            body = resp.json()
        except ValueError:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator plan 返回非 JSON")
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator plan 返回非 JSON",
                detail="响应体不是合法 JSON；上游服务异常。",
                status="failed",
                duration_ms=elapsed,
            )
            return self._error(capability_id, trace_id, "票务服务返回异常，请稍后再试")

        # 拿行程核心字段（plan/options/leg_summaries），生成 request_id 写入待确认表
        plan_payload = {
            "plan": body.get("plan"),
            "options": body.get("options") or [],
            "leg_summaries": body.get("leg_summaries") or [],
            "missing_fields": body.get("missing_fields") or [],
            "extracted_params": body.get("extracted_params") or {},
            "step_results": body.get("step_results") or [],
            "raw_message": body.get("message"),
        }
        request_id = str(uuid4())
        await save_pending_plan(request_id, user_id, plan_payload)
        elapsed = int((_time.monotonic() - t0) * 1000)

        option_count = len(plan_payload["options"])
        leg_count = len(plan_payload["leg_summaries"])
        await _emit(
            node="ota_coordinator_client",
            action="ota-coordinator 已生成行程方案",
            detail=(
                f"request_id={request_id[:8]}...；方案 {leg_count} 段；可选项 {option_count} 个；"
                f"等待用户确认。"
            ),
            input=None,
            output={
                "request_id": request_id,
                "option_count": option_count,
                "leg_count": leg_count,
                "has_missing_fields": bool(plan_payload["missing_fields"]),
            },
            duration_ms=elapsed,
            status="completed",
        )

        # 推 need_confirm 事件给前端（progress_callback 非 None 时），前端据此渲染确认 UI
        if progress_callback is not None:
            try:
                from app.orchestrator.execution_trace import need_confirm_event
                await progress_callback(need_confirm_event(
                    capability=capability_id or "book_trip",
                    request_id=request_id,
                    plan=plan_payload["plan"],
                    options=plan_payload["options"],
                    leg_summaries=plan_payload["leg_summaries"],
                    message=plan_payload["raw_message"] or "请选择行程方案",
                ))
            except Exception:
                logger.warning("need_confirm 事件推送失败", exc_info=True)

        # 构造 waiting_confirm 状态结果，前端先看到方案卡；用户点确认再走 confirm()
        data: dict = {
            "request_id": request_id,
            "plan": plan_payload["plan"],
            "options": plan_payload["options"],
            "leg_summaries": plan_payload["leg_summaries"],
        }
        if plan_payload["missing_fields"]:
            data["missing_fields"] = plan_payload["missing_fields"]
        if plan_payload["extracted_params"]:
            data["extracted_params"] = plan_payload["extracted_params"]
        message = plan_payload["raw_message"] or "已生成行程方案，请选择后确认"
        # 修 #2：leg_summaries 含空 leg（status=empty）时追加警告，
        # 明确告知用户「这条 leg 当天无方案」而非「系统漏了」；
        # 用户反馈痛点：「没有去程的规划，没有显示具体日期」
        empty_warning = _format_empty_legs_warning(plan_payload["leg_summaries"])
        if empty_warning:
            message = f"{message}（{empty_warning}）"
        # 修 #2 配套：把含警告的 message 同步写进 data["message"]，
        # 让 build_waiting_payload("ota_plan", data) 能从 raw.get("message") 拿到含警告的文本。
        # 否则 LangGraph 走 interrupt 路径时 message 走默认兜底，警告丢失。
        data["message"] = message
        return CapabilityResult(
            status="waiting_confirm",
            capability=capability_id or "book_trip",
            message=message,
            data=data,
            trace_id=trace_id,
        )

    async def confirm(
        self,
        *,
        request_id: str,
        user_id: int,
        trace_id: str | None = None,
        selected_option_ids: list[str] | None = None,
        selected_options: dict[str, str] | None = None,
        progress_callback: callable = None,
    ) -> CapabilityResult:
        """用户确认行程方案后，调用 ota-coordinator 真正下单/出票。

        流程：
        1. 校验 request_id 存在 + 归属 user_id + 未过 TTL（过期/跨用户 → denied）
        2. 从 Redis 待确认表取出缓存的 plan_payload
        3. POST {base_url}/api/v1/confirm，body 含 request_id + selected_options + plan/legs
        4. 把响应结果转成 CapabilityResult 透传

        Args:
            request_id: plan() 返回的待确认 ID
            user_id: 当前用户 ID（与 plan() 必须一致）
            trace_id: 链路追踪 ID（X-Trace-Id header）
            selected_option_ids: 用户在前端选中的 option_id 列表（旧路径，向后兼容）
            selected_options: 用户按 leg 分组选中的 option dict（新路径，per-leg）
            progress_callback: 可选 SSE 进度回调
        """
        pending = await load_pending_plan(request_id)
        if pending is None:
            return CapabilityResult(
                status="denied", capability="book_trip",
                message="确认请求不存在或已失效，请重新发起行程方案",
                data={"error_code": "PENDING_NOT_FOUND"},
                trace_id=trace_id,
            )
        pending_user_id = pending.get("user_id")
        plan_payload = pending.get("plan_payload") or {}
        # 跨用户确认一律拒绝（防越权）
        if pending_user_id != user_id:
            logger.warning("ota confirm 跨用户拒绝: pending_user=%s current_user=%s",
                           pending_user_id, user_id)
            return CapabilityResult(
                status="denied", capability="book_trip",
                message="无权确认该行程方案",
                data={"error_code": "PENDING_USER_MISMATCH"},
                trace_id=trace_id,
            )
        # 归属校验通过后消费 pending 项，阻断并发确认重复提交
        await consume_pending_plan(request_id)

        payload: dict = {
            "request_id": request_id,
            "user_id": user_id,
            "plan": plan_payload.get("plan"),
            "options": plan_payload.get("options") or [],
            "selected_option_ids": selected_option_ids or [],
        }
        # 新路径：per-leg dict（与 selected_option_ids 同时存在时，ota-coordinator 优先用 selected_options）
        if selected_options:
            payload["selected_options"] = dict(selected_options)
        if plan_payload.get("leg_summaries"):
            payload["leg_summaries"] = plan_payload["leg_summaries"]
        if plan_payload.get("extracted_params"):
            payload["extracted_params"] = plan_payload["extracted_params"]
        headers = {"Content-Type": "application/json"}
        if trace_id:
            headers["X-Trace-Id"] = trace_id

        target_url = f"{self.base_url}/api/v1/confirm"

        async def _emit(node: str, action: str, detail: str, status: str = "completed",
                          *, input=None, output=None, error=None, duration_ms=None):
            if progress_callback is None:
                return
            try:
                from app.orchestrator.execution_trace import execution_trace_event
                await progress_callback(execution_trace_event(
                    node=node, action=action, detail=detail, status=status,
                    input=input, output=output, target=self.base_url,
                    duration_ms=duration_ms, error=error,
                ))
            except Exception:
                logger.warning("ota-coordinator confirm trace 推送失败", exc_info=True)

        t0 = _time.monotonic()
        await _emit(
            node="ota_coordinator_client",
            action="调用 ota-coordinator 确认行程",
            detail=f"request_id={request_id[:8]}... → {target_url}",
            input={"request_id": request_id, "user_id": user_id,
                   "selected_option_ids": selected_option_ids or []},
        )

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(target_url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator confirm 超时: %s", self.base_url)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator confirm 调用超时",
                detail=f"已等待 {elapsed}ms 超过 {self.timeout}s。",
                status="failed",
                error={"type": "TimeoutException", "message": str(exc)},
                duration_ms=elapsed,
            )
            return CapabilityResult(
                status="error", capability="book_trip",
                message="行程确认超时，请稍后再试",
                data={"error_code": "OTA_CONFIRM_TIMEOUT"},
                trace_id=trace_id,
            )
        except httpx.HTTPError as exc:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator confirm 不可达: %s (%s)", self.base_url, exc)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator confirm 不可达",
                detail=f"{self.base_url} 连接失败（{type(exc).__name__}）。",
                status="failed",
                error={"type": type(exc).__name__, "message": str(exc)},
                duration_ms=elapsed,
            )
            return CapabilityResult(
                status="error", capability="book_trip",
                message="票务服务暂不可用，请稍后再试",
                data={"error_code": "OTA_CONFIRM_UNREACHABLE"},
                trace_id=trace_id,
            )

        if resp.status_code != 200:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator confirm 返回异常状态: %s", resp.status_code)
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator confirm 返回非 200",
                detail=f"HTTP {resp.status_code}",
                status="failed",
                output={"http_status": resp.status_code},
                error={"type": "HTTPStatusError", "message": f"HTTP {resp.status_code}"},
                duration_ms=elapsed,
            )
            return CapabilityResult(
                status="error", capability="book_trip",
                message="票务服务处理失败，请稍后再试",
                data={"error_code": "OTA_CONFIRM_HTTP_ERROR"},
                trace_id=trace_id,
            )

        try:
            body = resp.json()
        except ValueError:
            elapsed = int((_time.monotonic() - t0) * 1000)
            logger.warning("ota-coordinator confirm 返回非 JSON")
            await _emit(
                node="ota_coordinator_client",
                action="ota-coordinator confirm 返回非 JSON",
                detail="响应体不是合法 JSON。",
                status="failed",
                duration_ms=elapsed,
            )
            return CapabilityResult(
                status="error", capability="book_trip",
                message="票务服务返回异常，请稍后再试",
                data={"error_code": "OTA_CONFIRM_BAD_JSON"},
                trace_id=trace_id,
            )

        # 复用现有 _to_result 聚合（含 step_results/plan/missing_fields）
        # capability_id 推断：plan_payload 内有 capability 时优先用，否则 book_trip
        cap_id = plan_payload.get("capability_id") or "book_trip"
        result = self._to_result(body, cap_id, trace_id)
        elapsed = int((_time.monotonic() - t0) * 1000)
        step_results = body.get("step_results") or []
        await _emit(
            node="ota_coordinator_client",
            action="ota-coordinator 行程确认完成",
            detail=(
                f"request_id={request_id[:8]}...；"
                f"overall={body.get('overall_status')}；{len(step_results)} 步"
            ),
            input=None,
            output={"status": result.status, "step_count": len(step_results)},
            duration_ms=elapsed,
            status="completed" if result.status == "ok" else "failed",
        )
        return result

    async def chat(
        self,
        user_input: str,
        capability_id: str | None = None,
        session_id: str | None = None,
        trace_id: str | None = None,
        progress_callback: callable = None,
    ) -> CapabilityResult:
        """向后兼容的薄包装：直接转调 plan()。

        阶段 2 之前调用方期待 /api/v1/chat 单次返回结果；
        阶段 2 后统一走两阶段（plan→confirm），但保留 chat() 入口
        让旧测试/调用方零回归。
        """
        return await self.plan(
            user_input=user_input,
            capability_id=capability_id,
            user_id=0,  # 向后兼容：旧调用方通常不传 user_id
            session_id=session_id,
            trace_id=trace_id,
            progress_callback=progress_callback,
        )

    @staticmethod
    def _error(capability_id: str | None, trace_id: str | None, message: str) -> CapabilityResult:
        return CapabilityResult(
            status="error", capability=capability_id or "book_trip",
            message=message, data=None, trace_id=trace_id,
        )

    @staticmethod
    def _to_result(body: dict, capability_id: str | None, trace_id: str | None) -> CapabilityResult:
        overall = body.get("overall_status")
        step_results = body.get("step_results") or []
        status = _STATUS_MAP.get(overall, "error")
        data: dict = {"step_results": step_results}
        if body.get("plan"):
            data["plan"] = body["plan"]
        # 始终透传结构化字段，让前端直接渲染「还缺什么」+ 预填表单
        if body.get("missing_fields"):
            data["missing_fields"] = body["missing_fields"]
        if body.get("extracted_params"):
            data["extracted_params"] = body["extracted_params"]

        # message 优先级：ota-coordinator 返回的明确 message 永远透传；
        # 只有当 ota-coordinator 完全没回 message 时才走 _format_message 兜底。
        msg = body.get("message")
        if msg is None:
            msg = _format_message(step_results, overall)

        return CapabilityResult(
            status=status,
            capability=capability_id or "book_trip",
            message=msg,
            data=data,
            trace_id=trace_id,
        )


def _extract_items(step: dict) -> list:
    """从单个 step_result 提取 items 列表。

    worker 返回 {"ok": true, "data": {...}}，StepResult.data 即为该结构；
    兼容内层 data 缺省时直接取 items。
    """
    data = step.get("data") or {}
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    return (inner or {}).get("items") or data.get("items") or []


def _format_empty_legs_warning(leg_summaries: list) -> str:
    """从 leg_summaries 提取空 leg，生成中文警告文本。

    修 #2：当某 leg 的 status="empty" 时，告知用户「这条 leg 没数据，请确认日期或起点终点」
    而不是「系统漏了」。空 leg 顺序按 leg_summaries 原顺序拼接（去程 → 酒店 → 回程）。

    Args:
        leg_summaries: ota-coordinator 返回的 leg 摘要列表，
                       每项含 leg / status / summary 字段。

    Returns:
        中文警告文本（如 "去程、回程当天无方案，请确认日期或起点终点是否正确"）；
        无空 leg 时返回空串。
    """
    if not leg_summaries:
        return ""
    leg_labels = {"departure": "去程", "hotel": "酒店", "return": "回程"}
    empty = [
        leg_labels.get(s.get("leg"), s.get("leg", "?"))
        for s in leg_summaries
        if s.get("status") == "empty"
    ]
    if not empty:
        return ""
    return "、".join(empty) + "当天无方案，请确认日期或起点终点是否正确"


def _format_message(step_results: list, overall: str) -> str:
    """把 step_results 里的真实票务数据格式化为用户可读文本。"""
    if not step_results:
        if overall == "rejected":
            return "暂未识别到明确的订票需求，请补充出发地、目的地和日期后再试"
        return "票务查询未返回结果，请稍后再试"

    sections: list[str] = []
    for sr in step_results:
        if sr.get("status") == "input_required":
            sections.append(f"⚠️ {sr.get('error') or '部分信息需要补充'}")
            continue
        if sr.get("status") != "completed":
            sections.append(f"⚠️ {sr.get('error') or '该步骤处理失败'}")
            continue
        items = _extract_items(sr)
        sections.append(_format_items(items) if items else "- 未找到符合条件的选项")

    return "\n\n".join(sections) or "票务查询未返回结果，请稍后再试"


def _format_items(items: list) -> str:
    """根据 items 字段类型格式化航班 / 车次 / 酒店列表。

    修 #4a：航班行追加日期（MM/DD）让用户能区分不同日期的航班；
    airport code 仍保留（PEK→SHA），完整机场名（如「首都」「虹桥」）保留在 raw 字段，
    前端按需展示。当前文本宽度有限，不嵌入完整机场名避免行过长。
    """
    first = items[0] or {}
    if "flight_no" in first:
        lines = ["为您找到以下航班："]
        for it in items:
            dep_time = it.get("departure_time", "")
            date_short = dep_time.split("T")[0][5:].replace("-", "/") if "T" in dep_time else ""
            date_segment = f" {date_short}" if date_short else ""
            lines.append(
                f"- {it.get('flight_no')} {it.get('airline_name', '')}"
                f"{date_segment} "
                f"{it.get('departure_airport', '')}→{it.get('arrival_airport', '')} "
                f"{_short_time(it.get('departure_time'))}-{_short_time(it.get('arrival_time'))} "
                f"¥{it.get('min_price', '')}"
            )
        return "\n".join(lines)
    if "train_no" in first:
        lines = ["为您找到以下车次："]
        for it in items:
            lines.append(
                f"- {it.get('train_no')} {it.get('departure_station', '')}→{it.get('arrival_station', '')} "
                f"{_short_time(it.get('departure_time'))}-{_short_time(it.get('arrival_time'))} "
                f"¥{it.get('min_price', '')}"
            )
        return "\n".join(lines)
    if "hotel_name" in first:
        lines = ["为您找到以下酒店："]
        for it in items:
            lines.append(
                f"- {it.get('hotel_name')}（{it.get('brand_name', '')}）"
                f"{it.get('star_rating', '')}星 ¥{it.get('min_price', '')}起 "
                f"评分{it.get('rating_score', '')}"
            )
        return "\n".join(lines)
    return "查询结果：\n" + "\n".join(f"- {it}" for it in items)


ota_coordinator_client = OtaCoordinatorClient()


__all__ = ["OtaCoordinatorClient", "ota_coordinator_client"]
