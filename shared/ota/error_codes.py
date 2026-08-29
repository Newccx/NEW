"""TripSim Hub Mock OTA 业务错误码 → A2A Task status 映射。

TripSim 统一响应包：
- 业务成功：HTTP 200 + {"code": "0", "data": {...}}
- 业务失败：HTTP 200 + {"code": "<ERR_CODE>", "message": "..."}
- 校验失败：HTTP 422
- 系统异常：HTTP 500

本模块只做 code → (A2A Task status, 用户可见 message) 映射，不做网络/重试逻辑。

A2A Task status 语义（对齐 shared/a2a/protocol.py）：
- completed     成功
- input_required 需要追问补全输入（如城市码无法识别、参数无效）
- failed        失败（资源不存在 / 被拒 / 系统异常）
"""

# code -> (A2A Task status, 用户可见 message)
TRIPSIM_CODE_MAP: dict[str, tuple[str, str]] = {
    # 资源未找到
    "FLIGHT_NOT_FOUND":      ("failed",          "未找到符合条件的航班，请尝试更换日期或航线"),
    "TRAIN_NOT_FOUND":       ("failed",          "未找到符合条件的车次，请尝试更换日期或车次类型"),
    "HOTEL_NOT_FOUND":       ("failed",          "未找到符合条件的酒店，请尝试更换城市或日期"),
    "ORDER_NOT_FOUND":       ("failed",          "订单不存在或已删除"),

    # 输入问题（需要追问）
    "CITY_NOT_FOUND":        ("input_required",  "出发地或目的地城市代码无法识别，请确认"),
    "INVALID_ARGUMENT":      ("input_required",  "请求参数无效，请检查日期、数量或选项"),
    "MISSING_IDEMPOTENCY_KEY": ("input_required", "缺少幂等键 idempotency_key"),

    # 操作被拒绝
    "INVENTORY_NOT_ENOUGH":  ("failed",          "所选舱位/房型库存不足，请更换其他选项"),
    "ORDER_STATUS_INVALID":  ("failed",          "订单当前状态不允许该操作"),
    "ORDER_EXPIRED":         ("failed",          "订单已超时未支付，请重新下单"),
    "REFUND_NOT_ALLOWED":    ("failed",          "该订单或舱位不支持退款"),
    "CHANGE_NOT_ALLOWED":    ("failed",          "该订单或舱位不支持改签"),
    "PAYMENT_FAILED":        ("failed",          "支付失败，请检查支付方式或稍后再试"),

    # 系统错误
    "SYSTEM_BUSY":           ("failed",          "OTA 服务繁忙，请稍后再试"),
}

DEFAULT_ERROR: tuple[str, str] = ("failed", "OTA 服务返回未知错误")


def map_tripsim_code(code: str) -> tuple[str, str]:
    """TripSim code → (A2A Task status, 用户可见 message)。"""
    return TRIPSIM_CODE_MAP.get(code, DEFAULT_ERROR)


__all__ = ["TRIPSIM_CODE_MAP", "DEFAULT_ERROR", "map_tripsim_code"]
