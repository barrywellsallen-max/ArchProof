# -*- coding: utf-8 -*-
"""规则层入口：run_rules(读图结果, 前提) → 各条规则（R1–R11、R13–R16）的结论与检查项。

整图问题先于规则判定（规则文档第三部分）：
- 格式不支持：不给规则判定（全部"不适用"）；
- 读取不全：全部规则"需核对"；
- 导出不完整：受影响的规则（如门窗残留 → R4）"需核对"，其余照常判定并注明。
前提（第二部分）：建筑类型非住宅 → 不判定；非城镇住宅 → 以 GB 55038 为依据的检查项"需核对"。
"""
import hashlib
import re

from drawing.rules.common import (COUNTED, FAIL, NOT_APPLICABLE, NOT_CHECKED, NOT_INCLUDED, PASS, SEVERITY, SUGGEST,
                                 UNKNOWN, Premise, attach_refs, item, worst)
from drawing.rules.r_levels import USER_NOTE
from drawing.rules.r_doors import run_r4
from drawing.rules.r_levels import run_r1, run_r7
from drawing.rules.r_rails import run_r2, run_r3
from drawing.rules.r_batch2 import run_r9, run_r10
from drawing.rules.r_egress import run_r13, run_r14, run_r15, run_r16
from drawing.rules.r_rooms import run_r8, run_r11
from drawing.rules.r_stairs import run_r5, run_r6

RULES = [
    ("R1", "层高", run_r1), ("R2", "阳台与临空栏杆高度", run_r2), ("R3", "楼梯扶手与栏杆高度", run_r3),
    ("R4", "门宽", run_r4), ("R5", "楼梯踏步与级数", run_r5), ("R6", "楼梯梯段净宽", run_r6), ("R7", "电梯设置", run_r7),
    ("R8", "房间使用面积", run_r8), ("R9", "卧室短边净宽", run_r9), ("R10", "套型", run_r10),
    ("R11", "卫生间门的位置", run_r11),          # V0.2 第一次（R8、R11，10/29）与第二次交付（R9、R10，10/30），依赖平面模型
    ("R13", "安全出口数量", run_r13), ("R14", "前室使用面积与短边", run_r14), ("R15", "楼梯间与前室的门的开启方向", run_r15),
    ("R16", "疏散走道与首层疏散外门净宽", run_r16),   # V0.3（11/01），依赖疏散模型
]
RULE_INFO = [{"id": rid, "name": name} for rid, name, _ in RULES]
URBAN_MSG = "GB 55038 只适用于城镇住宅项目"


def _blanket(rid, name, status, finding):
    return {"id": rid, "name": name, "status": status, "counts": {}, "items": [item("整体", status, finding, brief='检查前提不满足，无法检查', notes=[])], "notes": []}


_WAIVE_ORDER = {FAIL: 0, UNKNOWN: 1, SUGGEST: 2, PASS: 3, NOT_INCLUDED: 4, NOT_CHECKED: 5}


def _apply_waive_rules(rules, waive_map):
    """按核对口径（kind='waive'）把命中的检查项改为未发现问题并注明依据（V0.10 第四节）。"""
    for r in rules:
        rid = r["id"]
        changed = False
        for it in r["items"]:
            winfo = waive_map.get(f"{rid}|{it['object_id']}")
            if not winfo or it["status"] in (NOT_INCLUDED, NOT_CHECKED):
                continue
            if rid == "R10" and winfo.get("target_type") == "unit":
                # V0.10.1：R10 按户不适用口径已在 run_r10 内只免掉对应原因、套内面积照查，不在此处整条改为未发现问题
                continue
            src_loc = winfo.get("source_loc") or ""
            w_text = winfo.get("text") or ""
            note = f"按你在「{src_loc}」的核对口径：{w_text}"
            it["status"] = PASS
            if note not in it["finding"]:
                it["finding"] += f"（{note}）"
            it["user_provided"] = True
            it["user_basis"] = "核对口径"
            it["check_rule_id"] = winfo["rule_id"]
            it["check_rule_source"] = src_loc
            it["check_rule_text"] = w_text
            it["check_rule_kind"] = "waive"
            changed = True
        if changed:
            counted = [i for i in r["items"] if i["status"] in COUNTED]
            if counted:
                r["status"] = worst(i["status"] for i in counted)
            r["items"] = sorted(r["items"], key=lambda i: _WAIVE_ORDER.get(i["status"], 9))
            r["counts"] = {
                s: sum(1 for i in r["items"] if i["status"] == s)
                for s in (FAIL, UNKNOWN, SUGGEST, PASS, NOT_INCLUDED, NOT_CHECKED)
            }


