"""变更签收领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ChangeService(BaseModuleService):
    MODULE = "change"
    ENTITY = "变更单"
    OPERATION_TERM = "签收变更"
    ACTION_HOLD = None
    LIST_FIELDS = ["变更事项", "影响田块", "生效日期", "签收期限", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["变更事项", "影响田块", "生效日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签收变更": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def check_hold_plan(self) -> dict:
        """变更签收 → 种植计划 action_hold：列出被未签收/排队签收变更阻塞的计划。"""
        from app.store import store
        changes = store.rows(self.MODULE)
        # 真实已签只认“已确认”；草稿、待确认均未签，排队中的签收也还没生效。
        pending_changes = [c for c in changes if c.get("status") in ("草稿", "待确认")]
        try:
            from app.deployment import OUTBOX_QUEUED, coordinator
            queued = coordinator.list_outbox(OUTBOX_QUEUED)
        except Exception:
            queued = []
        queued_change_ids = {
            q.get("entry_id") for q in queued if q.get("module") == self.MODULE
        }
        plans = store.rows("seasonplan")
        blocked = []
        for plan in plans:
            version = plan.get("生效版本", "")
            if any(c.get("生效版本", "") == version for c in pending_changes):
                blocked.append({"plan_id": plan["id"], "version": version, "status": plan.get("status"), "reason": "存在未签收变更"})
            elif any(
                c.get("生效版本", "") == version and c["id"] in queued_change_ids
                for c in changes
            ):
                blocked.append({"plan_id": plan["id"], "version": version, "status": plan.get("status"), "reason": "变更签收仍在排队"})
        return {
            "ok": True,
            "pending_change_count": len(pending_changes),
            "queued_change_count": len(queued_change_ids),
            "blocked_plans": blocked,
            "blocked_count": len(blocked),
            "message": "本季还有未真实签收的变更单，请先签收变更。" if blocked else "所有变更已真实签收，可以发布计划",
        }
