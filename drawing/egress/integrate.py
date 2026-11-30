# -*- coding: utf-8 -*-
"""疏散模型接入图纸检查（V0.3，11/01）：在读图子进程中紧接平面模型运行，复用已读图元与平面模型结果（不重复读图），
结果写进读图明细 analysis["egress"]，供 R13–R16、定位图、图纸概况与重新检查使用。

- 整段有时间上限 DRAWING_EGRESS_TIMEOUT_S（默认 30 秒），在每张平面、每个房间、每户之间检查；
  超时或出错时结果作废（status = 超时 / 出错，views 为空），R13–R16 判"需核对"并写明原因，其余规则不受影响；
- 重新检查不重跑疏散模型（绘图数据不保留）：建筑高度等输入改变时只重新判定，房间类别的修正不影响已求出的路线。
"""
import json
import os
import time
import traceback

from drawing.egress.model import EgressTimeout, build

DEFAULT_TIMEOUT_S = 30.0
INPUT_KEYS = ("plan", "doors", "levels", "elevators")


def timeout_s():
    try:
        return float(os.environ.get("DRAWING_EGRESS_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
    except ValueError:
        return DEFAULT_TIMEOUT_S


def run_egress(a, drawings, deadline=None, overrides=None):
    """→ 写进 analysis["egress"] 的字典（不抛异常）。输入先做一次 JSON 往返，与保存的读图明细、原型核对时的输入一致。"""
    t0 = time.time()
    limit = timeout_s()
    dl = t0 + limit if deadline is None else min(deadline, t0 + limit)

    def check():
        if time.time() > dl:
            raise EgressTimeout()
    out = {"status": "完成", "reason": "", "timeout_s": limit, "height": None, "views": []}
    plan = a.get("plan") or {}
    if plan.get("status") != "完成":
        out.update(status="未建模", reason=f"平面模型{plan.get('status') or '没有运行'}：{plan.get('reason') or ''}".rstrip("："), seconds=round(time.time() - t0, 2))
        return out
    try:
        data = json.loads(json.dumps({k: a.get(k) for k in INPUT_KEYS}, ensure_ascii=False, default=str))
        out.update(build(data, drawings, check, overrides=overrides))
    except EgressTimeout:
        out.update(status="超时", reason=f"疏散模型超过 {limit:g} 秒上限，结果作废", views=[])
    except Exception as ex:  # noqa: BLE001  疏散模型的任何错误都不影响读图与其他规则
        out.update(status="出错", reason=f"{type(ex).__name__}: {str(ex)[:200]}", trace=traceback.format_exc()[-1500:], views=[])
    out["seconds"] = round(time.time() - t0, 2)
    return out
