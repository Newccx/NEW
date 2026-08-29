"""行程规划生成器。

输入：用户行程目标（goal）+ 可选上下文（context / user_constraints）
处理：调 LLM 拆解为 A2A 任务序列（Plan IR）
输出：Plan（通过 plan_validator 强校验后返回）

骨架阶段行为：
- 优先尝试调项目内 llm_client.chat()；不可达时降级为规则化 stub Plan
- 这样既能验证端到端流程，又不依赖外部 LLM 服务可达性
- 阶段 4 OTA 接入完成后，stub 替换为更复杂的 LLM 调度
"""

import json
import logging
import re
from typing import Any

from services.planner_agent.plan_ir import Plan, plan_from_dict

logger = logging.getLogger(__name__)


# ─────────────────────────── Prompt 模板 ───────────────────────────

PROMPT_TEMPLATE = """你是行程规划助手。请根据用户目标拆解为 A2A 任务序列，严格按 JSON 输出。

【可用 worker agent 及其能力】（来自 Agent Registry）
{agent_cards_brief}

【输出格式】
{{
  "goal": "用户目标的复述",
  "steps": [
    {{
      "id": "s1",
      "agent_id": "flight-agent-v1 / train-agent-v1 / hotel-agent-v1",
      "action": "上述能力白名单中的 capability name",
      "params": {{...必需参数...}},
      "after": [],
      "rationale": "为什么需要这一步",
      "mode": "read" | "write",
      "requires_confirmation": true | false,
      "options_ref": "可选，关联上层 options 列表 ref id",
      "idempotency_key": "WRITE 步骤必填，格式 {{trip_id}}:{{task_id}}:{{action}}",
      "leg": "departure" | "hotel" | "return"
    }}
  ]
}}

【字段语义】
- mode=read：仅查询，无副作用，可任意重跑（search_*）
- mode=write：产生副作用（create_order / pay / cancel），必须填 idempotency_key
- requires_confirmation：true 时编排器在该步前停下，返回 request_id 让用户确认
- options_ref：用于 wait_user_confirm 步骤关联上层的候选项 ref
- leg：book_trip 场景区分去程/酒店/回程

【book_trip 标准 11 步模板】
1. search_flight_outbound        (read, leg=departure)
2. search_hotel                  (read, leg=hotel)
3. search_flight_return          (read, leg=return)
4. compare_options               (read, options_ref=compare_set, 客户端组装候选项)
5. wait_user_confirm             (write, requires_confirmation=true, options_ref=compare_set)
6. create_flight_outbound_order  (write, leg=departure, idempotency_key=...)
7. create_hotel_order            (write, leg=hotel,        idempotency_key=...)
8. create_flight_return_order    (write, leg=return,      idempotency_key=...)
9. pay_flight_outbound           (write, leg=departure, idempotency_key=...)
10. pay_hotel                    (write, leg=hotel,        idempotency_key=...)
11. pay_flight_return            (write, leg=return,      idempotency_key=...)
（trip_id 由系统分配，{{trip_id}} 占位即可）

约束：
1. 严格使用上方列出的 agent_id 与 action；不可编造
2. 必填参数必须齐全（见每个 capability 的 required_params）
3. 步骤间依赖用 after 表达（如酒店查询需在机票查询后进行）
4. WRITE 步骤必须给 idempotency_key，避免重复扣款
5. 仅输出 JSON，不要任何解释文字

【用户目标】
{goal}

【上下文】
{context}
"""


