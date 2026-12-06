"""修复方案领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

完结动作必须读取工段确认凭证台账：没有通过预审的有效凭证时，通用资源路由
上的状态流转也不能把方案直接置为「已完结」，避免绕过凭证口径。
"""
from __future__ import annotations

from contextlib import closing

from app.segment_ledger import ledger_store
from app.services.base import BaseModuleService


class RemedyPlanService(BaseModuleService):
    MODULE = "remedy_plan"
    ENTITY = "方案文档"
    OPERATION_TERM = "编制方案"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联地块", "修复目标", "修复技术", "修复周期", "投资估算", "编制人", "编制日期", "备注说明"]
    REQUIRED_FIELDS = ["关联地块", "修复目标", "修复技术"]
    STATUS_ORDER = ["编制中", "已审批", "实施中", "已调整", "已完结"]
    ACTION_RULES = {"编制方案": "已审批", "提交审批": "实施中", "开始实施": "已调整", "方案调整": "已完结"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str):
        target = self.ACTION_RULES.get(action)
        if target == "已完结":
            entry = self.get_entry(entry_id)
            if entry is not None and entry.get("status") != "已完结":
                with closing(ledger_store.connect()) as db:
                    marker = ledger_store.fetch_one(
                        db,
                        "SELECT plan_id FROM plan_closure_markers WHERE plan_id=?",
                        (entry_id,),
                    )
                if marker is None:
                    return None, (
                        "方案完结必须以工段确认凭证为依据：请先在「工段凭证台账」"
                        "完成各工段完结预审并调用方案完结接口"
                    )
        return super()._run_action(entry_id, action)
