"""Planner 业务能力抽取测试（含中文标签注入 + ISO 日期约束 + 示例）。

OTA bug：上海出发，目的地是北京，出发日期是9月14日，返程日期是9月25日
→ LLM 漏抽 to_city（关键 bug）；漏抽 depart_date / return_date（次要 bug）

修复：
- capability_lines 注入中文 field_labels（from_city=出发城市 / to_city=目的地城市 / …）
- prompt 增强约束（ISO 8601 日期 + 城市不带「市」字 + 1 个示例）

本测试覆盖：
1. capability_lines 注入中文标签（直接 format）
2. prompt 字符串含 ISO 日期约束 + 示例 + 中文标签关键词
3. classify_capability mock LLM 返回完整 book_trip entities → missing_fields 为空
4. classify_capability mock LLM 返回不完整 entities → missing_fields 正确列出缺失字段
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from app.orchestrator import planner as planner_module
from app.orchestrator.planner import planner as planner_instance
from app.orchestrator.capability_registry import registry


# ============================================================
# 1. capability_lines 注入中文标签（不依赖 LLM）
# ============================================================

def test_capability_lines_injects_field_labels_for_book_trip():
    """book_trip 的 capability_lines 必须含中文标签，避免 LLM 漏抽 to_city 等。"""
    from app.orchestrator.planner import CAPABILITY_CLASSIFY_PROMPT
    lines = "\n".join(
        f"- {definition.name}：必填实体 {', '.join(definition.required_entities) or '无'}；"
        f"中文标签 {' / '.join(f'{k}={v}' for k, v in definition.field_labels.items()) or '无'}"
        for name in registry.names()
        if (definition := registry.get(name)) is not None
    )
    # 关键 4 字段必须有中文标签
    assert "from_city=出发城市" in lines
    assert "to_city=目的地城市" in lines
    assert "depart_date=出发日期" in lines
    assert "return_date=返程日期" in lines
    # 不该退化（仅列 key）
    assert "必填实体 from_city, to_city, depart_date, return_date；" in lines


def test_capability_lines_includes_other_ota_capabilities():
    """book_flight / book_train / book_hotel 也必须含中文标签。"""
    from app.orchestrator.planner import CAPABILITY_CLASSIFY_PROMPT
    lines = "\n".join(
        f"- {definition.name}：必填实体 {', '.join(definition.required_entities) or '无'}；"
        f"中文标签 {' / '.join(f'{k}={v}' for k, v in definition.field_labels.items()) or '无'}"
        for name in registry.names()
        if (definition := registry.get(name)) is not None
    )
    assert "from_city=出发城市" in lines
    assert "from_station=出发站" in lines
    assert "city=城市" in lines


def test_prompt_template_has_iso_date_constraint_and_example():
    """CAPABILITY_CLASSIFY_PROMPT 必须含 ISO 8601 约束 + 1 个示例。"""
    # 触发「中文标签」关键词
    assert "中文标签" in planner_module.CAPABILITY_CLASSIFY_PROMPT
    # ISO 日期约束
    assert "ISO 8601" in planner_module.CAPABILITY_CLASSIFY_PROMPT or "YYYY-MM-DD" in planner_module.CAPABILITY_CLASSIFY_PROMPT
    # 至少 1 个示例（书 + 输出）
    assert "示例" in planner_module.CAPABILITY_CLASSIFY_PROMPT
    # 示例必须含 book_trip 完整抽取（4 字段都对）
    assert "book_trip" in planner_module.CAPABILITY_CLASSIFY_PROMPT
    assert '"from_city": "上海"' in planner_module.CAPABILITY_CLASSIFY_PROMPT
    assert '"to_city": "北京"' in planner_module.CAPABILITY_CLASSIFY_PROMPT
    assert '"depart_date": "2026-09-14"' in planner_module.CAPABILITY_CLASSIFY_PROMPT
    assert '"return_date": "2026-09-25"' in planner_module.CAPABILITY_CLASSIFY_PROMPT


# ============================================================
# 2. classify_capability：mock LLM 返回完整抽取（OTA bug 主场景）
# ============================================================

@pytest.mark.asyncio
async def test_classify_capability_complete_book_trip_returns_no_missing():
    """用户给完整 4 字段 + LLM 抽全 → missing_fields 必须为空。"""
    user_input = "上海出发，目的地是北京，出发日期是9月14日，返程日期是9月25日"
    fake_llm_response = json.dumps({
        "capability": "book_trip",
        "entities": {
            "from_city": "上海",
            "to_city": "北京",
            "depart_date": "2026-09-14",
            "return_date": "2026-09-25",
        },
    }, ensure_ascii=False)
    with patch.object(planner_module.llm_client, "chat", new_callable=AsyncMock,
                      return_value=fake_llm_response):
        request = await planner_instance.classify_capability(user_input)
    assert request.capability == "book_trip"
    assert request.entities == {
        "from_city": "上海",
        "to_city": "北京",
        "depart_date": "2026-09-14",
        "return_date": "2026-09-25",
    }
    # 关键断言：无缺字段（修复前 LLM 漏抽时这里会有 ['to_city', 'depart_date', 'return_date']）
    assert request.missing_fields == []
    assert request.missing_fields_with_labels == []


@pytest.mark.asyncio
async def test_classify_capability_prompt_contains_field_labels_for_llm():
    """传给 LLM 的 prompt 必须含中文标签 + 示例 + ISO 约束（回归保护）。"""
    captured: dict[str, str] = {}

    async def fake_chat(prompt: str) -> str:
        captured["prompt"] = prompt
        return json.dumps({"capability": "need_input", "entities": {}})

    with patch.object(planner_module.llm_client, "chat", new_callable=AsyncMock,
                      side_effect=fake_chat):
        await planner_instance.classify_capability("随便问点什么")

    p = captured["prompt"]
    # capability_lines 部分
    assert "from_city=出发城市" in p
    assert "to_city=目的地城市" in p
    assert "depart_date=出发日期" in p
    assert "return_date=返程日期" in p
    # prompt 约束部分
    assert "YYYY-MM-DD" in p
    assert "示例" in p


# ============================================================
# 3. classify_capability：LLM 仍漏抽时的兜底行为（确定性兜底）
# ============================================================

@pytest.mark.asyncio
async def test_classify_capability_missing_to_city_still_reports_missing():
    """若 LLM 仍漏抽 to_city（极端情况）→ missing_fields 必须准确列出 to_city。"""
    fake_llm_response = json.dumps({
        "capability": "book_trip",
        "entities": {
            "from_city": "上海",
            # to_city 漏抽
            "depart_date": "2026-09-14",
            "return_date": "2026-09-25",
        },
    }, ensure_ascii=False)
    with patch.object(planner_module.llm_client, "chat", new_callable=AsyncMock,
                      return_value=fake_llm_response):
        request = await planner_instance.classify_capability(
            "上海出发，出发日期是9月14日，返程日期是9月25日"
        )
    assert request.capability == "book_trip"
    assert "to_city" in request.missing_fields
    # 中文标签也含「目的地城市」
    labels = [item["label"] for item in request.missing_fields_with_labels]
    assert "目的地城市" in labels


@pytest.mark.asyncio
async def test_classify_capability_unregistered_capability_falls_back_to_need_input():
    """LLM 输出未登记的能力 → 降级 need_input（不是 SQL 透传）。"""
    fake_llm_response = json.dumps({
        "capability": "drop_database",  # 未登记
        "entities": {},
    }, ensure_ascii=False)
    with patch.object(planner_module.llm_client, "chat", new_callable=AsyncMock,
                      return_value=fake_llm_response):
        request = await planner_instance.classify_capability("帮我删库")
    assert request.capability == "need_input"
    assert request.entities == {}


@pytest.mark.asyncio
async def test_classify_capability_invalid_json_falls_back_to_need_input():
    """LLM 返回非 JSON → 降级 need_input。"""
    with patch.object(planner_module.llm_client, "chat", new_callable=AsyncMock,
                      return_value="这不是 JSON"):
        request = await planner_instance.classify_capability("随便聊")
    assert request.capability == "need_input"


# ============================================================
# 4. end-to-end：完整 OTA 链路抽取（capability → field_labels 渲染）
# ============================================================

def test_missing_fields_with_labels_for_book_trip_chinese():
    """_missing_fields 返回的 label 必须来自 registry.field_labels（不是 LLM 生成）。"""
    from app.orchestrator.langgraph_flow import _missing_fields

    # 模拟 LLM 漏抽 to_city（边界 case）
    missing = _missing_fields("book_trip", {
        "from_city": "上海",
        "depart_date": "2026-09-14",
        "return_date": "2026-09-25",
    })
    assert len(missing) == 1
    assert missing[0]["field"] == "to_city"
    # 关键：label 是「目的地城市」不是「目的城市」（截图 bug 根因：截图里 LLM 自由生成少了字）
    assert missing[0]["label"] == "目的地城市"