def run_rules(analysis, premise: Premise):
    premise.validate()
    whole = analysis.get("whole", {})
    out = {"premise": premise.__dict__, "whole": whole, "supported": True, "message": "", "rules": [], "summary": {}}
    if premise.building_type != "住宅":
        out.update(supported=False, message="只支持住宅")
        return out
    wstatus = whole.get("status", "正常")
    affected = set()
    for iss in whole.get("issues", []):
        if iss["type"] == "导出不完整":
            affected |= set(iss.get("affected_rules") or ["全部"])
    for rid, name, fn in RULES:
        if wstatus == "格式不支持":
            out["rules"].append(_blanket(rid, name, NOT_APPLICABLE, "图纸格式不支持，未做规则判定"))
            continue
        if wstatus == "读取不全":
            out["rules"].append(_blanket(rid, name, UNKNOWN, "图纸读取不全，整图判\"需核对\""))
            continue
        if rid in affected or "全部" in affected:
            out["rules"].append(_blanket(rid, name, UNKNOWN, "图中残留天正自定义对象（导出不完整），本条涉及的构件未能读取"))
            continue
        r = fn(analysis, premise)
        if rid in ("R13", "R14", "R15", "R16") and any(rm.get("boundary_edit") for pv in (analysis.get("plan") or {}).get("views", []) for rm in pv.get("rooms", [])):
            r.setdefault("notes", []).append("本图有房间按你修改的边界重建，公共空间与疏散路线按修改后的边界计算")
        if affected:
            r["notes"].append("本图导出不完整（部分构件未能读取），本条照常判定，结果仅供参考")
        if not premise.urban:
            for it in r["items"]:
                cl = it.get("clause") or {}
                if cl.get("standard_code") == "GB 55038" and it["status"] in (FAIL, PASS, SUGGEST):
                    it["finding"] = f"{URBAN_MSG}（原判：{it['status']}；{it['finding']}）"
                    it["status"] = UNKNOWN
                    it["brief"] = "非城镇住宅，条文适用性待核"
                    it["notes"] = []
            r["status"] = worst(i["status"] for i in r["items"]) or UNKNOWN
        out["rules"].append(r)
    attach_refs(out["rules"], analysis)
    uobj = set(((analysis.get("user") or {}).get("objects") or {}).keys())
    for r in out["rules"]:              # 没有具体对象的检查项（层数、踢面高、整体）也给稳定编号
        for it in r["items"]:
            if "（依据你新增的房间）" in it.get("finding", ""):
                it["user_basis"] = "新增的房间"
                it["user_provided"] = True
            if not it.get("object_id"):
                it["object_id"] = f"{r['id']}-{it['item']}"
            if it["object_id"] in uobj:   # 用户修正过的对象：注明依据
                it["user_provided"] = True
            if it.get("user_provided") and not it.get("user_basis") and USER_NOTE not in it["finding"]:
                it["finding"] += f"（{USER_NOTE}）"
    waive_map = (analysis.get("user") or {}).get("waive_check_rules") or {}
    if waive_map:
        _apply_waive_rules(out["rules"], waive_map)
    out["issues"] = collect_issues(out["rules"])
    out["issue_counts"], out["issue_counts_merged"] = count_issues(out["rules"])
    out["summary"] = {s: sum(1 for r in out["rules"] if r["status"] == s) for s in (FAIL, UNKNOWN, SUGGEST, PASS)}
    order = sorted((r for r in out["rules"] if r["status"] in SEVERITY), key=lambda r: -SEVERITY[r["status"]])
    out["overall"] = order[0]["status"] if order else NOT_APPLICABLE
    return out


