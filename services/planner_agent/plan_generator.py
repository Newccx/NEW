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
- requires_confirmation：保留字段；两阶段由 /plan（只跑 read）/confirm（只跑 write）端点天然分隔，勿在 plan 内插入 wait 节点
- options_ref：预留字段；编排器在 /plan 阶段从 search 结果组装候选项，非 A2A step
- leg：book_trip 场景区分去程/酒店/回程

【book_trip 标准 9 步模板】
1. search_flights                (read, leg=departure)
2. search_hotels                 (read, leg=hotel)
3. search_flights                (read, leg=return)
4. create_flight_order           (write, leg=departure, idempotency_key=...)
5. create_hotel_order            (write, leg=hotel,        idempotency_key=...)
6. create_flight_order           (write, leg=return,      idempotency_key=...)
7. pay_flight_order              (write, leg=departure, idempotency_key=...)
8. pay_hotel_order               (write, leg=hotel,        idempotency_key=...)
9. pay_flight_order              (write, leg=return,      idempotency_key=...)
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
        """降级 Plan（骨架阶段 + 阶段 2 两阶段模板）。

        路由规则（关键词 → 模板）：
        - 出差/行程/差旅/商务出行 → book_trip 9 步（search×3 + create×3 + pay×3，含 WRITE 幂等键）
        - 机票/航班/flight          → book_flight 3 步（search + create + pay）
        - 酒店/住宿/hotel           → book_hotel 2 步（search + create）
        - 火车/高铁/train           → book_train 2 步（search + create）

        compare_options / wait_user_confirm 不在此生成——它们是编排器内部控制流节点，
        由 ota-coordinator 的 /plan（read）/confirm（write）两阶段端点承接，
        而非需要 A2A dispatch 的 worker step（否则 plan_validator 会因白名单缺失拒绝）。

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

        # ──────────────── book_trip：出差/行程 11 步标准模板（per-leg transport 动态生成） ────────────────
        #
        # per-leg transport 配置（ota-coordinator 抽取后传入）：
        # - depart_transport: "flight" | "train"
        # - return_transport: "flight" | "train"
        # 任一字段缺失则默认 "flight"（向后兼容）。
        #
        # TRANSPORT_SPEC 描述一个 transport 对应的 worker agent + A2A capability +
        # params 字段映射（flight: from_city/to_city；train: from_station/to_station）。
        TRANSPORT_SPEC = {
            "flight": {
                "agent_id": "flight-agent-v1",
                "search_action": "search_flights",
                "create_action": "create_flight_order",
                "pay_action": "pay_flight_order",
                "from_key": "from_city",
                "to_key": "to_city",
            },
            "train": {
                "agent_id": "train-agent-v1",
                "search_action": "search_trains",
                "create_action": "create_train_order",
                "pay_action": "pay_train_order",
                "from_key": "from_station",
                "to_key": "to_station",
            },
        }
        depart_spec = TRANSPORT_SPEC.get(
            extracted.get("depart_transport", "flight"), TRANSPORT_SPEC["flight"]
        )
        return_spec = TRANSPORT_SPEC.get(
            extracted.get("return_transport", "flight"), TRANSPORT_SPEC["flight"]
        )

        # book_trip 触发关键词：除"出差/行程/差旅/商务出行"外，覆盖口语化表达
        # 「出发」「目的地」「返程」「去」「回」——用户常直接说"北京出发，目的地是上海，
        # 9月5日去，9月8日回"，无"出差/行程"字眼也能命中 book_trip 模板。
        is_trip = any(k in lower for k in ["出差", "行程", "差旅", "商务出行", "出发", "目的地", "返程"])
        if is_trip:
            # 构造 leg 搜索 step（按 transport 选 flight vs train）
            from_city = extracted.get("from_city", "TODO")
            to_city = extracted.get("to_city", "TODO")
            depart_date = extracted.get("depart_date", extracted.get("date", "TODO"))
            return_date = extracted.get("return_date", "TODO")

            # s1：去程 search（flight 或 train，按 depart_transport）
            s1_search_params = {
                depart_spec["from_key"]: from_city,
                depart_spec["to_key"]: to_city,
                "date": depart_date,
            }
            # s3：回程 search（from/to 对调）
            s3_search_params = {
                return_spec["from_key"]: to_city,
                return_spec["to_key"]: from_city,
                "date": return_date,
            }

            # 修 #4b：多机场 UX —— 用户口语指定具体机场时，透传 from_airport / to_airport
            # 覆盖默认城市码搜索（仅 flight 段有效；train 不接受机场码）。
            # TripSim 已支持 airport code 作为 origin/destination。
            depart_from_airport = extracted.get("from_airport")
            depart_to_airport = extracted.get("to_airport")
            return_from_airport = extracted.get("to_airport")
            return_to_airport = extracted.get("from_airport")
            if depart_spec["agent_id"] == "flight-agent-v1":
                if depart_from_airport:
                    s1_search_params["from_airport"] = depart_from_airport
                if depart_to_airport:
                    s1_search_params["to_airport"] = depart_to_airport
            if return_spec["agent_id"] == "flight-agent-v1":
                if return_from_airport:
                    s3_search_params["from_airport"] = return_from_airport
                if return_to_airport:
                    s3_search_params["to_airport"] = return_to_airport

            # product_id 字段：flight 调 flight_id，train 调 train_id（按 transport 切换）
            depart_id_field = depart_spec["from_key"].replace("from_", "") + "_id"  # from_city→city_id 不对，特殊处理
            depart_id_field = "flight_id" if depart_spec["agent_id"] == "flight-agent-v1" else "train_id"
            return_id_field = "flight_id" if return_spec["agent_id"] == "flight-agent-v1" else "train_id"

            steps = [
                # 1) 去程查询（read, leg=departure）
                {
                    "id": "s1",
                    "agent_id": depart_spec["agent_id"],
                    "action": depart_spec["search_action"],
                    "params": s1_search_params,
                    "after": [],
                    "rationale": f"去程{depart_spec['search_action']}查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "departure",
                },
                # 2) 酒店查询（read, leg=hotel）
                {
                    "id": "s2", "agent_id": "hotel-agent-v1", "action": "search_hotels",
                    "params": {
                        "city": to_city,
                        "check_in": depart_date,
                        "check_out": return_date,
                    },
                    "after": ["s1"],
                    "rationale": "酒店查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "hotel",
                },
                # 3) 回程查询（read, leg=return）
                {
                    "id": "s3",
                    "agent_id": return_spec["agent_id"],
                    "action": return_spec["search_action"],
                    "params": s3_search_params,
                    "after": ["s2"],
                    "rationale": f"回程{return_spec['search_action']}查询（read，无副作用）",
                    "mode": "read", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": None,
                    "leg": "return",
                },
                # 4) 创建去程订单（write，params 待用户选定后回填）
                {
                    "id": "s4",
                    "agent_id": depart_spec["agent_id"],
                    "action": depart_spec["create_action"],
                    "params": {depart_id_field: "TODO", "sku": "TODO", "passenger": "TODO", "contact": "TODO"},
                    "after": ["s3"],
                    "rationale": f"创建去程{depart_spec['create_action']}（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None,
                    "idempotency_key": _idem(f"{depart_spec['create_action']}_outbound"),
                    "leg": "departure",
                },
                # 5) 创建酒店订单（write）
                {
                    "id": "s5", "agent_id": "hotel-agent-v1", "action": "create_hotel_order",
                    "params": {"hotel_id": "TODO", "sku": "TODO", "guest": "TODO", "contact": "TODO"},
                    "after": ["s3"],
                    "rationale": "创建酒店订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_hotel_order"),
                    "leg": "hotel",
                },
                # 6) 创建回程订单（write）
                {
                    "id": "s6",
                    "agent_id": return_spec["agent_id"],
                    "action": return_spec["create_action"],
                    "params": {return_id_field: "TODO", "sku": "TODO", "passenger": "TODO", "contact": "TODO"},
                    "after": ["s3"],
                    "rationale": f"创建回程{return_spec['create_action']}（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None,
                    "idempotency_key": _idem(f"{return_spec['create_action']}_return"),
                    "leg": "return",
                },
                # 7) 支付去程（write）
                {
                    "id": "s7",
                    "agent_id": depart_spec["agent_id"],
                    "action": depart_spec["pay_action"],
                    "params": {"order_no": "TODO"},
                    "after": ["s4"],
                    "rationale": f"支付去程{depart_spec['pay_action']}（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None,
                    "idempotency_key": _idem(f"{depart_spec['pay_action']}_outbound"),
                    "leg": "departure",
                },
                # 8) 支付酒店（write）
                {
                    "id": "s8", "agent_id": "hotel-agent-v1", "action": "pay_hotel_order",
                    "params": {"order_no": "TODO"},
                    "after": ["s5"],
                    "rationale": "支付酒店（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_hotel"),
                    "leg": "hotel",
                },
                # 9) 支付回程（write）
                {
                    "id": "s9",
                    "agent_id": return_spec["agent_id"],
                    "action": return_spec["pay_action"],
                    "params": {"order_no": "TODO"},
                    "after": ["s6"],
                    "rationale": f"支付回程{return_spec['pay_action']}（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None,
                    "idempotency_key": _idem(f"{return_spec['pay_action']}_return"),
                    "leg": "return",
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_flight：机票 3 步 ────────────────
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
                    "id": "s2", "agent_id": "flight-agent-v1", "action": "create_flight_order",
                    "params": {"flight_id": "TODO", "sku": "TODO", "passenger": "TODO", "contact": "TODO"},
                    "after": ["s1"],
                    "rationale": "创建机票订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_flight_order"),
                    "leg": None,
                },
                {
                    "id": "s3", "agent_id": "flight-agent-v1", "action": "pay_flight_order",
                    "params": {"order_no": "TODO"},
                    "after": ["s2"],
                    "rationale": "支付机票（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("pay_flight"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_hotel：酒店 2 步 ────────────────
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
                    "id": "s2", "agent_id": "hotel-agent-v1", "action": "create_hotel_order",
                    "params": {"hotel_id": "TODO", "sku": "TODO", "guest": "TODO", "contact": "TODO"},
                    "after": ["s1"],
                    "rationale": "创建酒店订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_hotel_order"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        # ──────────────── book_train：火车 2 步 ────────────────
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
                    "id": "s2", "agent_id": "train-agent-v1", "action": "create_train_order",
                    "params": {"train_id": "TODO", "sku": "TODO", "passenger": "TODO", "contact": "TODO"},
                    "after": ["s1"],
                    "rationale": "创建火车票订单（write，需幂等）",
                    "mode": "write", "requires_confirmation": False,
                    "options_ref": None, "idempotency_key": _idem("create_train_order"),
                    "leg": None,
                },
            ]
            return plan_from_dict({"goal": goal, "steps": steps})

        raise ValueError("无法从目标识别任何 A2A 任务（stub 规则未命中）")


__all__ = ["PlanGenerator", "PROMPT_TEMPLATE"]