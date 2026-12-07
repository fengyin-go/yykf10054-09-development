"""温度热像领域服务。

读数缺少有效校准时，值班员可执行「暂缓诊断」，把该笔读数转成校准待办
（calibration 模块）续办，而不是输出未知诊断。暂缓期间该热像不允许走
确认/研判等正常诊断动作，恢复诊断后由校准待办统一回填修正读数。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService

# 与 calibration 服务约定的状态保持字面量一致，避免跨模块循环导入。
# 续办成功后由 calibration 服务统一写回「已恢复诊断」。
HOLD_STATUS = "待补校准"


class ThermalService(BaseModuleService):
    MODULE = "thermal"
    ENTITY = "温度"
    OPERATION_TERM = "热像确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "热像编号",
        "传感器编号",
        "最高温度",
        "异常区域",
        "热像日期",
        "诊断状态",
        "负责人",
        "附注",
    ]
    REQUIRED_FIELDS = ["热像编号", "传感器编号", "最高温度", "异常区域"]
    STATUS_ORDER = ["草稿", "待确认", "待补校准", "已恢复诊断", "已确认", "已撤回"]
    ACTION_RULES = {
        "热像确认": "已确认",
        "提交确认": "待确认",
        "暂缓诊断": HOLD_STATUS,
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "暂缓诊断":
            return self._suspend(entry_id, remark)
        entry = self.get_entry(entry_id)
        if entry is not None and entry.get("status") == HOLD_STATUS:
            return None, "该读数正待补校准，诊断已暂缓，请在「校准待办」中续办，不能按普通读数确认"
        return super().run_action(entry_id, action, remark)

    def _suspend(self, entry_id: int, remark: str | None) -> tuple[dict[str, Any] | None, str]:
        # 延迟导入避免 thermal <-> calibration 循环依赖。
        from app.services.calibration import CalibrationService, DEFAULT_HOLD_REASON

        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == HOLD_STATUS:
            return None, "该读数已暂缓诊断，校准待办仍在待补，请勿重复暂缓"

        sensor_code = str(entry.get("传感器编号", "")).strip()
        if not sensor_code:
            return None, "缺少传感器编号，无法登记校准待办"

        hold = CalibrationService().open_hold(
            thermal_id=entry_id,
            thermal_code=str(entry.get("热像编号", "")),
            sensor_code=sensor_code,
            raw_reading=entry.get("最高温度"),
            reason=(remark or DEFAULT_HOLD_REASON),
        )
        with self._edit():
            current = self._find(entry_id)
            current["status"] = HOLD_STATUS
            current["诊断状态"] = HOLD_STATUS
            current["关联待办id"] = hold["id"]
            current["pending"] = True
            current["abnormal"] = False
        return current, f"已暂缓诊断并登记校准待办 {hold['待办编号']}，待 {sensor_code} 补校准后续办"

    # 事务小助手：保持与基类相同的 store.edit 用法，集中在本模块内写。
    def _edit(self):
        from app.store import store

        return store.edit(self.MODULE)

    def _find(self, entry_id: int) -> dict[str, Any]:
        from app.store import store

        return store.find(self.MODULE, entry_id)
