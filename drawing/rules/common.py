# -*- coding: utf-8 -*-
"""规则层公共部分：档位、检查项、前提参数、汇总。

档位严重程度：问题 > 需核对 > 建议 > 未发现问题（10/29 改名，原为 不通过 > 无法判断 > 建议改进 > 通过；规则文档第一部分）。
另有两个不参与汇总的标记：未纳入检查（检修楼梯）、不检查（不在规则对象内的门，如阳台门、储藏间门）。
规则代码只给出规范编号与条文号，条文原文由接口层调用 get_clause 取得（attach_clauses）。
"""
import os
from dataclasses import dataclass

FAIL, UNKNOWN, SUGGEST, PASS = "问题", "需核对", "建议", "未发现问题"
NOT_INCLUDED, NOT_CHECKED, NOT_APPLICABLE = "未纳入检查", "不检查", "不适用"
SEVERITY = {FAIL: 3, UNKNOWN: 2, SUGGEST: 1, PASS: 0}
COUNTED = (FAIL, UNKNOWN, SUGGEST, PASS)

STAIR_TYPES = ("套内", "公共", "不确定")
PROJECT_TYPES = ("新建", "改造")

# R6 量法余量（mm）：10/21 产品决定不取余量（默认 0），图上量多少按多少比较；保留配置项。
# 图上量到的是墙线到踏步线端点，规范量至墙体装饰面和扶手中心线，图面值可能略大于实际净宽（已知局限）。
R6_MARGIN_MM = float(os.environ.get("DRAWING_R6_MARGIN_MM", "0"))


@dataclass
class Premise:
    stair_type: str = "不确定"     # 套内 / 公共 / 不确定
    project: str = "新建"          # 新建 / 改造
    urban: bool = True             # 是否城镇住宅
    building_type: str = "住宅"
    building_height_m: float | None = None    # 建筑高度（选填，V0.3）：用户填写，优先于图中文字与推算值

    def validate(self):
        if self.stair_type not in STAIR_TYPES:
            raise ValueError(f"楼梯类型只能是 {'/'.join(STAIR_TYPES)}")
        if self.project not in PROJECT_TYPES:
            raise ValueError(f"新建/改造只能是 {'/'.join(PROJECT_TYPES)}")
        if self.building_height_m is not None and not 1 <= self.building_height_m <= 600:
            raise ValueError("建筑高度应在 1–600 m 之间")
        return self


def clause(code, cid):
    return {"standard_code": code, "clause_id": cid}


def item(name, status, finding, cl=None, location=None, *, brief=None, notes=None, **extra):
    d = {"item": name, "status": status, "finding": finding, "clause": cl, "location": location or {}}
    if brief is not None and status in (FAIL, UNKNOWN, SUGGEST):
        d.update(brief=brief, notes=list(dict.fromkeys(notes or [])))
    d.update(extra)
    if brief is not None and status in (FAIL, UNKNOWN, SUGGEST):
        basis = extra.get("user_basis") or ""
        if basis and "边界" not in basis:
            d["notes"].append("按核对口径" if extra.get("check_rule_id") or basis == "核对口径" else "依据你的确认")
        d["notes"] = list(dict.fromkeys(d["notes"]))[:4]
    return d


def worst(statuses):
    ss = [s for s in statuses if s in SEVERITY]
    if not ss:
        return None
    return max(ss, key=lambda s: SEVERITY[s])


def combine_candidates(verdicts):
    """多个候选（门的类别、楼梯类型）各自的结论 → 一致则取之，不一致则需核对。"""
    vs = set(verdicts)
    return vs.pop() if len(vs) == 1 else UNKNOWN


def rule_result(rid, name, items, notes=None, empty_finding="未读到可检查的对象", empty_brief="未读到可检查的对象"):
    counted = [i for i in items if i["status"] in COUNTED]
    if not counted:
        items = items + [item("整体", UNKNOWN, empty_finding, brief=empty_brief)]
        counted = items[-1:]
    st = worst(i["status"] for i in counted)
    order = {FAIL: 0, UNKNOWN: 1, SUGGEST: 2, PASS: 3, NOT_INCLUDED: 4, NOT_CHECKED: 5}
    items = sorted(items, key=lambda i: order.get(i["status"], 9))
    counts = {s: sum(1 for i in items if i["status"] == s) for s in (FAIL, UNKNOWN, SUGGEST, PASS, NOT_INCLUDED, NOT_CHECKED)}
    return {"id": rid, "name": name, "status": st, "counts": counts, "items": items, "notes": notes or []}


def object_refs(a):
    """读图明细 → {object_id: {handle, instances}}（V0.2.5）。没有单个图元的对象（楼层、户、踏步线量取的楼梯等）不在其中。"""
    refs = {}

    def put(oid, rec):
        if oid and rec.get("handle"):
            refs[oid] = {"handle": rec["handle"], "instances": rec.get("instances")}
    for d in (a.get("doors") or {}).get("doors", []):
        put(d.get("object_id"), d)
        for prefix in ("r11", "r15", "r16"):      # R15、R16 的门（V0.3）
            put(f"{prefix}-{d.get('object_id')}", d)
    for w in (a.get("tables") or {}).get("windows", []):
        put(w.get("object_id"), w)
    for r in a.get("rails") or []:
        put(r.get("object_id"), r)
    for s in (a.get("stairs") or {}).get("step_dims", []):
        put(s.get("object_id"), s)
    for v in (a.get("plan") or {}).get("views", []):
        for r in v.get("rooms", []):
            put(r.get("object_id"), r)
            put(f"r14-{r.get('object_id')}", r)   # R14 前室（V0.3）
            put(f"r16-{r.get('id')}", r)          # R16 走道（V0.3）
    return refs


def attach_refs(rules, a):
    """检查项带上对应图元的句柄与实例数；没有单个图元的检查项为 None。"""
    refs = object_refs(a)
    for r in rules:
        for it in r.get("items", []):
            ref = refs.get(it.get("object_id"), {})
            it["handle"], it["instances"] = ref.get("handle"), ref.get("instances")
    return rules


def lim_m(v):
    return f"{v:.2f} m"
