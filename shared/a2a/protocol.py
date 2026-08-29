"""A2A 协议类型定义。

对齐 Google A2A spec（2025-06 版本）的核心数据结构：
- AgentCard：agent 自我描述（注册到 Registry 后供其他 agent 发现）
- Message：agent 间传递的结构化消息（由若干 Part 组成）
- Task：异步工作单元，带生命周期
- Artifact：任务产出物

设计原则：
- 全部 Pydantic BaseModel，强类型 + JSON 序列化
- 字段名采用 snake_case（Python 习惯）
- 不在此层处理网络/鉴权/重试——那些在 transport.py / auth.py
"""

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ─────────────────────────── 枚举与字面量 ───────────────────────────

TaskStatus = Literal["working", "completed", "failed", "input_required", "canceled"]
MessageRole = Literal["user", "agent"]
PartType = Literal["text", "data", "file"]
Modality = Literal["text", "data", "file"]


# ─────────────────────────── Agent 自我描述 ───────────────────────────

class AgentCapability(BaseModel):
    """单个能力描述：供其他 agent 或 LLM 理解本 agent 能做什么。"""

    model_config = ConfigDict(extra="ignore")

    name: str
    description: str
    required_params: list[str] = Field(default_factory=list)
    optional_params: list[str] = Field(default_factory=list)
    # 副作用类型：read 仅查询（可任意重跑），write 产生副作用（需幂等键/用户确认）
    side_effect: Literal["read", "write"] = "read"


class AgentAuthentication(BaseModel):
    """Agent 鉴权要求声明。"""

    type: Literal["jwt", "api_key", "mtls"] = "jwt"
    scopes: list[str] = Field(default_factory=list)
    header_name: str = "Authorization"


class AgentCard(BaseModel):
    """A2A Agent Card：agent 的能力描述与连接信息。

    与现有 CapabilityDefinition 的区别：
    - CapabilityDefinition 是 ota-coordinator 内部的业务能力白名单（不跨服务）
    - AgentCard 是 agent 自我描述，注册到 Registry 后供其他 agent 拉取使用
    """

    agent_id: str                                       # 全局唯一，如 "flight-agent-v1"
    name: str                                           # 显示名
    description: str                                    # 自然语言描述，供 LLM 选择
    version: str                                        # 语义化版本，如 "1.0.0"
    url: str                                            # A2A endpoint，如 "http://flight-agent:8002/a2a"
    capabilities: list[AgentCapability] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)     # 自由文本技能标签
    input_modes: list[Modality] = Field(default_factory=lambda: ["text", "data"])
    output_modes: list[Modality] = Field(default_factory=lambda: ["text", "data"])
    authentication: AgentAuthentication = Field(default_factory=AgentAuthentication)
    metadata: dict[str, Any] = Field(default_factory=dict)


# ─────────────────────────── Message / Part ───────────────────────────

class TextPart(BaseModel):
    """文本片段。"""

    type: Literal["text"] = "text"
    text: str


class DataPart(BaseModel):
    """结构化数据片段。用于传递 Plan IR、订单对象等。"""

    type: Literal["data"] = "data"
    data: dict[str, Any]
    schema_uri: str | None = None                       # 可选：数据类型 schema URI


class FilePart(BaseModel):
    """文件片段（base64 编码）。OTA 场景暂未使用，预留扩展。"""

    type: Literal["file"] = "file"
    name: str
    mime_type: str
    content_base64: str


MessagePart = TextPart | DataPart | FilePart


class Message(BaseModel):
    """A2A Message：role + parts。"""

    role: MessageRole
    parts: list[MessagePart]                            # 至少一个 Part


# ─────────────────────────── Task / Artifact ───────────────────────────

class Artifact(BaseModel):
    """任务产出物。"""

    name: str
    description: str | None = None
    parts: list[MessagePart]


class Task(BaseModel):
    """A2A Task：异步工作单元。

    lifecycle: working → completed / failed / input_required / canceled
    """

    id: str
    status: TaskStatus = "working"
    messages: list[Message] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)   # 含 trace_id / correlation_id / user_id

    def is_terminal(self) -> bool:
        """任务是否已结束（completed/failed/canceled）。input_required 不是终态。"""
        return self.status in {"completed", "failed", "canceled"}


# ─────────────────────────── Transport 请求/响应包装 ───────────────────────────

class TransportHeader(BaseModel):
    """HTTP 请求 header（透传 JWT + 全链路 trace）。"""

    authorization: str | None = None                    # "Bearer <JWT>"
    trace_id: str | None = None                         # 全链路 UUID
    correlation_id: str | None = None                   # 单次会话关联 ID
    user_agent: str | None = None                       # 调用方 agent ID


__all__ = [
    "AgentAuthentication",
    "AgentCapability",
    "AgentCard",
    "Artifact",
    "DataPart",
    "FilePart",
    "Message",
    "MessagePart",
    "MessageRole",
    "PartType",
    "Task",
    "TaskStatus",
    "TextPart",
    "TransportHeader",
    "Modality",
]