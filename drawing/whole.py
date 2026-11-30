# -*- coding: utf-8 -*-
"""整图检查（规则文档第三部分，先于规则判定）：格式不支持 / 导出不完整 / 读取不全。"""
import re

from drawing.world import DOOR_BLOCK, WIN_BLOCK

TCH_STD_LAYERS = {"WALL", "WINDOW", "WINDOW_TEXT", "STAIR", "PUB_DIM", "PUB_TEXT", "AXIS", "AXIS_TEXT", "DIM_ELEV",
                  "DIM_SYMB", "PUB_HATCH", "COLUMN", "SPACE", "PUB_TITLE", "DIM_LEAD", "EVTR", "BALCONY", "HANDRAIL"}

UNSUPPORTED = "格式不支持"
INCOMPLETE_EXPORT = "导出不完整"
READ_INCOMPLETE = "读取不全"

MESSAGES = {
    UNSUPPORTED: "不是天正 T3 导出图（没有 T3 门窗块和天正标准图层），V0.1 无法检查。请在天正中执行\"图形导出\"为 T3 格式后再上传。",
    INCOMPLETE_EXPORT: "部分构件未能读取，请在天正中重新执行图形导出 T3",
    READ_INCOMPLETE: "图纸读取不全，整图判\"需核对\"。",
}


def whole_checks(rr, world):
    """rr：ReadResult；world：World（可为 None）。返回 {"status", "issues": [...], "detail": {...}}。"""
    doc = rr.doc
    issues = []
    detail = {}
    if doc is None:
        issues.append({"type": READ_INCOMPLETE, "message": MESSAGES[READ_INCOMPLETE], "reasons": rr.issues or ["未能读取图元"]})
        return {"status": READ_INCOMPLETE, "issues": issues, "detail": detail}

    # ---- 格式不支持：没有 T3 门窗块，且天正标准图层不足 ----
    names = {b.name for b in doc.blocks.values()}
    t3_blocks = sorted(n for n in names if DOOR_BLOCK.match(n) or WIN_BLOCK.match(n))
    layers = {v for v in doc.layers.values() if v}
    std = sorted(l for l in layers if l.upper() in TCH_STD_LAYERS)
    detail.update(t3_door_window_blocks=len(t3_blocks), tch_standard_layers=std)
    if not t3_blocks and len(std) < 3:
        issues.append({"type": UNSUPPORTED, "message": MESSAGES[UNSUPPORTED],
                       "reasons": [f"T3 门窗块 0 个，天正标准图层 {len(std)} 个"]})

    # ---- 导出不完整：天正自定义对象实例（代理图元 / 未知类），只有类定义不算 ----
    tch = {}
    for e in doc.proxies:
        nm = e.class_name or "（未知类）"
        tch[nm] = tch.get(nm, 0) + 1
    tch_inst = {k: v for k, v in tch.items() if k.upper().startswith("TCH")}
    other_proxy = {k: v for k, v in tch.items() if not k.upper().startswith("TCH")}
    for k, v in rr.tch_unknown_log.items():   # LibreDWG 日志中的 Unknown Class entity TCH_*（实例）
        if k not in tch_inst and re.match(r"TCH_", k):
            tch_inst[k] = v
    detail.update(tch_instances=tch_inst, other_proxies=other_proxy, tch_log=rr.tch_unknown_log)
    if tch_inst:
        affects = []
        if any(re.search(r"OPENING|DOOR|WINDOW|CORNER_WINDOW", k) for k in tch_inst):
            affects.append("R4")
        if any(re.search(r"STAIR|HANDRAIL", k) for k in tch_inst):
            affects += ["R3", "R5", "R6"]
        if any(re.search(r"ELEV|LIFT", k) for k in tch_inst):
            affects.append("R7")
        issues.append({"type": INCOMPLETE_EXPORT, "message": MESSAGES[INCOMPLETE_EXPORT],
                       "reasons": [f"{k} × {v}" for k, v in sorted(tch_inst.items())], "affected_rules": sorted(set(affects)) or ["全部"]})
    elif other_proxy:
        detail["note"] = "存在非天正的代理图元：" + "、".join(f"{k}×{v}" for k, v in other_proxy.items())

    # ---- 读取不全 ----
    if rr.issues:
        issues.append({"type": READ_INCOMPLETE, "message": MESSAGES[READ_INCOMPLETE], "reasons": list(rr.issues)})
    if world is not None and world.walk_stats.get("missing_block", 0) > 0:
        detail["missing_block_refs"] = world.walk_stats["missing_block"]

    order = [UNSUPPORTED, READ_INCOMPLETE, INCOMPLETE_EXPORT]
    status = next((o for o in order if any(i["type"] == o for i in issues)), "正常")
    return {"status": status, "issues": issues, "detail": detail}
