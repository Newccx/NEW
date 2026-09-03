"""Pydantic 数据模型

定义 API 请求/响应的数据结构。
"""

from pydantic import BaseModel


# 查询相关
class QueryRequest(BaseModel):
    question: str
    session_id: str | None = None
    user_id: int | None = None
    tenant_id: int | None = None
    intent: str | None = None  # 前端快捷入口直达意图（query/create/...），跳过分类


class QueryResponse(BaseModel):
    status: str  # ok / clarify / error
    # 修复：data 同时接受 list[dict]（query 成功路径）与 dict（need_input 路径
    # 返回 {"missing_fields": [...]}）。faf02d6 引入以来一直是 list[dict]，
    # 之前 4 字段全缺的低概率触发掩盖了与 need_input 路径的类型不匹配；
    # Bug 3 修复后 need_input 路径更容易被触发，所以这里需要兼容。
    data: list[dict] | dict | None = None
    sql: str | None = None
    message: str | None = None
    error_code: str | None = None


# 报表相关
class ReportRequest(BaseModel):
    question: str
    format: str = "table"  # table / chart / excel
    user_id: int | None = None
    tenant_id: int | None = None


class ReportResponse(BaseModel):
    status: str
    data: list[dict] | None = None
    title: str | None = None
    columns: list[dict] | None = None
    message: str | None = None
    error_code: str | None = None


# 健康检查
class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
