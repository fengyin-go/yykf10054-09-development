"""通过真实 HTTP 接口验证校准待办全流程（仅用标准库 urllib）。"""
from __future__ import annotations

import json
import urllib.request

BASE = "http://127.0.0.1:8000/api"
failures: list[str] = []


def call(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {label}" + (f" -> {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def rows(module: str) -> list[dict]:
    return call("GET", f"/{module}?size=200")["items"]


def find(module: str, field: str, value: str) -> dict:
    return next(r for r in rows(module) if r.get(field) == value)


# 1. D-6 暂缓诊断
d6 = find("thermal", "传感器编号", "D-6")
r = call("POST", f"/thermal/{d6['id']}/actions",
         {"action": "暂缓诊断", "remark": "D-6 82度缺有效校准，暂缓"})
check("D-6 暂缓成功并生成待办", r["ok"] and r["entry"]["status"] == "待补校准", r["message"])
hold = next(h for h in rows("calibration") if h["热像编号"] == "THER-D6")

# 2. 待补期间热像确认被拦截
g1 = call("POST", f"/thermal/{d6['id']}/actions", {"action": "热像确认"})
check("待补期间热像确认拦截", not g1["ok"], g1["message"])

# 3. 待补期间人工研判被拦截（不把未知当低置信度转人工）
g2 = call("POST", "/review", {"values": {
    "研判编号": "RV-HTTP-1", "原预测项": "THER-D6", "研判意见": "未知转人工"}})
check("待补期间禁止转人工确认", not g2["ok"] and "待补校准" in g2["message"], g2["message"])

# 4. 无校准时直接续办 -> 中断回到原待办，页面能拿到原因
r2 = call("POST", f"/calibration/{hold['id']}/actions", {"action": "续办诊断"})
hold = find("calibration", "待办编号", hold["待办编号"])
check("无校准续办中断回原待办并说明原因",
      r2["ok"] and hold["status"] == "待补校准" and "尚无已确认" in hold["最近续办说明"],
      hold["最近续办说明"])

# 5. 仅 D-7 校准 -> D-6 继续待补
d7_sensor = find("sensor", "传感器编号", "D-7")
call("POST", f"/sensor/{d7_sensor['id']}/actions", {"action": "提交确认"})
r3 = call("POST", f"/sensor/{d7_sensor['id']}/actions", {"action": "校准确认"})
hold = find("calibration", "待办编号", hold["待办编号"])
check("仅 D-7 补校准，D-6 仍待补证",
      hold["status"] == "待补校准" and hold["校准读数"] == "", r3["message"][:90])

# 6. D-6 漂移4度获准 -> 自动续办，模型实际用 78 度
d6_calib = next(r for r in rows("sensor")
                if r["传感器编号"] == "D-6" and float(r["漂移量值"]) == 4.0)
call("POST", f"/sensor/{d6_calib['id']}/actions", {"action": "提交确认"})
r4 = call("POST", f"/sensor/{d6_calib['id']}/actions", {"action": "校准确认"})
hold = find("calibration", "待办编号", hold["待办编号"])
check("D-6 获准漂移4度后办结，模型采用78度",
      hold["status"] == "已办结" and float(hold["校准读数"]) == 78.0
      and "模型实际采用 78.0 度" in hold["最近续办说明"], hold["预测回执"])

# 7. 热像回填实际采信读数
d6_after = find("thermal", "热像编号", "THER-D6")
check("热像回填 78 度并标记已恢复诊断",
      float(d6_after["最高温度"]) == 78.0 and d6_after["诊断状态"] == "已恢复诊断")

# 8. 重复续办幂等：只有一份预测回执
call("POST", f"/calibration/{hold['id']}/actions", {"action": "续办诊断"})
preds = [p for p in rows("prediction") if p.get("来源待办id") == hold["id"]]
check("反复重试只保留一份有效预测回执", len(preds) == 1, hold["预测回执"])

# 9. D-8：未知分类 -> 待人工研判（与待补校准不同状态）
d8 = find("thermal", "传感器编号", "D-8")
call("POST", f"/thermal/{d8['id']}/actions", {"action": "暂缓诊断"})
h8 = next(h for h in rows("calibration") if h["热像编号"] == "THER-D8")
check("D-8 暂缓期间为待补校准", h8["status"] == "待补校准")
call("POST", f"/calibration/{h8['id']}/actions", {"action": "续办诊断"})
h8 = find("calibration", "待办编号", h8["待办编号"])
p8 = next(p for p in rows("prediction") if p["id"] == h8["预测记录id"])
check("D-8 恢复后未知分类进待人工研判",
      h8["status"] == "已办结" and p8["status"] == "待人工研判"
      and p8["预测故障"] == "未知", p8["分类说明"])

print("\n" + ("HTTP 全流程通过" if not failures else f"失败：{failures}"))
raise SystemExit(1 if failures else 0)
