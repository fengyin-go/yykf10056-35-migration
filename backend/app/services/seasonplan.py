"""季末计划领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SeasonplanService(BaseModuleService):
    MODULE = "seasonplan"
    ENTITY = "季末计划"
    OPERATION_TERM = "发布计划"
    # 发布核验：同版本的变更只有“已确认”（真实已签）才算数；
    # 草稿、待确认都视为未签收，排队中的签收也不算已办，全部拦住发布。
    ACTION_HOLD = {
        'action': '发布计划',
        'source': 'change',
        'match_field': '生效版本',
        'blocking_statuses': ['草稿', '待确认'],
        'message': '本季还有未真实签收的变更单，请先完成变更签收。',
    }
    LIST_FIELDS = ["季度名称", "耕种方案", "植保方案", "收割方案", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["季度名称", "耕种方案", "植保方案"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布计划": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
