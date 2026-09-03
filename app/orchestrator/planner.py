"""任务规划器

职责：
- 意图理解（LLM 结合上下文判定，确定性代码校验输出）
- 任务分解
- 执行计划生成

意图语义由 LLM 统一理解，避免关键词覆盖不足导致错误路由；LLM 输出仍由白名单校验，
权限、数据范围和写操作风控仍由后续确定性链路强制执行。
"""

import logging
import re
import json
from typing import Optional

from app.agent.llm_client import llm_client
from app.orchestrator.capability_registry import registry
from app.orchestrator.capability_schema import CapabilityRequest

logger = logging.getLogger(__name__)

# 意图规则表（打分制，每个意图对应一组关键词，命中关键词按长度之和计分）
# 关键词越长/越具体，权重越高
INTENT_RULES = [
    # 任务规划（今日/本月/本年任务切分）——放最前，长词优先，避免误判
    ("task_plan", [
        "今日任务", "今天任务", "本月任务", "本年任务", "今年任务",
        "今日计划", "本月计划", "年度任务", "年度计划", "今天做什么",
        "任务切分", "拆分任务", "规划任务",
    ]),
    # 记忆/回顾
    ("memory", [
        "记得", "之前说", "之前聊", "刚才", "聊了什么", "我问了",
        "上一轮", "刚才说了", "之前问了", "我还说过", "回顾",
    ]),
    # 时间/日期（只匹配明确的纯时间询问，避免误命中含"今天""日期"的业务查询）
    ("time", [
        "几点", "几号", "星期几",
        "当前时间", "现在时间", "日历",
    ]),
    # 天气（"天气怎么样"权重高，压过 knowledge 的"怎么"避免歧义；"多少度"压过 query 的"多少"）
    ("weather", [
        "天气怎么样", "天气", "气温", "温度", "多少度", "摄氏度",
        "下雨", "下雪", "降温", "升温", "台风", "暴雨", "雾霾",
        "阴天", "多云", "刮风", "晴朗", "降雨", "降雪",
    ]),
    # 闲聊/问候
    ("chat", [
        "你好", "您好", "你是谁", "谢谢", "再见", "哈喽", "嗨",
        "早上好", "中午好", "晚上好", "在吗", "介绍一下", "你能做什么",
    ]),
    # 创建单据（只保留明确的创建动词，避免与 report/knowledge/update 冲突）
    ("create", [
        "创建", "新建", "下单", "开单", "建单",
        "帮我创建", "请帮我创建", "新增",
    ]),
    # 更新状态
    ("update", [
        "修改", "更新", "变更", "改为", "改成", "审批通过",
        "确认收货", "提交审批", "驳回", "作废", "取消订单",
        "改成已完成", "状态改为",
    ]),
    # 报表
    ("report", [
        "报表", "图表", "趋势", "汇总", "统计图", "柱状", "折线",
        "饼图", "分析报告", "可视化", "排名", "占比",
    ]),
    # 知识/规则/流程
    ("knowledge", [
        "流程", "规则", "制度", "怎么", "如何", "什么是",
        "指南", "手册", "说明", "步骤", "标准", "规范",
        "允许", "不允许", "可以吗",
    ]),
    # 查询（默认放最后，覆盖面最广）
    ("query", [
        "查询", "查一下", "多少", "数量", "库存", "订单", "销售",
        "采购", "明细", "列表", "单号", "金额", "统计", "看看",
        "有哪些", "有没有", "在哪", "什么时候",
    ]),
]

# 规则引擎置信度阈值：当多个意图命中时，只有当最高分 >= 次高分 × RATIO 时才判定为无歧义
# 比值越大越保守（更多请求交给 LLM），越小越激进（更多请求由规则直接裁决）
_RULE_CONFIDENCE_RATIO = 2.0

# 合法意图集合（LLM 输出校验白名单，防止脏数据透传到下游路由）
VALID_INTENTS = {"query", "create", "update", "report", "knowledge", "memory", "time", "weather", "chat", "profile", "task_plan", "task_create"}

