"""Approval Tool - 审批流程工具（阶段 5：旧路径退役）

历史职责：
- 创建审批流程
- 审批/驳回单据
- 查询审批状态

阶段 5 清理：
原 [approval_instance](无 `sys_` 前缀) / `approval_log` 表与生产 DDL
（`sys_approval_instance` / `sys_approval_record`）不一致，是历史残留。

Phase 3「统一 Approval」（commit 72f5440）已将审批流迁至 sys_approval_* 链路：
- 写入端：[app/services/order_workflow_service.py](app/services/order_workflow_service.py)
  按 cfg.approval_instance_table / approval_log_table 走 sys_* 表
- 触发端：[app/orchestrator/approval_gateway.py](app/orchestrator/approval_gateway.py)
  4 类 WaitingType 协议统一

本工具仅保留方法签名以便兼容历史 import；所有方法返回 status='error' 引导调用方
改用 sys_approval_* 链路。Phase 6 讨论整文件退役。
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)

_DEPRECATION_MESSAGE = (
    "approval_tool 旧路径已退役（无 sys_ 前缀的 approval_instance / approval_log 表"
    "与生产 DDL 不一致）。请改用 sys_approval_* 链路（approval_gateway + "
    "order_workflow_service）。"
)


class ApprovalTool:
    """审批流程工具（旧路径保留兼容签名，所有方法均返回退役 error）。"""

    async def create_approval(
        self,
        doc_type: str,
        doc_id: str,
        doc_no: str,
        applicant_id: int,
        tenant_id: int,
        amount: float = 0,
    ) -> dict:
        """旧路径已退役：返回 error，调用方应改走 approval_gateway。"""
        logger.warning(
            "approval_tool.create_approval 已退役 doc_type=%s doc_no=%s",
            doc_type, doc_no,
        )
        return {"status": "error", "message": _DEPRECATION_MESSAGE}

    async def approve(
        self,
        *args,
        **kwargs,
    ) -> dict:
        """旧路径已退役：返回 error。"""
        logger.warning("approval_tool.approve 已退役 args=%s kwargs=%s", args, kwargs)
        return {"status": "error", "message": _DEPRECATION_MESSAGE}

    async def reject(
        self,
        *args,
        **kwargs,
    ) -> dict:
        """旧路径已退役：返回 error。"""
        logger.warning("approval_tool.reject 已退役 args=%s kwargs=%s", args, kwargs)
        return {"status": "error", "message": _DEPRECATION_MESSAGE}

    async def get_approval_status(
        self,
        doc_type: str,
        doc_id: str,
        tenant_id: int,
    ) -> dict:
        """旧路径已退役：返回 error。"""
        logger.warning(
            "approval_tool.get_approval_status 已退役 doc_type=%s doc_id=%s",
            doc_type, doc_id,
        )
        return {"status": "error", "message": _DEPRECATION_MESSAGE}


# 全局实例（保留兼容 import）
approval_tool = ApprovalTool()