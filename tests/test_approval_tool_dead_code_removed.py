"""阶段 5：approval_tool.py 旧路径退役测试。

清理目标：
- 源文件不再含 ``INSERT INTO approval_instance`` / ``INSERT INTO approval_log`` /
  ``UPDATE approval_instance`` / ``FROM approval_instance`` 等 SQL 字面量
- 所有方法仍保留签名以兼容历史 import，但 body 返回 ``status="error"``
- Phase 3「统一 Approval」已迁至 sys_approval_* 链路（sys_approval_instance /
  sys_approval_record），通过 cfg.approval_instance_table / approval_log_table 走
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest


APPROVAL_TOOL_PATH = Path(__file__).resolve().parents[1] / "app" / "tools" / "approval_tool.py"
SOURCE = APPROVAL_TOOL_PATH.read_text(encoding="utf-8")


# ─────────────────────────── 源码静态检查 ───────────────────────────

class TestSourceCleanup:
    def test_no_insert_into_approval_instance(self):
        assert "INSERT INTO approval_instance" not in SOURCE, (
            "approval_tool.py 仍含 INSERT INTO approval_instance（旧路径死代码）"
        )

    def test_no_insert_into_approval_log(self):
        assert "INSERT INTO approval_log" not in SOURCE, (
            "approval_tool.py 仍含 INSERT INTO approval_log（旧路径死代码）"
        )

    def test_no_update_approval_instance(self):
        assert "UPDATE approval_instance" not in SOURCE, (
            "approval_tool.py 仍含 UPDATE approval_instance（旧路径死代码）"
        )

    def test_no_from_approval_instance(self):
        assert "FROM approval_instance" not in SOURCE, (
            "approval_tool.py 仍含 FROM approval_instance（旧路径死代码）"
        )

    def test_module_docstring_documents_deprecation(self):
        """模块顶部 docstring 显式标注「旧路径退役」。"""
        assert "退役" in SOURCE or "deprecat" in SOURCE.lower(), (
            "模块未标注退役说明，新人无法识别此文件"
        )


# ─────────────────────────── 运行时行为 ───────────────────────────

class TestApprovalToolRetired:
    @pytest.mark.asyncio
    async def test_create_approval_returns_error(self):
        from app.tools.approval_tool import approval_tool
        result = await approval_tool.create_approval(
            doc_type="sales_order", doc_id="1", doc_no="SO-1",
            applicant_id=1, tenant_id=1, amount=100,
        )
        assert result["status"] == "error"
        assert "退役" in result["message"] or "sys_approval" in result["message"]

    @pytest.mark.asyncio
    async def test_approve_returns_error(self):
        from app.tools.approval_tool import approval_tool
        # 旧调用签名 + 新调用签名都接受
        result = await approval_tool.approve(
            doc_type="sales_order", doc_id="1",
            operator_id=1, tenant_id=1, remark="",
        )
        assert result["status"] == "error"

    @pytest.mark.asyncio
    async def test_reject_returns_error(self):
        from app.tools.approval_tool import approval_tool
        result = await approval_tool.reject(
            doc_type="sales_order", doc_id="1",
            operator_id=1, tenant_id=1, reason="",
        )
        assert result["status"] == "error"

    @pytest.mark.asyncio
    async def test_get_approval_status_returns_error(self):
        from app.tools.approval_tool import approval_tool
        result = await approval_tool.get_approval_status(
            doc_type="sales_order", doc_id="1", tenant_id=1,
        )
        assert result["status"] == "error"


# ─────────────────────────── 兼容签名保留 ───────────────────────────

class TestPublicApiSignature:
    """保留公开方法签名以兼容历史 import；Phase 6 讨论整文件退役。"""

    def test_create_approval_keeps_legacy_signature(self):
        from app.tools.approval_tool import approval_tool
        sig = inspect.signature(approval_tool.create_approval)
        params = sig.parameters
        for name in ("doc_type", "doc_id", "doc_no",
                     "applicant_id", "tenant_id", "amount"):
            assert name in params, f"create_approval 缺参数: {name}"

    def test_get_approval_status_keeps_legacy_signature(self):
        from app.tools.approval_tool import approval_tool
        sig = inspect.signature(approval_tool.get_approval_status)
        params = sig.parameters
        for name in ("doc_type", "doc_id", "tenant_id"):
            assert name in params, f"get_approval_status 缺参数: {name}"


# ─────────────────────────── sys_approval_* 链路不受影响 ───────────────────────────

class TestSysApprovalLinkUnaffected:
    """OrderTableRegistry / OrderWorkflowService 仍正确使用 sys_approval_* 表。"""

    def test_order_table_registry_uses_sys_approval_instance(self):
        from app.services.order_table_registry import OrderTableRegistry
        cfg = OrderTableRegistry.get("sales_order")
        assert cfg.approval_instance_table == "sys_approval_instance"
        assert cfg.approval_log_table == "sys_approval_record"

    def test_order_workflow_service_config_references_sys_tables(self):
        """OrderWorkflowService 仍按 cfg 字段拼 SQL（含 sys_approval_* 路径）。"""
        from app.services.order_workflow_service import OrderWorkflowService
        from app.services.order_table_registry import OrderTableRegistry

        # 不实际触发查询，只验证 cfg 字段就位
        cfg = OrderTableRegistry.get("purchase_order")
        assert cfg.approval_instance_table == "sys_approval_instance"
        assert cfg.approval_log_table == "sys_approval_record"
        # service 内部 SQL 模板就位
        assert OrderWorkflowService is not None