CAPABILITY_CLASSIFY_PROMPT = """你是企业业务能力识别器。根据对话历史和当前用户输入，
只能输出一个 JSON 对象，格式为 {{\"capability\": \"能力名称\", \"entities\": {{\"实体名\": \"值\"}}}}。
禁止输出 SQL、解释、Markdown 或未登记能力。

可用能力及必填实体（含中文标签）：
{capabilities}

约束：
- 日期类实体统一输出 ISO 8601 格式 YYYY-MM-DD（如「今天」→ 当前日期，「明天」→ 当前日期 +1 天，「9 月 14 日」→ 2026-09-14；当前日期以系统时间为准）。
- 中文城市名按原样保留，不要带「市」字（如「上海」不是「上海市」）。
- 字段值优先从用户当前输入提取；上一轮草稿 / 对话历史只用作指代消解（避免漏抽当前已明示的字段）。
- 只输出能力白名单中已登记的 capability；不确定时输出 {{\"capability\": \"need_input\", \"entities\": {{}}}}。

示例：
输入：上海出发，目的地是北京，出发日期是9月14日，返程日期是9月25日
输出：{{"capability": "book_trip", "entities": {{"from_city": "上海", "to_city": "北京", "depart_date": "2026-09-14", "return_date": "2026-09-25"}}}}

时间语义边界：用户询问天气时，无论问的是当前/今天、明天、后天，还是「未来 N 天」「N 天后」，统一输出 query_weather（worker 节点会按日期语义分发到实时或预报接口，1-7 天内均覆盖）。

语义边界：只有用户明确询问“你是谁”“你是什么助手”“你能做什么”时才选择 describe_assistant。用户说“以后叫我X”“请叫我X”“我叫X”时选择 set_preferred_name 并提取 preferred_name；问“我是谁”“你应该叫我什么/啥”时选择 get_my_profile。问候、闲聊、质疑、纠错、追问、情绪表达，以及“你可以查询天气吗”这类具体能力问题，一律选择 chat，绝不能选择 describe_assistant。用户问自己的权限时选择 get_my_permissions。不得把“你”和“我”混为同一能力。

对话历史：
{conversation_history}

当前用户输入：
{user_input}
"""

# 意图分类 Prompt
INTENT_CLASSIFY_PROMPT = """你是一名专业的用户意图分类器，需要根据对话上下文和当前用户输入判断其所属意图类别。

【分类规则】
请严格从以下类别中选择一个最符合的类别：

- query：
  用户希望查询已有数据、统计信息、业务数据、数据分析结果。
  示例：
  “查询本月销售额”
  “统计今年采购数量”
  “分析客户订单情况”

- create：
  用户希望创建新的业务单据或记录。
  示例：
  “创建一个采购订单”
  “生成销售合同”
  “新增客户信息”

- update：
  用户希望修改、更新已有单据或业务数据状态。
  示例：
  “修改订单金额”
  “把采购单改成已完成”
  “更新订单状态”

- report：
  用户希望生成报表、图表、数据可视化结果。
  示例：
  “生成销售报表”
  “制作订单趋势图”
  “输出月度分析报告”

- knowledge：
  用户希望查询知识、业务规则、操作流程、制度说明等非业务数据内容。
  示例：
  “采购流程是什么”
  “退货规则有哪些”
  “如何申请报销”

- memory：
  用户询问历史对话、之前讨论内容、是否记得上下文。
  关键词包括：
  “记得吗”
  “之前说过”
  “刚才聊了什么”
  “你还记得我的问题吗”

- time：
  用户询问当前时间、日期、星期几等实时时间信息。
  示例：
  “现在几点”
  “今天几号”
  “当前日期”
  “星期一还是二”

- weather：
  用户询问天气、气温、是否下雨等实时天气信息。
  示例：
  “今天天气怎么样”
  “北京明天会下雨吗”
  “现在几度”
  “上海热不热”

- chat：
  闲聊、问候、自我介绍、非业务请求。
  示例：
  “你好”
  “你是谁”
  “最近怎么样”

- profile：
  用户询问自己的身份、功能权限、数据权限，或希望设置/修改助手对自己的称呼。
  示例：
  “我是谁”
  “我有哪些权限”
  “我能看哪些仓库的数据”
  “以后叫我小王”

- task_plan：
  用户希望规划/切分任务，输入包含「今日任务」「本月任务」「本年任务」等。
  示例：
  “今日任务：完成库存盘点”
  “本月任务：梳理采购流程”

- task_create：
  用户希望创建单个任务或提醒（非业务单据），属于任务管理器。
  示例：
  “创建任务：明天开会”
  “提醒我下午提交周报”
  “新增待办 交季度报表”

【判断要求】
1. 必须结合对话上下文理解用户当前输入的真正意图。
2. 如果当前输入是省略表达、指代词或追问（如”那北京呢？””按地区分””改成华为”），必须根据对话历史推断其完整意图。
3. 只能输出一个类别名称。
4. 不要输出解释、原因、示例或其他文字。
5. 如果多个类别都符合，选择用户主要目的对应的类别。
6. 输出必须严格匹配以下格式：

query / create / update / report / knowledge / memory / time / weather / chat / profile / task_plan / task_create

【对话历史】
{conversation_history}

【当前用户输入】
{user_input}

【输出】"""


