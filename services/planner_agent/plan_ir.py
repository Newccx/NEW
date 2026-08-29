"""A2A Plan IR 数据模型。

与 app/orchestrator/plan_schema.py 的区别：
- app/orchestrator/plan_schema.py：内部 LangGraph 编排的 Plan IR（action 是业务能力 ID）
- 本文件：planner-agent 输出给 ota-coordinator 的 Plan IR（action 是 A2A capability，agent_id 是 worker agent）

设计原则：
- Plan IR 只表达"做什么 + 任务间依赖"，不规定执行细节（timeout/retry 由 ota-coordinator 补全）
- PlanStep.agent_id：目标 worker agent 的 agent_id（必须在 Registry 中存在）
- PlanStep.action：A2A capability name（必须存在于目标 agent 的 AgentCard.capabilities）
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PlanStep(BaseModel):
    """单个 A2A 任务步骤。

    Attributes:
        id: 步骤唯一标识（如 s1 / s2）
        agent_id: 目标 worker agent（如 "flight-agent-v1"）
        action: A2A capability name（如 "search_flights"），必须属于 agent_id 的能力白名单
        params: 步骤入参
        after: 依赖的前置步骤 ID 列表（空表示无依赖，可与同级并行）
        rationale: LLM 生成时的理由，便于审计（可空）
        mode: 步骤副作用类型：read 仅查询；write 产生副作用（需用户确认/幂等键）
        requires_confirmation: 是否在执行前需要用户确认（典型：wait_user_confirm / pay）
        options_ref: 关联到上层 options 列表的 ref id（前端用来预填选择项，可空）
        idempotency_key: 幂等键（WRITE 步骤必填；READ 步骤可空）
        leg: 行程分腿标识（book_trip 场景区分 departure/hotel/return）
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    agent_id: str
    action: str
    params: dict = Field(default_factory=dict)
    after: list[str] = Field(default_factory=list)
    rationale: str | None = None

    # 阶段 2 扩展字段（全部 default，向下兼容）
    mode: Literal["read", "write"] = "read"
    requires_confirmation: bool = False
    options_ref: str | None = None
    idempotency_key: str | None = None
    leg: Literal["departure", "hotel", "return"] | None = None


class Plan(BaseModel):
    """planner-agent 输出的行程计划。

    Attributes:
        goal: 计划目标（用户请求的原文 / 改写）
        steps: 步骤列表（至少 1 步）
    """

    goal: str
    steps: list[PlanStep]


def plan_from_dict(data: dict) -> Plan:
    """从 LLM 输出的 dict 构造 Plan（容忍字段缺失/类型偏差）。

    Raises:
        ValueError: 缺 goal / steps 或 steps 为空
    """
    if not isinstance(data, dict):
        raise ValueError("LLM 输出不是 JSON 对象")

    goal = (data.get("goal") or "").strip()
    if not goal:
        raise ValueError("Plan 缺少 goal 字段或为空")
    steps_raw = data.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("Plan 缺少 steps 字段或为空")

    steps: list[PlanStep] = []
    for i, s in enumerate(steps_raw):
        if not isinstance(s, dict):
            continue
        try:
            steps.append(PlanStep(
                id=s.get("id") or f"s{i + 1}",
                agent_id=(s.get("agent_id") or "").strip(),
                action=(s.get("action") or "").strip(),
                params=s.get("params") or {},
                after=s.get("after") or s.get("depends_on") or [],
                rationale=s.get("rationale"),
                # 阶段 2 新字段（缺失时落到 default，保持向下兼容）
                mode=s.get("mode") or "read",
                requires_confirmation=bool(s.get("requires_confirmation", False)),
                options_ref=s.get("options_ref"),
                idempotency_key=s.get("idempotency_key"),
                leg=s.get("leg"),
            ))
        except Exception as e:
            raise ValueError(f"step #{i + 1} 字段非法: {e}") from e

    if not steps:
        raise ValueError("Plan steps 全部被过滤为空")

    return Plan(goal=goal, steps=steps)


__all__ = ["Plan", "PlanStep", "plan_from_dict"]