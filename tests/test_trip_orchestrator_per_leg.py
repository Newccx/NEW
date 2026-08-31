"""TripOrchestrator per-leg WAIT 状态机测试（阶段 4）。

覆盖：
- TripContext 新增 pending_leg 字段
- 3 个新 per-leg WAIT 状态出边唯一确定
- RESERVE_* 完成后必须先经 WAIT_USER_CONFIRM_* 才进下一预订
- user_confirmed 事件同步 pending_leg + selected_options
- 旧 WAIT_USER_CONFIRM 单态仍兼容（不出边但可读取）

完全 mock 仓储（与 test_trip_orchestrator.py 同款 MockRepo）。
"""

from __future__ import annotations

import pytest

from app.orchestrator.trip_context import TripContext, TripOrder
from app.orchestrator.trip_orchestrator import TripOrchestrator


# ─────────────────────────── Mock 仓储 ───────────────────────────

class MockRepo:
    """TripOrchestrator 协议 mock：全部 in-memory。"""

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
        return True

    async def record_order(
        self, trip_id: str, order: TripOrder, detail: dict | None = None,
    ) -> None:
        self.orders.append((trip_id, order))

    async def update_trip_context(self, trip_id: str, ctx: TripContext) -> bool:
        self.contexts[trip_id] = ctx
        return True


def _make_ctx(state: str = "START") -> TripContext:
    return TripContext(trip_id="trip-1", user_id=1, workflow_state=state)  # type: ignore[arg-type]


@pytest.fixture
def repo() -> MockRepo:
    return MockRepo()


@pytest.fixture
def orchestrator(repo: MockRepo) -> TripOrchestrator:
    return TripOrchestrator(repo)


# ─────────────────────────── TripContext.pending_leg ───────────────────────────

class TestPendingLegField:
    """TripContext 阶段 4 新增 pending_leg 字段。"""

    def test_pending_leg_default_none(self):
        ctx = TripContext(trip_id="t1", user_id=1)
        assert ctx.pending_leg is None

    def test_pending_leg_accepts_valid_leg(self):
        ctx = TripContext(
            trip_id="t1", user_id=1,
            pending_leg="departure",  # type: ignore[arg-type]
        )
        assert ctx.pending_leg == "departure"

    def test_workflow_states_tuple_has_per_leg_states(self):
        """WORKFLOW_STATES 元组含 3 个新 per-leg WAIT 状态。"""
        from app.orchestrator.trip_context import WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_DEPARTURE" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_HOTEL" in WORKFLOW_STATES
        assert "WAIT_USER_CONFIRM_RETURN" in WORKFLOW_STATES


# ─────────────────────────── per-leg WAIT 状态出边 ───────────────────────────

class TestPerLegWaitTransitions:
    """3 个 per-leg WAIT 状态 → 各自唯一预订阶段（状态机自描述）。"""

    @pytest.mark.asyncio
    async def test_wait_confirm_departure_user_confirmed_to_reserve_outbound(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM_DEPARTURE")
        decision = await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-departure",
                       "leg": "departure", "option_id": "FL1"},
        )
        assert decision.action == "advance"
        assert decision.next_state == "RESERVE_OUTBOUND"

    @pytest.mark.asyncio
    async def test_wait_confirm_hotel_user_confirmed_to_reserve_hotel(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM_HOTEL")
        decision = await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-hotel",
                       "leg": "hotel", "option_id": "H1"},
        )
        assert decision.next_state == "RESERVE_HOTEL"

    @pytest.mark.asyncio
    async def test_wait_confirm_return_user_confirmed_to_reserve_return(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM_RETURN")
        decision = await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-return",
                       "leg": "return", "option_id": "T1"},
        )
        assert decision.next_state == "RESERVE_RETURN"


# ─────────────────────────── RESERVE → WAIT 链 ───────────────────────────

