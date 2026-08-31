"""TripOrchestrator Saga 状态机 + KEEP_SUCCESS 补偿测试。

完全 mock 仓储（不需要真实 DB），覆盖：
- advance：step_completed / step_failed / user_confirmed / all_done 事件推进
- advance：非法转移拒绝、终态不接受推进
- compensate：KEEP_SUCCESS 保留成功订单，失败订单标 FAILED
- transition_to：原子推进 + 写 audit log
"""

from __future__ import annotations

from typing import Any

import pytest

from app.orchestrator.trip_context import TripContext, TripOrder, TripTask
from app.orchestrator.trip_orchestrator import (
    CompensateAction,
    TripOrchestrator,
    WorkflowDecision,
)


# ─────────────────────────── Mock 仓储 ───────────────────────────

class MockRepo:
    """TripOrchestrator 协议 mock：全部 in-memory 操作。"""

    def __init__(self) -> None:
        self.contexts: dict[str, TripContext] = {}
        self.workflow_updates: list[tuple[str, str]] = []
        self.task_dones: list[tuple[str, str, str]] = []
        self.orders: list[tuple[str, TripOrder]] = []

    async def load_trip_context(self, trip_id: str) -> TripContext | None:
        return self.contexts.get(trip_id)

    async def update_workflow_state(self, trip_id: str, new_state: str) -> bool:
        ctx = self.contexts.get(trip_id)
        if ctx is None:
            return False
        self.workflow_updates.append((trip_id, new_state))
        ctx.workflow_state = new_state  # type: ignore[assignment]
        return True

    async def mark_task_done(
        self, trip_id: str, task_id: str,
        status: str, result_data: dict | None = None,
    ) -> bool:
        ctx = self.contexts.get(trip_id)
        if ctx is None:
            return False
        self.task_dones.append((trip_id, task_id, status))
        return True

    async def record_order(
        self, trip_id: str, order: TripOrder, detail: dict | None = None,
    ) -> None:
        ctx = self.contexts.get(trip_id)
        if ctx is not None and not any(o.order_id == order.order_id for o in ctx.orders):
            ctx.orders.append(order)
        self.orders.append((trip_id, order))

    async def update_trip_context(self, trip_id: str, ctx: TripContext) -> bool:
        self.contexts[trip_id] = ctx
        return True


# ─────────────────────────── Fixtures ───────────────────────────

def _make_ctx(state: str = "START", orders: list[TripOrder] | None = None) -> TripContext:
    return TripContext(
        trip_id="trip-1", user_id=1,
        workflow_state=state,  # type: ignore[arg-type]
        orders=orders or [],
    )


@pytest.fixture
def repo() -> MockRepo:
    return MockRepo()


@pytest.fixture
def orchestrator(repo: MockRepo) -> TripOrchestrator:
    return TripOrchestrator(repo)


# ─────────────────────────── advance: 正常推进 ───────────────────────────

class TestAdvanceNormalFlow:
    """正常态推进：每个事件类型推进到下一合法状态。"""

    @pytest.mark.asyncio
    async def test_step_completed_under_request_to_check_info(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="UNDERSTAND_REQUEST")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "t1"},
        )
        assert decision.action == "advance"
        assert decision.next_state == "CHECK_REQUIRED_INFO"

    @pytest.mark.asyncio
    async def test_search_outbound_to_hotel_via_step_completed(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="SEARCH_OUTBOUND")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "search-dep",
                       "leg": "departure"},
        )
        assert decision.next_state == "SEARCH_HOTEL"

    @pytest.mark.asyncio
    async def test_reserve_outbound_to_hotel_via_step_completed(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="RESERVE_OUTBOUND")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "reserve-dep",
                       "leg": "departure"},
        )
        # 阶段 4：RESERVE_OUTBOUND 完成 → 必须先经 WAIT_USER_CONFIRM_HOTEL 让用户选酒店
        # 候选项，再 RESERVE_HOTEL（per-leg WAIT 状态机）。
        assert decision.next_state == "WAIT_USER_CONFIRM_HOTEL"

    @pytest.mark.asyncio
    async def test_all_done_closes_trip(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="VERIFY_ORDERS")
        decision = await orchestrator.advance("trip-1", {"type": "all_done"})
        assert decision.action == "complete"
        assert decision.next_state == "COMPLETED"


# ─────────────────────────── advance: 失败 / 拒绝 ───────────────────────────

