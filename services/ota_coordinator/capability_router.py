"""ota-coordinator 业务能力白名单。

设计：
- 业务能力 ID（如 "ota.book_trip"）→ 触发条件（关键字）+ Plan IR 模板
- 收到用户请求时，先路由到业务能力，再调 planner-agent 拆解为 A2A 任务序列

注意：业务能力白名单与 AgentCard.capabilities 的区别：
- AgentCard.capabilities：worker agent 自身能力描述（注册到 Registry）
- 本模块：ota-coordinator 视角的"业务能力"（对用户的对外能力）
"""

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from shared.ota.city_codes import CITY_NAME_TO_CODE

logger = logging.getLogger(__name__)

# 北京时间（部署服务器与 TripSim 均按 CST 对账）
_CST = timezone(timedelta(hours=8))


# ─────────────────────────── 业务能力定义 ───────────────────────────

class OtaCapability:
    """单个 ota-coordinator 业务能力"""

    def __init__(
        self,
        capability_id: str,
        description: str,
        keywords: list[str],
        required_user_inputs: list[str],
        planner_skill: str,
    ):
        self.capability_id = capability_id
        self.description = description
        # 触发关键字（小写匹配）
        self.keywords = [k.lower() for k in keywords]
        self.required_user_inputs = required_user_inputs
        # 调 planner-agent 时使用的 skill（planner-agent 会基于 goal + skill 拼 prompt）
        self.planner_skill = planner_skill

    def matches(self, user_text: str) -> bool:
        """检查用户文本是否匹配本能力的关键字"""
        text = user_text.lower()
        return any(k in text for k in self.keywords)


# 业务能力白名单（OTA 场景 4 个能力）
#
# ⚠️ 顺序敏感：route() 用首个匹配胜出。
# book_trip 必须排在最前——它的关键词（出差/行程/trip/出行）是组合意图信号，
# 比单产品关键词（机票/酒店）更强；否则「出差订机票和酒店」会被 book_flight
# 抢先匹配，导致酒店/返程字段缺失。
OTA_CAPABILITIES: list[OtaCapability] = [
    OtaCapability(
        capability_id="ota.book_trip",
        description="订出差行程（机票+酒店+火车 组合）",
        keywords=["出差", "行程", "trip", "出行"],
        required_user_inputs=["from_city", "to_city", "depart_date", "return_date"],
        planner_skill="book_trip",
    ),
    OtaCapability(
        capability_id="ota.book_flight",
        description="订机票",
        keywords=["机票", "航班", "flight", "订票"],
        required_user_inputs=["from_city", "to_city", "date"],
        planner_skill="book_flight",
    ),
    OtaCapability(
        capability_id="ota.book_train",
        description="订火车票",
        keywords=["火车", "高铁", "train", "动车"],
        required_user_inputs=["from_station", "to_station", "date"],
        planner_skill="book_train",
    ),
    OtaCapability(
        capability_id="ota.book_hotel",
        description="订酒店",
        keywords=["酒店", "住宿", "hotel"],
        required_user_inputs=["city", "check_in", "check_out"],
        planner_skill="book_hotel",
    ),
]


class CapabilityRouter:
    """业务能力路由器：用户文本 → 业务能力"""

    def __init__(self, capabilities: list[OtaCapability] | None = None):
        self.capabilities = capabilities or OTA_CAPABILITIES

    def route(self, user_text: str) -> OtaCapability | None:
        """根据用户文本匹配业务能力，返回首个匹配的能力；无匹配返回 None。"""
        for cap in self.capabilities:
            if cap.matches(user_text):
                return cap
        return None

    def get(self, capability_id: str) -> OtaCapability | None:
        """按能力 ID 精确查找，供上游已识别能力时跳过关键词路由。

        兼容命名空间差异：主服务 CapabilityRequest.capability 用 "book_trip"（无前缀），
        本 router 注册的是 "ota.book_trip"（带前缀）。两端解耦阶段 4 才落地，
        这里先做剥前缀匹配，避免主服务发 "book_trip" 时精确查找落空掉到关键词兜底
        （用户输入若不含 "出差/行程/trip/出行" 关键词会返回 options=[]）。
        """
        for cap in self.capabilities:
            if cap.capability_id == capability_id:
                return cap
        # 剥前缀兜底：上游短名（book_trip）→ 本地名（ota.book_trip）
        for cap in self.capabilities:
            if cap.capability_id.split(".")[-1] == capability_id:
                return cap
        return None

    def list_capabilities(self) -> list[dict]:
        """列出所有业务能力（供前端展示 / 调试）"""
        return [
            {
                "capability_id": c.capability_id,
                "description": c.description,
                "keywords": c.keywords,
                "required_user_inputs": c.required_user_inputs,
                "planner_skill": c.planner_skill,
            }
            for c in self.capabilities
        ]


