"""故障分类模型"""
from typing import Any
FAULT_KW = {"轴承故障":["振动异常","温度骤升","异响","磨损","游隙"],"润滑不良":["粘度下降","铁谱异常","油温过高","泡沫"],"电气故障":["短路","过载","绝缘","跳闸","电弧"],"密封失效":["泄漏","压力下降","密封圈","裂纹"]}
def classify(text:str)->dict[str,Any]:
    tl=text.lower();scores:dict[str,int]={}
    for cat,words in FAULT_KW.items():
        s=sum(1 for w in words if w.lower() in tl)
        if s>0:scores[cat]=s
    if not scores:return{"category":"未知","confidence":0.0}
    t=sum(scores.values());b=max(scores,key=scores.get)
    return{"category":b,"confidence":round(scores[b]/t,3)}
def should_review(c:float,t:float=0.6)->bool:return c<t

def to_number(value: Any) -> float | None:
    """把登记值转成数值；空值或无法识别的文本返回 None，交由调用方决定状态。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None