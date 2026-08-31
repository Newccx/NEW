"""Agent Orchestrator - 系统大脑

基于 LangGraph 图编排：
- 意图理解（规则引擎优先，LLM 兜底）
- 任务规划
- 选择 Agent
- 管理执行流程
- 安全防护

图结构见 app/orchestrator/langgraph_flow.py，节点严格区分确定性/LLM。
对外保持 process() 签名不变，路由层无需改动。
"""

import logging
import uuid
from collections.abc import Callable
from enum import Enum

from pydantic import BaseModel

from langgraph.types import Command

from app.security.tracing import generate_trace_id, set_trace_id
from app.orchestrator.langgraph_flow import get_graph, set_callbacks

logger = logging.getLogger(__name__)


class TaskType(str, Enum):
    """任务类型"""
    QUERY = "query"
    REPORT = "report"
    CREATE = "create"
    UPDATE = "update"
    KNOWLEDGE = "knowledge"
    MEMORY = "memory"
    CHAT = "chat"
    UNKNOWN = "unknown"


class TaskState(str, Enum):
    """任务状态"""
    CREATED = "created"
    PLANNING = "planning"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"


class Task(BaseModel):
    """任务定义"""
    task_id: str
    task_type: TaskType
    state: TaskState = TaskState.CREATED
    agent_name: str = ""
    input: dict = {}
    output: dict = {}
    error: str = None


class Orchestrator:
    """Agent 编排器"""

    def __init__(self):
        self.graph = get_graph()

    async def _has_pending_interrupt(self, config: dict) -> bool:
        """判断该 session（thread_id）是否有未完成的 interrupt（图挂起在补参节点）。"""
        try:
            snapshot = await self.graph.aget_state(config)
        except Exception:
            return False
        return any(getattr(task, "interrupts", ()) for task in snapshot.tasks)

    async def process(
        self,
        user_input: str,
        session_id: str,
        user_id: int,
        tenant_id: int,
        intent: str = None,
        user_permissions: dict | None = None,
        progress_callback: Callable | None = None,
        stream_callback: Callable | None = None,
        user_info: dict | None = None,
        confirm: bool = False,
        confirmation_request_id: str = "",
        capability: str | None = None,
        selected_option_ids: list[str] | None = None,
        selected_options: dict[str, str] | None = None,
    ) -> dict:
        """处理用户请求（基于 LangGraph 图执行）

        Args:
            user_input: 用户输入
            session_id: 会话 ID
            user_id: 用户 ID
            tenant_id: 租户 ID
            intent: 前端直达意图（可选，快捷按钮直接携带，跳过分类）
            progress_callback: 进度回调（可选，流式输出时由各图节点调用）
            stream_callback: 用户可见回答 token 回调（可选）
            user_info: 用户完整信息（含 roles/is_super_admin，供 Policy Engine 做 RBAC 判定）
            confirm: 第二阶段确认标记（OTA 行程二次确认时为 True）
            confirmation_request_id: 待确认请求 ID
            capability: 强制指定业务能力（透传到 capability_request.capability）
            selected_option_ids: 用户选中的 OTA option_id 列表（confirm 阶段透传，旧路径）
            selected_options: 用户按 leg 分组选中的 option dict（confirm 阶段透传，新路径）

        Returns:
            dict: 执行结果
        """
        # 生成 trace_id，贯穿全链路
        trace_id = generate_trace_id()
        set_trace_id(trace_id)

        # 从 Redis 加载会话历史
        from app.memory.session_memory import get_messages, get_context
        messages = await get_messages(session_id)
        context = await get_context(session_id)

        # 初始状态
        state = {
            "user_input": user_input,
            "session_id": session_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "intent": intent,
            "trace_id": trace_id,
            "messages": messages,
            "context": context,
            "user_permissions": user_permissions or {},
            "user_info": user_info or {},
            "confirm": confirm,
            "confirmation_request_id": confirmation_request_id,
            "selected_option_ids": selected_option_ids or [],
            "selected_options": selected_options or {},
        }

        try:
            # 回调经 ContextVar 传递（state 需可序列化以支持 checkpointer）
            set_callbacks(progress_callback, stream_callback)
            config = {"configurable": {"thread_id": session_id}}
            invoke_input = state
            # 同 session 有未完成的 interrupt → 用 Command(resume) 原地继续填空，不重跑整图
            if await self._has_pending_interrupt(config):
                invoke_input = Command(resume=user_input)
            final_state = await self.graph.ainvoke(invoke_input, config=config)

            # 图挂起（interrupt）→ 把挂起值透出为 need_input 结果（前端契约不变）
            interrupts = final_state.get("__interrupt__")
            if interrupts:
                result = dict(interrupts[0].value)
                result.setdefault("trace_id", trace_id)
                return result

            result = final_state.get("result") or {
                "status": "error",
                "message": "编排执行未返回结果",
                "error_code": "EMPTY_RESULT",
            }
            capability_request = final_state.get("capability_request") or {}
            if isinstance(capability_request, dict) and capability_request.get("capability"):
                result.setdefault("capability", capability_request["capability"])
            result.setdefault("trace_id", trace_id)
            return result
        except Exception as e:
            logger.error(f"编排执行失败: {e}", exc_info=True)
            err_msg = str(e) if str(e) else f"执行超时（{type(e).__name__}），请稍后重试"
            return {
                "status": "error", "message": err_msg, "error_code": "EXECUTION_ERROR",
                "capability": "unknown", "trace_id": trace_id,
            }