class TestReserveToWaitChaining:
    """RESERVE_* step_completed 后必须经 WAIT_USER_CONFIRM_* 才进下一预订。"""

    @pytest.mark.asyncio
    async def test_reserve_outbound_completed_to_wait_confirm_hotel(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="RESERVE_OUTBOUND")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "reserve-dep",
                       "leg": "departure"},
        )
        assert decision.next_state == "WAIT_USER_CONFIRM_HOTEL"

    @pytest.mark.asyncio
    async def test_reserve_hotel_completed_to_wait_confirm_return(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="RESERVE_HOTEL")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "reserve-hotel",
                       "leg": "hotel"},
        )
        assert decision.next_state == "WAIT_USER_CONFIRM_RETURN"

    @pytest.mark.asyncio
    async def test_reserve_return_completed_to_confirm_bookings(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        """最后一个 RESERVE_ 完成后直接进 CONFIRM_BOOKINGS（不再进 WAIT）。"""
        repo.contexts["trip-1"] = _make_ctx(state="RESERVE_RETURN")
        decision = await orchestrator.advance(
            "trip-1", {"type": "step_completed", "task_id": "reserve-return",
                       "leg": "return"},
        )
        assert decision.next_state == "CONFIRM_BOOKINGS"


# ─────────────────────────── pending_leg 同步 ───────────────────────────

class TestPendingLegSync:
    """user_confirmed 事件触发 pending_leg + selected_options 同步。"""

    @pytest.mark.asyncio
    async def test_user_confirmed_syncs_pending_leg_and_selected_options(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM_DEPARTURE")
        await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-dep",
                       "leg": "departure", "option_id": "FL1"},
        )
        ctx = repo.contexts["trip-1"]
        assert ctx.pending_leg == "departure"
        assert ctx.selected_options.get("departure") == "FL1"

    @pytest.mark.asyncio
    async def test_pending_leg_updates_for_each_leg_in_sequence(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        """完整 trip 走完三段：departure → hotel → return，pending_leg 依次更新。"""
        # 第 1 段：departure
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM_DEPARTURE")
        await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-dep",
                       "leg": "departure", "option_id": "FL1"},
        )
        assert repo.contexts["trip-1"].pending_leg == "departure"
        assert repo.contexts["trip-1"].selected_options == {"departure": "FL1"}

        # 第 2 段：hotel
        repo.contexts["trip-1"].workflow_state = "WAIT_USER_CONFIRM_HOTEL"
        await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-hotel",
                       "leg": "hotel", "option_id": "H1"},
        )
        assert repo.contexts["trip-1"].pending_leg == "hotel"
        assert repo.contexts["trip-1"].selected_options == {"departure": "FL1", "hotel": "H1"}

        # 第 3 段：return
        repo.contexts["trip-1"].workflow_state = "WAIT_USER_CONFIRM_RETURN"
        await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "task_id": "select-return",
                       "leg": "return", "option_id": "T1"},
        )
        assert repo.contexts["trip-1"].pending_leg == "return"
        assert repo.contexts["trip-1"].selected_options == {
            "departure": "FL1", "hotel": "H1", "return": "T1",
        }


# ─────────────────────────── 向后兼容 ───────────────────────────

class TestLegacyCompatibility:
    """旧 WAIT_USER_CONFIRM 单态仍存在（不出边但不影响读取）。"""

    @pytest.mark.asyncio
    async def test_legacy_wait_user_confirm_no_outgoing_edges(
        self, repo: MockRepo, orchestrator: TripOrchestrator,
    ):
        """旧态 WAIT_USER_CONFIRM 收到 user_confirmed 仍按 leg 推进（向后兼容）。"""
        repo.contexts["trip-1"] = _make_ctx(state="WAIT_USER_CONFIRM")
        decision = await orchestrator.advance(
            "trip-1", {"type": "user_confirmed", "leg": "departure"},
        )
        # 旧逻辑：WAIT_USER_CONFIRM + leg=departure → RESERVE_OUTBOUND（兼容旧数据）
        assert decision.next_state == "RESERVE_OUTBOUND"

    def test_legacy_wait_user_confirm_state_can_be_set(self):
        """旧态仍可在 TripContext 上设置（已有 DB 行可能用到）。"""
        ctx = TripContext(
            trip_id="t1", user_id=1,
            workflow_state="WAIT_USER_CONFIRM",  # type: ignore[arg-type]
        )
        assert ctx.workflow_state == "WAIT_USER_CONFIRM"