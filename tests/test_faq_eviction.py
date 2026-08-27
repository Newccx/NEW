"""FAQ 月度热点淘汰单元测试（monkeypatch 隔离 DB/Redis）"""

import asyncio
from app.services import knowledge_service
from app.services import faq_cache


def test_previous_month_january(monkeypatch):
    """1 月时上一月为去年 12 月"""
    import datetime as dt
    class FakeDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 15)
    monkeypatch.setattr(faq_cache, "datetime", FakeDateTime)
    assert faq_cache.previous_month() == "202512"


def test_previous_month_normal(monkeypatch):
    """普通月份返回上个月份 yyyyMM"""
    import datetime as dt
    class FakeDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 8, 15)
    monkeypatch.setattr(faq_cache, "datetime", FakeDateTime)
    assert faq_cache.previous_month() == "202607"


def test_evict_cold_faqs_evicts_below_threshold(monkeypatch):
    async def fake_read(sql, params=None):
        return [
            {"tenant_id": 1, "kb_id": 1, "id": 10},
            {"tenant_id": 1, "kb_id": 1, "id": 20},
        ]
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_read)

    hits = {10: 3, 20: 50}  # 10 低于阈值(10)，20 高于
    async def fake_get_hit(tid, kid, fid, month=None):
        return hits.get(fid, 0)
    invalidated = []
    async def fake_invalidate(tid, kid, fid):
        invalidated.append(fid)
    monkeypatch.setattr(faq_cache, "get_monthly_hit", fake_get_hit)
    monkeypatch.setattr(faq_cache, "invalidate_faq", fake_invalidate)

    result = asyncio.run(knowledge_service.evict_cold_faqs())
    assert result["evicted"] == 1
    assert invalidated == [10]
