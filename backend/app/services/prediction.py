"""诊断预测领域服务。

普通登记的预测在登记时走一次本地分类模型，按置信度分流：低置信度进入
「待人工研判」，与「待补校准」属于不同经办状态；校准待办续办时通过
create_from_calibration 用实际获准的修正读数生成唯一一份预测回执。
"""
from __future__ import annotations

from typing import Any

from app.model import classify, should_review
from app.services.base import BaseModuleService

# 模型低置信度对应的经办状态，和校准侧的「待补校准」严格区分。
STATUS_REVIEW = "待人工研判"


class PredictionService(BaseModuleService):
    MODULE = "prediction"
    ENTITY = "预测"
    OPERATION_TERM = "预测确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["预测编号", "设备编号", "预测故障", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["预测编号", "设备编号", "预测故障"]
    STATUS_ORDER = ["草稿", "待确认", STATUS_REVIEW, "已确认", "已撤回"]
    ACTION_RULES = {
        "预测确认": "已确认",
        "提交确认": "待确认",
        "转人工研判": STATUS_REVIEW,
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        result = classify(str(values.get("预测故障", "")))
        confidence = result["confidence"]
        target_status = STATUS_REVIEW if should_review(confidence) else "待确认"

        from app.store import store

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["预测故障"] = result["category"]
        entry["置信度值"] = confidence
        entry["status"] = target_status
        entry["pending"] = target_status != "已确认"
        entry["abnormal"] = target_status == STATUS_REVIEW
        entry["来源"] = values.get("来源", "人工登记")
        if values.get("来源待办id") is not None:
            entry["来源待办id"] = values["来源待办id"]
        entry["分类说明"] = (
            f"模型分类「{result['category']}」，置信度 {confidence}，"
            f"{'低于阈值转人工研判' if target_status == STATUS_REVIEW else '进入待确认'}"
        )
        rows.append(entry)
        self.after_create(entry)
        return entry, []

    def create_from_calibration(
        self,
        *,
        entry: dict[str, Any],
        corrected: float,
        result: dict[str, Any],
    ) -> tuple[dict[str, Any], str]:
        """校准续办专用：用实际获准读数生成（或复用）唯一一份预测回执。"""
        from app.store import store

        confidence = result["confidence"]
        target_status = STATUS_REVIEW if should_review(confidence) else "待确认"
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            # 幂等保护：同一待办已有预测时复用，不重复产生回执。
            existing = next(
                (row for row in rows if row.get("来源待办id") == entry["id"]),
                None,
            )
            if existing is not None:
                receipt = self._receipt(existing)
                return existing, receipt

            record = {
                "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
                "status": target_status,
                "pending": target_status != "已确认",
                "abnormal": target_status == STATUS_REVIEW,
                "预测编号": f"PRED-C{entry['id']:04d}",
                "设备编号": entry.get("热像编号", ""),
                "预测故障": result["category"],
                "置信度值": confidence,
                "负责人": "校准续办",
                "附注": (
                    f"校准待办 {entry.get('待办编号')} 续办生成，"
                    f"模型实际采用修正后读数 {corrected} 度"
                ),
                "来源": "校准续办",
                "来源待办id": entry["id"],
                "采用读数": corrected,
                "分类说明": (
                    f"模型分类「{result['category']}」，置信度 {confidence}，"
                    f"{'低于阈值转人工研判' if target_status == STATUS_REVIEW else '进入待确认'}"
                ),
            }
            rows.append(record)
            return record, self._receipt(record)

    @staticmethod
    def _receipt(record: dict[str, Any]) -> str:
        return (
            f"预测回执 {record['预测编号']}：{record['预测故障']}"
            f"（置信度 {record['置信度值']}，状态 {record['status']}）"
        )