def collect_issues(rules):
    """问题清单（首屏展示）：所有"问题""建议"的检查项，按规则、楼层排序（规则文档第八部分）。
    同一规则、同一结论、同一原因（finding 去掉楼层与对象部分后相同）的项合并为一条（10/22），item 写成范围，
    带 count 与 members[]（每个对象的 object_id、location、finding）；单独一项也带 count = 1 与 members[]，前端统一渲染。
    rules[].items 不合并。"""
    order = {r[0]: i for i, r in enumerate(RULES)}
    flat = []
    for r in rules:
        for it in r.get("items", []):
            if it["status"] in (FAIL, SUGGEST):
                fl = (it.get("location") or {}).get("floors") or []
                flat.append((r, it, (order.get(r["id"], 99), min(fl) if fl else 999, -SEVERITY[it["status"]])))
    out = []
    for g in _groups(flat):
        r, it, k = g[0]
        clause = it.get("clause")
        if len(g) == 1:
            entry = {"rule_id": r["id"], "rule_name": r["name"], "status": it["status"], "item": it["item"],
                     "finding": it["finding"], "object_id": it.get("object_id"), "location": it.get("location") or {},
                     "handle": it.get("handle"), "instances": it.get("instances"),
                     "clause": clause, "user_provided": bool(it.get("user_provided")), "count": 1,
                     "members": [_member(it)], "_k": k}
            if it.get("check_rule_id"):
                entry["user_basis"] = it.get("user_basis") or "核对口径"
                entry["check_rule_id"] = it["check_rule_id"]
            entry.update({k: it[k] for k in ("brief", "notes") if k in it})
            out.append(entry)
            continue
        members = sorted((x[1] for x in g), key=lambda m: min((m.get("location") or {}).get("floors") or [999]))
        entry = {"rule_id": r["id"], "rule_name": r["name"], "status": it["status"], "item": _merged_item(members),
                 "finding": _norm_finding(it["finding"], it), "object_id": _group_id(r["id"], members),
                 "location": _merged_location(members), "clause": clause,
                 "user_provided": bool(it.get("user_provided")), "count": len(g),
                 "members": [_member(m) for m in members], "_k": min(x[2] for x in g)}
        if it.get("check_rule_id"):
            entry["user_basis"] = it.get("user_basis") or "核对口径"
            entry["check_rule_id"] = it["check_rule_id"]
        entry.update({k: it[k] for k in ("brief", "notes") if k in it})
        out.append(entry)
    out.sort(key=lambda x: x["_k"])
    for x in out:
        x.pop("_k")
    return out


def count_issues(rules):
    """顶部问题计数（10/22）：按检查项计（合并前）与按问题清单的合并口径计（合并后），各含 问题 / 建议 / 需核对。"""
    flat = [(r, it, None) for r in rules for it in r.get("items", []) if it["status"] in (FAIL, SUGGEST, UNKNOWN)]
    keys = (FAIL, SUGGEST, UNKNOWN)
    by_item = {s: sum(1 for _, it, _ in flat if it["status"] == s) for s in keys}
    by_group = {s: sum(1 for g in _groups(flat) if g[0][1]["status"] == s) for s in keys}
    return by_item, by_group


_FLOOR_PART = re.compile(r"(?:地下\s*)?-?\d+(?:\s*[–~～-]\s*\d+)?(?:\s*、\s*\d+(?:\s*[–~～-]\s*\d+)?)*\s*层")


