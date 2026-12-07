"""传感器校准领域服务。

校准确认后，只会自动续办同一传感器编号的校准待办；别的传感器读数不会
被这笔校准恢复。续办结果（成功或仍缺条件）由 calibration 服务负责判定，
本服务只透传经办说明。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.calibration import CalibrationService


class SensorService(BaseModuleService):
    MODULE = "sensor"
    ENTITY = "传感器"
    OPERATION_TERM = "校准确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["传感器编号", "安装位置", "校准日期", "漂移量值", "负责人", "附注"]
    REQUIRED_FIELDS = ["传感器编号", "安装位置", "校准日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"校准确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        result, message = super().run_action(entry_id, action, remark)
        if result is None or action != "校准确认":
            return result, message

        sensor_code = str(result.get("传感器编号", ""))
        calibration_service = CalibrationService()
        notes: list[str] = []
        for hold in calibration_service.pending_for_sensor(sensor_code):
            _entry, hold_message, completed = calibration_service.resume(int(hold["id"]))
            notes.append(
                f"待办 {hold.get('待办编号')}："
                f"{'已办结' if completed else '仍待补证'}（{hold_message}）"
            )
        if notes:
            message = f"{message}；已联动同一传感器的校准待办：{'；'.join(notes)}"
        return result, message
