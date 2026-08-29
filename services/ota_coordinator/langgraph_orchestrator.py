"""ota-coordinator LangGraph 编排器。

职责：
- 输入：planner-agent 返回的 Plan IR（plan.steps 含 agent_id + action + params + after）
- 处理：按依赖关系拓扑序执行；每个 step 调对应 worker agent 的 A2A capability
- 输出：聚合后的 dict（含 goal / 各 step 结果 / status）

设计原则（CLAUDE.md: Simplicity First）：
- 不引入真正的 LangGraph StateGraph（仅沿用其"状态机编排"的概念）
- 单文件 ≤ 200 行；执行模型清晰：拓扑序遍历 + 串行 await
- 失败策略：单步失败立即终止整体（fail-fast）；返回 status=partial/failed

依赖：
- A2ADispatcher：实际发 A2A 请求到 worker agent
- services.planner_agent.plan_ir.Plan：上游 planner-agent 的 IR
"""

import logging
from typing import Any, Literal

from services.ota_coordinator.a2a_dispatcher import A2ADispatcher
from services.planner_agent.plan_ir import Plan

logger = logging.getLogger(__name__)


# ─────────────────────────── 执行结果模型 ───────────────────────────

class StepResult:
    """单个 step 的执行结果（用于聚合）。

    status 字面量：
    - completed      成功完成
    - failed         失败（终止编排）
    - input_required 部分信息缺失（不终止，继续后续）
    - skipped        阶段 2：被 mode_filter 过滤掉，未执行
    """

    def __init__(self, step_id: str, status: str, data: dict[str, Any] | None = None, error: str | None = None):
        self.step_id = step_id
        self.status = status  # "completed" / "failed" / "input_required" / "skipped"
        self.data = data or {}
        self.error = error

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"step_id": self.step_id, "status": self.status}
        if self.data:
            out["data"] = self.data
        if self.error:
            out["error"] = self.error
        return out


class OrchestrationResult:
    """整体编排结果"""

    def __init__(self, goal: str, step_results: list[StepResult], overall_status: str):
        self.goal = goal
        self.step_results = step_results
        self.overall_status = overall_status  # "completed" / "partial" / "failed"

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "overall_status": self.overall_status,
            "step_count": len(self.step_results),
            "step_results": [r.to_dict() for r in self.step_results],
        }


# ─────────────────────────── 拓扑序执行 ───────────────────────────

def _topological_order(plan: Plan) -> list[list[str]]:
    """把 plan.steps 按 after 依赖分组，返回层级列表。

    Returns:
        二维列表：levels[i] 是第 i 批可并行执行的 step_id 列表。
        （骨架阶段 ota-coordinator 串行执行，levels 仅用于依赖校验）
    """
    steps_by_id = {s.id: s for s in plan.steps}
    # 入度 = after 列表长度
    in_degree: dict[str, int] = {sid: 0 for sid in steps_by_id}
    for s in plan.steps:
        for dep in s.after:
            if dep not in steps_by_id:
                logger.warning(f"step {s.id} 引用了不存在的依赖 {dep}，忽略")
                continue
            in_degree[s.id] += 1

    levels: list[list[str]] = []
    remaining = set(steps_by_id.keys())
    while remaining:
        # 当前 in_degree == 0 的 step
        ready = sorted([sid for sid in remaining if in_degree[sid] == 0])
        if not ready:
            raise ValueError(f"plan 中存在循环依赖，无法拓扑：剩余 {sorted(remaining)}")
        levels.append(ready)
        for sid in ready:
            remaining.discard(sid)
            # 其他 step 的入度减 1（取决于 sid）
            for other_sid in remaining:
                other = steps_by_id[other_sid]
                if sid in other.after:
                    in_degree[other_sid] -= 1
    return levels


# ─────────────────────────── Orchestrator ───────────────────────────

