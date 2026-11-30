# -*- coding: utf-8 -*-
"""改后复查（V0.5，规则文档 docs/图纸自查规则_V0.5.md 第三、四节）：两版检查结果逐条对比。

只在两版结果之间做对比，**不改变任何规则的判定与限值**。对象对应用 drawing/revise/match.py（前置实验的方法）。

- digest(a)：检查完成时从读图明细取出对比所需的最少信息（门洞、门两侧房间、房间与疏散空间轮廓、楼梯位置），
  随检查结果保留 DRAWING_RESULT_RETENTION_DAYS 天；图纸文件与读图明细 24 小时后删除，复查只用对比摘要。
- compare(prev_digest, prev_res, new_digest, new_res)：→ 结果字段 recheck（逐条对应、六档复查结论、本次新增、摘要、整体偏移、差异比例）。

五档复查结论（V0.5.1 取消"需确认"）：
  已解决   上一版问题 / 建议，同一对象这次为"未发现问题"；
  仍存在   同一对象档位不变（上一版需核对、这次仍需核对也记为仍存在）；
  档位变化 问题 ↔ 建议、变为需核对，或上一版需核对这次有了确定结论（不计入已解决）；
  无法对应 新图纸上找不到上一版的对象（一对多、多对一同样不强行对应）——**不得判为已解决**；
  本次新增 这次的问题 / 建议，上一版没有对应项或对应项为"未发现问题"。
- 对象类别变了（门两侧房间、房间类别，如楼梯间改成储物间）：按新版（新类别）的判定给结论，并注明"对象类别已变化：楼梯间 → 储物间，按新类别判断"；
  新版类别只是推测（可信度中 / 低）时不记已解决（现有规则本来就不会据此判未发现问题，这里再兜底一次）。
- 只在有出入时出项的图纸一致性检查（门窗表核对 DW、面积对账 R12，V0.5.1）：上一版的出入项在新版消失，
  且新版同一张表识别出来、该项检查完整运行、没有发现问题时记"已解决"（注明"该项本次核对一致"），前提不满足仍记"无法对应"（gone_check）。
汇总项（带 count，如"未建出平面模型的平面"）不参与"已解决"：这次为未发现问题时记为档位变化。
"""
import json
import math
from collections import Counter

import re

from drawing.revise.match import CFG, ISSUE, _poly, category_change, match, new_category_uncertain

PROBLEM = ("问题", "建议")
VERDICTS = ("已解决", "仍存在", "档位变化", "无法对应", "本次新增")
OFFSET_CFG = {"tol_mm": 50, "min_doors": 5, "zero_max": 0.3, "support_min": 0.6, "min_shift_mm": 500}
DIGEST_VERSION = 2          # 2（V0.5.1）：加表格摘要 tables（门窗表编号、面积表户型、面积标注位置），供"消失项算已解决"核对前提
CONSISTENCY = ("R12", "DW")
GONE_NOTE = "该项本次核对一致"
# 图纸一致性中表示"读不全、没核对"的项：它们本身是读图的不确定，不是出入；新版中出现这些项时，消失的出入项不能算已解决
READ_FAIL_PREFIX = ("dw-table-", "area-table-")
READ_FAIL_IDS = ("dw-code-read-low", "dw-unread-cells")


# ---------------- 对比摘要 ----------------
def _r(v):
    return round(v) if isinstance(v, (int, float)) else v


def _pts(pts):
    return [[_r(p[0]), _r(p[1])] for p in pts or []]


