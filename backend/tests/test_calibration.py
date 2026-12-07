# 校准待办专项测试：暂缓诊断、同传感器续办、经办状态分流与回执幂等
from __future__ import annotations

import pytest

from app.model import classify, should_review
from app.services import SERVICES
from app.store import store

thermal_svc = SERVICES["thermal"]
sensor_svc = SERVICES["sensor"]
calib_svc = SERVICES["calibration"]
pred_svc = SERVICES["prediction"]
review_svc = SERVICES["review"]

PREFIX = "T-CAL-"


@pytest.fixture
def fixture_rows():
    """登记带统一前缀的测试数据，测试结束后按前缀清理，保持用例相互独立。

    暂缓/续办会隐式生成 calibration、prediction 行，因此清理按编号与关联
    字段的前缀匹配，而不是只清理显式登记的 id。
    """
    created: dict[str, list[int]] = {"thermal": [], "sensor": [], "calibration": [],
                                     "prediction": [], "review": []}

    def make_thermal(sensor_code: str, reading, note: str = "轴承位温度骤升") -> dict:
        entry, missing = thermal_svc.create_entry({
            "热像编号": f"{PREFIX}TH-{sensor_code}",
            "传感器编号": sensor_code,
            "最高温度": reading,
            "异常区域": "轴承位",
            "热像日期": "2026-12-05",
            "负责人": "测试值班员",
            "附注": note,
        })
        assert not missing
        created["thermal"].append(entry["id"])
        return entry

    def make_sensor(sensor_code: str, drift, status: str = "草稿") -> dict:
        entry, missing = sensor_svc.create_entry({
            "传感器编号": sensor_code,
            "安装位置": "轴承位",
            "校准日期": "2026-12-06",
            "漂移量值": drift,
            "负责人": "测试校准员",
            "附注": f"{PREFIX}{sensor_code}",
        })
        assert not missing
        if status == "已确认":
            sensor_svc.run_action(entry["id"], "提交确认")
            entry, _ = sensor_svc.run_action(entry["id"], "校准确认")
        created["sensor"].append(entry["id"])
        return entry

    yield {"thermal": make_thermal, "sensor": make_sensor, "created": created}

    def belongs_to_test(row: dict) -> bool:
        joined = " ".join(str(value) for value in row.values())
        return PREFIX in joined

    for module in ("review", "prediction", "calibration", "sensor", "thermal"):
        with store.edit(module):
            rows = store.rows(module)
            rows[:] = [row for row in rows if not belongs_to_test(row)]


def open_hold(thermal_entry: dict) -> dict:
    entry, message = thermal_svc.run_action(thermal_entry["id"], "暂缓诊断")
    assert entry is not None, message
    return next(
        h for h in store.rows("calibration")
        if h.get("热像记录id") == thermal_entry["id"]
    )


def confirm(entry_id: int) -> None:
    sensor_svc.run_action(entry_id, "提交确认")
    sensor_svc.run_action(entry_id, "校准确认")


