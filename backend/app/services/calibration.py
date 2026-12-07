"""校准待办领域服务。

读数缺少有效校准时，诊断被暂缓成「待补校准」记录，而不是把未知诊断当成
低置信度预测转给人工研判。续办只接受同一传感器编号、且已确认的校准结果，
按绑定的漂移量把原始读数修正为可采信读数后，再交回分类模型；反复重试只
保留一份有效预测回执。
"""
from __future__ import annotations

from typing import Any

from app.model import classify, to_number
from app.services.base import BaseModuleService
from app.store import store

# 续办时的经办状态，区别于模型低置信度产生的「待人工研判」。
# 补证中断不会新建状态，而是回到「待补校准」并在最近续办说明里写明原因。
STATUS_PENDING_CALIBRATION = "待补校准"
STATUS_COMPLETED = "已办结"

DEFAULT_HOLD_REASON = "传感器读数缺少有效校准，暂缓故障诊断，待补校准后续办"
DEFAULT_BLOCK_REASON = "校准条件未满足，中断续办并回到原待办继续补证"


class CalibrationService(BaseModuleService):
    MODULE = "calibration"
    ENTITY = "校准待办"
    OPERATION_TERM = "续办诊断"
    LIST_FIELDS = [
        "待办编号",
        "热像编号",
        "传感器编号",
        "原始读数",
        "校准读数",
        "故障类型",
        "最近续办说明",
    ]
    REQUIRED_FIELDS = ["待办编号", "热像编号", "传感器编号", "原始读数"]
    STATUS_ORDER = [STATUS_PENDING_CALIBRATION, STATUS_COMPLETED]
    ACTION_RULES = {"续办诊断": STATUS_COMPLETED}
    NEGATIVE_ACTIONS: list[str] = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 待办只能由温度热像的「暂缓诊断」动作登记，避免手工登记产生无法续办的脏记录。
        return None, ["__guard__:校准待办只能通过温度热像的「暂缓诊断」动作生成，不能手工登记"]

    # ------------------------------------------------------------------ 登记
    def open_hold(
        self,
        *,
        thermal_id: int,
        thermal_code: str,
        sensor_code: str,
        raw_reading: Any,
        reason: str = DEFAULT_HOLD_REASON,
    ) -> dict[str, Any]:
        """把一笔缺校准的读数登记为可续办的待补校准记录。"""
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            entry = {
                "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
                "status": STATUS_PENDING_CALIBRATION,
                "pending": True,
                "abnormal": False,
                "待办编号": self._next_code(rows),
                "热像编号": thermal_code,
                "热像记录id": thermal_id,
                "传感器编号": sensor_code,
                "原始读数": raw_reading,
                "校准读数": "",
                "漂移量值": "",
                "校准记录id": None,
                "故障类型": "",
                "预测记录id": None,
                "预测回执": "",
                "最近续办说明": reason,
            }
            rows.append(entry)
            return entry

    @staticmethod
    def _next_code(rows: list[dict[str, Any]]) -> str:
        return f"CALI-{max((int(row.get('id', 0)) for row in rows), default=0) + 1:04d}"

    # -------------------------------------------------------------- 续办主流程
    def resume(self, entry_id: int) -> tuple[dict[str, Any] | None, str, bool]:
        """续办一笔待补校准。

        返回 (待办, 说明, 是否已办结)。条件不满足时保持/回到待补状态并写明
        原因，不会产生预测；同一待办已办结后重复续办幂等返回原回执。
        """
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", False

        # 幂等：办结项的读数与它实际关联的校准结果保持一致，重试不重复出回执。
        if entry.get("status") == STATUS_COMPLETED:
            return entry, f"该待办已办结，有效预测回执：{entry.get('预测回执', '')}", True

        sensor_code = str(entry.get("传感器编号", ""))
        calibration = self._usable_calibration(sensor_code)
        if calibration is None:
            return self._block(
                entry_id,
                f"传感器 {sensor_code} 尚无已确认的校准记录，{DEFAULT_BLOCK_REASON}",
            )

        drift = to_number(calibration.get("漂移量值"))
        if drift is None:
            return self._block(
                entry_id,
                f"传感器 {sensor_code} 的校准记录缺少可用漂移量值，{DEFAULT_BLOCK_REASON}",
            )

        raw = to_number(entry.get("原始读数"))
        if raw is None:
            return self._block(
                entry_id,
                f"原始读数 {entry.get('原始读数')!r} 无法识别为数值，{DEFAULT_BLOCK_REASON}",
            )

        corrected = round(raw - drift, 3)
        return self._complete(entry_id, calibration, raw, drift, corrected)

    def _usable_calibration(self, sensor_code: str) -> dict[str, Any] | None:
        """只取同一传感器编号、且已确认的校准；别的传感器校准不能恢复本笔。"""
        for row in store.rows("sensor"):
            if row.get("传感器编号") == sensor_code and row.get("status") == "已确认":
                return row
        return None

    def _classify_text(self, entry: dict[str, Any], corrected: float) -> str:
        thermal = store.find("thermal", int(entry["热像记录id"])) or {}
        return " ".join(
            str(part)
            for part in [
                f"修正后温度 {corrected} 度",
                thermal.get("异常区域", ""),
                thermal.get("附注", ""),
            ]
            if part
        )

    def _block(self, entry_id: int, reason: str) -> tuple[dict[str, Any], str, bool]:
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            # 回到原待办继续：保留可续办身份，仅把中断原因展示给值班员。
            entry["status"] = STATUS_PENDING_CALIBRATION
            entry["pending"] = True
            entry["最近续办说明"] = reason
            return entry, reason, False

    def _complete(
        self,
        entry_id: int,
        calibration: dict[str, Any],
        raw: float,
        drift: float,
        corrected: float,
    ) -> tuple[dict[str, Any], str, bool]:
        # 顺序提交三个模块的写事务，避免同一 SQLite 连接上嵌套 BEGIN IMMEDIATE。
        # 先算出分类结果并落预测，再把关联校准与回执绑定回待办。
        from app.services.prediction import PredictionService

        current = self.get_entry(entry_id)
        result = classify(self._classify_text(current, corrected))
        prediction, receipt = PredictionService().create_from_calibration(
            entry=current,
            corrected=corrected,
            result=result,
        )
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            entry["校准记录id"] = calibration.get("id")
            entry["校准日期"] = calibration.get("校准日期", "")
            entry["漂移量值"] = drift
            entry["校准读数"] = corrected
            entry["故障类型"] = result["category"]
            entry["预测记录id"] = prediction["id"]
            entry["预测回执"] = receipt
            entry["最近续办说明"] = (
                f"已按传感器 {entry['传感器编号']} 校准记录"
                f"（id={calibration.get('id')}，漂移 {drift} 度）"
                f"把原始读数 {raw} 度修正为 {corrected} 度，模型实际采用 {corrected} 度"
            )
            entry["status"] = STATUS_COMPLETED
            entry["pending"] = False

        with store.edit("thermal"):
            thermal = store.find("thermal", int(entry["热像记录id"]))
            if thermal is not None:
                thermal["最高温度"] = corrected
                thermal["关联校准id"] = calibration.get("id")
                thermal["关联待办id"] = entry_id
                thermal["诊断状态"] = "已恢复诊断"
                thermal["pending"] = False

        message = (
            f"续办完成：模型实际采用修正后读数 {corrected} 度，{receipt}"
        )
        return entry, message, True

    # 路由层动作统一入口：只暴露「续办诊断」。
    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action != "续办诊断":
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry, message, _completed = self.resume(entry_id)
        return entry, message

    def pending_for_sensor(self, sensor_code: str) -> list[dict[str, Any]]:
        return [
            row
            for row in store.rows(self.MODULE)
            if row.get("传感器编号") == sensor_code
            and row.get("status") != STATUS_COMPLETED
        ]