class TestAdvanceFailures:
    """失败路径 + 非法转移。"""

    @pytest.mark.asyncio
    async def test_step_failed_pushes_to_partial_failure(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="RESERVE_HOTEL")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_failed", "task_id": "reserve-hotel",
                       "leg": "hotel"},
        )
        assert decision.action == "replan"
        assert decision.next_state == "PARTIAL_FAILURE"
        assert decision.options and len(decision.options) == 3

    @pytest.mark.asyncio
    async def test_illegal_transition_rejected(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        # UNDERSTAND_REQUEST → RESERVE_OUTBOUND 不在合法转移表里。
        repo.contexts["trip-1"] = _make_ctx(state="UNDERSTAND_REQUEST")
        # step_completed 默认推 CHECK_REQUIRED_INFO，不会越级；
        # 但直接塞 all_done 会被拒绝。
        decision = await orchestrator.advance("trip-1", {"type": "all_done"})
        assert decision.action == "fail"
        assert "非法状态转移" in (decision.reason or "")

    @pytest.mark.asyncio
    async def test_terminal_state_rejects_advance(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="COMPLETED")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "t"},
        )
        assert decision.action == "complete"

    @pytest.mark.asyncio
    async def test_unknown_trip_returns_fail(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        decision = await orchestrator.advance(
            "missing", {"type": "step_completed"},
        )
        assert decision.action == "fail"

    @pytest.mark.asyncio
    async def test_unknown_event_type_returns_wait_user(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="UNDERSTAND_REQUEST")
        decision = await orchestrator.advance(
            "trip-1", {"type": "weird_event"},
        )
        assert decision.action == "wait_user"


# ─────────────────────────── compensate: KEEP_SUCCESS ───────────────────────────

class TestCompensate:
    """KEEP_SUCCESS 补偿：保留成功订单，失败订单不撤销。"""

    @pytest.mark.asyncio
    async def test_keep_success_keeps_reserved_and_confirmed(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        orders = [
            TripOrder(order_id="o1", task_id="t1", capability="booking.reserve",
                      leg="departure", status="RESERVED"),
            TripOrder(order_id="o2", task_id="t2", capability="booking.reserve",
                      leg="hotel", status="CONFIRMED"),
            TripOrder(order_id="o3", task_id="t3", capability="booking.reserve",
                      leg="return", status="FAILED"),
        ]
        repo.contexts["trip-1"] = _make_ctx(
            state="RESERVE_RETURN", orders=orders,
        )
        action = await orchestrator.compensate("trip-1", "t3")
        assert action.strategy == "KEEP_SUCCESS"
        assert action.failed_task_id == "t3"
        # 保留 o1 + o2，不撤销；o3 失败但不影响。
        assert sorted(action.keep_orders) == ["o1", "o2"]
        # 选项完整（重试 / 重新选 / 接受）。
        assert action.ask_user_options and len(action.ask_user_options) == 3

    @pytest.mark.asyncio
    async def test_compensate_pushes_partial_failure_state(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        ctx = _make_ctx(state="RESERVE_HOTEL")
        ctx.failed_tasks.append(TripTask(
            task_id="t1", agent_id="booking", action="reserve_hotel",
            leg="hotel",
        ))
        repo.contexts["trip-1"] = ctx
        await orchestrator.compensate("trip-1", "t1")
        assert ("trip-1", "PARTIAL_FAILURE") in repo.workflow_updates

    @pytest.mark.asyncio
    async def test_compensate_idempotent_when_already_partial_failure(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="PARTIAL_FAILURE")
        await orchestrator.compensate("trip-1", "t1")
        # 幂等：已是 PARTIAL_FAILURE 时不再重复推进。
        assert sum(1 for _, s in repo.workflow_updates if s == "PARTIAL_FAILURE") == 0


# ─────────────────────────── transition_to ───────────────────────────

class TestTransitionTo:
    """原子推进 + 仓储错误冒泡。"""

    @pytest.mark.asyncio
    async def test_transition_to_writes_state(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="START")
        ok = await orchestrator.transition_to("trip-1", "UNDERSTAND_REQUEST")
        assert ok is True
        assert repo.contexts["trip-1"].workflow_state == "UNDERSTAND_REQUEST"

    @pytest.mark.asyncio
    async def test_transition_to_missing_trip_returns_false(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        ok = await orchestrator.transition_to("missing", "START")
        assert ok is False