def digest(a):
    """读图明细 → 对比摘要（与读图明细同样的字段名，只留 match.py 用到的部分；坐标取整到 mm）。"""
    doors = []
    for d in (a.get("doors") or {}).get("doors", []):
        fr = d.get("frame") or {}
        op = d.get("opening") or {}
        doors.append({"object_id": d.get("object_id"), "block": d.get("block"), "handle": d.get("handle"), "instances": d.get("instances"),
                      "width_mm": d.get("width_mm"),
                      "frame": {"c": _pts([fr["c"]])[0], "u": [round(fr["u"][0], 4), round(fr["u"][1], 4)]} if fr.get("c") and fr.get("u") else {},
                      "opening": {"width_mm": op.get("width_mm"), "bounds": [_r(x) for x in op["bounds"]]} if op.get("bounds") else {"width_mm": op.get("width_mm")},
                      "sides": [{"room": s.get("room"), "category": s.get("category")} for s in d.get("sides") or []],
                      "location": {k: (d.get("location") or {}).get(k) for k in ("x", "y", "view")}})
    views = []
    for v in (a.get("plan") or {}).get("views", []):
        views.append({"title": v.get("title"), "rooms": [{"id": r["id"], "name": r.get("name"), "category": r.get("category"),
                                                           "confidence": r.get("confidence"), "area_m2": r.get("area_m2"),
                                                           "doors": r.get("doors") or [], "outline": _pts(r.get("outline"))}
                                                          for r in v.get("rooms", [])]})
    eviews = []
    for v in (a.get("egress") or {}).get("views", []):
        eviews.append({"title": v.get("title"), "spaces": [{"id": s["id"], "name": s.get("name"), "category": s.get("category"),
                                                             "area_m2": s.get("area_m2"), "outline": _pts(s.get("outline"))}
                                                            for s in v.get("spaces", [])]})
    stairs = [{"center": _pts([s["center"]])[0]} for s in (a.get("stairs") or {}).get("stairs", []) if s.get("center")]
    tabs = a.get("tables") or {}
    tables = {"door_window": [{"status": tb.get("status"), "codes": sorted({_code(r.get("code")) for r in tb.get("rows") or [] if r.get("code")})}
                              for tb in tabs.get("door_window") or []],
              "area": [{"status": tb.get("status"), "types": sorted({r.get("type") for r in tb.get("rows") or [] if r.get("type")})}
                       for tb in tabs.get("area") or []],
              "area_texts": [[_r(t["x"]), _r(t["y"])] for t in tabs.get("area_texts") or [] if t.get("x") is not None]}
    return {"digest_version": DIGEST_VERSION, "doors": {"doors": doors}, "plan": {"views": views}, "egress": {"views": eviews},
            "stairs": {"stairs": stairs}, "tables": tables}


def _code(s):
    return re.sub(r"\s+", "", s or "").upper()


# ---------------- 整体偏移 ----------------
def _door_centers(dg):
    out = []
    for d in (dg.get("doors") or {}).get("doors", []):
        c = (d.get("frame") or {}).get("c")
        if c:
            out.append((c[0], c[1], d.get("width_mm") or 0))
    return out


def detect_offset(prev_dg, new_dg):
    """两版图形整体平移：上一版门洞中点在原位有对应门的比例很低（≤ zero_max），而按同一平移量能对上的比例很高（≥ support_min）。
    平移量 = 各门洞中点之差（只比宽度相差 ≤ 50 mm 的门）的众数，取整到 tol_mm。→ {"dx_mm", "dy_mm", "support", "doors"} 或 None。"""
    c = OFFSET_CFG
    pa, pb = _door_centers(prev_dg), _door_centers(new_dg)
    if len(pa) < c["min_doors"] or len(pb) < c["min_doors"]:
        return None
    tol = c["tol_mm"]
    grid = {}
    for x, y, w in pb:
        grid.setdefault((round(x / tol), round(y / tol)), []).append((x, y, w))

    def hits(dx, dy):
        n = 0
        for x, y, w in pa:
            gx, gy = round((x + dx) / tol), round((y + dy) / tol)
            if any(abs(x + dx - q[0]) <= tol and abs(y + dy - q[1]) <= tol
                   for i in (-1, 0, 1) for j in (-1, 0, 1) for q in grid.get((gx + i, gy + j), ())):
                n += 1
        return n
    if hits(0, 0) / len(pa) > c["zero_max"]:
        return None
    votes = Counter()
    for x, y, w in pa:
        for q in pb:
            if abs((q[2] or 0) - (w or 0)) <= 50:
                votes[(round((q[0] - x) / tol) * tol, round((q[1] - y) / tol) * tol)] += 1
    if not votes:
        return None
    (dx, dy), _ = votes.most_common(1)[0]
    if math.hypot(dx, dy) < c["min_shift_mm"]:
        return None
    sup = hits(dx, dy) / len(pa)
    if sup < c["support_min"]:
        return None
    return {"dx_mm": dx, "dy_mm": dy, "support": round(sup, 3), "doors": len(pa)}


# ---------------- 前后量值 ----------------
_VALUES = (("opening_mm", "门宽", "mm"), ("width_mm", "宽度", "mm"), ("area_m2", "面积", "m²"), ("short_m", "短边", "m"),
           ("width_m", "净宽", "m"), ("farthest_m", "最远户门距离", "m"), ("exit_count", "安全出口", "个"))


