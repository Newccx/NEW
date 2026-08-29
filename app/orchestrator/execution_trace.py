"""面向用户展示的执行链路事件。

设计目标：让用户在 UI 上看到「每一步处理了什么数据 / 调了哪个外部服务 / 在哪一步失败」。
事件字段：
- 基础：node（编排节点名）/ action（人类可读动作）/ detail（短说明）/ status（completed/failed）
- 输入：input（dict）—— 本步骤接收的关键数据
- 输出：output（dict/list）—— 本步骤返回的数据摘要
- 调用目标：target（str）—— 外部服务 URL / agent_id（如 ota-coordinator / flight-agent-v1）
- 耗时：duration_ms（int）—— 本步骤耗时
- 错误：error（dict）—— {type, message, hint}，status=failed 时必填

特殊事件：
- type="need_confirm"：OTA 行程方案等待用户在前端选定/确认时推送，
  前端据此渲染确认 UI（plan 步骤列表 + option 单选卡片 + 确认/取消按钮）。
"""

from typing import Any


def execution_trace_event(
    *,
    node: str,
    action: str,
    detail: str = "",
    status: str = "completed",
    input: Any | None = None,
    output: Any | None = None,
    target: str | None = None,
    duration_ms: int | None = None,
    error: dict | None = None,
) -> dict:
    """构造 SSE 进度事件。input/output 仅当非空时透传，避免事件体积膨胀。"""
    event: dict[str, Any] = {
        "type": "progress",
        "node": node,
        "action": action,
        "detail": detail,
        "status": status,
    }
    # 用 truthy 判断过滤 None / 空 dict / 空列表 / 空字符串，避免 SSE 噪音
    if input:
        event["input"] = input
    if output:
        event["output"] = output
    if target:
        event["target"] = target
    if duration_ms is not None:
        event["duration_ms"] = duration_ms
    if error:
        event["error"] = error
    return event


def need_confirm_event(
    *,
    capability: str,
    request_id: str,
    plan: dict | None = None,
    options: list | None = None,
    leg_summaries: list | None = None,
    message: str = "",
) -> dict:
    """推送 OTA 行程确认卡片事件（前端渲染确认 UI）。

    与 execution_trace_event 区别：type="need_confirm" 表示「这是等待用户操作的中间态」，
    前端不仅要在执行链路面板里展示，还要渲染 option 单选卡片并允许用户点确认。

    Args:
        capability: 业务能力 ID（book_flight / book_train / book_hotel / book_trip）
        request_id: ota-coordinator plan() 返回的待确认 ID，前端回传时用
        plan: 行程方案主结构（包含 legs / total_price / summary 等），可选
        options: 可选项列表（每项含 option_id / leg / summary），可选
        leg_summaries: 各段行程摘要（如航班/车次/酒店简述），可选
        message: 给用户看的引导文案（可空）

    Returns:
        dict: SSE 事件 dict；type="need_confirm"，None/空值不写入
    """
    event: dict[str, Any] = {
        "type": "need_confirm",
        "capability": capability,
        "request_id": request_id,
    }
    # None / 空值不写入，避免 SSE 噪音；与 execution_trace_event 的过滤策略一致
    if plan:
        event["plan"] = plan
    if options:
        event["options"] = options
    if leg_summaries:
        event["leg_summaries"] = leg_summaries
    if message:
        event["message"] = message
    return event


__all__ = ["execution_trace_event", "need_confirm_event"]
