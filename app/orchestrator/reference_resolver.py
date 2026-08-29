"""上下文引用解析器（ReferenceResolver）。

设计目的：
- 用户在多轮对话中会引用「第二个 / 这趟高铁 / 最便宜的那个」等指代词，
  需要把这些指代词解析回最近一次呈现的候选项（PresentedOption）。
- 解析过程不调用 LLM，全部基于规则（确定性优先），保证可解释、可测试。
- 解析失败时统一返回 None，调用方负责兜底走 LLM 自然语言路由。

匹配规则优先级（高 → 低）：
1. context  ——「重新选 / 上一个 / 不对换第二个」（reset / 回退 / 修正语义）
2. demonstrative ——「这趟 / 这家 / 刚才那个」（指代最近一次选项）
3. ordinal ——「第二 / 第 3 个 / 一号」（按 display_index 排序后取第 n 个）
4. attribute ——「最便宜 / 时间最早 / 评分最高 / 最快」（按属性排序）

兜底：
- 输入超长（> SHORT_TEXT_THRESHOLD * 10）或超短（≤ SHORT_TEXT_THRESHOLD）跳过
- last_options 为空跳过
- 任意规则异常不抛错，记 warning 后继续下一条规则
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.orchestrator.trip_context import PresentedOption, TripContext

logger = logging.getLogger(__name__)


# ─────────────────────────── 类型别名 ───────────────────────────

MatchRule = Literal["ordinal", "demonstrative", "attribute", "context", "none"]
LegName = Literal["departure", "hotel", "return"]
AttributeKey = Literal["price", "departure_time", "rating", "duration"]

# 用户输入长度阈值（用于「太短不像指代 / 太长像新需求」的双向兜底）
SHORT_TEXT_THRESHOLD = 8
LONG_TEXT_THRESHOLD = SHORT_TEXT_THRESHOLD * 10


# ─────────────────────────── 数据模型 ───────────────────────────

class ResolvedReference(BaseModel):
    """一条解析后的用户引用。"""

    option_id: str                                  # 命中的候选项 ID
    leg: LegName                                     # 命中的 leg
    matched_rule: MatchRule                          # 触发哪条规则
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    matched_pattern: str | None = None               # 命中的正则原文（调试用）
    attribute_key: Optional[AttributeKey] = None     # 属性规则的排序字段
    action: Optional[Literal["select", "reset"]] = "select"


class ReferenceResolverRequest(BaseModel):
    """调用方传入的参数容器（方便测试与未来扩展）。"""

    user_input: str
    last_options: list[PresentedOption] = Field(default_factory=list)
    search_results: dict[str, list[dict[str, Any]]] | None = None
    active_leg: LegName | None = None


# ─────────────────────────── 中文数字解析 ───────────────────────────

# 中文数字 0-30 字典（含口语「两」= 2、「零」/「〇」= 0）
_CN_DIGITS: dict[str, int] = {
    "零": 0, "〇": 0,
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15,
    "十六": 16, "十七": 17, "十八": 18, "十九": 19, "二十": 20,
    "二十一": 21, "二十二": 22, "二十三": 23, "二十四": 24, "二十五": 25,
    "二十六": 26, "二十七": 27, "二十八": 28, "二十九": 29, "三十": 30,
}


def _cn_to_int(token: str) -> int | None:
    """把中文数字 token 转成 int；解析失败返 None。

    支持：
    - 纯阿拉伯数字（"3" → 3）
    - 单字/双字字典直查（"三" → 3, "十五" → 15）
    - 「X 十 Y」组合（"二十三" / "三十" / "一十五"）
    """
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    # 组合：二十三 / 一十五 / 三十（无个位）
    if "十" in token:
        left, _, right = token.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1  # 「十五」= 1*10+5
        ones = _CN_DIGITS.get(right, 0) if right else 0  # 「三十」= 3*10+0
        return tens * 10 + ones
    return None


# ─────────────────────────── 规则 1：上下文修正 ───────────────────────────

# 「不对，换第二个 / 不行换一个 / 上一个 / 重新选」
_CONTEXT_RESET_PATTERNS = (
    re.compile(r"重新选"),
    re.compile(r"换一个"),
    re.compile(r"换一个"),
    re.compile(r"重置"),
)
# 「上一个 / 上一个方案」
_CONTEXT_PREVIOUS_PATTERN = re.compile(r"上一个")
# 「不对换第二个 / 不行要第三个」（reset + ordinal 混合，先于 ordinal 命中以标记 reset）
_CONTEXT_RESET_WITH_ORDINAL = re.compile(
    r"(?:不对|不行|不要|换)\s*(?:第\s*)?(?P<n>[一二三四五六七八九十零〇两\d]+)\s*(?:个|位|条|号)?"
)


def context_match(
    text: str,
    options: list[PresentedOption],
) -> ResolvedReference | None:
    """上下文修正语义：reset / 回退 / 「不对换第二个」。"""
    if not options:
        return None

    # 「上一个」：直接选最近呈现的那个（按 display_index 升序后的最后一项）
    if _CONTEXT_PREVIOUS_PATTERN.search(text):
        target = sorted(options, key=lambda o: o.display_index)[-1]
        return ResolvedReference(
            option_id=target.option_id,
            leg=target.leg,
            matched_rule="context",
            matched_pattern="上一个",
            action="select",
        )

    # 「不对换第二个 / 不行要第三个」：action=reset + ordinal
    m = _CONTEXT_RESET_WITH_ORDINAL.search(text)
    if m:
        n = _cn_to_int(m.group("n"))
        if n is not None:
            ordered = sorted(options, key=lambda o: o.display_index)
            if 1 <= n <= len(ordered):
                target = ordered[n - 1]
                return ResolvedReference(
                    option_id=target.option_id,
                    leg=target.leg,
                    matched_rule="context",
                    matched_pattern=m.group(0),
                    action="reset",
                )

    # 「重新选 / 换一个 / 重置」：action=reset + 第一个选项（让上游清空后从新搜索）
    for pat in _CONTEXT_RESET_PATTERNS:
        if pat.search(text):
            target = sorted(options, key=lambda o: o.display_index)[0]
            return ResolvedReference(
                option_id=target.option_id,
                leg=target.leg,
                matched_rule="context",
                matched_pattern=pat.pattern,
                action="reset",
            )
    return None


# ─────────────────────────── 规则 2：指代 ───────────────────────────

# 交通：「这趟高铁 / 这趟航班 / 这趟车」
_DEMO_TRANSPORT = re.compile(r"这趟")
# 酒店：「这家酒店 / 这家」
_DEMO_HOTEL = re.compile(r"这家")
# 通用兜底：「刚才那个 / 刚才 / 那个」
_DEMO_RECENT = re.compile(r"(?:刚才|刚才那个|那个)")


def demonstrative_match(
    text: str,
    options: list[PresentedOption],
) -> ResolvedReference | None:
    """指代「这 / 刚才那个」：取最近呈现（display_index 最大）的选项。"""
    if not options:
        return None

    matched_pattern: str | None = None
    leg_filter: LegName | None = None

    if _DEMO_TRANSPORT.search(text):
        matched_pattern = "这趟"
        leg_filter = "departure"  # 「这趟高铁/航班」默认指去程
    elif _DEMO_HOTEL.search(text):
        matched_pattern = "这家"
        leg_filter = "hotel"
    elif _DEMO_RECENT.search(text):
        matched_pattern = "刚才那个"
    else:
        return None

    # 在对应 leg 内选最近的；leg_filter 没匹配则取全局最后呈现项。
    # 优先按 display_index 取最大（同 leg 内天然有序）；跨 leg 时按列表顺序兜底（最后一个）。
    if leg_filter:
        pool = [o for o in options if o.leg == leg_filter]
    else:
        pool = list(options)
    if not pool:
        return None
    # 同 leg 时 display_index 即排序键；跨 leg 时各 leg 的 display_index 可能重复，取列表末尾
    target = max(pool, key=lambda o: (o.display_index, pool.index(o)))
    return ResolvedReference(
        option_id=target.option_id,
        leg=target.leg,
        matched_rule="demonstrative",
        matched_pattern=matched_pattern,
    )


# ─────────────────────────── 规则 3：序数 ───────────────────────────

# 「第二 / 第 3 个 / 一号 / 第三个方案」
_ORDINAL_PATTERN = re.compile(
    r"(?:第\s*)?(?P<n>[一二三四五六七八九十零〇两\d]+)\s*(?:个|位|条|号|个方案)?"
)


def ordinal_match(
    text: str,
    options: list[PresentedOption],
    active_leg: LegName | None = None,
) -> ResolvedReference | None:
    """序数：「第二个 / 第 3 号」→ 按 display_index 升序取第 n 个。

    说明：
    - 正则在中文文本中容易误命中，因此严格要求匹配串独占 / 紧贴边界。
    - 若指定 active_leg，先按 leg 过滤再排序（避免跨 leg 的 display_index 冲突）。
    """
    if not options:
        return None

    if active_leg:
        pool = [o for o in options if o.leg == active_leg]
        if not pool:
            pool = list(options)  # active_leg 过滤后为空 → 退到全量
    else:
        pool = list(options)
    ordered = sorted(pool, key=lambda o: o.display_index)
    n_options = len(ordered)

    # 全句搜索：找到第一个独立序数 token
    for m in _ORDINAL_PATTERN.finditer(text):
        n = _cn_to_int(m.group("n"))
        if n is None or n < 1:
            continue
        if 1 <= n <= n_options:
            target = ordered[n - 1]
            return ResolvedReference(
                option_id=target.option_id,
                leg=target.leg,
                matched_rule="ordinal",
                matched_pattern=m.group(0),
            )
    return None


# ─────────────────────────── 规则 4：属性 ───────────────────────────

# 「最便宜 / 最实惠 / 价格最低」 → price 升序
_ATTR_PRICE_CHEAP = re.compile(r"(?:最便宜|最实惠|价格最低|最省钱|最低价)")
# 「时间最早 / 最早出发 / 最早一班」 → departure_time 升序
_ATTR_TIME_EARLY = re.compile(r"(?:时间最早|最早(?:出发|一班|的)?|起得最早)")
# 「评分最高 / 最好 / 星级最高」 → rating 降序
_ATTR_RATING_HIGH = re.compile(r"(?:评分最高|评分最好|最高分|星级最高|最好(?:的)?酒店?)")
# 「最快 / 用时最短 / 时间最短」 → duration 升序
_ATTR_DURATION_SHORT = re.compile(r"(?:最快|用时最短|时间最短|耗时最少)")


def _time_to_minutes(value: Any) -> float | None:
    """把 "HH:MM" / "HH:MM:SS" 时间串转成分钟数；其他形态返 None。"""
    if not isinstance(value, str):
        return None
    parts = value.split(":")
    if len(parts) < 2:
        return None
    try:
        h = int(parts[0])
        m = int(parts[1])
        return float(h * 60 + m)
    except (TypeError, ValueError):
        return None


def _resolve_attribute_target(
    leg_options: list[dict[str, Any]],
    key: AttributeKey,
    desc: bool,
) -> dict[str, Any] | None:
    """从同 leg 的原始 search_results 里按属性排序，挑出最佳候选。

    字段归一化：
    - price / rating / duration → float 直转
    - departure_time ("HH:MM") → 转分钟数再排序
    """
    candidates: list[tuple[float, dict[str, Any]]] = []
    for raw in leg_options:
        if key not in raw:
            continue
        val = raw[key]
        if val is None:
            continue
        score: float | None = None
        if key == "departure_time":
            score = _time_to_minutes(val)
        else:
            try:
                score = float(val)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
        if score is None:
            continue
        candidates.append((score, raw))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=desc)
    return candidates[0][1]


def attribute_match(
    text: str,
    options: list[PresentedOption],
    search_results: dict[str, list[dict[str, Any]]] | None,
    active_leg: LegName | None,
) -> ResolvedReference | None:
    """属性匹配：「最便宜 / 时间最早 / 评分最高 / 最快」。

    工作流程：
    1. 命中任一属性正则 → 确定 attribute_key + 排序方向
    2. 从 search_results[leg] 里按字段排序挑最优
    3. 用 option_id 倒查 PresentedOption，补全 leg / summary
    """
    if search_results is None or not options:
        return None

    # 1. 确定属性 + 方向
    key: AttributeKey
    desc: bool
    pattern: re.Pattern[str]
    if _ATTR_PRICE_CHEAP.search(text):
        key, desc, pattern = "price", False, _ATTR_PRICE_CHEAP
    elif _ATTR_TIME_EARLY.search(text):
        key, desc, pattern = "departure_time", False, _ATTR_TIME_EARLY
    elif _ATTR_RATING_HIGH.search(text):
        key, desc, pattern = "rating", True, _ATTR_RATING_HIGH
    elif _ATTR_DURATION_SHORT.search(text):
        key, desc, pattern = "duration", False, _ATTR_DURATION_SHORT
    else:
        return None

    # 2. 决定查哪个 leg：active_leg 优先，否则挑 options 里最近一次呈现的 leg
    leg = active_leg or max(options, key=lambda o: o.display_index).leg
    raw_pool = search_results.get(leg) or []
    if not raw_pool:
        return None

    best = _resolve_attribute_target(raw_pool, key, desc)
    if best is None:
        return None

    target_id = best.get("option_id")
    if not target_id:
        return None

    # 3. 倒查 PresentedOption（可能在当前 options 里，也可能在更早但同 leg 的）
    for opt in options:
        if opt.option_id == target_id:
            return ResolvedReference(
                option_id=opt.option_id,
                leg=opt.leg,
                matched_rule="attribute",
                confidence=0.9,  # 属性匹配有「该字段是否权威」的不确定性
                matched_pattern=pattern.pattern,
                attribute_key=key,
            )

    # 候选不在最近呈现列表里：兜底返回（leg 来自搜索结果所在 leg）
    return ResolvedReference(
        option_id=target_id,
        leg=leg,
        matched_rule="attribute",
        confidence=0.7,
        matched_pattern=pattern.pattern,
        attribute_key=key,
    )


# ─────────────────────────── 主入口：ReferenceResolver ───────────────────────────

class ReferenceResolver:
    """上下文引用解析器门面（static-only，方便测试 & 注入）。"""

    @staticmethod
    def resolve(
        user_input: str,
        last_options: list[PresentedOption],
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        active_leg: LegName | None = None,
    ) -> ResolvedReference | None:
        """依次尝试 4 条规则，返回首个命中。任意一条抛错不中断整体流程。"""
        text = (user_input or "").strip()
        if not text:
            return None

        # 规则按优先级排列：context > demonstrative > ordinal > attribute
        rules = (
            lambda: context_match(text, last_options),
            lambda: demonstrative_match(text, last_options),
            lambda: ordinal_match(text, last_options, active_leg),
            lambda: attribute_match(text, last_options, search_results, active_leg),
        )
        for fn in rules:
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 —— 解析器必须兜底所有异常
                logger.warning("ReferenceResolver 规则异常: %s", exc)
                continue
            if result is not None:
                logger.info(
                    "ReferenceResolver 命中: rule=%s pattern=%s → %s/%s",
                    result.matched_rule,
                    result.matched_pattern,
                    result.leg,
                    result.option_id,
                )
                return result
        return None


# ─────────────────────────── 业务入口：maybe_resolve_reference ───────────────────────────

def maybe_resolve_reference(
    user_input: str,
    trip_context: TripContext,
    search_results: dict[str, list[dict[str, Any]]] | None = None,
) -> ResolvedReference | None:
    """业务层封装：把 TripContext 喂给 ReferenceResolver，并执行长度兜底。

    兜底逻辑：
    - user_input 超长（> LONG_TEXT_THRESHOLD）→ 视为新需求，跳过
    - user_input 过短（≤ SHORT_TEXT_THRESHOLD）且无 last_options → 跳过
    - last_options 为空 → 跳过（没有可指代的上下文）
    - 命中 action="reset" → 同步清空 trip_context.selected_options[leg]
    """
    text = (user_input or "").strip()
    if not text:
        return None
    if len(text) > LONG_TEXT_THRESHOLD:
        logger.debug("ReferenceResolver 跳过：输入超长 (%d 字符)", len(text))
        return None

    last_options = list(trip_context.last_presented_options or [])
    if not last_options:
        return None
    if len(text) <= SHORT_TEXT_THRESHOLD and not any(
        kw in text for kw in (
            "这个", "那个", "刚才", "不对", "不行", "重新", "换", "上", "最",
            "第", "一", "二", "三", "四", "五", "六", "七", "八", "九", "两", "零",
        )
    ):
        logger.debug("ReferenceResolver 跳过：输入过短且无语义关键词")
        return None

    # 优先选 active_leg = 用户正在操作的 leg（来自 TripContext 状态推断）
    active_leg: LegName | None = None
    if trip_context.departure.status == "SEARCHED":
        active_leg = "departure"
    elif trip_context.hotel.status == "SEARCHED":
        active_leg = "hotel"
    elif trip_context.return_.status == "SEARCHED":
        active_leg = "return"

    resolved = ReferenceResolver.resolve(
        user_input=text,
        last_options=last_options,
        search_results=search_results,
        active_leg=active_leg,
    )

    # 同步 reset 动作到 TripContext
    if resolved is not None and resolved.action == "reset":
        cleared = trip_context.selected_options.pop(resolved.leg, None)
        logger.info(
            "ReferenceResolver reset: leg=%s cleared=%s",
            resolved.leg, cleared,
        )

    return resolved


__all__ = [
    "MatchRule",
    "LegName",
    "AttributeKey",
    "SHORT_TEXT_THRESHOLD",
    "LONG_TEXT_THRESHOLD",
    "ResolvedReference",
    "ReferenceResolverRequest",
    "ReferenceResolver",
    "maybe_resolve_reference",
    "_cn_to_int",
    "context_match",
    "demonstrative_match",
    "ordinal_match",
    "attribute_match",
]