def values_text(p_it, q_it):
    """前后量值（"门宽 0.75 → 0.78 m"）：两版都有的第一个量。"""
    for key, label, unit in _VALUES:
        a, b = p_it.get(key), q_it.get(key)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            if unit == "mm":
                return f"{label} {a / 1000:.2f} → {b / 1000:.2f} m"
            if unit == "个":
                return f"{label} {a:g} → {b:g} 个"
            return f"{label} {a:.2f} → {b:.2f} {unit}"
    return ""


def _values(p, q):
    """检查项自带的量值优先；门没有量出墙洞时取对比摘要中的门宽。"""
    t = values_text(p.it, q.it)
    if not t and p.kind == "door" and q.kind == "door":
        a, b = p.width(), q.width()
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            t = f"门宽 {a / 1000:.2f} → {b / 1000:.2f} m"
    return t


# ---------------- 条目键（与设计师反馈、修订清单同一口径） ----------------
def blocks(res):
    """规则与图纸一致性（R12、DW）的全部检查块（顺序与批注编号一致）。"""
    out = list((res or {}).get("rules", []))
    out += list(((res or {}).get("consistency") or {}).get("sections") or [])
    return out


def item_keys(res):
    """{id(检查项): 条目键}：只给带批注的检查项（问题 / 建议 / 需核对），键与 drawing/revise/export.py row_key 一致。"""
    from drawing.revise.annotate import annotated_items
    from drawing.revise.export import row_key
    seen, out = Counter(), {}
    for rid, _, it in annotated_items(res or {}):
        oid = it.get("object_id") or ""
        seen[(rid, oid)] += 1
        out[id(it)] = row_key(rid, oid, seen[(rid, oid)])
    return out


# ---------------- 消失的图纸一致性出入项（V0.5.1） ----------------
def is_discrepancy(rid, it):
    """图纸一致性（R12、DW）中表示"有出入"的项（一律需核对）；"读不全、没核对"的项与汇总项不算。"""
    if rid not in CONSISTENCY or it.get("count") is not None or it.get("item") == "整体":
        return False
    oid = it.get("object_id") or ""
    return not oid.startswith(READ_FAIL_PREFIX) and oid not in READ_FAIL_IDS


def _section(res, rid):
    for b in ((res or {}).get("consistency") or {}).get("sections") or []:
        if b.get("id") == rid:
            return b
    for b in (res or {}).get("rules") or []:            # 兼容把一致性并在 rules 里的结果
        if b.get("id") == rid:
            return b
    return None


_UNIT_TYPE = re.compile(r"^(\S+) (?:户型套内使用面积|套型面积线)")


def gone_check(p, new_res, new_dg):
    """上一版的出入项 p 在新版对应不上时，能否记"已解决"。→ (是否满足前提, 说明)。前提：
    新版同一张表识别出来了（门窗表 / 面积表，或该房间的面积标注），且该项检查完整运行、没有发现问题。任何一条读不到都不满足。"""
    rid, it = p.rid, p.it
    name = "门窗表" if rid == "DW" else "面积表与面积标注"
    sec = _section(new_res, rid)
    if not sec or sec.get("status") in (None, "不适用"):
        return False, f"新版没有识别出{name}"
    items = sec.get("items") or []
    if any((x.get("object_id") or "").startswith(READ_FAIL_PREFIX) or (x.get("object_id") or "") == "dw-code-read-low" for x in items):
        return False, f"新版{name}读不全，没有完整核对"
    tabs = (new_dg or {}).get("tables")
    if tabs is None:
        return False, "新版对比摘要没有表格信息"
    if rid == "DW":
        code = _code(it.get("code"))
        if not code:
            return False, "上一版该项没有门窗编号"
        if not any(tb.get("status") == "读出" and code in tb.get("codes", []) for tb in tabs.get("door_window") or []):
            return False, f"新版门窗表中没有读到 {code}"
        for x in items:
            if (x.get("object_id") or "") == "dw-unread-cells" and code in [_code(c) for c in x.get("codes") or []]:
                return False, f"新版门窗表中 {code} 的格子读不出，没有核对"
            if _code(x.get("code")) == code:
                return False, f"新版 {code} 仍有出入（位置对应不上）"
        return True, f"新版门窗表 {code} 的数量与宽度与图上一致"
    # R12
    if any("平面模型不可用" in n for n in sec.get("notes") or []):
        return False, "新版平面模型不可用，没有对账"
    if it.get("room_id"):                                   # 房间面积标注 ↔ 轮廓面积
        if p.poly is None:
            return False, "上一版房间没有轮廓"
        from shapely.geometry import Point
        pts = [Point(x, y) for x, y in tabs.get("area_texts") or [] if p.poly.contains(Point(x, y))]
        if not pts:
            return False, "新版该房间内没有读到面积标注"
        rooms = [_poly(r.get("outline")) for v in (new_dg.get("plan") or {}).get("views", []) for r in v.get("rooms", [])]
        c = CFG["space"]
        for q in rooms:
            if q is None or not any(q.contains(pt) for pt in pts):
                continue
            inter = q.intersection(p.poly).area
            small, big = min(q.area, p.poly.area), max(q.area, p.poly.area)
            if small and big and inter / small >= c["overlap_small"] and inter / big >= c["overlap_big"]:
                return True, "新版该房间的面积标注与轮廓面积一致"
        return False, "新版没有与上一版位置对应、带面积标注的房间"
    read = [tb for tb in tabs.get("area") or [] if tb.get("status") == "读出"]
    if not read:
        return False, "新版没有读出面积表"
    if any("没有找到对应的户型标注" in n for n in sec.get("notes") or []):
        return False, "新版面积表中有户型没有对账"
    m = _UNIT_TYPE.match(it.get("item") or "")
    if m:                                                   # 某户套内使用面积 / 套型面积线
        tp = m.group(1)
        if not any(tp in tb.get("types", []) for tb in read):
            return False, f"新版面积表中没有读到 {tp}"
        if any((_UNIT_TYPE.match(x.get("item") or "") or [None, None])[1] == tp for x in items):
            return False, f"新版 {tp} 仍有出入（位置对应不上）"
        return True, f"新版面积表 {tp} 与图上一致"
    if (it.get("item") or "").startswith("面积表与图上合计普遍相差"):
        if any(is_discrepancy(rid, x) for x in items):
            return False, "新版仍有面积表与图上不一致的户"
        return True, "新版面积表与图上合计一致"
    return False, "无法确认该项本次是否核对"