class PlanGenerator:
    """行程规划生成器"""

    def __init__(self, llm_client: Any = None):
        self.llm_client = llm_client  # None 时降级为 stub

    async def generate(
        self,
        goal: str,
        agent_cards: list[dict] | None = None,
        context: dict | None = None,
        user_constraints: dict | None = None,
    ) -> Plan:
        """生成 Plan IR。

        Args:
            goal: 用户行程目标原文
            agent_cards: Registry 中可用 agent 列表（来自 Registry.get_agent_registry）
            context: 可选上下文（如当前用户/位置/已有订单）
            user_constraints: 可选约束（如预算、出发时间）

        Returns:
            Plan（已 plan_from_dict 解析）

        Raises:
            ValueError: 解析失败
        """
        if not goal or not goal.strip():
            raise ValueError("goal 不能为空")

        if self.llm_client is None:
            logger.info("LLM client 不可用，降级为 stub Plan")
            return self._stub_plan(goal, agent_cards or [], context)

        # 构造 prompt
        cards_brief = self._summarize_cards(agent_cards or [])
        prompt = PROMPT_TEMPLATE.format(
            agent_cards_brief=cards_brief,
            goal=goal.strip(),
            context=json.dumps(context or {}, ensure_ascii=False),
        )

        try:
            raw = await self.llm_client.chat(prompt)
        except Exception as e:
            logger.warning(f"LLM 调用失败，降级为 stub: {e}")
            return self._stub_plan(goal, agent_cards or [], context)

        # 解析 LLM 输出
        plan_dict = self._extract_json(raw)
        return plan_from_dict(plan_dict)

    def _summarize_cards(self, cards: list[dict]) -> str:
        """压缩 AgentCard 列表为提示词片段。"""
        lines = []
        for c in cards:
            agent_id = c.get("agent_id", "")
            name = c.get("name", "")
            lines.append(f"- {agent_id} ({name})")
            for cap in c.get("capabilities", []) or []:
                req = ", ".join(cap.get("required_params", []) or [])
                lines.append(f"  - {cap.get('name')}: 必填=[{req}]")
        return "\n".join(lines) if lines else "（无可用 agent）"

    def _extract_json(self, raw: str) -> dict:
        """从 LLM 文本中提取首个 JSON 对象（容忍 ```json ... ``` 包裹）。"""
        text = raw.strip()
        # 去掉 markdown 围栏
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
        # 取首个 { ... } 块
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError("LLM 输出中找不到 JSON 对象")
        return json.loads(match.group(0))

    def _stub_plan(self, goal: str, agent_cards: list[dict], context: dict | None = None) -> Plan:
        """降级 Plan（骨架阶段 + 阶段 2 WAIT_USER_CONFIRM 模板）。

        路由规则（关键词 → 模板）：
        - 出差/行程/差旅/商务出行 → book_trip 11 步（search×3 + compare + wait_user_confirm
                                       + create×3 + pay×3，含 WRITE 幂等键 + 用户确认节点）
        - 机票/航班/flight          → book_flight 4 步（search + wait_user_confirm + create + pay）
        - 酒店/住宿/hotel           → book_hotel 3 步（search + wait_user_confirm + create）
        - 火车/高铁/train           → book_train 3 步（search + wait_user_confirm + create）

        params 从 context.extracted_params 填充（ota-coordinator 已抽取），
        缺省时用 "TODO" 兜底，让 plan_validator 必填参数校验通过。
        WRITE 步骤的 idempotency_key 统一填 "{trip_id}:{task_id}:{action}"。
        """
        extracted = (context or {}).get("extracted_params") or {}
        lower = goal.lower()

        # 兜底 trip_id / task_id（stub 阶段没有真实 trip，由前端/后续 RPC 注入）
        trip_id = extracted.get("trip_id") or "trip-stub"
        task_id = extracted.get("task_id") or "task-stub"

        def _idem(action: str) -> str:
            """生成符合规范的幂等键：{trip_id}:{task_id}:{action}"""
            return f"{trip_id}:{task_id}:{action}"

        steps: list[dict] = []

        # ──────────────── book_trip：出差/行程 11 步标准模板 ────────────────
        is_trip = any(k in lower for k in ["出差", "行程", "差旅", "商务出行"])
        if is_trip:
            steps = [
                # 1) 去程航班查询（read, leg=departure）
                {
                    "id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                    "params": {
                        "from_city": extracted.get("from_city", "TODO"),
                        "to_city": extracted.get("to_city", "TODO"),
                        "date": extracted.get("depart_date", extracted.get("date", "TODO")),
                    },
                    "after": [],
                    "rationale": "去程航班查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "departure",
                },
                # 2) 酒店查询（read, leg=hotel）
                {
                    "id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                    "params": {
                        "city": extracted.get("to_city", extracted.get("city", "TODO")),
                        "check_in": extracted.get("depart_date", "TODO"),
                        "check_out": extracted.get("return_date", "TODO"),
                    },
                    "after": ["s1"],
                    "rationale": "酒店查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "hotel",
                },
                # 3) 回程航班查询（read, leg=return）
                {
                    "id": "s3", "agent_id": "flight-agent-v1", "action": "search_flights",
                    "params": {
                        "from_city": extracted.get("to_city", "TODO"),
                        "to_city": extracted.get("from_city", "TODO"),
                        "date": extracted.get("return_date", "TODO"),
                    },
                    "after": ["s2"],
                    "rationale": "回程航班查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "return",
                },
                # 4) 客户端组装 compare 结果（read，ota-coordinator 在 step 数据里回传候选项）
                {
                    "id": "s4", "agent_id": "ota-coordinator-v1", "action": "compare_options",
                    "params": {"ref": "compare_set"},
                    "after": ["s3"],
                    "rationale": "前端组装 compare 候选项（read）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": "compare_set", "idempotency_key": None,
                    "leg": None,
                },
                # 5) 等用户确认（write，编排器在此停下返回 request_id）
                {
                    "id": "s5", "agent_id": "ota-coordinator-v1", "action": "wait_user_confirm",
                    "params": {"ref": "compare_set"},
                    "after": ["s4"],
                    "rationale": "等待用户确认 compare 结果（write，触发 WAIT_USER_CONFIRM）",
                    "mode": "write", "requires_confirmation": True,
                    "options_ref": "compare_set", "idempotency_key": _idem("wait_user_confirm"),
                    "leg": None,
                },
                # 6) 创建去程订单（write）
                {
                    "id": "s6", "agent_id": "flight-agent-v1", "action": "create_order",
                    "params": {"leg": "departure"},
                    "after": ["s5"],
                    "rationale": "创建去程航班订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_flight_outbound_order"),
                    "leg": "departure",
                },
                # 7) 创建酒店订单（write）
                {
                    "id": "s7", "agent_id": "hotel-agent-v1", "action": "create_order",
                    "params": {"leg": "hotel"},
                    "after": ["s5"],
                    "rationale": "创建酒店订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_hotel_order"),
                    "leg": "hotel",
                },
                # 8) 创建回程订单（write）
                {
                    "id": "s8", "agent_id": "flight-agent-v1", "action": "create_order",
                    "params": {"leg": "return"},
                    "after": ["s5"],
                    "rationale": "创建回程航班订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_flight_return_order"),
                    "leg": "return",
                },
                # 9) 支付去程（write）
                {
                    "id": "s9", "agent_id": "flight-agent-v1", "action": "pay",
                    "params": {"leg": "departure"},
                    "after": ["s6"],
                    "rationale": "支付去程航班（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_flight_outbound"),
                    "leg": "departure",
                },
                # 10) 支付酒店（write）
                {
                    "id": "s10", "agent_id": "hotel-agent-v1", "action": "pay",
                    "params": {"leg": "hotel"},
                    "after": ["s7"],
                    "rationale": "支付酒店（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_hotel"),
                    "leg": "hotel",
                },
                # 11) 支付回程（write）
                {
                    "id": "s11", "agent_id": "flight-agent-v1", "action": "pay",
                    "params": {"leg": "return"},
                    "after": ["s8"],
                    "rationale": "支付回程航班（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_flight_return"),
                    "leg": "return",
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_flight：机票 4 步 ────────────────
        if any(k in lower for k in ["机票", "航班", "flight"]):
            steps = [
                {
                    "id": "s1", "agent_id": "flight-agent-v1", "action": "search_flights",
                    "params": {
                        "from_city": extracted.get("from_city", "TODO"),
                        "to_city": extracted.get("to_city", "TODO"),
                        "date": extracted.get("date", extracted.get("depart_date", "TODO")),
                    },
                    "after": [],
                    "rationale": "查询航班（read）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None, "leg": None,
                },
                {
                    "id": "s2", "agent_id": "ota-coordinator-v1", "action": "wait_user_confirm",
                    "params": {"ref": "flight_set"},
                    "after": ["s1"],
                    "rationale": "等待用户确认航班（write，触发 WAIT_USER_CONFIRM）",
                    "mode": "write", "requires_confirmation": True,
                    "options_ref": "flight_set", "idempotency_key": _idem("wait_user_confirm"),
                    "leg": None,
                },
                {
                    "id": "s3", "agent_id": "flight-agent-v1", "action": "create_order",
                    "params": {},
                    "after": ["s2"],
                    "rationale": "创建机票订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_flight_order"),
                    "leg": None,
                },
                {
                    "id": "s4", "agent_id": "flight-agent-v1", "action": "pay",
                    "params": {},
                    "after": ["s3"],
                    "rationale": "支付机票（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_flight"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_hotel：酒店 3 步 ────────────────
        if any(k in lower for k in ["酒店", "住宿", "hotel"]):
            steps = [
                {
                    "id": "s1", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                    "params": {
                        "city": extracted.get("city", "TODO"),
                        "check_in": extracted.get("check_in", "TODO"),
                        "check_out": extracted.get("check_out", "TODO"),
                    },
                    "after": [],
                    "rationale": "查询酒店（read）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None, "leg": None,
                },
                {
                    "id": "s2", "agent_id": "ota-coordinator-v1", "action": "wait_user_confirm",
                    "params": {"ref": "hotel_set"},
                    "after": ["s1"],
                    "rationale": "等待用户确认酒店（write，触发 WAIT_USER_CONFIRM）",
                    "mode": "write", "requires_confirmation": True,
                    "options_ref": "hotel_set", "idempotency_key": _idem("wait_user_confirm"),
                    "leg": None,
                },
                {
                    "id": "s3", "agent_id": "hotel-agent-v1", "action": "create_order",
                    "params": {},
                    "after": ["s2"],
                    "rationale": "创建酒店订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_hotel_order"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_train：火车 3 步 ────────────────
        if any(k in lower for k in ["火车", "高铁", "train"]):
            steps = [
                {
                    "id": "s1", "agent_id": "train-agent-v1", "action": "search_trains",
                    "params": {
                        "from_station": extracted.get("from_station", "TODO"),
                        "to_station": extracted.get("to_station", "TODO"),
                        "date": extracted.get("date", "TODO"),
                    },
                    "after": [],
                    "rationale": "查询火车（read）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None, "leg": None,
                },
                {
                    "id": "s2", "agent_id": "ota-coordinator-v1", "action": "wait_user_confirm",
                    "params": {"ref": "train_set"},
                    "after": ["s1"],
                    "rationale": "等待用户确认车次（write，触发 WAIT_USER_CONFIRM）",
                    "mode": "write", "requires_confirmation": True,
                    "options_ref": "train_set", "idempotency_key": _idem("wait_user_confirm"),
                    "leg": None,
                },
                {
                    "id": "s3", "agent_id": "train-agent-v1", "action": "create_order",
                    "params": {},
                    "after": ["s2"],
                    "rationale": "创建火车票订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_train_order"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        raise ValueError("无法从目标识别任何 A2A 任务（stub 规则未命中）")


__all__ = ["PlanGenerator", "PROMPT_TEMPLATE"]