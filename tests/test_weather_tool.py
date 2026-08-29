"""天气查询工具测试"""

import pytest

from app.config import settings
from app.tools.weather_tool import WeatherTool


@pytest.mark.asyncio
async def test_missing_city():
    """缺少城市名返回错误"""
    tool = WeatherTool()
    result = await tool.execute("")
    assert result["status"] == "error"
    assert result["error_code"] == "MISSING_CITY"


@pytest.mark.asyncio
async def test_key_not_configured(monkeypatch):
    """未配置 API Key 返回明确错误"""
    monkeypatch.setattr(settings, "qweather_api_key", "")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.qweatherapi.com")
    tool = WeatherTool()
    result = await tool.execute("北京")
    assert result["status"] == "error"
    assert result["error_code"] == "WEATHER_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_host_not_configured(monkeypatch):
    """未配置独立 API Host 返回明确错误"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "")
    tool = WeatherTool()
    result = await tool.execute("北京")
    assert result["status"] == "error"
    assert result["error_code"] == "WEATHER_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_weather_query_ok(monkeypatch):
    """正常天气查询（mock 城市解析与实时天气接口）"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")

    async def fake_resolve(self, city, api_key, base_url):
        return "101010100", "北京"

    async def fake_fetch(self, location_id, api_key, base_url):
        return {
            "text": "晴",
            "temp": "5",
            "feelsLike": "1",
            "humidity": "40",
            "windDir": "东北风",
            "windScale": "3",
            "precip": "0.0",
            "pressure": "1020",
            "vis": "10",
            "obsTime": "2026-08-13T10:00+08:00",
        }

    monkeypatch.setattr(WeatherTool, "_resolve_location", fake_resolve)
    monkeypatch.setattr(WeatherTool, "_fetch_now", fake_fetch)

    tool = WeatherTool()
    result = await tool.execute("北京")
    assert result["status"] == "ok"
    assert result["city"] == "北京"
    assert result["weather"] == "晴"
    assert result["temp"] == "5"
    assert result["humidity"] == "40"


@pytest.mark.asyncio
async def test_city_not_found(monkeypatch):
    """城市未找到返回错误"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")

    async def fake_resolve(self, city, api_key, base_url):
        return None, city

    monkeypatch.setattr(WeatherTool, "_resolve_location", fake_resolve)

    tool = WeatherTool()
    result = await tool.execute("不存在的城市")
    assert result["status"] == "error"
    assert result["error_code"] == "CITY_NOT_FOUND"


@pytest.mark.asyncio
async def test_forecast_7d(monkeypatch):
    """7 天预报：必须返回 7 个未来日（不含今天）"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")

    async def fake_resolve(self, city, api_key, base_url):
        return "101010100", "北京"

    # QWeather 10d 接口返 10 项，第 0 项是今天；用户说"未来7天"应跳过今天取后 7 项
    fake_daily = [
        {"fxDate": f"2026-09-{d:02d}", "textDay": "晴", "textNight": "多云",
         "tempMax": "30", "tempMin": "20", "windDirDay": "东北风", "windScaleDay": "3"}
        for d in range(1, 11)  # 09-01 到 09-10
    ]

    async def fake_fetch_forecast(self, location_id, days, api_key, base_url):
        assert location_id == "101010100"
        assert days == 10  # days=7 应升级到 10d 接口才能给齐
        return fake_daily

    monkeypatch.setattr(WeatherTool, "_resolve_location", fake_resolve)
    monkeypatch.setattr(WeatherTool, "_fetch_forecast", fake_fetch_forecast)

    tool = WeatherTool()
    result = await tool.forecast("北京", days=7)
    assert result["status"] == "ok"
    assert result["city"] == "北京"
    assert result["days"] == 7
    assert len(result["forecast"]) == 7
    # 必须跳过今天（第 0 项 09-01），首日应为 09-02
    assert result["forecast"][0]["date"] == "2026-09-02"
    assert result["forecast"][-1]["date"] == "2026-09-08"