# ---------------- 对比 ----------------
def _verdict(p, q, how):
    """→ (复查结论, 补充说明)。对象类别变了的按新版（新类别）的判定给结论（V0.5.1）。"""
    if q is None:
        return "无法对应", ""
    cc = category_change(p, q)
    note = f"对象类别已变化：{cc[1]} → {cc[2]}，按新类别判断" if cc else ""
    if q.status == "未发现问题":
        if p.it.get("count") is not None:
            return "档位变化", "汇总项不判已解决"
        if p.status == "需核对" and not is_discrepancy(p.rid, p.it):
            return "档位变化", "；".join(x for x in (note, "上次需核对，这次有了确定结论（不计入已解决）") if x)
        if cc and new_category_uncertain(q):        # 兜底：新类别只是推测时不能据此算已解决
            return "档位变化", f"{note}；新类别为推测（可信度不高），不计入已解决"
        return "已解决", note
    if q.status == p.status:
        return "仍存在", note
    return "档位变化", note


def compare(prev_dg, prev_res, new_dg, new_res, new_ratio=0.5):
    """→ recheck 字段（不含上一版任务信息，由接口层补 prev）。new_ratio：差异过大的阈值（无法对应 / 可对应对象）。"""
    pv = {"rules": blocks(prev_res)}
    nv = {"rules": blocks(new_res)}
    pk, nk = item_keys(prev_res), item_keys(new_res)
    off = detect_offset(prev_dg, new_dg)
    out = {"available": True, "offset": None, "items": [], "new_items": [], "labels": {}, "converted": False}
    if off:
        out["offset"] = {**off, "message": f"图纸位置整体变化（整体平移约 {off['dx_mm'] / 1000:.1f} m、{off['dy_mm'] / 1000:.1f} m），无法逐项复查"}
        out["summary"] = {k: 0 for k in VERDICTS} | {"prev_problems": sum(1 for b in pv["rules"] for it in b.get("items", []) if it["status"] in PROBLEM)}
        out["summary_text"] = out["offset"]["message"]
        out["match"] = {"matchable": 0, "unmatched": 0, "ratio": None, "threshold": new_ratio, "too_different": False}
        return out
    m = match(prev_dg, pv, new_dg, nv, use_handle=False, recategorize=True)     # 两次上传之间句柄不可用（规则文档第四节）
    matched_new, prev_pass = set(), set()
    matchable = unmatched = 0
    for x in m["pairs"]:
        p, q = x["prev"], x["new"]
        if q is not None:
            matched_new.add(id(q))
            if p.status not in ISSUE:
                prev_pass.add(id(q))
        if p.kind != "plain" and p.it.get("count") is None:
            matchable += 1
            unmatched += q is None
        if p.status not in ISSUE:
            if q is not None and q.status == "需核对":     # 上一版未发现问题、这次变为需核对：标"档位变化"（不计入摘要，摘要只数上一版的问题项）
                out["labels"][f"{q.rid}|{q.it.get('object_id') or ''}"] = "档位变化"
            continue
        v, note = _verdict(p, q, x["how"])
        gone = False
        if q is None and x["how"] == "无法对应" and is_discrepancy(p.rid, p.it):
            ok, why = gone_check(p, new_res, new_dg)
            if ok:
                v, note, gone = "已解决", f"{GONE_NOTE}（{why}）", True
            else:
                note = f"该项在新版不再出现，但{why}，不能确认已改好"
        row = {"prev_key": pk.get(id(p.it)), "rule_id": p.rid, "prev_object_id": p.it.get("object_id"), "item": p.it["item"],
               "prev_status": p.status, "prev_location": (p.it.get("location") or {}).get("text") or "",
               "new_key": nk.get(id(q.it)) if q else None, "new_object_id": q.it.get("object_id") if q else None,
               "new_item": q.it["item"] if q else None, "new_status": q.status if q else None,
               "how": "不再出现" if gone else x["how"],
               "why": x["why"], "verdict": v, "note": note, "gone": gone,
               "category_changed": bool(q is not None and category_change(p, q)), "discrepancy": is_discrepancy(p.rid, p.it),
               "values": _values(p, q) if q is not None and v in ("仍存在", "档位变化") else ""}
        out["items"].append(row)
        if q is not None and q.status in ISSUE:
            out["labels"][f"{q.rid}|{q.it.get('object_id') or ''}"] = v
    for q in m["new_objs"]:
        if q.status in PROBLEM and (id(q) not in matched_new or id(q) in prev_pass):
            out["new_items"].append({"key": nk.get(id(q.it)), "rule_id": q.rid, "object_id": q.it.get("object_id"), "item": q.it["item"],
                                     "status": q.status, "location": (q.it.get("location") or {}).get("text") or "",
                                     "why": "上一版没有对应项" if id(q) not in matched_new else "上一版同一对象为未发现问题"})
            out["labels"][f"{q.rid}|{q.it.get('object_id') or ''}"] = "本次新增"
    c = Counter(r["verdict"] for r in out["items"] if r["prev_status"] in PROBLEM)
    s = {k: c.get(k, 0) for k in VERDICTS if k != "本次新增"}
    s["本次新增"] = len(out["new_items"])
    s["prev_problems"] = sum(1 for r in out["items"] if r["prev_status"] in PROBLEM)
    s["prev_unknown"] = sum(1 for r in out["items"] if r["prev_status"] == "需核对")
    s["unknown_settled"] = sum(1 for r in out["items"] if r["prev_status"] == "需核对" and r["new_status"] in ("问题", "建议", "未发现问题"))
    # 图纸一致性的出入项（一律需核对，不计入上面的问题与建议）：本次核对一致的条数（V0.5.1）
    s["consistency_prev"] = sum(1 for r in out["items"] if r["discrepancy"])
    s["consistency_resolved"] = sum(1 for r in out["items"] if r["discrepancy"] and r["verdict"] == "已解决")
    s["category_changed"] = sum(1 for r in out["items"] if r["category_changed"])
    out["summary"] = s
    out["summary_text"] = summary_text(s)
    ratio = unmatched / matchable if matchable else 0.0
    out["match"] = {"matchable": matchable, "unmatched": unmatched, "ratio": round(ratio, 3), "threshold": new_ratio,
                    "too_different": bool(matchable) and ratio > new_ratio}
    return out


def summary_text(s):
    t = (f"上次 {s['prev_problems']} 条问题与建议：已解决 {s['已解决']} 条，仍存在 {s['仍存在']} 条，档位变化 {s['档位变化']} 条，"
         f"无法对应 {s['无法对应']} 条；本次新增 {s['本次新增']} 条")
    if s.get("prev_unknown"):
        t += f"。上次需核对 {s['prev_unknown']} 条，其中 {s['unknown_settled']} 条这次有了确定结论"
    if s.get("consistency_prev"):
        t += f"。图纸一致性上次有出入 {s['consistency_prev']} 条，其中 {s.get('consistency_resolved', 0)} 条本次核对一致"
    return t


def dumps(dg):
    return json.dumps(dg, ensure_ascii=False, separators=(",", ":"))
