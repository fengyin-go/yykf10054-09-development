"""人工研判领域服务。

模型低置信度（诊断预测模块的「待人工研判」）才进入人工研判；读数处于
「待补校准」期间没有可采信的诊断，禁止把它包装成研判项转人工确认。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.calibration import STATUS_COMPLETED


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "研判"
    OPERATION_TERM = "研判确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["研判编号", "原预测项", "研判意见", "最终结论", "负责人", "附注"]
    REQUIRED_FIELDS = ["研判编号", "原预测项", "研判意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"研判确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _open_hold_refs(self) -> list[dict[str, Any]]:
        from app.store import store

        return [
            row
            for row in store.rows("calibration")
            if row.get("status") != STATUS_COMPLETED
        ]

    def _blocked_by_open_hold(self, text: str) -> str | None:
        ref = str(text or "")
        for hold in self._open_hold_refs():
            thermal_code = str(hold.get("热像编号", ""))
            if thermal_code and thermal_code in ref:
                return (
                    f"热像 {thermal_code} 的读数正待补校准（待办 {hold.get('待办编号')}），"
                    "校准补齐前不能把未知诊断作为低置信度转人工确认"
                )
        return None

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        blocked = self._blocked_by_open_hold(values.get("原预测项"))
        if blocked:
            return None, [f"__guard__:{blocked}"]
        return super()._create_entry(values)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with self._edit_module():
            return self._create_entry(values)

    def _edit_module(self):
        from app.store import store

        return store.edit(self.MODULE)

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        entry = self.get_entry(entry_id)
        if entry is not None and action in ("研判确认", "提交确认"):
            blocked = self._blocked_by_open_hold(entry.get("原预测项"))
            if blocked:
                return None, blocked
        return super().run_action(entry_id, action, remark)
