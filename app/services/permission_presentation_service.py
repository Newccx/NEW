"""将数据库权限码转换成面向用户的业务功能说明。"""

import re
from dataclasses import dataclass

from app.agent.llm_client import llm_client


_MODULES = {
    "SALES_ORDER": "销售订单", "SALES": "销售管理", "CUSTOMER": "客户管理",
    "INVENTORY_OVERVIEW": "库存概览", "INVENTORY": "库存", "INVENTORY_RECORD": "库存记录",
    "STOCK_IN": "入库单", "STOCK_OUT": "出库单", "STOCK_TRANSFER": "调拨单",
    "PURCHASE_ORDER": "采购订单", "PURCHASE_REQUISITION": "采购申请", "PURCHASE": "采购管理",
    "APPROVAL_ALL": "全部审批", "APPROVAL_PENDING": "待审批", "APPROVAL_DONE": "已办审批", "APPROVAL": "审批管理",
    "REPORT_COMPARE": "报表对比", "REPORT": "报表", "FINANCE_REPORT": "财务报表",
    "FINANCE_BANK": "银行账户", "FINANCE_TRANSFER": "资金划转", "FINANCE_PAYMENT": "付款管理",
    "FINANCE_RECEIPT": "收款管理", "FINANCE": "财务管理", "ACCOUNT": "账户管理",
    "TRANSFER": "资金划转", "PAYMENT": "付款管理", "RECEIPT": "收款管理",
    "SALARY_CONFIG": "薪资配置", "SALARY_RECORD": "薪资记录", "EXPENSE_REIMBURSE": "费用报销", "EXPENSE": "费用报销",
    "AUDIT_LOG": "审计日志", "SYSTEM_USER": "用户管理", "SYSTEM_ROLE": "角色管理",
    "SYSTEM_PERMISSION": "权限管理", "SYSTEM_REGION": "区域管理", "SYSTEM_CONFIG": "系统配置", "SYSTEM_AI_CONFIG": "AI 配置",
    "USER": "用户管理", "ROLE": "角色管理", "PERMISSION": "权限管理", "REGION": "区域管理",
    "BILL_CONFIG": "单据配置", "DOCUMENT_CONFIG": "单据配置", "WORKFLOW": "工作流", "BUTTON_PERMISSION": "按钮权限",
    "BUTTON_PERM": "按钮权限", "TENANT": "租户管理", "PRODUCT_SKU": "商品规格", "PRODUCT_CATEGORY": "商品分类",
    "PRODUCT": "商品管理", "WAREHOUSE": "仓库管理", "SUPPLIER": "供应商管理", "DASHBOARD": "经营看板",
    "AI_CHAT": "AI 对话", "AI_KB": "AI 知识库", "AI_EXPORT": "AI 导出", "AI_TEST": "AI 测试", "AI_STATS": "AI 统计", "AI": "AI 助手",
}

_ACTIONS = {
    "ADD": "新增", "CREATE": "新建", "EDIT": "编辑", "DELETE": "删除", "VIEW": "查看",
    "QUERY": "查询", "OVERVIEW": "概览", "SUBMIT": "提交", "APPROVE": "审批通过", "REJECT": "审批驳回",
    "IMPORT": "导入", "EXPORT": "导出", "RESET_PWD": "重置密码", "PERMISSION": "配置权限",
    "DISABLE": "停用", "PAY": "发放", "GEN_PO": "生成采购订单", "REFRESH": "刷新", "CHART": "查看图表",
    "ALERT": "查看预警", "RECEIVE": "收款",
}


@dataclass(frozen=True)
class PermissionPresentation:
    feature_groups: list[dict[str, list[str] | str]]
    summary: str


class PermissionPresentationService:
    """权限码是内部事实，中文功能清单才是用户可见结果。"""

    def __init__(self, client=llm_client):
        self.llm_client = client

    async def present(self, permission_codes: list[str] | None, is_super_admin: bool = False) -> PermissionPresentation:
        groups = self._feature_groups(permission_codes, is_super_admin)
        fallback = self._fallback_summary(groups, is_super_admin)
        try:
            prompt = (
                "你是企业权限说明助手。仅根据下面的中文业务功能清单，生成一段不超过120字的自然语言说明。"
                "不得编造功能、不得输出英文权限码或下划线标识，直接面向用户说“你可以……”。\n"
                f"功能清单：{self._group_text(groups)}"
            )
            reply = (await self.llm_client.chat(prompt, temperature=0.1, max_tokens=200)).strip()
            if reply and not re.search(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", reply):
                return PermissionPresentation(groups, reply)
        except Exception:
            pass
        return PermissionPresentation(groups, fallback)

    @staticmethod
    def _feature_groups(permission_codes: list[str] | None, is_super_admin: bool) -> list[dict[str, list[str] | str]]:
        if is_super_admin:
            return [{"module": "全部业务功能", "actions": ["不受限"]}]
        grouped: dict[str, list[str]] = {}
        for code in permission_codes or []:
            module, action = PermissionPresentationService._to_feature(code)
            if not module or not action:
                continue
            grouped.setdefault(module, [])
            if action not in grouped[module]:
                grouped[module].append(action)
        return [{"module": module, "actions": actions} for module, actions in grouped.items()]

    @staticmethod
    def _to_feature(code: str) -> tuple[str, str]:
        normalized = str(code or "").strip().upper()
        for key in sorted(_MODULES, key=len, reverse=True):
            if normalized == key:
                return _MODULES[key], "使用"
            if normalized.startswith(f"{key}_"):
                suffix = normalized[len(key) + 1:]
                return _MODULES[key], _ACTIONS.get(suffix, "使用")
        return "其他已授权功能", "使用"

    @staticmethod
    def _group_text(groups: list[dict[str, list[str] | str]]) -> str:
        return "；".join(f"{item['module']}：{'、'.join(item['actions'])}" for item in groups)

    @staticmethod
    def _fallback_summary(groups: list[dict[str, list[str] | str]], is_super_admin: bool) -> str:
        if is_super_admin:
            return "你是超级管理员，可以使用全部业务功能。"
        features = [f"{action}{item['module']}" for item in groups for action in item["actions"]]
        if not features:
            return "当前未查询到已授权的业务功能。"
        return f"你当前可以：{'、'.join(features)}。"


permission_presentation_service = PermissionPresentationService()
