"""TripSim Hub Mock OTA 业务错误码到 CapabilityResult.status 的映射。

TripSim 的统一响应包：
- 业务成功：HTTP 200 + {"code": "0", "data": {...}}
- 业务失败：HTTP 200 + {"code": "<ERR_CODE>", "message": "..."}
- Pydantic 校验失败：HTTP 422
- 系统异常：HTTP 500 + code=SYSTEM_BUSY
- 服务未就绪：HTTP 503（仅就绪探测）

本模块只做 code → (status, message) 映射，不做网络/重试逻辑。
"""

from typing import Literal

# 与 app/orchestrator/capability_schema.py::CapabilityResult.status 对齐
OTAStatus = Literal["ok", "need_input", "waiting_confirm", "denied", "not_found", "error"]

# code -> (status, 用户可见 message)
# 状态语义：
#   not_found  - 资源不存在；前端应引导用户换条件重新搜索
#   need_input - 输入不合法；前端应追问补全
#   denied     - 业务规则不允许；前端应解释为什么不能做
#   error      - 系统异常；前端应建议稍后重试
TRIPSIM_CODE_MAP: dict[str, tuple[OTAStatus, str]] = {
    # 资源未找到
    "FLIGHT_NOT_FOUND":      ("not_found",  "未找到符合条件的航班，请尝试更换日期或航线"),
    "TRAIN_NOT_FOUND":       ("not_found",  "未找到符合条件的车次，请尝试更换日期或车次类型"),
    "HOTEL_NOT_FOUND":       ("not_found",  "未找到符合条件的酒店，请尝试更换城市或日期"),
    "ORDER_NOT_FOUND":       ("not_found",  "订单不存在或已删除"),

    # 输入问题（需要追问）
    "CITY_NOT_FOUND":        ("need_input", "出发地或目的地城市代码无法识别，请确认"),
    "INVALID_ARGUMENT":      ("need_input", "请求参数无效，请检查日期、数量或选项"),

    # 操作被拒绝
    "INVENTORY_NOT_ENOUGH":  ("denied",     "所选舱位/房型库存不足，请更换其他选项"),
    "ORDER_STATUS_INVALID":  ("denied",     "订单当前状态不允许该操作"),
    "ORDER_EXPIRED":         ("denied",     "订单已超时未支付，请重新下单"),
    "REFUND_NOT_ALLOWED":    ("denied",     "该订单或舱位不支持退款"),
    "CHANGE_NOT_ALLOWED":    ("denied",     "该订单或舱位不支持改签"),
    "PAYMENT_FAILED":        ("denied",     "支付失败，请检查支付方式或稍后再试"),

    # 系统错误
    "SYSTEM_BUSY":           ("error",      "OTA 服务繁忙，请稍后再试"),
}

DEFAULT_ERROR: tuple[OTAStatus, str] = ("error", "OTA 服务返回未知错误")


def map_ota_error(code: str) -> tuple[OTAStatus, str]:
    """根据 TripSim 业务码返回 (CapabilityResult.status, 用户可见 message)。"""
    return TRIPSIM_CODE_MAP.get(code, DEFAULT_ERROR)


def is_retryable(code: str) -> bool:
    """TripSim code 是否值得重试。仅 SYSTEM_BUSY 重试，业务错误重试无意义。"""
    return code == "SYSTEM_BUSY"