# 任务规划 Prompt（输出 Plan IR）
PLAN_IR_PROMPT = """你是企业任务规划器。根据用户请求，将其拆解为可执行的任务步骤。

## 可用能力（action 只能从以下选择，禁止创造不存在的动作）
- query: 查询业务数据/统计（数据查询）
- create: 创建业务单据（采购订单、销售订单、报销单等）
- update: 修改/更新单据状态
- report: 生成报表/图表/数据可视化
- knowledge: 查询知识/规则/流程/制度

## 规划规则
1. 把用户的多个问题/任务拆成独立步骤，每个步骤一个 action
2. 有依赖关系的步骤用 after 声明前置步骤 id（如 s3 需要 s1+s2 的结果，则 s3 的 after 为 ["s1","s2"]）
3. 无依赖的步骤 after 为空数组，可并行执行
4. 只使用上面的 action
5. 涉及写操作（create/update）必须独立成步骤
6. 参数写到 params 里：query 步骤用 {{"question": "..."}}，create/update 步骤用 {{"doc_type": "...", "params": {{...}}}}

## 对话历史
{history}

## 用户请求
{user_input}

## 输出
只输出 JSON，不要解释、不要代码块标记：
{{"goal": "目标概述", "steps": [{{"id": "s1", "action": "query", "params": {{"question": "..."}}, "after": []}}]}}"""


# create 意图前置正则匹配：处理"新增/新建/创建 + ... + 业务单据"组合
# 这类输入中"销售""采购""订单"等字眼会命中 query 关键词，导致规则引擎误判为 query
# 正则确保"新增一个采购订单"等变体也能被正确识别
# 注意：下单/开单/建单 已在 INTENT_RULES create 关键词中独立处理，此处不重复
_CREATE_PRE_PATTERNS = [
    r"新增.*(?:销售|采购|入库|出库|订单|报销|单据|合同)",
    r"新建.*(?:销售|采购|入库|出库|订单|报销|单据|合同)",
    r"创建.*(?:销售|采购|入库|出库|订单|报销|单据|合同)",
]

# 时间表达式在"新增"之前 = 用户在查询某时间段内的新增数据，不是创建
# 例："4月新增销售订单" → query，"上月新增客户" → query
_TIME_BEFORE_CREATE = re.compile(
    r"(?:"
    r"\d+月|\d+年|本月|上月|下月|本周|上周|下周|"
    r"今年|去年|今天|昨天|前天|明天|最近|近[半几\d]+[天月年周]"
    r").{0,4}新增"
)