def _norm_finding(finding, it):
    """finding 去掉楼层与对象部分（楼层文字、对象编号、检查项名称）后的表述，用于判断"同一原因"与合并后的表述。"""
    f = finding or ""
    for part in (it.get("object_id"), it.get("item")):
        if part and len(part) >= 3:
            f = f.replace(part, "")
    f = _FLOOR_PART.sub("", f)
    f = re.sub(r"（\s*）|\(\s*\)", "", f)
    f = re.sub(r"^[，,；;：:\s]+|[，,；;\s]+$", "", f)
    return re.sub(r"\s{2,}", " ", f)


def _groups(flat):
    """按（规则、结论、条文、是否用户提供、去掉楼层与对象后的 finding）分组，保持首次出现的顺序。"""
    groups = {}
    for r, it, k in flat:
        cl = it.get("clause") or {}
        key = (r["id"], it["status"], cl.get("standard_code"), cl.get("clause_id"), bool(it.get("user_provided")),
               _norm_finding(it["finding"], it))
        groups.setdefault(key, []).append((r, it, k))
    return list(groups.values())


def _member(it):
    return {**{k: it[k] for k in ("brief", "notes") if k in it}, "object_id": it.get("object_id"), "item": it["item"], "location": it.get("location") or {}, "finding": it["finding"],
            "handle": it.get("handle"), "instances": it.get("instances")}


def _floors(members):
    return sorted({f for m in members for f in ((m.get("location") or {}).get("floors") or [])})


def _merged_item(members):
    from drawing.sheets import floor_text
    fl = _floors(members)
    if fl and all(re.fullmatch(r"-?\d+ 层|地下 \d+ 层", m["item"]) for m in members):
        return floor_text(fl)                                          # 逐层检查项："2–30 层"
    items = list(dict.fromkeys(m["item"] for m in members))
    unit = "樘" if all(str(m.get("object_id") or "").startswith("door-") for m in members) else "处"
    base = items[0] if len(items) == 1 else f"{items[0]} 等"
    return f"{base}，共 {len(members)} {unit}" + (f"，{floor_text(fl)}" if fl else "")


def _merged_location(members):
    from drawing.sheets import floor_text
    fl = _floors(members)
    sheets = list(dict.fromkeys(" ".join(x for x in ((m.get("location") or {}).get("sheet_no"), (m.get("location") or {}).get("sheet")) if x)
                                for m in members))
    sheets = sorted(x for x in sheets if x)
    loc = {"floors": fl, "sheets": sheets}
    loc["text"] = " / ".join(x for x in ("、".join(sheets[:3]) + (" 等" if len(sheets) > 3 else ""), floor_text(fl) if fl else "") if x)         or f"共 {len(members)} 处"
    return loc


def _group_id(rule_id, members):
    h = hashlib.sha1("|".join(sorted(str(m.get("object_id")) for m in members)).encode("utf-8")).hexdigest()[:8]
    return f"group-{rule_id}-{h}"


def attach_clauses(result, getter=None):
    """为每个检查项（及问题清单）附上条文原文（get_clause 取得；取不到时显示"条文原文暂不可用"）。"""
    if getter is None:
        from retrieval.clause_tools import get_clause as getter
    cache = {}

    def fill(cl):
        if not cl:
            return
        key = (cl["standard_code"], cl["clause_id"])
        if key not in cache:
            try:
                c = getter(*key)
                ok = c.get("status") in ("找到",) and c.get("text")
                cache[key] = {"text": c["text"] if ok else "条文原文暂不可用",
                              "standard_name": c.get("standard_name", ""), "standard_full_code": c.get("standard_code", "")}
            except Exception:  # noqa: BLE001  条文库不可用时不影响判定结果
                cache[key] = {"text": "条文原文暂不可用", "standard_name": "", "standard_full_code": ""}
        cl.update(cache[key])
    for r in result.get("rules", []):
        for it in r.get("items", []):
            fill(it.get("clause"))
    for it in result.get("issues", []):       # 结果经过 JSON 往返后与检查项不再共用字典，单独附上
        fill(it.get("clause"))
    return result
