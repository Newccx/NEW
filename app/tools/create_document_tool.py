"""单据创建工具

支持创建各类 ERP 单据：
- 采购订单 (purchase_order)
- 销售订单 (sales_order)
- 入库单 (stock_in_order)
- 出库单 (stock_out_order)
- 调拨单 (stock_transfer_order)
- 销售退货单 (sales_return_order)
- 报销单 (expense_reimbursement)

每个写操作都记录审计日志。

阶段 5：单据类型配置改为 [DocTypeRegistry](app/services/doc_type_registry.py) 统一管理，
消除本地 DOCUMENT_TYPES 硬编码字典。
"""

import logging
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import text
from app.db.session import get_session
from app.services.doc_type_registry import DocTypeRegistry

logger = logging.getLogger(__name__)


class DocumentResult:
    """单据创建结果"""

    def __init__(self, doc_id: str, doc_type: str, status: str, message: str):
        self.doc_id = doc_id
        self.doc_type = doc_type
        self.status = status
        self.message = message

    def to_dict(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "doc_type": self.doc_type,
            "status": self.status,
            "message": self.message,
        }


# 单据类型配置（阶段 5：改为 DocTypeRegistry 统一管理，本地字典已删除）
# 旧 DOCUMENT_TYPES 字典保留 import 别名以兼容外部测试 fixture。
DOCUMENT_TYPES = {cfg.doc_type: cfg for cfg in (DocTypeRegistry.get(k) for k in DocTypeRegistry.list_keys()) if cfg}


async def create_document(
    doc_type: str,
    payload: dict,
    user_id: int,
    tenant_id: int,
    idempotency_key: str = None,
) -> DocumentResult:
    """创建单据"""
    # 验证单据类型（阶段 5：走 DocTypeRegistry）
    cfg = DocTypeRegistry.get(doc_type)
    if cfg is None:
        return DocumentResult(
            doc_id="",
            doc_type=doc_type,
            status="error",
            message=f"不支持的单据类型: {doc_type}，支持: {', '.join(DocTypeRegistry.list_keys())}",
        )

    # 验证必填字段
    missing_fields = []
    for field in cfg.required_fields:
        if field not in payload or payload[field] is None:
            missing_fields.append(field)

    if missing_fields:
        return DocumentResult(
            doc_id="",
            doc_type=doc_type,
            status="error",
            message=f"缺少必填字段: {', '.join(missing_fields)}",
        )

    # 生成单据编号
    doc_no = f"{doc_type.upper()}-{uuid.uuid4().hex[:8].upper()}"

    try:
        async for session in get_session():
            # 构建 INSERT 语句
            fields = ["tenant_id", "created_by", "created_at"]
            values = [":tenant_id", ":created_by", ":created_at"]
            params = {
                "tenant_id": tenant_id,
                "created_by": user_id,
                "created_at": datetime.now(),
            }

            # 添加单据编号
            if cfg.no_field:
                fields.append(cfg.no_field)
                values.append(f":no_field")
                params["no_field"] = doc_no

            # 添加单据字段
            for field in cfg.required_fields + cfg.optional_fields:
                if field in payload and payload[field] is not None:
                    fields.append(field)
                    values.append(f":{field}")
                    params[field] = payload[field]

            # 添加状态字段
            if cfg.status_field:
                fields.append(cfg.status_field)
                values.append(f":status")
                params["status"] = cfg.default_status

            # 执行插入
            sql = f"INSERT INTO {cfg.table} ({', '.join(fields)}) VALUES ({', '.join(values)})"
            await session.execute(text(sql), params)

            # 记录审计日志（使用现有表结构）
            await session.execute(
                text("""
                    INSERT INTO audit_log (tenant_id, user_id, module, operation, entity_type, entity_no, content, status, created_at)
                    VALUES (:tenant_id, :user_id, :module, :operation, :entity_type, :entity_no, :content, :status, :created_at)
                """),
                {
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "module": doc_type,
                    "operation": "CREATE",
                    "entity_type": doc_type,
                    "entity_no": doc_no,
                    "content": str(payload),
                    "status": "SUCCESS",
                    "created_at": datetime.now(),
                },
            )

            await session.commit()

            logger.info(f"单据创建成功: {doc_type} {doc_no}")

            return DocumentResult(
                doc_id=doc_no,
                doc_type=doc_type,
                status="ok",
                message=f"单据创建成功，状态: {cfg.default_status}",
            )

    except Exception as e:
        logger.error(f"单据创建失败: {e}", exc_info=True)
        return DocumentResult(
            doc_id="",
            doc_type=doc_type,
            status="error",
            message=f"单据创建失败: {str(e)}",
        )