@pytest.mark.asyncio
async def test_forecast_clamps_days_to_1_to_7(monkeypatch):
    """days 必须落在 1-7 区间，否则返回 INVALID_DAYS"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")
    tool = WeatherTool()
    result = await tool.forecast("北京", days=10)
    assert result["status"] == "error"
    assert result["error_code"] == "INVALID_DAYS"


@pytest.mark.asyncio
async def test_forecast_3d_skips_today(monkeypatch):
    """days=3 必须返 3 个未来日（跳过今天），即使 3d 接口第一项是今天。"""
    monkeypatch.setattr(settings, "qweather_api_key", "test-key")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")

    async def fake_resolve(self, city, api_key, base_url):
        return "101010100", "北京"

    async def fake_fetch_forecast(self, location_id, days, api_key, base_url):
        assert days == 7  # days=3 应升级到 7d 才能拿到 3 个未来日
        return [
            {"fxDate": "2026-08-29", "textDay": "晴", "textNight": "晴",
             "tempMax": "29", "tempMin": "18"},
            {"fxDate": "2026-08-30", "textDay": "晴", "textNight": "晴",
             "tempMax": "30", "tempMin": "19"},
            {"fxDate": "2026-08-31", "textDay": "晴", "textNight": "晴",
             "tempMax": "31", "tempMin": "20"},
            {"fxDate": "2026-09-01", "textDay": "晴", "textNight": "晴",
             "tempMax": "32", "tempMin": "21"},
            {"fxDate": "2026-09-02", "textDay": "晴", "textNight": "晴",
             "tempMax": "33", "tempMin": "22"},
            {"fxDate": "2026-09-03", "textDay": "晴", "textNight": "晴",
             "tempMax": "34", "tempMin": "23"},
            {"fxDate": "2026-09-04", "textDay": "晴", "textNight": "晴",
             "tempMax": "35", "tempMin": "24"},
        ]

    monkeypatch.setattr(WeatherTool, "_resolve_location", fake_resolve)
    monkeypatch.setattr(WeatherTool, "_fetch_forecast", fake_fetch_forecast)

    tool = WeatherTool()
    result = await tool.forecast("北京", days=3)
    assert result["status"] == "ok"
    assert len(result["forecast"]) == 3
    assert result["forecast"][0]["date"] == "2026-08-30"
    assert result["forecast"][1]["date"] == "2026-08-31"
    assert result["forecast"][2]["date"] == "2026-09-01"


@pytest.mark.parametrize("days, expected_api_days", [
    (1, 3),   # today + future 2 → 跳过后 2 个未来日
    (2, 3),
    (3, 7),   # today + future 6 → 跳过后 6 个未来日
    (6, 7),
    (7, 10),  # today + future 9 → 跳过后 9 个未来日
])
def test_pick_qweather_days(days, expected_api_days):
    """按 days 选 QWeather 接口，确保跳过后剩 ≥ days 个未来日"""
    assert WeatherTool._pick_qweather_days(days) == expected_api_days


@pytest.mark.asyncio
async def test_forecast_uses_correct_qweather_endpoint(monkeypatch):
    """确认 _fetch_forecast 调 /v7/weather/{days}d 路径"""
    captured = {}

    async def fake_client_get(self, url, params=None):
        captured["url"] = url
        captured["params"] = params

        class FakeResp:
            status_code = 200
            def json(self):
                return {"code": "200", "daily": []}
        return FakeResp()

    import httpx
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_client_get)
    monkeypatch.setattr(settings, "qweather_api_key", "k")
    monkeypatch.setattr(settings, "qweather_api_host", "demo.re.qweatherapi.com")

    tool = WeatherTool()
    await tool._fetch_forecast("101010100", days=3, api_key="k", base_url="https://demo.re.qweatherapi.com")
    assert captured["url"].endswith("/v7/weather/3d")
