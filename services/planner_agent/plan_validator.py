"""Plan IR 强校验。

校验项：
1. agent_id 在 Registry 中存在（active 或 stale 状态）
2. action 在目标 agent 的 AgentCard.capabilities 中登记
3. 必填参数齐全（capability.required_params ⊆ params）
4. 依赖关系合法（after 引用的 ID 都在 steps 中，无循环依赖）
5. leg 字段提示：OTA 行程相关 step（search_flights/search_hotels/search_trains）
   缺失 leg 时记录 warning，便于后续优化 LLM prompt；不阻断校验（ota-coordinator
   的 _aggregate_options 已有兜底逻辑）。

校验失败抛出 PlanValidationError（含失败步骤 ID + 原因）。
"""

import logging
from typing import Any

from services.planner_agent.plan_ir import Plan, PlanStep

logger = logging.getLogger(__name__)


class PlanValidationError(Exception):
    """Plan 校验失败（带失败原因）。"""

    def __init__(self, reason: str, step_id: str = "", extra: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.step_id = step_id
        self.extra = extra or {}


class PlanValidator:
    """Plan 强校验器。

    使用：
        validator = PlanValidator(registry_cards=[card1, card2, ...])
        await validator.validate(plan)
    """

    def __init__(self, registry_cards: list[dict] | None = None):
        """registry_cards：来自 AgentRegistry 的 AgentCard 列表。

        每个元素须为 AgentCard.model_dump() 或 AgentCard 实例。
        构造时不强制要求；validate 时再传入。
        """
        self._cards_by_id: dict[str, Any] = {}
        if registry_cards:
            self._register_cards(registry_cards)

    def _register_cards(self, cards: list[Any]) -> None:
        for c in cards:
            agent_id = c.get("agent_id") if isinstance(c, dict) else c.agent_id
            if agent_id:
                self._cards_by_id[agent_id] = c

    def load_from_registry(self, cards: list[Any]) -> None:
        """重新载入 AgentCard 列表（每次 validate 前调用，避免缓存过期）。"""
        self._cards_by_id.clear()
        self._register_cards(cards)

    def get_cards(self) -> dict[str, Any]:
        return dict(self._cards_by_id)

    async def validate(self, plan: Plan) -> None:
        """强校验 Plan。失败抛 PlanValidationError。"""
        # 1. 收集 step id 用于依赖检查
        step_ids = {s.id for s in plan.steps}

        # 2. 依赖图（用于循环检测）
        adjacency: dict[str, list[str]] = {s.id: list(s.after) for s in plan.steps}

        # 3. 逐 step 校验
        for step in plan.steps:
            await self._validate_step(step, step_ids)

        # 4. 循环依赖检测（DFS）
        self._check_cycles(adjacency)

    async def _validate_step(self, step: PlanStep, step_ids: set[str]) -> None:
        # 3.1 agent_id 必填
        if not step.agent_id:
            raise PlanValidationError(
                reason="step 缺少 agent_id",
                step_id=step.id,
            )

        # 3.2 action 必填
        if not step.action:
            raise PlanValidationError(
                reason="step 缺少 action",
                step_id=step.id,
                extra={"agent_id": step.agent_id},
            )

        # 3.3 agent_id 必须在 Registry 中（active 或 stale）
        card = self._cards_by_id.get(step.agent_id)
        if card is None:
            raise PlanValidationError(
                reason=f"目标 agent 未在 Registry 注册: {step.agent_id}",
                step_id=step.id,
                extra={"agent_id": step.agent_id, "action": step.action},
            )

        # 3.4 action 必须在该 agent 的 capabilities 中
        capabilities = card.get("capabilities") if isinstance(card, dict) else card.capabilities
        capability_names = {c.get("name") if isinstance(c, dict) else c.name for c in (capabilities or [])}
        if step.action not in capability_names:
            raise PlanValidationError(
                reason=f"action 不在 agent 能力白名单中: {step.action}",
                step_id=step.id,
                extra={
                    "agent_id": step.agent_id,
                    "action": step.action,
                    "available_capabilities": sorted(capability_names),
                },
            )

        # 3.5 必填参数检查
        cap_def = next(
            (c for c in (capabilities or []) if (c.get("name") if isinstance(c, dict) else c.name) == step.action),
            None,
        )
        if cap_def is not None:
            required = cap_def.get("required_params", []) if isinstance(cap_def, dict) else cap_def.required_params
            missing = [p for p in required if p not in step.params]
            if missing:
                raise PlanValidationError(
                    reason=f"action 必填参数缺失: {missing}",
                    step_id=step.id,
                    extra={"agent_id": step.agent_id, "action": step.action, "missing": missing},
                )

        # 3.6 after 依赖的 step_id 必须存在
        for dep in step.after:
            if dep not in step_ids:
                raise PlanValidationError(
                    reason=f"after 依赖的 step_id 不存在: {dep}",
                    step_id=step.id,
                    extra={"missing_dep": dep},
                )

        # 3.7 OTA leg 提示：read 步骤缺失 leg 时记录 warning（不阻断）
        # ota-coordinator _aggregate_options 已有兜底（按 action 顺序推断 leg），
        # 但缺 leg 会让前端看不到"该段暂无方案"提示，故此处给出 warning 提醒优化 prompt。
        _OTA_READ_ACTIONS = {"search_flights", "search_hotels", "search_trains"}
        if step.mode == "read" and step.action in _OTA_READ_ACTIONS and not step.leg:
            logger.warning(
                "OTA read step 缺 leg 字段（不影响执行，ota-coordinator 兜底推断）: "
                "step_id=%s action=%s agent_id=%s",
                step.id, step.action, step.agent_id,
            )

    def _check_cycles(self, adjacency: dict[str, list[str]]) -> None:
        """DFS 检测循环依赖。"""
        WHITE, GRAY, BLACK = 0, 1, 2
        color: dict[str, int] = {k: WHITE for k in adjacency}

        def dfs(node: str) -> None:
            color[node] = GRAY
            for nxt in adjacency.get(node, []):
                if nxt not in color:
                    continue
                if color[nxt] == GRAY:
                    raise PlanValidationError(
                        reason=f"检测到循环依赖: {node} -> {nxt}",
                        step_id=node,
                        extra={"cycle_path": [node, nxt]},
                    )
                if color[nxt] == WHITE:
                    dfs(nxt)
            color[node] = BLACK

        for n in list(adjacency.keys()):
            if color[n] == WHITE:
                dfs(n)


__all__ = ["PlanValidationError", "PlanValidator"]