async def get_document(doc_type: str, doc_id: str) -> dict | None:
    """获取单据详情"""
    cfg = DocTypeRegistry.get(doc_type)
    if cfg is None:
        return None

    try:
        async for session in get_session():
            # 根据单据编号查询
            no_field = cfg.no_field or "id"
            result = await session.execute(
                text(f"SELECT * FROM {cfg.table} WHERE {no_field} = :no LIMIT 1"),
                {"no": doc_id},
            )
            row = result.mappings().first()
            return dict(row) if row else None

    except Exception as e:
        logger.error(f"获取单据失败: {e}", exc_info=True)
        return None


async def update_document_status(
    doc_type: str,
    doc_id: str,
    new_status: str,
    user_id: int,
    remark: str = None,
) -> DocumentResult:
    """更新单据状态"""
    cfg = DocTypeRegistry.get(doc_type)
    if cfg is None:
        return DocumentResult(
            doc_id=doc_id,
            doc_type=doc_type,
            status="error",
            message=f"不支持的单据类型: {doc_type}",
        )

    # 状态流转验证
    valid_transitions = {
        "DRAFT": ["SUBMITTED", "CANCELLED"],
        "SUBMITTED": ["APPROVED", "REJECTED"],
        "APPROVED": ["COMPLETED"],
        "REJECTED": ["DRAFT"],
    }

    try:
        async for session in get_session():
            # 获取当前状态
            no_field = cfg.no_field or "id"
            result = await session.execute(
                text(f"SELECT {cfg.status_field} FROM {cfg.table} WHERE {no_field} = :no LIMIT 1"),
                {"no": doc_id},
            )
            row = result.fetchone()
            if not row:
                return DocumentResult(
                    doc_id=doc_id,
                    doc_type=doc_type,
                    status="error",
                    message=f"单据不存在: {doc_id}",
                )

            current_status = row[0]

            # 验证状态流转
            if current_status not in valid_transitions:
                return DocumentResult(
                    doc_id=doc_id,
                    doc_type=doc_type,
                    status="error",
                    message=f"当前状态 {current_status} 不允许流转",
                )

            allowed_next = valid_transitions[current_status]
            if new_status not in allowed_next:
                return DocumentResult(
                    doc_id=doc_id,
                    doc_type=doc_type,
                    status="error",
                    message=f"不允许从 {current_status} 流转到 {new_status}，允许: {', '.join(allowed_next)}",
                )

            # 更新状态
            await session.execute(
                text(f"UPDATE {cfg.table} SET {cfg.status_field} = :status, updated_at = :updated_at WHERE {no_field} = :no"),
                {"status": new_status, "updated_at": datetime.now(), "no": doc_id},
            )

            # 记录审计日志
            await session.execute(
                text("""
                    INSERT INTO audit_log (tenant_id, user_id, module, operation, entity_type, entity_no, content, status, created_at)
                    VALUES (:tenant_id, :user_id, :module, :operation, :entity_type, :entity_no, :content, :status, :created_at)
                """),
                {
                    "tenant_id": 1,
                    "user_id": user_id,
                    "module": doc_type,
                    "operation": f"STATUS_CHANGE:{current_status}->{new_status}",
                    "entity_type": doc_type,
                    "entity_no": doc_id,
                    "content": remark or "",
                    "status": "SUCCESS",
                    "created_at": datetime.now(),
                },
            )

            await session.commit()

            logger.info(f"单据状态更新: {doc_id} {current_status} -> {new_status}")

            return DocumentResult(
                doc_id=doc_id,
                doc_type=doc_type,
                status="ok",
                message=f"状态已更新: {current_status} -> {new_status}",
            )

    except Exception as e:
        logger.error(f"单据状态更新失败: {e}", exc_info=True)
        return DocumentResult(
            doc_id=doc_id,
            doc_type=doc_type,
            status="error",
            message=f"状态更新失败: {str(e)}",
        )