class OtaOrchestrator:
    """编排器：Plan → 串行 A2A dispatch → 聚合。"""

    def __init__(self, dispatcher: A2ADispatcher):
        self.dispatcher = dispatcher

    async def run_plan(
        self,
        plan: Plan,
        mode_filter: Literal["all", "read", "write"] = "all",
    ) -> OrchestrationResult:
        """执行 Plan（拓扑序 + 串行 await）。

        Args:
            plan: 来自 planner-agent 的 Plan IR
            mode_filter: 阶段 2 扩展，控制执行模式：
                - "all"   : 跑所有步骤（向后兼容；阶段 1 行为）
                - "read"  : 只跑 mode=read 的步骤；write 步骤标记为 skipped
                - "write" : 只跑 mode=write 的步骤；read 步骤标记为 skipped

        Returns:
            OrchestrationResult：含每步结果 + 总体状态

        Raises:
            ValueError: 拓扑错误（循环依赖）
        """
        levels = _topological_order(plan)
        logger.info(f"Plan 拓扑序：{levels}（共 {len(plan.steps)} 步，mode_filter={mode_filter}）")

        steps_by_id = {s.id: s for s in plan.steps}
        step_results: list[StepResult] = []
        overall_status = "completed"
        batch_index = 0

        for batch in levels:
            batch_index += 1
            for step_id in batch:
                step = steps_by_id[step_id]

                # ── 阶段 2：按 mode_filter 跳过不匹配的步骤 ──
                if mode_filter != "all" and step.mode != mode_filter:
                    logger.info(
                        f"[{batch_index}/{len(levels)}] 跳过 step {step_id} → "
                        f"{step.agent_id}/{step.action}（mode={step.mode}, filter={mode_filter}）"
                    )
                    step_results.append(
                        StepResult(step_id=step.id, status="skipped",
                                   data={"reason": f"mode={step.mode} != filter={mode_filter}"})
                    )
                    continue

                logger.info(
                    f"[{batch_index}/{len(levels)}] 执行 step {step_id} → "
                    f"{step.agent_id}/{step.action}"
                )
                try:
                    task = await self.dispatcher.call_worker(
                        agent_id=step.agent_id,
                        action=step.action,
                        params=step.params,
                        task_id=f"ota-{step_id}",
                    )
                    if task.status == "completed":
                        data = _extract_task_data(task)
                        step_results.append(StepResult(step_id=step.id, status="completed", data=data))
                    elif task.status == "input_required":
                        data = _extract_task_data(task)
                        # 透传 worker 返回的具体提示（如「城市无法识别」），缺失时再兜底
                        detail = (data or {}).get("message") or "部分信息需要补充"
                        step_results.append(
                            StepResult(step_id=step.id, status="input_required", data=data,
                                       error=detail),
                        )
                        overall_status = "partial"
                        # 不立即终止，仍继续后续步骤（依赖可能不依赖此 step 的输出）
                    else:  # failed / canceled
                        err_msg = "; ".join(_extract_task_text(task)) or f"step {step.id} failed"
                        step_results.append(StepResult(step_id=step.id, status="failed", error=err_msg))
                        overall_status = "failed"
                        # fail-fast：终止后续
                        logger.error(f"step {step.id} 失败，终止编排：{err_msg}")
                        return OrchestrationResult(plan.goal, step_results, "failed")
                except Exception as e:
                    logger.exception(f"step {step.id} dispatch 异常")
                    step_results.append(StepResult(step_id=step.id, status="failed", error=str(e)))
                    return OrchestrationResult(plan.goal, step_results, "failed")

        if overall_status == "completed" and step_results and any(
            r.status == "input_required" for r in step_results
        ):
            overall_status = "partial"

        return OrchestrationResult(plan.goal, step_results, overall_status)


# ─────────────────────────── Task → 数据提取 ───────────────────────────

def _extract_task_data(task) -> dict[str, Any]:
    """从 Task.artifacts 提取 DataPart.data。"""
    for art in task.artifacts or []:
        for part in art.parts or []:
            # part 可能是 Pydantic 模型或 dict
            if hasattr(part, "type") and part.type == "data":
                return getattr(part, "data", {}) or {}
            if isinstance(part, dict) and part.get("type") == "data":
                return part.get("data") or {}
    return {}


def _extract_task_text(task) -> list[str]:
    """从 Task.messages / artifacts 提取文本（用于错误信息）。"""
    texts: list[str] = []
    for msg in task.messages or []:
        for part in msg.parts or []:
            if hasattr(part, "type") and part.type == "text":
                texts.append(getattr(part, "text", "") or "")
            elif isinstance(part, dict) and part.get("type") == "text":
                texts.append(part.get("text") or "")
    return [t for t in texts if t]


__all__ = ["OtaOrchestrator", "OrchestrationResult", "StepResult", "_topological_order"]