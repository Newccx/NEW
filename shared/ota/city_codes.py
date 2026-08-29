"""中文城市名 → TripSim 三字城市码归一化（worker / ota-coordinator 共享）。

TripSim Hub 的 search 接口要求三字城市码（如 BJS）或机场三字码（如 PEK）。
ota-coordinator 的 UserInputExtractor 目前只抽三字码正则，中文城市名（如"北京"）识别不到；
worker 收到中文城市名时也需要归一化。这里提供统一映射，让"北京出差"能真正查 BJS → SHA。
"""

# 中文城市名 / 常见别名 → 三字城市码
CITY_NAME_TO_CODE: dict[str, str] = {
    "北京": "BJS", "北京市": "BJS",
    "上海": "SHA", "上海市": "SHA",
    "广州": "CAN", "广州市": "CAN",
    "深圳": "SZX", "深圳市": "SZX",
    "成都": "CTU", "成都市": "CTU",
    "杭州": "HGH", "杭州市": "HGH",
    "武汉": "WUH", "武汉市": "WUH",
    "西安": "XIY", "西安市": "XIY",
    "南京": "NKG", "南京市": "NKG",
    "天津": "TSN", "天津市": "TSN",
    "青岛": "TAO", "青岛市": "TAO",
    "重庆": "CKG", "重庆市": "CKG",
    "厦门": "XMN", "厦门市": "XMN",
    "长沙": "CSX", "长沙市": "CSX",
    "昆明": "KMG", "昆明市": "KMG",
    "三亚": "SYX", "三亚市": "SYX",
    "大连": "DLC", "大连市": "DLC",
    "哈尔滨": "HRB", "哈尔滨市": "HRB",
    "郑州": "CGO", "郑州市": "CGO",
    "沈阳": "SHE", "沈阳市": "SHE",
    "济南": "TNA", "济南市": "TNA",
    "海口": "HAK", "海口市": "HAK",
    "福州": "FOC", "福州市": "FOC",
    "贵阳": "KWE", "贵阳市": "KWE",
    "南宁": "NNG", "南宁市": "NNG",
    "合肥": "HFE", "合肥市": "HFE",
    "南昌": "KHN", "南昌市": "KHN",
    "太原": "TYN", "太原市": "TYN",
    "乌鲁木齐": "URC", "乌鲁木齐市": "URC",
}


def normalize_city_code(value: str | None) -> str | None:
    """把中文城市名 / 三字码统一归一化为大写三字码。

    - "北京" / "北京市" → "BJS"
    - "bjs" / "BJS" / "PEK" → 原样大写返回（TripSim 城市码与机场码都接受）
    - 无法识别 → None
    """
    if not value:
        return None
    v = value.strip()
    if not v:
        return None
    # 已是三字字母码（城市码或机场码），大小写不敏感
    if len(v) == 3 and v.isalpha():
        return v.upper()
    # 中文城市名 → 三字码
    return CITY_NAME_TO_CODE.get(v)


__all__ = ["CITY_NAME_TO_CODE", "normalize_city_code"]