class TestCalibrationHold:
    def test_suspend_creates_resumable_hold_without_prediction(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S1", 82)
        hold = open_hold(thermal)

        assert hold["status"] == "待补校准"
        assert hold["pending"] is True
        assert float(hold["原始读数"]) == 82.0
        assert hold["预测记录id"] is None
        # 暂缓期间没有任何预测/研判被制造出来。
        assert all(p.get("来源待办id") != hold["id"] for p in store.rows("prediction"))

        refreshed = thermal_svc.get_entry(thermal["id"])
        assert refreshed["status"] == "待补校准"
        blocked, _ = thermal_svc.run_action(thermal["id"], "热像确认")
        assert blocked is None

    def test_other_sensor_calibration_cannot_resume(self, fixture_rows):
        thermal_d6 = fixture_rows["thermal"]("D6X", 82)
        fixture_rows["thermal"]("D7X", 79)
        hold = open_hold(thermal_d6)

        # 续办前先验证一次中断：无已确认校准，回到原待办并写明原因。
        blocked_entry, reason, done = calib_svc.resume(hold["id"])
        assert done is False
        assert blocked_entry["status"] == "待补校准"
        assert "尚无已确认" in reason

        d7 = fixture_rows["sensor"]("D7X", 2, status="已确认")
        assert d7["status"] == "已确认"
        still = calib_svc.get_entry(hold["id"])
        # 别的传感器（D7X）校准不能恢复 D6X 这笔读数。
        assert still["status"] == "待补校准"
        assert still["预测记录id"] is None

    def test_resume_uses_approved_drift_and_adopted_reading_78(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S2", 82)
        hold = open_hold(thermal)
        sensor = fixture_rows["sensor"]("S2", 4)

        confirm(sensor["id"])
        done = calib_svc.get_entry(hold["id"])

        assert done["status"] == "已办结"
        assert float(done["校准读数"]) == 78.0
        assert float(done["漂移量值"]) == 4.0
        assert done["校准记录id"] == sensor["id"]
        assert "模型实际采用 78.0 度" in done["最近续办说明"]

        prediction = next(p for p in store.rows("prediction")
                          if p["id"] == done["预测记录id"])
        assert float(prediction["采用读数"]) == 78.0
        assert thermal_svc.get_entry(thermal["id"])["最高温度"] == 78.0

    def test_repeated_resume_keeps_single_receipt(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S3", 82)
        hold = open_hold(thermal)
        sensor = fixture_rows["sensor"]("S3", 4, status="已确认")

        first, first_msg, done = calib_svc.resume(hold["id"])
        assert done is True
        second, second_msg, done_again = calib_svc.resume(hold["id"])
        assert done_again is True
        assert first["预测记录id"] == second["预测记录id"]

        receipts = [p for p in store.rows("prediction")
                    if p.get("来源待办id") == hold["id"]]
        assert len(receipts) == 1
        assert "已办结" in second_msg

    def test_two_drift_records_binding_stays_consistent_on_correction(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S4", 79)
        hold = open_hold(thermal)
        first_calib = fixture_rows["sensor"]("S4", 2, status="已确认")

        entry, _msg, done = calib_svc.resume(hold["id"])
        assert done is True
        assert float(entry["校准读数"]) == 77.0
        bound_id = entry["校准记录id"]
        assert bound_id == first_calib["id"]

        # 第一次续办后又收到校准更正：办结项仍与实际关联的校准结果一致。
        correction = fixture_rows["sensor"]("S4", 5, status="已确认")
        final = calib_svc.get_entry(hold["id"])
        assert final["校准记录id"] == bound_id
        assert float(final["校准读数"]) == 77.0
        assert float(final["漂移量值"]) == 2.0
        assert correction["id"] != bound_id
        assert len([p for p in store.rows("prediction")
                    if p.get("来源待办id") == hold["id"]]) == 1

    def test_hold_and_low_confidence_are_different_states(self, fixture_rows):
        # 无故障关键词的读数：恢复诊断后模型给未知分类、置信度 0，进待人工研判。
        thermal = fixture_rows["thermal"]("S5", 65, note="常规巡检无异常描述")
        hold = open_hold(thermal)
        assert hold["status"] == "待补校准"

        fixture_rows["sensor"]("S5", 0, status="已确认")
        done, _msg, completed = calib_svc.resume(hold["id"])
        assert completed is True

        prediction = next(p for p in store.rows("prediction")
                          if p["id"] == done["预测记录id"])
        assert prediction["预测故障"] == "未知"
        assert prediction["status"] == "待人工研判"
        assert done["status"] == "已办结"
        # 模型分流规则本身：低置信度才需要人工研判。
        assert should_review(classify("无任何关键词的现象")["confidence"]) is True

    def test_manual_low_confidence_prediction_goes_to_review(self, fixture_rows):
        entry, missing = pred_svc.create_entry({
            "预测编号": f"{PREFIX}LOW",
            "设备编号": "DEV-LOW",
            "预测故障": "没有匹配关键词的现象描述",
        })
        assert not missing
        fixture_rows["created"]["prediction"].append(entry["id"])
        assert entry["预测故障"] == "未知"
        assert entry["status"] == "待人工研判"

    def test_review_guard_blocks_unknown_diagnosis_during_hold(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S6", 82)
        hold = open_hold(thermal)

        entry, missing = review_svc.create_entry({
            "研判编号": f"{PREFIX}RV1",
            "原预测项": thermal["热像编号"],
            "研判意见": "把未知诊断当低置信度转人工",
        })
        assert entry is None
        assert missing and missing[0].startswith("__guard__:")
        assert "待补校准" in missing[0]

        # 校准补齐办结后，同一读数不再被守卫拦截。
        fixture_rows["sensor"]("S6", 4, status="已确认")
        assert calib_svc.get_entry(hold["id"])["status"] == "已办结"
        ok, missing_after = review_svc.create_entry({
            "研判编号": f"{PREFIX}RV2",
            "原预测项": thermal["热像编号"],
            "研判意见": "补证完成后的正常研判",
        })
        assert not missing_after and ok is not None
        fixture_rows["created"]["review"].append(ok["id"])

    def test_sensor_confirmation_auto_resumes_matching_hold(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S7", 82)
        hold = open_hold(thermal)
        sensor = fixture_rows["sensor"]("S7", 4)

        _result, message = sensor_svc.run_action(sensor["id"], "校准确认")
        assert "联动" in message
        done = calib_svc.get_entry(hold["id"])
        assert done["status"] == "已办结"
        assert float(done["校准读数"]) == 78.0

    def test_duplicate_suspend_is_rejected(self, fixture_rows):
        thermal = fixture_rows["thermal"]("S8", 82)
        open_hold(thermal)
        again, message = thermal_svc.run_action(thermal["id"], "暂缓诊断")
        assert again is None
        assert "已暂缓" in message
        assert len([h for h in store.rows("calibration")
                    if h.get("热像记录id") == thermal["id"]]) == 1

    def test_hold_cannot_be_created_manually(self):
        entry, missing = calib_svc.create_entry({
            "待办编号": "CALI-FAKE",
            "热像编号": "THER-FAKE",
            "传感器编号": "SX",
            "原始读数": 80,
        })
        assert entry is None
        assert missing and missing[0].startswith("__guard__:")
        assert "暂缓诊断" in missing[0]
        assert all(h.get("待办编号") != "CALI-FAKE" for h in store.rows("calibration"))
