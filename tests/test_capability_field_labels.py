"""通用 Slot Filling：registry 层单测

Phase 2：通用化 `CapabilityDefinition` 的字段声明（field_labels / optional_entities），
并把 5 个写单据 capability 从 `WriteAgent.DOC_TYPE_FIELDS` 双份维护迁入 registry。
本测试覆盖 schema/registry 层的元数据契约，零 LangGraph / LLM 依赖。
"""

import pytest

from app.orchestrator.capability_schema import (
    CapabilityDefinition,
    CapabilityRequest,
)
from app.orchestrator.capability_registry import registry


# ============================================================
# CapabilityDefinition 新增字段默认行为
# ============================================================

def test_capability_definition_field_labels_default_empty():
    """未显式传 field_labels 时默认为空字典（向后兼容旧注册）。"""
    definition = CapabilityDefinition(name="x", handler="h")
    assert definition.field_labels == {}
    assert isinstance(definition.field_labels, dict)


def test_capability_definition_optional_entities_default_empty():
    """未显式传 optional_entities 时默认为空元组。"""
    definition = CapabilityDefinition(name="x", handler="h")
    assert definition.optional_entities == ()


def test_capability_definition_accepts_field_labels_and_optional():
    """显式传 field_labels / optional_entities 时正常赋值。"""
    definition = CapabilityDefinition(
        name="purchase_order",
        required_entities=("supplier_name",),
        optional_entities=("total_amount",),
        field_labels={"supplier_name": "供应商名称", "total_amount": "金额"},
        write_operation=True,
        handler="write",
    )
    assert definition.field_labels == {"supplier_name": "供应商名称", "total_amount": "金额"}
    assert definition.optional_entities == ("total_amount",)


# ============================================================
# Registry：OTA 4 能力补 label 后契约
# ============================================================

def test_registry_ota_flight_has_field_labels():
    """OTA 订机票能力必须声明字段 + 中文 label（供前端结构化展示）。"""
    definition = registry.get("book_flight")
    assert definition is not None
    assert definition.required_entities == ("from_city", "to_city", "date")
    assert definition.field_labels["from_city"] == "出发城市"
    assert definition.field_labels["to_city"] == "目的地城市"
    assert definition.field_labels["date"] == "出发日期"
    # label 必须覆盖所有 required_entities
    assert set(definition.required_entities).issubset(set(definition.field_labels.keys()))


def test_registry_ota_train_has_field_labels():
    """OTA 订火车能力必须声明字段 + 中文 label。"""
    definition = registry.get("book_train")
    assert definition is not None
    assert definition.required_entities == ("from_station", "to_station", "date")
    assert definition.field_labels["from_station"] == "出发站"
    assert definition.field_labels["to_station"] == "到达站"
    assert definition.field_labels["date"] == "出发日期"


def test_registry_ota_hotel_has_field_labels():
    """OTA 订酒店能力必须声明字段 + 中文 label。"""
    definition = registry.get("book_hotel")
    assert definition is not None
    assert definition.required_entities == ("city", "check_in", "check_out")
    assert definition.field_labels["city"] == "城市"
    assert definition.field_labels["check_in"] == "入住日期"
    assert definition.field_labels["check_out"] == "离店日期"


def test_registry_ota_trip_has_field_labels():
    """OTA 行程能力必须声明字段 + 中文 label（含往返日期）。"""
    definition = registry.get("book_trip")
    assert definition is not None
    assert definition.required_entities == ("from_city", "to_city", "depart_date", "return_date")
    assert definition.field_labels["depart_date"] == "出发日期"
    assert definition.field_labels["return_date"] == "返程日期"


# ============================================================
# Registry：5 个写单据 capability 注册
# ============================================================

@pytest.mark.parametrize("doc_type,perm_code", [
    ("purchase_order", "PURCHASE_ORDER_ADD"),
    ("sales_order", "SALES_ORDER_ADD"),
    ("stock_in_order", "STOCK_IN_ADD"),
    ("stock_out_order", "STOCK_OUT_ADD"),
    ("expense_reimbursement", "EXPENSE_ADD"),
])
def test_registry_write_capability_registered(doc_type, perm_code):
    """5 个写单据 capability 全部注册进 registry：write_operation=True + field_labels + permission_code。"""
    definition = registry.get(doc_type)
    assert definition is not None, f"写单据 {doc_type} 未注册"
    assert definition.write_operation is True
    assert definition.requires_confirmation is True
    assert definition.handler == "write"
    assert definition.permission_code == perm_code
    # required_entities 非空
    assert len(definition.required_entities) >= 2
    # field_labels 必须覆盖所有 required_entities
    assert set(definition.required_entities).issubset(set(definition.field_labels.keys()))


def test_registry_purchase_order_specific_labels():
    """采购订单的 field_labels 是中文 label（前端展示用）。"""
    definition = registry.get("purchase_order")
    labels = definition.field_labels
    assert "供应商" in labels["supplier_name"]
    assert "仓库" in labels["warehouse_name"]
    assert "订单日期" in labels["order_date"]


# ============================================================
# CapabilityRequest.missing_fields_with_labels 契约
# ============================================================

def test_capability_request_missing_fields_with_labels_uses_registry():
    """CapabilityRequest.missing_fields_with_labels 从 registry 计算并带 label。"""
    request = CapabilityRequest(capability="purchase_order", entities={})
    missing = request.missing_fields_with_labels
    assert len(missing) == 3
    for item in missing:
        assert set(item.keys()) == {"field", "label"}
    # 字段名集合
    fields = {item["field"] for item in missing}
    assert fields == {"supplier_name", "warehouse_name", "order_date"}


def test_capability_request_missing_fields_with_labels_partial():
    """部分字段已填时，missing_fields_with_labels 只返回未填字段。"""
    request = CapabilityRequest(
        capability="purchase_order",
        entities={"supplier_name": "ABC 供应商"},
    )
    missing = request.missing_fields_with_labels
    fields = {item["field"] for item in missing}
    assert "supplier_name" not in fields
    assert "warehouse_name" in fields
    assert "order_date" in fields


def test_capability_request_missing_fields_with_labels_all_filled():
    """全部字段已填时返回空列表。"""
    request = CapabilityRequest(
        capability="purchase_order",
        entities={
            "supplier_name": "ABC",
            "warehouse_name": "上海仓",
            "order_date": "2026-01-01",
        },
    )
    assert request.missing_fields_with_labels == []


def test_capability_request_missing_fields_with_labels_unknown_capability():
    """未注册 capability 走旧逻辑：返回空列表（不抛错）。"""
    request = CapabilityRequest(capability="nonexistent_capability", entities={})
    assert request.missing_fields_with_labels == []


def test_capability_request_missing_fields_string_legacy_preserved():
    """旧的 missing_fields（list[str]）必须保留，向后兼容。"""
    request = CapabilityRequest(capability="purchase_order", entities={})
    assert isinstance(request.missing_fields, list)
    assert all(isinstance(field, str) for field in request.missing_fields)
    assert set(request.missing_fields) == {"supplier_name", "warehouse_name", "order_date"}