"""端到端验证：校准待办的暂缓、续办、幂等与经办状态分流。

用法（在 backend 目录下）：
  WORKBENCH_DB=runtime/scenario.sqlite3 .venv/bin/python /workspace/scripts/scenario_check.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.getcwd())

from app.services import SERVICES  # noqa: E402
from app.store import store  # noqa: E402

thermal_svc = SERVICES["thermal"]
sensor_svc = SERVICES["sensor"]
calib_svc = SERVICES["calibration"]
pred_svc = SERVICES["prediction"]
review_svc = SERVICES["review"]

failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {label}" + (f" -> {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def find(module: str, code_field: str, code: str) -> dict:
    row = next(r for r in store.rows(module) if r.get(code_field) == code)
    return row


def confirm_sensor(sensor_id: int) -> None:
    # 草稿 -> 待确认 -> 已确认
    sensor_svc.run_action(sensor_id, "提交确认")
    sensor_svc.run_action(sensor_id, "校准确认")


# ------------------------------------------------------------ 场景一：D-6/D-7
print("== 场景一：D-6 82度暂缓，仅 D-7 补校准，D-6 继续待补 ==")
d6 = find("thermal", "热像编号", "THER-D6")
d7_thermal = find("thermal", "热像编号", "THER-D7")

entry, msg = thermal_svc.run_action(int(d6["id"]), "暂缓诊断")
check("D-6 暂缓诊断成功", entry is not None and entry["status"] == "待补校准", msg)

holds = calib_svc.list_entries(page=1, size=50)[0]
check("生成 1 条校准待办", len(holds) == 1, str([h["待办编号"] for h in holds]))
hold = holds[0]
check("待办绑定 D-6 且记录原始读数 82",
      hold["传感器编号"] == "D-6" and float(hold["原始读数"]) == 82.0)

# 待补期间不能走普通诊断动作
blocked, block_msg = thermal_svc.run_action(int(d6["id"]), "热像确认")
check("待补期间热像确认被拦截", blocked is None, block_msg)

# 待补期间不能转人工研判
rv, missing = review_svc.create_entry({
    "研判编号": "REVI-T1", "原预测项": "THER-D6", "研判意见": "想人工确认未知诊断",
})
check("待补期间禁止转人工确认", rv is None and missing and missing[0].startswith("__guard__:"),
      str(missing))
check("待补期间没有任何针对该读数的预测",
      all(p.get("来源待办id") != hold["id"] for p in store.rows("prediction")))

# 直接续办：无已确认校准 -> 中断并回到原待办
h2, rmsg, done = calib_svc.resume(int(hold["id"]))
check("无校准时续办中断、回到待补状态",
      not done and h2["status"] == "待补校准" and "尚无已确认" in rmsg, rmsg)

# 仅 D-7 补校准
d7_sensor = find("sensor", "传感器编号", "D-7")
confirm_sensor(int(d7_sensor["id"]))
hold_after = calib_svc.get_entry(int(hold["id"]))
check("仅 D-7 校准后 D-6 仍待补证", hold_after["status"] == "待补校准")
check("D-7 联动未办结 D-6 待办",
      hold_after["预测记录id"] is None and hold_after["校准读数"] == "")

# D-6 获准修正漂移 4 度（确认 id=5 那份；id=4 的 3 度仍是草稿）
d6_drift4 = next(r for r in store.rows("sensor")
                 if r.get("传感器编号") == "D-6" and float(r["漂移量值"]) == 4.0)
confirm_sensor(int(d6_drift4["id"]))
done_hold = calib_svc.get_entry(int(hold["id"]))
check("D-6 漂移4度获准后待办自动办结", done_hold["status"] == "已办结")
check("模型实际采用 78 度（82-4）", float(done_hold["校准读数"]) == 78.0,
      done_hold["最近续办说明"])
check("绑定的是漂移4度那条校准（而非3度草稿）",
      done_hold["校准记录id"] == d6_drift4["id"] and float(done_hold["漂移量值"]) == 4.0)

pred = next(p for p in store.rows("prediction") if p["id"] == done_hold["预测记录id"])
check("续办生成预测回执且采用读数78", float(pred["采用读数"]) == 78.0
      and pred["预测故障"] == "轴承故障", done_hold["预测回执"])
check("有明确故障分类，不是未知", pred["预测故障"] != "未知")

updated_thermal = find("thermal", "热像编号", "THER-D6")
check("热像读数回填为实际采信值 78", float(updated_thermal["最高温度"]) == 78.0
      and updated_thermal["诊断状态"] == "已恢复诊断")

# 反复重试：只能有一份有效回执
again, amsg, adone = calib_svc.resume(int(hold["id"]))
preds_for_hold = [p for p in store.rows("prediction") if p.get("来源待办id") == hold["id"]]
check("重复续办幂等，不产生第二份预测", adone and len(preds_for_hold) == 1, amsg)

# ------------------------------------------------ 场景二：两份漂移 + 中途更正
print("\n== 场景二：两份漂移记录，第一次续办期间收到校准更正 ==")
d7 = find("thermal", "热像编号", "THER-D7")
e7, m7 = thermal_svc.run_action(int(d7["id"]), "暂缓诊断")
hold7 = next(h for h in store.rows("calibration") if h["热像编号"] == "THER-D7"
             and h["status"] != "已办结")
# D-7 已有一份已确认校准（漂移2），先续办一次（但先撤回模拟更正前状态重建）
# 直接验证：续办成功后，又登记一份新的 D-7 校准，办结读数仍与原关联校准一致
h7, msg7, done7 = calib_svc.resume(int(hold7["id"]))
check("D-7 首次续办按漂移2办结（79-2=77）",
      done7 and float(h7["校准读数"]) == 77.0 and h7["校准记录id"] is not None, msg7)
bound_calib_id = h7["校准记录id"]

# 办结后收到校准更正：新增一份 D-7 漂移记录（不影响已办结项的关联）
new_calib, _ = sensor_svc.create_entry({
    "传感器编号": "D-7", "安装位置": "轴承位", "校准日期": "2026-12-07",
    "漂移量值": 5, "负责人": "校准员乙", "附注": "续办后收到的校准更正",
})
sensor_svc.run_action(int(new_calib["id"]), "提交确认")
sensor_svc.run_action(int(new_calib["id"]), "校准确认")
final7 = calib_svc.get_entry(int(hold7["id"]))
check("办结项读数与实际关联校准保持一致，不受后续更正影响",
      final7["校准记录id"] == bound_calib_id and float(final7["校准读数"]) == 77.0
      and float(final7["漂移量值"]) == 2.0)
preds7 = [p for p in store.rows("prediction") if p.get("来源待办id") == hold7["id"]]
check("D-7 待办只有一份有效预测回执", len(preds7) == 1)

# --------------------------------------------- 场景三：未知分类 -> 待人工研判
print("\n== 场景三：无关键词读数恢复诊断后进入待人工研判，与待补校准分流 ==")
d8 = find("thermal", "热像编号", "THER-D8")
e8, m8 = thermal_svc.run_action(int(d8["id"]), "暂缓诊断")
hold8 = next(h for h in store.rows("calibration") if h["热像编号"] == "THER-D8")
check("D-8 暂缓期间是待补校准状态", hold8["status"] == "待补校准")
h8, msg8, done8 = calib_svc.resume(int(hold8["id"]))  # D-8 种子里已有已确认校准
check("D-8 校准满足后续办办结", done8, msg8)
pred8 = next(p for p in store.rows("prediction") if p["id"] == h8["预测记录id"])
check("无法分类时预测为未知且进入待人工研判",
      pred8["预测故障"] == "未知" and pred8["status"] == "待人工研判",
      pred8["分类说明"])
check("待补校准与待人工研判是不同经办状态",
      h8["status"] == "已办结" and pred8["status"] == "待人工研判")

# 普通低置信度预测登记同样进待人工研判
low, _ = pred_svc.create_entry({
    "预测编号": "PRED-LOW1", "设备编号": "DEV-X", "预测故障": "无匹配关键词的现象",
})
check("普通低置信度登记直接进待人工研判", low["status"] == "待人工研判", low["分类说明"])

print("\n" + ("全部通过" if not failures else f"失败 {len(failures)} 项：{failures}"))
sys.exit(1 if failures else 0)