# 必填字段 → 用户可见中文标签（用于生成「请补充：XX」提示）
FIELD_LABELS: dict[str, str] = {
    "from_city": "出发城市",
    "to_city": "目的地城市",
    "city": "城市",
    "from_station": "出发站",
    "to_station": "到达站",
    "date": "出发日期",
    "depart_date": "出发日期",
    "return_date": "返程日期",
    "check_in": "入住日期",
    "check_out": "离店日期",
}


# ─────────────────────────── 用户输入抽取 ───────────────────────────

class UserInputExtractor:
    """从用户文本抽取业务能力所需参数（骨架阶段：关键字匹配占位）。"""

    # 三字代码 → 城市代码（仅示例，覆盖 BJS/PVG/...）
    CITY_CODES = ["BJS", "PVG", "SHA", "CAN", "SZX", "CTU", "HGH", "WUH", "XIY", "NKG", "TSN", "TAO"]

    # 相对日期词 → 天数偏移（「明天」→ +1；按长词优先遍历，避免「大后天」被「后天」截胡）
    RELATIVE_DAY_OFFSET = {"大后天": 3, "后天": 2, "明天": 1, "今天": 0}
    WEEKDAY_CN = "一二三四五六日"  # 与 date.weekday() 对齐：0=周一 … 6=周日

    # 交通方式关键词（用于 per-leg transport 抽取）
    # 优先级：先看「火车/高铁/动车」→ train；再看「机票/航班/飞机」→ flight；都没有则按 capability 默认。
    TRANSPORT_KEYWORDS = (
        ("train", ["火车票", "高铁票", "动车票", "坐火车", "坐高铁", "乘高铁", "乘火车"]),
        ("flight", ["机票", "航班", "飞机票", "坐飞机", "乘飞机", "飞来"]),
    )
    # 交通方式 → agent_id/action（用于 plan_generator stub）
    TRANSPORT_AGENT_MAP = {
        "flight": {"agent_id": "flight-agent-v1", "search_action": "search_flights",
                   "create_action": "create_flight_order", "pay_action": "pay_flight_order",
                   "from_key": "from_city", "to_key": "to_city"},
        "train":  {"agent_id": "train-agent-v1",  "search_action": "search_trains",
                   "create_action": "create_train_order", "pay_action": "pay_train_order",
                   "from_key": "from_station", "to_key": "to_station"},
    }

    # 机场关键词 → 三字码（修 #4b「如果一个城市有多个机场我怎么选择」）
    # TripSim 已支持 airport code 作为 origin/destination；用户口语中带机场关键字时
    # 抽取出来透传到 flight-agent.search_flights，覆盖默认的城市码搜索。
    _AIRPORT_KEYWORDS: dict[str, str] = {
        # 北京
        "首都": "PEK",
        "大兴": "PKX",
        # 上海
        "虹桥": "SHA",
        "浦东": "PVG",
        # 广州
        "白云": "CAN",
        # 深圳
        "宝安": "SZX",
        # 成都
        "双流": "CTU",
        "天府": "TFU",
    }
    # 机场上下文关键字——纯三字码（如「订 BJS 到 SHA 的机票」）不会触发机场识别，
    # 否则会和城市码混淆；必须搭配「机场/航站楼/起飞/落地/飞」之类的语义词。
    _AIRPORT_CONTEXT_KEYWORDS = ("机场", "航站楼", "起飞", "落地", "降落")

    @classmethod
    def _today(cls) -> date:
        """北京时间今天。"""
        return datetime.now(_CST).date()

    @classmethod
    def _resolve_relative_date(cls, text: str, today: date | None = None) -> date | None:
        """把相对日期（明天/后天/下周一…）解析为绝对日期；无匹配返回 None。"""
        today = today or cls._today()

        # 1. 天偏移词（长词在前）
        for word in ("大后天", "后天", "明天", "今天"):
            if word in text:
                return today + timedelta(days=cls.RELATIVE_DAY_OFFSET[word])

        # 2. 「下周X」/「本周X」/ 裸「周X」
        m = re.search(r"(下周|本周|周)([一二三四五六日])", text)
        if m:
            prefix, day_cn = m.group(1), m.group(2)
            target = cls.WEEKDAY_CN.index(day_cn)  # 0=周一 … 6=周日
            this_monday = today - timedelta(days=today.weekday())
            if prefix == "下周":
                return this_monday + timedelta(days=target + 7)
            if prefix == "本周":
                return this_monday + timedelta(days=target)
            # 裸「周X」：最近的下一个该星期（今天已是则取下周）
            delta = (target - today.weekday()) % 7
            return today + timedelta(days=delta or 7)

        return None

    @classmethod
    def _resolve_days_offset(cls, text: str) -> int | None:
        """把「N 天后 / 一周后 / 半个月后」解析为相对天数；无匹配返回 None。

        用于行程规划（book_trip）的返程日期：
        - 「3 天后回来」→ +3；「一周后回」→ +7；「半个月后」→ +15
        - 注意：仅在文本含「后」时匹配，避免误吞「3 天」字样
        """
        m = re.search(r"(\d+)\s*天后", text)
        if m:
            return int(m.group(1))
        if "一周后" in text or "七天后" in text:
            return 7
        if "半个月后" in text or "两周后" in text or "十四天后" in text:
            return 14
        if "一个月后" in text or "三十天后" in text:
            return 30
        return None

    @classmethod
    def _extract_destination_by_preposition(cls, text: str) -> str | None:
        """识别「去/到 X 出差」中的目的地三字码。

        - 优先匹配「去/到 + 三字码」；否则在「去/到」后扫描 2~4 个汉字，
          取能在 CITY_NAME_TO_CODE 里命中的最长前缀（避免「上海经济舱」被整段吞掉）。
        - 无匹配返回 None（调用方应回退到出现顺序）。
        """
        # 1) 三字码（最可靠）
        m = re.search(r"(?:去|到)\s*([A-Za-z]{3})", text)
        if m:
            return m.group(1).upper()

        # 2) 中文城市名：「去/到」后的 2~4 个汉字，从长到短查表
        m = re.search(r"(?:去|到)\s*([一-龥]{2,4})", text)
        if not m:
            return None
        prefix = m.group(1)
        for length in (3, 2):
            if len(prefix) >= length and prefix[:length] in CITY_NAME_TO_CODE:
                return CITY_NAME_TO_CODE[prefix[:length]]
        return None

    @classmethod
    def _add_days(cls, date_str: str, days: int) -> str:
        """把 YYYY-MM-DD 日期加 days 天；无法解析时原样返回。"""
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
            return (d + timedelta(days=days)).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            return date_str

    @classmethod
    def _normalize_date_str(cls, raw: str) -> str:
        """把用户输入的中文/简式日期归一化为 YYYY-MM-DD。

        支持：
        - 「9月1日」「9月1号」「9月1」 → 当年 ISO（无年份信息）
        - 「09-01」「9-1」 → 当年 ISO
        - 「2026-09-01」原样返回
        - 无法解析时原样返回（让下游校验报错）
        """
        if not raw:
            return raw
        s = raw.strip()

        # 1. ISO 已是 YYYY-MM-DD
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s):
            return s

        # 2. 中文 X月X日 / X月X号 / X月X
        m = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]?", s)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            try:
                return cls._today().replace(month=month, day=day).strftime("%Y-%m-%d")
            except ValueError:
                return s

        # 3. 简式 X-X
        m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", s)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            try:
                return cls._today().replace(month=month, day=day).strftime("%Y-%m-%d")
            except ValueError:
                return s

        return s

    @classmethod
    def _extract_city_codes(cls, text: str) -> list[str]:
        """按文本出现顺序返回三字城市码列表。

        - 先扫描中文城市名（CITY_NAME_TO_CODE），记录 (出现位置, 三字码)；
        - 再扫描三字码（大写字母），记录 (start, 三字码)；
        - 合并后按出现位置排序，返回三字码列表。
        这样"北京"→"BJS"、"上海"→"SHA"能被识别，已有三字码输入也保留。
        """
        matches: list[tuple[int, str]] = []

        # 1. 中文城市名 → 三字码
        for name, code in CITY_NAME_TO_CODE.items():
            pos = text.find(name)
            while pos != -1:
                matches.append((pos, code))
                pos = text.find(name, pos + 1)

        # 2. 三字码（大写）
        for m in re.finditer(r"\b[A-Z]{3}\b", text.upper()):
            matches.append((m.start(), m.group()))

        # 合并后按出现位置排序，只返回码
        return [code for _, code in sorted(matches)]

    @classmethod
    def _extract_per_leg_transport(cls, text: str) -> dict[str, str]:
        """从口语化输入抽取去程/回程交通方式。

        支持的口语化表达：
        - 「去的时候坐飞机，回来坐高铁」 → {depart: "flight", return: "train"}
        - 「去程机票、返程火车」       → {depart: "flight", return: "train"}
        - 「订机票和火车票」            → {depart: "flight", return: "train"}（保守分配：去程机票、回程火车）
        - 「订火车票和酒店」            → {depart: "train", return: "train"}（火车单程）
        - 「订机票、火车票和酒店」      → {depart: "flight", return: "train"}（机票=去程、火车=返程）

        抽取规则：
        1. 先按 segment 关键字（去/去程/出发 + 返/回程/回来）拆上下文，
           命中某 segment 才覆盖该 segment 的默认值；
        2. 未命中的 segment 沿用全局默认值；
        3. 全局默认值：先看到 train 关键字 → "train"；否则 "flight"。
        """
        lower = text.lower()

        # 全局默认：文本里第一个出现的交通方式
        global_default = "flight"
        for kind, keywords in cls.TRANSPORT_KEYWORDS:
            if any(kw in lower for kw in keywords):
                global_default = kind
                break

        depart = global_default
        ret = global_default

        # segment 关键字（去程 / 回程）
        # 注意：「去火车」会被「火车」撞上——因此 segment 必须严格定位（"去火车" 整段匹配）
        # 用括号分组捕获，避免「去 X」误吞整段。
        # 简化：直接用顺序匹配——按段切分文本：去程段 / 回程段 / 主体段。
        # ① 回程段：从「回来」「回程」「返程」往后截断
        ret_kw = re.search(r"(回来|回程|返程|回的时候)", text)
        if ret_kw:
            ret_segment = text[ret_kw.start():]
            # 在 ret_segment 内查 transport 关键字（取首个命中）
            for kind, keywords in cls.TRANSPORT_KEYWORDS:
                if any(kw in ret_segment for kw in keywords):
                    ret = kind
                    break
            else:
                ret = global_default

        # ② 去程段：「去的时候」/「去程」/「出发」（在 ret_kw 之前取）
        head_end = ret_kw.start() if ret_kw else len(text)
        head_segment = text[:head_end]
        dep_kw = re.search(r"(去的时候|去程|出发|去坐|去乘|去搭)", head_segment)
        if dep_kw:
            dep_segment = head_segment[dep_kw.start():]
            for kind, keywords in cls.TRANSPORT_KEYWORDS:
                if any(kw in dep_segment for kw in keywords):
                    depart = kind
                    break
            else:
                depart = global_default

        # ③ 同时出现 train+flight 但都没明确 segment 时，按口语习惯分配：
        # 「机票和火车票」/「机票、火车票和酒店」 → 去程机票、回程火车
        # 「火车票和机票」/「火车票、机票和酒店」 → 去程火车、回程机票
        has_train = any(kw in lower for kw in cls.TRANSPORT_KEYWORDS[0][1])
        has_flight = any(kw in lower for kw in cls.TRANSPORT_KEYWORDS[1][1])
        if has_train and has_flight and dep_kw is None and ret_kw is None:
            # 看出现顺序
            train_pos = min((lower.find(kw) for kw in cls.TRANSPORT_KEYWORDS[0][1] if kw in lower), default=10**9)
            flight_pos = min((lower.find(kw) for kw in cls.TRANSPORT_KEYWORDS[1][1] if kw in lower), default=10**9)
            # 第一个出现的为去程
            if flight_pos < train_pos:
                depart, ret = "flight", "train"
            else:
                depart, ret = "train", "flight"

        return {"depart_transport": depart, "return_transport": ret}

    @classmethod
    def _extract_airports(cls, text: str) -> dict[str, str | None]:
        """修 #4b：抽取用户口语中指定的起降机场（覆盖默认城市码搜索）。

        返回 {"from_airport": "PEK"/None, "to_airport": "PKX"/None}。

        抽取规则：
        1. 机场关键词（首都/大兴/虹桥/浦东/...）→ 直接映射到三字码（最高优先级）；
        2. 机场上下文（机场/航站楼/起飞/落地）旁的三字码大写词 → 识别为机场码；
        3. 单纯三字码（如「BJS/SHA」）保留给城市码抽取，避免误把城市当机场。
        4. 「从/出发」前缀 → from_airport；「到/降落/落地」后缀 → to_airport。

        TripSim 已支持把 airport code 作为 origin/destination 传 search_flights，
        本函数输出透传到 flight-agent 即可让用户精确定位多机场。
        """
        result: dict[str, str | None] = {"from_airport": None, "to_airport": None}

        # 1. 关键词匹配（首都/大兴/虹桥/浦东...）—— 优先级最高
        for kw, code in cls._AIRPORT_KEYWORDS.items():
            idx = text.find(kw)
            if idx == -1:
                continue
            # 判断上下文方向：
            # - 前面有「从/出发/起飞」字样 → from_airport
            # - 后面有「降落/落地/到」字样 或 出现在文本末尾 → to_airport
            head_window = text[max(0, idx - 3):idx]
            tail_window = text[idx + len(kw):idx + len(kw) + 3]
            if any(prefix in head_window for prefix in ("从", "起飞")):
                result["from_airport"] = code
            elif any(suffix in tail_window for suffix in ("降落", "落地")):
                result["to_airport"] = code
            else:
                # 中性位置：按文本上下文的「去/到」就近判断
                # 找到该 kw 之前最近的「去/到」，若为「到」→ to_airport；「去」→ from_airport
                # 简化：用「from/to 都没有时」按能力调用方语境，这里默认 to_airport
                # （用户「明天北京去上海首都机场」中「首都」是目的地机场）
                result["to_airport"] = code

        # 2. 机场上下文（机场/航站楼/起飞/落地/降落）旁的大写三字码
        ctx_iter = list(re.finditer("|".join(cls._AIRPORT_CONTEXT_KEYWORDS), text))
        for m in ctx_iter:
            ctx_word = m.group()
            ctx_pos = m.start()
            # 在 ctx_pos 前后 ±15 字符窗口内找 [A-Z]{3}
            window_start = max(0, ctx_pos - 15)
            window_end = min(len(text), ctx_pos + len(ctx_word) + 15)
            window = text[window_start:window_end]
            for code_m in re.finditer(r"\b[A-Z]{3}\b", window):
                code = code_m.group()
                # 按上下文关键字语义决定方向：
                # - 起飞 → from_airport
                # - 落地/降落 → to_airport
                # - 机场/航站楼 → 看 ctx 前的「从/起飞」前缀或 ctx 后的「降落/落地」后缀
                if ctx_word == "起飞":
                    result["from_airport"] = code
                elif ctx_word in ("落地", "降落"):
                    result["to_airport"] = code
                else:
                    # 「机场/航站楼」中性：看最近的「从/到」字样判断方向
                    head_window = text[max(0, ctx_pos - 4):ctx_pos]
                    if "从" in head_window or "起飞" in head_window:
                        result["from_airport"] = code
                    else:
                        # 「到 SHA 机场」「PEK 机场出发」都按 to_airport 默认
                        result["to_airport"] = code

        return result

    @classmethod
    def extract(cls, capability: OtaCapability, user_text: str) -> dict[str, Any]:
        """从 user_text 抽取 capability 所需参数。

        骨架阶段：用简单正则匹配城市代码 + 日期；阶段 4 接 LLM 时升级为 NLU。
        """
        params: dict[str, Any] = {}
        text = user_text.strip()

        # 城市代码抽取（中文城市名 + 三字码，按出现顺序）
        city_matches = cls._extract_city_codes(text)

        # 目的地识别（仅对含 to_city 的能力，如 book_trip/book_flight）：
        # 文本形如「去上海出差」「到上海出差」的目的地优先于「出现顺序」的第 1 个城市。
        destination: str | None = None
        if "to_city" in capability.required_user_inputs:
            destination = cls._extract_destination_by_preposition(text)
            if destination is None and len(city_matches) >= 2:
                destination = city_matches[1]

        # 出发地：若 text 命中目的地（说明只有 1 个城市出现），将 from_city 设为 TODO，
        # 让 missing_required_inputs 提示用户补充；其他情况仍按出现顺序。
        from_city: str | None = city_matches[0] if city_matches else None
        if destination is not None and from_city == destination:
            from_city = None

        if "from_city" in capability.required_user_inputs:
            params["from_city"] = from_city or "TODO"
        if "to_city" in capability.required_user_inputs:
            params["to_city"] = destination or (
                city_matches[1] if len(city_matches) >= 2 else "TODO"
            )
        if "city" in capability.required_user_inputs:
            params["city"] = city_matches[0] if city_matches else "TODO"

        # 站点（复用城市码抽取：TripSim 火车票 search 接受城市码，中文站名由 worker 的 normalize_city_code 归一化）
        if "from_station" in capability.required_user_inputs:
            params["from_station"] = city_matches[0] if city_matches else "TODO"
        if "to_station" in capability.required_user_inputs:
            params["to_station"] = city_matches[1] if len(city_matches) >= 2 else "TODO"

        # 日期抽取：先绝对日期（YYYY-MM-DD / MM-DD / X月X日），否则相对日期（明天/后天/下周一）
        date_matches = re.findall(r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}|\d{1,2}月\d{1,2}日?)", text)
        if date_matches:
            # 归一化：中文「X月X日」/「X-X」 → YYYY-MM-DD（worker/TripSim 都要 ISO 格式）
            dates = [cls._normalize_date_str(d) for d in date_matches]
        else:
            relative = cls._resolve_relative_date(text)
            dates = [relative.strftime("%Y-%m-%d")] if relative else []

        # 日期字段缺省值：出发/入住默认今天；离店/返程默认「前一日期 +1 天」（如 check_out = check_in + 1）
        _default_start = cls._today().strftime("%Y-%m-%d")

        if "date" in capability.required_user_inputs:
            params["date"] = dates[0] if dates else _default_start
        if "depart_date" in capability.required_user_inputs:
            params["depart_date"] = dates[0] if dates else _default_start
        if "return_date" in capability.required_user_inputs:
            # 「N 天后」「一周后」「半个月后」会覆盖 dates 列表里的第二个日期（按用户口语优先）
            relative_days = cls._resolve_days_offset(text)
            if len(dates) >= 2 and relative_days is None:
                params["return_date"] = dates[1]
            elif relative_days is not None:
                params["return_date"] = cls._add_days(
                    params.get("depart_date") or _default_start, relative_days
                )
            else:
                params["return_date"] = cls._add_days(
                    params.get("depart_date") or _default_start, 1
                )
        if "check_in" in capability.required_user_inputs:
            params["check_in"] = dates[0] if dates else _default_start
        if "check_out" in capability.required_user_inputs:
            params["check_out"] = (
                dates[1] if len(dates) >= 2
                else cls._add_days(params.get("check_in") or _default_start, 1)
            )

        # per-leg transport 抽取（仅对 book_trip / book_flight 生效）：
        # plan_generator stub 会读这两个字段决定 search/create 调 flight-agent 还是 train-agent。
        if capability.capability_id in ("ota.book_trip", "ota.book_flight"):
            transports = cls._extract_per_leg_transport(text)
            params["depart_transport"] = transports["depart_transport"]
            params["return_transport"] = transports["return_transport"]

            # 机场抽取（修 #4b「多机场 UX」）：plan_generator 透传给 flight-agent，
            # TripSim 已支持 airport code 作为 origin/destination。
            airports = cls._extract_airports(text)
            params["from_airport"] = airports["from_airport"]
            params["to_airport"] = airports["to_airport"]

        return params

    @classmethod
    def missing_required_inputs(cls, capability: OtaCapability, params: dict[str, Any]) -> list[str]:
        """返回仍缺失（无法用缺省值兜底）的必填字段名列表；空表示可继续查询。

        城市/站点等字段无法合理缺省，抽取后仍为 "TODO" 时视为缺失；
        日期字段已在 extract 中给缺省值，故通常不会出现在这里。
        """
        missing: list[str] = []
        for field in capability.required_user_inputs:
            value = params.get(field)
            if value is None or str(value).strip() in ("", "TODO"):
                missing.append(field)
        return missing


# 全局实例
capability_router = CapabilityRouter()
user_input_extractor = UserInputExtractor()


__all__ = [
    "CapabilityRouter",
    "OtaCapability",
    "OTA_CAPABILITIES",
    "UserInputExtractor",
    "FIELD_LABELS",
    "capability_router",
    "user_input_extractor",
]