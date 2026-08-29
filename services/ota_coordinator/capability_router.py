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
OTA_CAPABILITIES: list[OtaCapability] = [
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
    OtaCapability(
        capability_id="ota.book_trip",
        description="订出差行程（机票+酒店+火车 组合）",
        keywords=["出差", "行程", "trip", "出行"],
        required_user_inputs=["from_city", "to_city", "depart_date", "return_date"],
        planner_skill="book_trip",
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
        """按能力 ID 精确查找，供上游已识别能力时跳过关键词路由。"""
        for cap in self.capabilities:
            if cap.capability_id == capability_id:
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
            dates = date_matches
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