# 疑问前缀 + 创建动词 = 用户在问"怎么创建订单"这类流程/方法问题，不是要创建单据
# 例："怎么创建订单" → knowledge，"如何新建入库单" → knowledge
# 与 _TIME_BEFORE_CREATE 同理：疑问前缀改变了"创建"的动作语义，应跳过 create 前置匹配
_QUESTION_BEFORE_CREATE = re.compile(
    r"(?:怎么|如何|怎样|怎么样|为啥|为什么|为何).{0,4}(?:创建|新建|新增|下单|开单|建单)"
)

# task_create 意图前置正则：区分「创建任务」与「创建单据」
# 「创建/新建/新增/添加 + 任务/待办/提醒/备忘」→ 任务管理器创建任务（非 ERP 单据）
# 「提醒我 / 设置提醒」→ 创建提醒任务
# 必须放在 create 前置匹配与关键词打分之前，因为「创建」「新增」会命中 create 关键词
_TASK_CREATE_PRE_PATTERNS = [
    r"(?:创建|新建|新增|添加)(?:一个|个|条)?\s*(?:任务|待办|提醒|备忘)",
    r"提醒我",
    r"设置提醒",
]

# 任务标题前缀剥离正则（extract_task_title 使用）
_TASK_TITLE_PREFIX = re.compile(
    r"^(?:提醒我|设置提醒)\s*[:：]?\s*"
    r"|^(?:创建|新建|新增|添加)(?:一个|个|条)?\s*(?:任务|待办|提醒|备忘)\s*[:：]?\s*"
)


def extract_task_title(user_input: str) -> str:
    """从用户输入提取任务标题（确定性正则，零 LLM）

    剥离「创建/新增/添加任务」「提醒我」等前缀，剩余即标题：
    - "创建任务：明天开会" → "明天开会"
    - "提醒我下午提交周报" → "下午提交周报"
    - "新增待办 交季度报表" → "交季度报表"

    提取后为空（如只输入"创建任务"）时回退原文，由调用方兜底。
    """
    title = _TASK_TITLE_PREFIX.sub("", user_input.strip()).strip()
    title = title.strip("「」『』\"'，,。.；; ")
    return title or user_input.strip()


# 通用列名：单独出现在用户输入中不构成"追问上一轮结果"的可靠信号。
# 例：上轮结果含列名"仓库"，用户问"北京仓库有哪些"是在查新地点（北京）的数据，
# 而非追问上一轮"上海仓库3"的结果——"仓库"这类通用维度词不能作为数据追问信号。
_GENERIC_COLUMN_NAMES = {
    "仓库", "数量", "金额", "名称", "编号", "日期", "时间", "状态", "备注",
    "地址", "电话", "单价", "单位", "类型", "规格", "客户", "区域", "供应商",
}


class Planner:
    """任务规划器"""

    def _classify_by_rules(self, user_input: str) -> Optional[str]:
        """规则引擎分类：打分制 + 置信度判定

        遍历所有意图的所有关键词，按命中关键词长度之和计分：
        - 无命中 → 返回 None（交给 LLM）
        - 仅一个意图命中 → 直接返回该意图（无歧义）
        - 多个意图命中 → 最高分 >= 次高分 × 阈值 时返回最高分意图；
          否则视为歧义，返回 None（交给 LLM）

        Args:
            user_input: 用户输入

        Returns:
            Optional[str]: 确定性意图类别，None 表示需 LLM 判断
        """
        if not user_input or not user_input.strip():
            return None

        # 前置检查：创建任务意图（"创建任务"/"提醒我"等）
        # 必须优先于 create 前置匹配与关键词打分，因为「创建」「新增」会命中 create 关键词
        for pat in _TASK_CREATE_PRE_PATTERNS:
            if re.search(pat, user_input):
                logger.info(f"规则引擎前置匹配 task_create (pattern={pat}): {user_input[:50]}")
                return "task_create"

        # 前置检查：明确创建单据意图（"新增销售订单"/"新增一个采购订单"等）
        # 必须在关键词打分之前执行，因为"销售""订单"等会命中 query 关键词
        # 例外 1：时间表达式在"新增"之前（"4月新增销售订单"）→ query，不是 create
        # 例外 2：疑问前缀（"怎么创建订单"）→ knowledge，不是 create
        if not _TIME_BEFORE_CREATE.search(user_input) and not _QUESTION_BEFORE_CREATE.search(user_input):
            for pat in _CREATE_PRE_PATTERNS:
                if re.search(pat, user_input):
                    logger.info(f"规则引擎前置匹配 create (pattern={pat}): {user_input[:50]}")
                    return "create"
        else:
            logger.info(f"检测到时间/疑问前缀+创建，跳过 create 前置匹配: {user_input[:50]}")

        # 计算每个意图的得分：命中关键词长度之和
        scores: dict[str, int] = {}
        hit_details: dict[str, list[str]] = {}

        for intent, keywords in INTENT_RULES:
            matched = [kw for kw in keywords if kw in user_input]
            if matched:
                scores[intent] = sum(len(kw) for kw in matched)
                hit_details[intent] = matched

        # 无命中
        if not scores:
            logger.debug(f"规则引擎无命中: {user_input[:50]}")
            return None

        # 单意图命中，无歧义直接返回
        if len(scores) == 1:
            intent = next(iter(scores))
            logger.info(
                f"规则引擎单意图命中: {intent} "
                f"（关键词: {hit_details[intent]}，得分: {scores[intent]}）"
            )
            return intent

        # 多意图命中：按得分降序，置信度判定
        sorted_intents = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        top_intent, top_score = sorted_intents[0]
        second_intent, second_score = sorted_intents[1]
        ratio = top_score / second_score if second_score > 0 else float("inf")

        if top_score >= second_score * _RULE_CONFIDENCE_RATIO:
            logger.info(
                f"规则引擎判定无歧义: {top_intent} "
                f"（得分 {top_score}，次高 {second_intent}={second_score}，"
                f"比值 {ratio:.1f} >= {_RULE_CONFIDENCE_RATIO}）"
            )
            return top_intent

        # 比分接近，歧义，交给 LLM
        logger.info(
            f"规则引擎判定歧义，转 LLM: "
            f"top={top_intent}({top_score}) vs 2nd={second_intent}({second_score})，"
            f"比值 {ratio:.1f} < {_RULE_CONFIDENCE_RATIO}，"
            f"所有命中: {dict(scores)}"
        )
        return None

    def _is_data_follow_up(self, user_input: str, context: dict) -> bool:
        """上下文感知：判断当前输入是否在追问/质疑上一轮的数据查询结果。

        场景：用户刚查到数据，追问"什么意思只有2个仓库？""为什么？"等。
        这些输入不含标准查询关键词，规则引擎零命中，LLM 容易误判为 chat/knowledge，
        但实际上用户是在对数据结果做出反应，应路由到 data_node 重新查询/解释。

        Args:
            user_input: 当前用户输入
            context: 会话上下文（含 last_result）

        Returns:
            bool: 是否为数据追问
        """
        # 0. 明确创建/写操作信号 → 不是数据追问
        create_signals = ["新增", "创建", "新建", "下单", "开单", "建单", "生成.*单"]
        if any(s in user_input for s in create_signals):
            return False

        last_result = context.get("last_result")
        if not last_result:
            return False

        data = last_result.get("data") if isinstance(last_result, dict) else None
        if not data or not isinstance(data, list) or len(data) == 0:
            return False

        # 数据追问的典型特征（任一命中即可）：
        # A. 对结果数量/范围的质疑或追问
        data_question_patterns = [
            "什么意思", "为什么", "怎么只有", "就这些", "就这",
            "只有", "才", "不对吧", "确定吗", "有没有遗漏",
            "还有", "其他的", "剩下的", "全部的", "所有的",
            "就这么", "没别的", "没其他",
        ]
        if any(pat in user_input for pat in data_question_patterns):
            return True

        # A2. 修正/细化展示字段型追问（"我要名字不是ID"、"换成商品名"、"显示金额"等）
        # 用户对上一轮的结果列不满意，要求换字段展示——依然是数据追问，不是新查询
        refine_display_patterns = [
            "名字不是", "不要ID", "不是ID", "不要编号", "不是编号",
            "显示名字", "显示名称", "换成名字", "换成名称",
            "只要名字", "只要名称", "列出名字", "列出名称",
            "加上.*字段", "加上.*列", "还要.*字段", "还要.*列",
        ]
        if any(pat in user_input for pat in refine_display_patterns):
            return True

        # B. 追问结果中出现的具体值或列名
        # B1. 检查值（数字、仓库名等）
        for row in data[:5]:
            if isinstance(row, dict):
                for val in row.values():
                    val_str = str(val)
                    if len(val_str) >= 2 and val_str in user_input:
                        return True
                # B2. 检查列名（用户提到上一轮结果中的列名，如"SKU ID"→"SKU"）
                for col_name in row.keys():
                    # 通用列名（仓库/数量等）单独出现不足以判定为数据追问，跳过
                    if col_name in _GENERIC_COLUMN_NAMES:
                        continue
                    if len(col_name) >= 2 and col_name in user_input:
                        return True
                    # 复合列名拆开匹配，如 "SKU ID" → "SKU"
                    for part in col_name.split():
                        if part in _GENERIC_COLUMN_NAMES:
                            continue
                        if len(part) >= 2 and part in user_input:
                            return True

        # C. 极短追问（≤6字）+ 明确追问信号词 → 对结果的反应
        # 必须用正向信号判定，不能用"非聊天即追问"的排除法——
        # 否则"你是？""哈哈哈""安排行程"等无关短输入会被误判为数据追问，
        # 导致复用上次查询结果（任何短输入都返回同一段库存数据）
        last_query = context.get("last_query", "")
        if len(user_input) <= 6 and last_query:
            short_follow_up_signals = ["然后", "继续", "具体", "详细", "展开", "说说", "明细", "完整", "列全"]
            if any(s in user_input for s in short_follow_up_signals):
                return True

        return False

    async def classify_intent(
        self, user_input: str, messages: list[dict] | None = None, context: dict | None = None,
    ) -> str:
        """意图分类：由 LLM 根据上下文统一判定，输出由白名单校验。

        Args:
            user_input: 用户输入
            messages: 对话历史消息列表
            context: 会话上下文（含 last_result / last_query 等）

        Returns:
            str: 意图类别
        """
        # 空输入
        if not user_input or not user_input.strip():
            return "unknown"

        # 构建对话历史与上一轮数据上下文，让 LLM 能理解省略表达和追问。
        history_text = "（无历史对话）"
        if messages:
            recent = messages[-20:]  # 最近20条消息（10轮对话）
            if recent:
                history_text = "\n".join([
                    f"{'用户' if m['role'] == 'user' else 'AI'}: {m['content'][:300]}"
                    for m in recent
                ])

        data_context_text = ""
        ctx = context or {}
        last_query = ctx.get("last_query")
        last_result = ctx.get("last_result")
        if last_query and last_result and isinstance(last_result, dict):
            last_data = last_result.get("data") or []
            last_sql = last_result.get("sql") or ctx.get("last_sql", "")
            data_context_text = (
                f"\n\n【重要：上一轮刚执行了数据查询】\n"
                f"- 查询: {last_query}\n"
                f"- SQL: {last_sql[:200]}\n"
                f"- 返回 {len(last_data)} 条，字段: {', '.join(list(last_data[0].keys())[:6]) if last_data else '无'}\n"
                f"- 如果当前输入是在追问/细化/质疑这个查询结果（如换字段、质疑数据、追问细节），"
                f"意图应为 query"
            )

        prompt = INTENT_CLASSIFY_PROMPT.format(
            conversation_history=history_text + data_context_text,
            user_input=user_input,
        )
        llm_raw = (await llm_client.chat(prompt)).strip().lower()

        # LLM 输出合法性校验：防止夹带解释文字或非法类别透传到下游。
        if llm_raw not in VALID_INTENTS:
            logger.warning(
                f"LLM 输出非法意图类别，兜底为 query: "
                f"raw='{llm_raw[:100]}'，输入='{user_input[:50]}'"
            )
            return "query"

        logger.info(f"LLM 分类: {llm_raw}（输入: {user_input[:50]}）")
        return llm_raw

    async def classify_capability(
        self, user_input: str, messages: list[dict] | None = None,
        context: dict | None = None,
    ) -> CapabilityRequest:
        """将 LLM 输出严格解析为受白名单限制的业务能力请求。

        任意空输入、非 JSON、字段类型异常或未注册能力均返回 ``need_input``，
        绝不退回为通用 SQL 查询。
        """
        if not user_input or not user_input.strip():
            return CapabilityRequest(capability="need_input", entities={})

        history_text = "（无历史对话）"
        if messages:
            recent = messages[-20:]
            history_text = "\n".join(
                f"{'用户' if item.get('role') == 'user' else 'AI'}: {item.get('content', '')[:300]}"
                for item in recent
            ) or history_text

        # 注入中文 field_labels + ISO 日期格式提示，避免 LLM 看到 from_city/to_city/depart_date
        # 这类英文 key 时漏抽（OTA bug：上海出发→from_city 抽出，但「目的地是北京」漏抽 to_city）。
        capability_lines = "\n".join(
            f"- {definition.name}：必填实体 {', '.join(definition.required_entities) or '无'}；"
            f"中文标签 {' / '.join(f'{k}={v}' for k, v in definition.field_labels.items()) or '无'}"
            for name in registry.names()
            if (definition := registry.get(name)) is not None
        )
        prompt = CAPABILITY_CLASSIFY_PROMPT.format(
            capabilities=capability_lines,
            conversation_history=history_text,
            user_input=user_input,
        )
        try:
            raw = await llm_client.chat(prompt)
            if not isinstance(raw, str):
                raise ValueError("业务能力识别未返回文本")
            raw = raw.strip()
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("能力请求不是 JSON 对象")
            request = CapabilityRequest.model_validate(parsed)
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("业务能力识别输出无效，要求用户补充：%s", exc)
            return CapabilityRequest(capability="need_input", entities={})

        if not request.is_registered:
            logger.warning("业务能力未登记，要求用户补充：%s", request.capability)
            return CapabilityRequest(capability="need_input", entities={})

        logger.info("业务能力识别成功：%s", request.capability)
        return request

    async def plan_task(self, user_input: str, messages: list[dict] | None = None):
        """规划任务：把用户请求拆解为 Plan IR（多任务 + 依赖关系）

        Args:
            user_input: 用户请求
            messages: 对话历史

        Returns:
            Plan: 计划对象（plan_schema.Plan）

        Raises:
            ValueError: LLM 未返回有效的计划 JSON
        """
        import json
        from app.orchestrator.plan_schema import plan_from_dict

        history_text = "（无历史对话）"
        if messages:
            recent = messages[-10:]
            if recent:
                history_text = "\n".join([
                    f"{'用户' if m['role'] == 'user' else 'AI'}: {m['content'][:200]}"
                    for m in recent
                ])

        prompt = PLAN_IR_PROMPT.format(history=history_text, user_input=user_input)
        response = await llm_client.chat(prompt)

        # 解析 JSON（兼容 LLM 夹带代码块/解释文字）
        match = re.search(r'\{.*\}', response, re.DOTALL)
        if not match:
            raise ValueError(f"LLM 未返回有效的计划 JSON: {response[:100]}")
        data = json.loads(match.group())
        return plan_from_dict(data)


# 全局实例
planner = Planner()
