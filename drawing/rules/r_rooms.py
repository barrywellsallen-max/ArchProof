# -*- coding: utf-8 -*-
"""R8 房间使用面积、R11 卫生间门的位置、图纸概况（V0.2 第一次交付，10/29）。数据来自平面模型（analysis["plan"]，drawing/plan/integrate.py）。

共同约定（V0.2 第三节）：
- 面积取平面模型的房间轮廓面积（墙线内围合；外墙窄条并入，单列的飘窗不计，管井风道不计）；
- 误差带 ±max(0.10 m², 2%×限值)，落在带内判"需核对"并写明"处在量取误差范围内"（drawing/rules/area_config.json）；
- 房间类别可信度：高 → 正常判定；中 → 最多"需核对"并写明"房间类别为推测"；低 → 不判，只汇总数量；
- 用户可修正房间类别、卫生间洁具配置、所属户、是否兼起居，不能修正面积与限值（drawing/rules/corrections.py）。
规则代码只给规范编号与条文号，条文原文由接口层用 get_clause 取得。
"""
import json
import math
import re
from functools import lru_cache
from itertools import combinations, product
from pathlib import Path

from shapely.geometry import Polygon

from drawing.rules.brief import area_brief, room_notes
from drawing.plan.ai.categories import category_of
from drawing.rules.common import FAIL, PASS, SUGGEST, UNKNOWN, clause, item, rule_result, worst

CONFIG_PATH = Path(__file__).with_name("area_config.json")
C_BED = clause("GB 55038", "4.1.1")
C_KITCHEN = clause("GB 55038", "4.1.4")
C_BATH = clause("GB 55038", "4.1.6")
C_BED_R = clause("GB 50096", "5.2.1")
C_LIVING_R = clause("GB 50096", "5.2.2")
C_KITCHEN_R = clause("GB 50096", "5.3.1")
C_BATH_R = clause("GB 50096", "5.4.2")
C_BATH_DOOR_R = clause("GB 50096", "5.4.3")

# 平面模型类别（drawing/plan/ai/config.json 的 name_map）→ R8 / R11 的房间类别；用户修正也用这几个名称
CATEGORY = {"卧室": "卧室", "起居室/客厅": "起居室", "起居室": "起居室", "厨房": "厨房", "卫生间": "卫生间"}
USER_CATEGORIES = ("卧室", "起居室", "厨房", "卫生间", "其他")
FIXTURES = ("便器", "洗浴器", "洗面器", "洗衣机")
HIGH, MID, LOW = "高", "中", "低"
USER_NOTE = "依据用户提供的信息"
SIZE_RE = re.compile(r"^(\d{3,4})\s*[*xX×]\s*(\d{3,4})$")


def edit_text(r):
    """一间改过边界的房间的面积变化文字（数值由后端给出，阶段 3 任务 ⑤b）；没改过返回空串。"""
    be = r.get("boundary_edit")
    if not be:
        return ""
    if be["kind"] == "add":
        return "依据你新增的房间"
    if be["kind"] == "clipped":
        return f"原识别 {be['orig_area_m2']:.2f} m² → 扣除你新增的房间后 {be['area_m2']:.2f} m²"
    verb = {"adjust": "你修改后", "split": "你切分后", "merge": "你合并后"}.get(be.get("kind"), "你修改后")
    t = f"原识别 {be['orig_area_m2']:.2f} m² → {verb} {be['area_m2']:.2f} m²"
    if be.get("across_wall"):
        t += "，两块之间的隔墙不计"
    if be.get("no_wall"):
        t += "；按你画的边界计算，附近没有墙线"
    return t


def edit_note(*rooms):
    """"依据你修改的边界"注明：这一项检查所用的房间里有改过边界的，写出面积变化；没有则为空串。"""
    ts = [edit_text(r) for r in rooms if r and r.get("boundary_edit")]
    if not ts:
        return ""
    # 沿用上一版的修改（V0.7.4）：这一项用到的改过边界的房间全部是沿用来的，才在末尾注明"（沿用第 N 版）"（有自己改的混在里面时不注）
    cfs = {r["boundary_edit"].get("carried_from") for r in rooms if r and r.get("boundary_edit")}
    tail = f"（沿用第 {next(iter(cfs))} 版）" if len(cfs) == 1 and None not in cfs else ""
    kinds = {r["boundary_edit"]["kind"] for r in rooms if r and r.get("boundary_edit")}
    suffix = "（依据你修改的边界）" if kinds - {"add", "clipped"} else ""
    prefix = "（按你画的边界计算，附近没有墙线）" if any(r and r.get("boundary_edit", {}).get("kind") == "add" and r["boundary_edit"].get("no_wall") for r in rooms) else ""
    return prefix + "".join(f"（{t}）" for t in dict.fromkeys(ts)) + suffix + tail


def confirm_note(basis, carried_from=None):
    """阶段 3 用户确认来源后缀。"""
    tail = f"（沿用第 {carried_from} 版）" if carried_from else ""
    return f"（依据你确认的{basis}）{tail}"


def check_rule_note(rule_info):
    """阶段 4 核对口径来源后缀。"""
    loc = (rule_info or {}).get("source_loc") or ""
    txt = (rule_info or {}).get("text") or ""
    if loc and txt:
        return f"（按你在「{loc}」的核对口径：{txt}）"
    if loc:
        return f"（按你在「{loc}」的核对口径）"
    return f"（按你的核对口径：{txt}）" if txt else "（按你的核对口径）"


def door_check_rule_note(rule_info):
    """V0.9 门两侧核对口径来源后缀。"""
    loc = (rule_info or {}).get("source_loc") or ""
    txt = (rule_info or {}).get("text") or ""
    if loc and txt:
        return f"（门两侧按你在「{loc}」的核对口径：{txt}）"
    if loc:
        return f"（门两侧按你在「{loc}」的核对口径）"
    return f"（门两侧按你的核对口径：{txt}）" if txt else "（门两侧按你的核对口径）"


def check_rule_fields(rule_info):
    return {
        "check_rule_id": rule_info.get("rule_id"),
        "check_rule_source": rule_info.get("source_loc"),
        "check_rule_text": rule_info.get("text"),
    }


@lru_cache(maxsize=1)
def config():
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for k in FIXTURES:
        f = cfg["fixtures"][k]
        f["_block"] = re.compile(f["block"], re.I) if f.get("block") else None
        f["_text"] = re.compile(f["text"]) if f.get("text") else None
    cfg["bed"]["_block"] = re.compile(cfg["bed"]["block"], re.I)
    k = cfg["ai_evidence"]["厨房"]
    k["_block"], k["_text"] = re.compile(k["block"], re.I), re.compile(k["text"])
    return cfg


@lru_cache(maxsize=1)
def _fixture_join_mm():
    """图形矩形已外扩的聚类距离（drawing/plan/plan_rules.json fixture_shapes.join_mm）。"""
    return json.loads((Path(__file__).resolve().parents[1] / "plan" / "plan_rules.json").read_text(encoding="utf-8"))["fixture_shapes"]["join_mm"]


# ---------------------------------------------------------------- 识别：洁具、床
def _sizes(labels):
    out = []
    for t in labels or []:
        m = SIZE_RE.match(re.sub(r"\s+", "", t))
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out.append((t, max(a, b), min(a, b)))
    return out


def _toilet_pairs(room):
    """相距很近、组合后外形符合便器尺寸的两块图形（V0.2.2）→ [(序号 a, 序号 b, 间距, 合并短边, 合并长边)]，每块图形只用一次。"""
    pc = config()["fixtures"]["便器"].get("pair")
    shapes, rects = room.get("shapes") or [], room.get("shape_rects") or []
    if not pc or len(rects) != len(shapes):
        return []
    join = _fixture_join_mm()
    polys = [Polygon(r).buffer(0) for r in rects]
    out, used = [], set()
    for i, j in combinations(range(len(shapes)), 2):
        if i in used or j in used:
            continue
        (s1, l1), (s2, l2) = shapes[i], shapes[j]
        (small, large) = ((s1, l1), (s2, l2)) if s1 * l1 <= s2 * l2 else ((s2, l2), (s1, l1))
        if not (pc["small"][0] <= small[1] <= pc["small"][1] and pc["small"][2] <= small[0] <= pc["small"][3]
                and pc["large"][0] <= large[1] <= pc["large"][1] and pc["large"][2] <= large[0] <= pc["large"][3]):
            continue
        gap = polys[i].distance(polys[j])
        if gap > pc["max_gap_mm"]:
            continue
        # 合并外形沿较小一块（座圈）的方向量：水箱被墙角切掉一角时（D6-E2）它自己的外接矩形是斜的，不能用来定方向
        seat = polys[i] if s1 * l1 <= s2 * l2 else polys[j]
        xs = list(seat.minimum_rotated_rectangle.exterior.coords)
        ux, uy = (xs[1][0] - xs[0][0]), (xs[1][1] - xs[0][1])
        un = math.hypot(ux, uy) or 1.0
        ux, uy = ux / un, uy / un
        pts = list(polys[i].exterior.coords) + list(polys[j].exterior.coords)
        a = max(x * ux + y * uy for x, y in pts) - min(x * ux + y * uy for x, y in pts)
        b = max(-x * uy + y * ux for x, y in pts) - min(-x * uy + y * ux for x, y in pts)
        sht, lng = round(min(a, b) - 2 * join), round(max(a, b) - 2 * join)
        lo, hi, c, d, e, f = pc["size"]
        if sht > 0 and lo <= lng <= hi and c <= sht <= d and e <= lng / sht <= f:
            used |= {i, j}
            out.append((i, j, round(gap), sht, lng))
    return out


def detect_fixtures(room):
    """房间内识别到的洁具：{类别: [依据, ...]}（块名、尺寸标注、标注文字）。"""
    cfg = config()["fixtures"]
    out = {}
    for name, w, l in room.get("blocks") or []:
        for k in cfg["order"]:
            if cfg[k]["_block"] and cfg[k]["_block"].search(name or ""):
                out.setdefault(k, []).append(f"块 {name}")
                break
    for t, lng, sht in _sizes(room.get("labels")):
        for k in cfg["order"]:
            if any(a <= lng <= b and c <= sht <= d for a, b, c, d in cfg[k]["size"]):
                out.setdefault(k, []).append(f"尺寸标注 {t}")
                break
    for t in room.get("labels") or []:
        if SIZE_RE.match(re.sub(r"\s+", "", t)):
            continue
        for k in cfg["order"]:
            if cfg[k]["_text"] and cfg[k]["_text"].search(t):
                out.setdefault(k, []).append(f"标注 {t}")
                break
    used = set()
    for a_, b_, d, w, ln in _toilet_pairs(room):       # V0.2.2：座圈与水箱分开画的坐便器
        used |= {a_, b_}
        out.setdefault("便器", []).append(f"两块图形合并 {ln}×{w} mm（相距 {d} mm）")
    for n, (sht, lng) in enumerate(room.get("shapes") or []):          # V0.2.1：家具 / 洁具图层线条聚成的图形
        if sht <= 0 or n in used:
            continue
        ar = lng / sht
        for k in cfg["order"]:
            if any(a <= lng <= b and c <= sht <= d and e <= ar <= f for a, b, c, d, e, f in cfg[k].get("shape") or []):
                out.setdefault(k, []).append(f"图形 {lng}×{sht} mm")
                break
    return out


def detect_beds(room):
    """房间内的床：[(依据, 宽 mm)]。块名含"床"/BED 的块取短边；床尺寸标注取宽。"""
    cfg = config()["bed"]
    out = []
    for name, w, l in room.get("blocks") or []:
        if cfg["_block"].search(name or "") and w:
            out.append((f"床块 {name}（{w}×{l} mm）", w))
    a, b, c, d = cfg["size_label"]
    for t, lng, sht in _sizes(room.get("labels")):
        if a <= lng <= b and c <= sht <= d:
            out.append((f"床尺寸标注 {t}", sht))
    return out


# ---------------------------------------------------------------- 只有 AI 判断的房间（V0.4.1）
AI_STATUS = "AI 推测"
UNKNOWN_CAT = "未知"
AI_ONLY_OK = "房间类别只有 AI 判断，按可能的类别分别判断结论一致"


def _rule_cat(c):
    """平面模型类别 → 规则用类别（卧室 / 起居室 / 厨房 / 卫生间），其余记"其他"。"""
    return CATEGORY[c] if c in CATEGORY else ("其他" if c else None)


def candidates(r):
    """可能类别集合 = AI 给出的类别 + 平面模型的规则候选类别；没有规则候选时加入 None（未知）。顺序固定、去重。"""
    out = []
    for c in [r.get("category")] + list(r.get("rule_candidates") or []):
        rc = _rule_cat(c)
        if rc and rc not in out:
            out.append(rc)
    if not r.get("rule_candidates"):
        out.append(None)
    return out


def cand_text(c):
    return UNKNOWN_CAT if c is None else c


def over_candidates(cands, judge):
    """对每个可能类别分别判定。judge(类别) → 档位，None 表示该规则对这个类别不适用。
    → (合并档位, 逐类说明)：全部为"未发现问题"或"不适用"时为未发现问题；含"未知"或任一类别为问题 / 建议 / 需核对时为需核对。"""
    parts, ok = [], True
    for c in cands:
        if c is None:
            parts.append(f"{UNKNOWN_CAT} → 无法判断")
            ok = False
            continue
        st = judge(c)
        parts.append(f"{c} → {'不适用' if st is None else st}")
        if st is not None and st != PASS:
            ok = False
    return (PASS if ok else UNKNOWN), "；".join(parts)


def ai_evidence(r, cat, fx):
    """只有 AI 判断的房间的图上确定性佐证（V0.4.1）：r 为房间，cat 为 AI 类别（规则用类别），fx 为识别到的洁具。
    → [依据, ...]；没有佐证时为空。佐证与类别的对应见 area_config.json ai_evidence。"""
    ev = config()["ai_evidence"].get(cat)
    if not ev:
        return []
    out = []
    for k in ev.get("fixtures") or []:
        out += [f"{k}（{x}）" for x in fx.get(k, [])[:1]]
    if ev.get("bed"):
        out += [b[0] for b in detect_beds(r)[:1]]
    if ev.get("_block"):
        out += [f"块 {name}" for name, w, l in (r.get("blocks") or []) if ev["_block"].search(name or "")][:1]
        labels = r.get("labels") or []
        out += [f"标注 {t}" for t in labels if not SIZE_RE.match(re.sub(r"\s+", "", t)) and ev["_text"].search(t)][:1]
        out += [f"尺寸标注 {t}" for t, lng, sht in _sizes(labels)
                if any(a <= lng <= b and c <= sht <= d for a, b, c, d in ev.get("size_label") or [])][:1]
    return out


def ai_note(*infos):
    """检查项说明中的"房间类别为 AI 推断（佐证：…）"；不涉及时为空串。"""
    xs = [i for i in infos if i.get("ai_evidence")]
    return "".join(f"（{x['conf_basis']}）" for x in xs)


def ai_fields(*infos):
    """检查项附加字段：涉及只有 AI 判断的房间时，写明 AI 类别与可能类别（抽查表用）；有佐证的写明 ai_inferred 与佐证；否则为空。"""
    out = {}
    xs = [i for i in infos if i.get("ai_only")]
    if xs:
        out.update({"ai_only": True, "ai_categories": [x.get("ai_cat") for x in xs],
                    "candidates": [[cand_text(c) for c in x["cands"]] for x in xs]})
    ev = [i for i in infos if i.get("ai_evidence")]
    if ev:
        out.update({"ai_inferred": True, "ai_inferred_categories": [x.get("ai_cat") for x in ev], "ai_evidence": [x["ai_evidence"] for x in ev]})
    return out


def ai_only_finding(st, finding, combined, desc, info):
    """只有 AI 判断时的结论与说明（合并档位 combined 由 over_candidates 给出）。"""
    if combined == PASS:
        return PASS, f"{finding}（{AI_ONLY_OK}：{desc}）"
    orig = f"原判：{st}；" if st != UNKNOWN else ""
    why = "规则没有候选类别" if None in info.get("cands", []) else "各类别结论不一致"
    return UNKNOWN, f"{finding}（{orig}房间类别只有 AI 判断（AI：{info.get('ai_cat') or UNKNOWN_CAT}），{why}，可能的类别：{desc}；结论为需核对）"


# ---------------------------------------------------------------- 取数（含用户修正）
def _views(a):
    plan = a.get("plan") or {}
    return [v for v in plan.get("views", []) if v.get("status") == "可处理"] if plan.get("status") == "完成" else []


def plan_state(a):
    """→ (可用, 原因)。"""
    from drawing.plan.integrate import unavailable_reason, usable
    p = a.get("plan")
    return usable(p), unavailable_reason(p)


def effective_units(v, uobj, uconfirm_rooms=None, uconfirm_doors=None, ucheck_rules=None, udoor_check_rules=None):
    """阶段 3 / 4：有用户确认或核对口径时按确认后的可信度与门两侧重算户归组可靠性（只用已有户与房间，不重新建模）；无确认时原样返回。"""
    units = v.get("units", [])
    if not uconfirm_rooms and not uconfirm_doors and not ucheck_rules and not udoor_check_rules:
        return units
    from drawing.plan.integrate import _door_ignorable, _unit_cfg
    uconfirm_rooms = uconfirm_rooms or {}
    uconfirm_doors = uconfirm_doors or {}
    ucheck_rules = ucheck_rules or {}
    udoor_check_rules = udoor_check_rules or {}
    rooms = v.get("rooms", [])
    oid_to_rid = {r["object_id"]: r["id"] for r in rooms if r.get("object_id")}
    eff_rooms, by = [], {}
    for r in rooms:
        oid = r.get("object_id")
        cr = uconfirm_rooms.get(oid)
        rule = None if (cr or (uobj.get(oid) or {}).get("category")) else ucheck_rules.get(oid)
        if cr:
            pcat = cr.get("category") or r.get("category")
            r2 = {**r, "name": cr.get("name") or r.get("name") or pcat, "category": pcat, "confidence": HIGH}
        elif rule:
            pcat = rule.get("category") or r.get("category")
            r2 = {**r, "name": r.get("name") or pcat, "category": pcat, "confidence": HIGH, "user_category": pcat}
        else:
            r2 = r
        eff_rooms.append(r2)
        by[r["id"]] = r2
    cfg = _unit_cfg()
    out = []
    for u in units:
        why, ignored = [], []
        if not u.get("entry_doors"):
            why.append("没有找到户门")
        low = [by[x]["name"] or x for x in u["rooms"] if x in by and by[x]["confidence"] == LOW]
        if low:
            why.append("套内有类别不确定的房间：" + "、".join(low[:4]))
        rs = set(u["rooms"])
        bad = []
        door_fixed, door_carried = False, None
        door_rules_used = []
        for d in v.get("doors", []):
            cd = uconfirm_doors.get(d.get("id"))
            drule = None if cd else udoor_check_rules.get(d.get("id"))
            if cd:
                sides = [{"room": oid_to_rid.get(s, s)} for s in cd["sides"]]
                d_eff = {**d, "sides": sides}
                if any(sd.get("room") in rs for sd in sides) and any(not sd.get("room") for sd in d.get("sides", [])):
                    door_fixed = True
                    door_carried = door_carried or cd.get("carried_from")
            elif drule:
                sides = [{"room": oid_to_rid.get(s, s)} for s in (drule.get("sides") or [])]
                d_eff = {**d, "sides": sides}
                if any(sd.get("room") in rs for sd in sides) and any(not sd.get("room") for sd in d.get("sides", [])):
                    door_rules_used.append(drule)
            else:
                sides = d.get("sides", [])
                d_eff = d
            if not (any(sd.get("room") in rs for sd in sides) and any(not sd.get("room") for sd in sides)):
                continue
            inside = by.get(next(sd["room"] for sd in sides if sd.get("room") in rs), {})
            ig = _door_ignorable(d_eff, inside, cfg, eff_rooms)
            (ignored if ig else bad).append(ig or d["id"])
        if bad:
            why.append(f"套内有 {len(bad)} 樘门的一侧未识别")
        basis = "找到户门，套内房间与门都已识别" if not why else "；".join(why)
        if ignored and not why:
            basis += "（不计一侧未识别的门：" + "、".join(ignored[:3]) + "）"
        out.append({**u, "reliable": not why, "reliable_basis": basis,
                    "_confirmed_doors_used": door_fixed, "_door_carried_from": door_carried,
                    **({"_door_check_rules": door_rules_used} if door_rules_used else {})})
    return out


def room_info(r, uobj, exclude=None, uconfirm_rooms=None, ucheck_rules=None):
    """房间的判定用信息：类别、可信度、洁具、所属户、是否兼起居（用户确认 / 修正 > 核对口径 > 识别）。
    exclude：不参与定类别的房间名（V0.2.1"西厨"：户内另有厨房时不按厨房检查）。"""
    u = uobj.get(r["object_id"]) or {}
    cr = (uconfirm_rooms or {}).get(r.get("object_id"))
    rule = None if (cr or u.get("category")) else (ucheck_rules or {}).get(r.get("object_id"))
    fx = detect_fixtures(r)
    if "fixtures" in u:
        fx = {k: [USER_NOTE] for k in u["fixtures"]}
    if cr:
        plan_cat = cr.get("category") or r.get("category")
        if plan_cat == "起居室":
            plan_cat = "起居室/客厅"
        cat = CATEGORY.get(plan_cat)
        return {"cat": cat, "plan_cat": plan_cat, "conf": HIGH, "conf_basis": "依据你确认的功能分区",
                "combined": False, "fixtures": fx, "unit": u.get("unit") or r.get("unit"),
                "unit_user": "unit" in u, "living_bedroom": u.get("living_bedroom"), "user": bool(u),
                "confirmed": True, "carried_from": cr.get("carried_from"), "user_name": cr.get("name")}
    if rule:
        plan_cat = rule.get("category") or r.get("category")
        if plan_cat == "起居室":
            plan_cat = "起居室/客厅"
        cat = CATEGORY.get(plan_cat)
        return {"cat": cat, "plan_cat": plan_cat, "conf": HIGH, "conf_basis": check_rule_note(rule).strip("（）"),
                "combined": False, "fixtures": fx, "unit": u.get("unit") or r.get("unit"),
                "unit_user": "unit" in u, "living_bedroom": u.get("living_bedroom"), "user": bool(u),
                "confirmed": True, "check_rule": rule, **({"user_name": rule["name"]} if rule.get("name") else {})}
    names = [n for n in (r.get("names") or []) if not (exclude and exclude.search(n))]
    if exclude and names != (r.get("names") or []):
        cats = {CATEGORY[c] for c in (category_of(n) for n in names) if c in CATEGORY}
        cat = next(iter(cats)) if len(cats) == 1 else None
    else:
        cats = {CATEGORY[c] for c in (r.get("categories") or []) if c in CATEGORY}
        cat = CATEGORY.get(r.get("category"))
    conf, conf_basis = r.get("confidence"), r.get("confidence_basis", "")
    combined = len(r.get("names") or []) > 1
    if u.get("category"):
        cat = None if u["category"] == "其他" else u["category"]
        cats, conf, conf_basis, combined = ({cat} if cat else set()), HIGH, USER_NOTE, False
    elif combined and len(cats) >= 2:
        conf, conf_basis = LOW, "面内有多类房间名：" + "/".join(r["names"])
    out = {"cat": cat, "conf": conf, "conf_basis": conf_basis, "combined": combined, "fixtures": fx,
           "unit": u.get("unit") or r.get("unit"), "unit_user": "unit" in u,
           "living_bedroom": u.get("living_bedroom"), "user": bool(u)}
    if r.get("name_status") == AI_STATUS and not u.get("category") and conf == MID:
        ev = ai_evidence(r, cat, fx) if cat else []
        if ev:
            # V0.4.1 修订（第 88 条）：有图上确定性佐证 → 可信度高、正常判定，说明中注明"房间类别为 AI 推断"
            out.update(conf=HIGH, conf_basis=f"{config()['ai_evidence']['note']}（AI：{r.get('category')}；佐证：{'、'.join(ev)}）",
                       ai_evidence=ev, ai_cat=r.get("category"))
        else:
            out["ai_only"], out["cands"], out["ai_cat"] = True, candidates(r), r.get("category")
    if exclude and names != (r.get("names") or []) and not u.get("category"):
        out["note"] = f"户内另有厨房，“{'、'.join(n for n in r['names'] if exclude.search(n))}”不按厨房检查"
    return out


def build_infos(v, uobj, uconfirm_rooms=None, uconfirm_doors=None, ucheck_rules=None):
    """一张平面所有房间的判定用信息。V0.2.1 决定 4：户归组可靠且户内另有"厨房"时，"西厨"不按厨房检查；
    户内没有其他厨房、或户归组不可靠时维持原样（含多类名称的开敞空间可信度为低，不判）。"""
    infos = {r["id"]: room_info(r, uobj, uconfirm_rooms=uconfirm_rooms, ucheck_rules=ucheck_rules) for r in v["rooms"]}
    pat = re.compile(config()["xichu"]["pattern"])
    reliable = {u["id"]: u.get("reliable") for u in effective_units(v, uobj, uconfirm_rooms, uconfirm_doors, ucheck_rules=ucheck_rules)}
    for r in v["rooms"]:
        if (uconfirm_rooms or {}).get(r.get("object_id")) or (ucheck_rules or {}).get(r.get("object_id")):
            continue
        if not any(pat.search(n) for n in (r.get("names") or [r.get("name") or ""])):
            continue
        uid = infos[r["id"]]["unit"]
        others = [x for x in v["rooms"] if x["id"] != r["id"] and infos[x["id"]]["unit"] == uid and infos[x["id"]]["cat"] == "厨房"
                  and not any(pat.search(n) for n in (x.get("names") or [x.get("name") or ""]))]
        if uid and (reliable.get(uid) or infos[r["id"]]["unit_user"]) and others:
            infos[r["id"]] = room_info(r, uobj, exclude=pat, uconfirm_rooms=uconfirm_rooms, ucheck_rules=ucheck_rules)
    return infos


def _location(v, r, name=None):
    from drawing.sheets import floor_text
    fl = v.get("floors") or []
    nm = name or r.get("name") or "未识别房间"
    xs = [p[0] for p in r["outline"]]
    ys = [p[1] for p in r["outline"]]
    parts = [v["title"]] + ([floor_text(fl)] if fl else []) + [f"{nm}（{r['id']}）"]
    return {"view": v["title"], "floors": fl, "rooms": nm, "room_id": r["id"],
            "x": round((min(xs) + max(xs)) / 2), "y": round((min(ys) + max(ys)) / 2), "text": " / ".join(parts)}


# ---------------------------------------------------------------- 面积比较
def tol(limit):
    t = config()["tolerance"]
    return max(t["abs_m2"], t["rel"] * limit)


def compare(area, limit, combined=False):
    """→ ("below" | "near" | "ok" | "combined", 说明)。combined：面积为整个开敞空间（被检查的房间只是其中一部分）。"""
    t = tol(limit)
    if area < limit - t:
        return "below", f"{area:.2f} m² < {limit:g} m²"
    if combined:
        ratio = config()["combined_space_ratio"]
        if area >= ratio * limit:
            return "ok", f"整个开敞空间 {area:.2f} m² ≥ {limit:g} m² 的 {ratio:g} 倍"
        return "combined", f"整个开敞空间 {area:.2f} m²，量不出该房间自身的面积（限值 {limit:g} m²）"
    if area <= limit + t:
        return "near", f"{area:.2f} m² 与限值 {limit:g} m² 之差在 ±{t:.2f} m² 以内，处在量取误差范围内"
    return "ok", f"{area:.2f} m² ≥ {limit:g} m²"


def _check(area, limit, fail_status, cl, what, combined=False):
    res, why = compare(area, limit, combined)
    if res == "below":
        return fail_status, f"{what}：{why}", cl
    if res in ("near", "combined"):
        return UNKNOWN, f"{what}：{why}", cl
    return PASS, f"{what}：{why}", cl


# ---------------------------------------------------------------- 户
def unit_facts(v, infos):
    """每户：可靠与否、卧室数、有无起居室（按修正后的类别）。"""
    out = {}
    for u in v.get("units", []):
        members = [r for r in v["rooms"] if infos[r["id"]]["unit"] == u["id"]]
        out[u["id"]] = {"reliable": u.get("reliable"), "basis": u.get("reliable_basis", ""),
                        "bedrooms": sum(1 for r in members if infos[r["id"]]["cat"] == "卧室"),
                        "living": any(infos[r["id"]]["cat"] == "起居室" for r in members)}
    return out


def living_bedroom(info, units):
    """是否兼起居的卧室：True / False / None（不确定）。所属户可靠、户内没有起居室、只有一间卧室时认定（V0.2）。"""
    if info["living_bedroom"] is not None:
        return bool(info["living_bedroom"]), USER_NOTE
    u = units.get(info["unit"]) if info["unit"] else None
    if u is None:
        return None, "不属于任何识别出的户"
    if not (u["reliable"] or info["unit_user"]):
        return None, f"户归组不可靠（{u['basis']}）"
    if not u["living"] and u["bedrooms"] == 1:
        return True, "所属户没有起居室、只有一间卧室"
    return False, "所属户有起居室" if u["living"] else f"所属户有 {u['bedrooms']} 间卧室"


def unit_type(info, units):
    """厨房所在套型：普通 / 最小 / None（不确定）。"""
    u = units.get(info["unit"]) if info["unit"] else None
    if u is None:
        return None, "不属于任何识别出的户"
    if not (u["reliable"] or info["unit_user"]):
        return None, f"户归组不可靠（{u['basis']}）"
    if u["living"]:
        return "普通", "所属户有起居室"
    return "最小", "所属户没有起居室（按兼起居的卧室处理）"


# ---------------------------------------------------------------- R8
def _cap(status, finding, info):
    """可信度"中"：结论最多为"需核对"。"""
    if info["conf"] == MID and status in (FAIL, SUGGEST):
        return UNKNOWN, f"{finding}（原判：{status}；房间类别为推测——{info['conf_basis']}，结论最多为需核对）"
    if info["conf"] == MID:
        return status, f"{finding}（房间类别为推测——{info['conf_basis']}）"
    return status, finding + ai_note(info)


def judge_room(r, info, units):
    """一间房的 R8 检查 → [(档位, 说明, 条文)]。"""
    lim = config()["limits"]
    A, cat, comb = r["area_m2"], info["cat"], info["combined"]
    out = []
    if cat == "卧室":
        lb, why = living_bedroom(info, units)
        out.append(_check(A, lim["卧室_强制"], FAIL, C_BED, "卧室使用面积", comb))
        if lb:
            out.append(_check(A, lim["兼起居卧室_强制"], FAIL, C_BED, f"兼起居的卧室（{why}）", comb))
            out.append(_check(A, lim["兼起居卧室_推荐"], SUGGEST, C_BED_R, f"兼起居的卧室（{why}）推荐值", comb))
        elif lb is None:
            res, w2 = compare(A, lim["兼起居卧室_强制"], comb)
            if res != "ok" and out[0][0] == PASS:
                out.append((UNKNOWN, f"不能确定是否兼起居（{why}），兼起居的卧室须 ≥ {lim['兼起居卧室_强制']:g} m²：{w2}", C_BED))
        beds = [b for b in detect_beds(r) if b[1] >= config()["bed"]["double_min_width_mm"]]
        if beds and not lb:
            out.append(_check(A, lim["双人卧室_推荐"], SUGGEST, C_BED_R, f"双人卧室（{beds[0][0]}）推荐值", comb))
    elif cat == "起居室":
        out.append(_check(A, lim["起居室_推荐"], SUGGEST, C_LIVING_R, "起居室（厅）使用面积推荐值", comb))
    elif cat == "厨房":
        out.append(_check(A, lim["厨房_强制"], FAIL, C_KITCHEN, "厨房使用面积", comb))
        ut, why = unit_type(info, units)
        if ut == "普通":
            out.append(_check(A, lim["厨房_普通套型_推荐"], SUGGEST, C_KITCHEN_R, f"普通套型的厨房（{why}）推荐值", comb))
        elif ut is None:
            res, w2 = compare(A, lim["厨房_普通套型_推荐"], comb)
            if res != "ok" and out[0][0] == PASS:
                out.append((UNKNOWN, f"不能确定是普通套型还是最小套型（{why}），普通套型的厨房推荐 ≥ "
                                     f"{lim['厨房_普通套型_推荐']:g} m²：{w2}", C_KITCHEN_R))
    elif cat == "卫生间":
        fx = info["fixtures"]
        have = [k for k in ("便器", "洗浴器", "洗面器") if k in fx]
        desc = "、".join(f"{k}（{fx[k][0]}）" for k in FIXTURES if k in fx) or "没有识别到洁具"
        if len(have) == 3:
            out.append(_check(A, lim["卫生间三件_强制"], FAIL, C_BATH, f"便器、洗浴器、洗面器集中配置的卫生间（{desc}）", comb))
        else:
            res, why = compare(A, lim["卫生间三件_强制"], comb)
            if res == "ok":
                out.append((PASS, f"洁具识别不全（识别到：{desc}），使用面积 {why}，即使三件集中也满足", C_BATH))
            else:
                combo = next((c for c in config()["bathroom_combos"] if set(c["fixtures"]) == set(k for k in FIXTURES if k in fx)), None)
                extra = f"；按识别到的组合，GB 50096 第 5.4.2 条要求 ≥ {combo['min_m2']:g} m²" if combo else ""
                cmp_ = f"使用面积 {why}" if res != "below" else f"使用面积 {A:.2f} m² < 2.5 m²"
                out.append((UNKNOWN, f"洁具识别不全（识别到：{desc}），{cmp_}（三件集中时的限值）{extra}，"
                                     f"请核对卫生间的洁具配置", C_BATH))
    return out


R8_CATS = ("卧室", "起居室", "厨房", "卫生间")


def _r8_eval(r, info, units):
    """一间房按 info 的类别做 R8 → (档位, 条文, 说明)；没有可检查的项时为 None。不含可信度封顶。"""
    checks = judge_room(r, info, units)
    if not checks:
        return None
    st = worst(c[0] for c in checks)
    cl = next(c[2] for c in checks if c[0] == st)
    finding = "；".join(c[1] for c in checks if c[0] == st) if st != PASS else "；".join(c[1] for c in checks)
    if info["combined"]:
        finding += f"（面内有多个房间名：{'/'.join(r['names'])}，面积按整个开敞空间计）"
    if r.get("bay_windows_m2"):          # V0.2.1 决定 11：单列的飘窗不计入使用面积
        finding += f"（另有飘窗 {r['bay_windows_m2']:.2f} m² 未计入）"
    if info.get("note"):
        finding += f"（{info['note']}）"
    return st, cl, finding


def run_r8(a, premise):
    ok, why = plan_state(a)
    if not ok:
        return rule_result("R8", "房间使用面积", [item("整体", UNKNOWN, f"平面模型不可用，无法量取房间面积：{why}", brief='平面模型不可用，量不出房间面积', notes=[])])
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    items, low, notes = [], [], []
    for v in _views(a):
        infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
        eff_v = {**v, "units": effective_units(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)}
        units = unit_facts(eff_v, infos)
        for r in v["rooms"]:
            info = infos[r["id"]]
            if r.get("kind") != "房间":
                continue
            if info["conf"] == LOW:
                if info["cat"] or not r.get("name"):
                    low.append(f"{v['title']} {r.get('name') or '未识别'}（{r['id']}，{info['conf_basis']}）")
                continue
            if info.get("ai_only"):
                # V0.4.1：只有 AI 判断的房间，按可能类别集合分别判断（集合中没有本规则检查的类别时不列）
                if not any(c in R8_CATS for c in info["cands"] if c):
                    continue
                base = {**info, "conf": HIGH, "cat": info["cat"] if info["cat"] in R8_CATS else next(c for c in info["cands"] if c in R8_CATS)}
                res = _r8_eval(r, base, units)
                if res is None:
                    continue
                st, cl, finding = res
                original_status = st
                comb, desc = over_candidates(info["cands"], lambda c: (_r8_eval(r, {**base, "cat": c}, units) or (None,))[0] if c in R8_CATS else None)
                st, finding = ai_only_finding(st, finding, comb, desc, info)
                gmin = config()["guessed_min_m2"]
                if st == PASS and r["area_m2"] < gmin:
                    st, finding = UNKNOWN, f"{finding}（面积 {r['area_m2']:.2f} m² < {gmin:g} m²，换成其他类别时可能不满足，不据 AI 判断判未发现问题）"
            else:
                if info["cat"] not in R8_CATS:
                    continue
                res = _r8_eval(r, info, units)
                if res is None:
                    continue
                st, cl, finding = res
                original_status = st
                gmin = config()["guessed_min_m2"]
                if info["conf"] == MID and st == PASS and r["area_m2"] < gmin:
                    # V0.2.1 决定 2：类别为推测时，只有面积 ≥ 5 m²（三类强制限值中最严的一个）才判未发现问题
                    st, finding = UNKNOWN, f"{finding}（房间类别为推测，面积 {r['area_m2']:.2f} m² < {gmin:g} m²，换成其他类别时可能不满足，不据推测判未发现问题）"
                st, finding = _cap(st, finding, info)
            extra_rule = {}
            if info.get("confirmed"):
                if info.get("check_rule"):
                    cr_info = info["check_rule"]
                    finding += check_rule_note(cr_info)
                    up, ubasis = True, "核对口径"
                    extra_rule = check_rule_fields(cr_info)
                else:
                    finding += confirm_note("功能分区", info.get("carried_from"))
                    up, ubasis = True, "功能分区"
            elif info["user"]:
                finding += f"（{USER_NOTE}）"
                up, ubasis = True, None
            else:
                up, ubasis = False, None
            if r.get("boundary_edit"):
                finding += edit_note(r)
                up, ubasis = True, ubasis or "修改的边界"
            name = r.get("name") or info["cat"]
            items.append(item(f"{name}（{r['id']}）{r['area_m2']:.2f} m²", st, finding, cl, _location(v, r), object_id=r["object_id"],
                              category=info["cat"], area_m2=r["area_m2"], confidence=info["conf"], room_id=r["id"],
                              user_provided=up, **({"user_basis": ubasis} if ubasis else {}), **extra_rule,
                              fixtures=sorted(info["fixtures"]) if info["cat"] == "卫生间" else None, **ai_fields(info), brief=area_brief(r, info, units, st)[0], notes=area_brief(r, info, units, st)[1] + room_notes(info, original_status)))
    if low:
        items.append(item("类别不确定的房间", UNKNOWN, f"{len(low)} 间房间类别不确定，未检查：" + "；".join(low[:6]) + ("等" if len(low) > 6 else ""),
                          None, {}, object_id="R8-uncertain", count=len(low), brief=f'{len(low)} 间房间类别不确定，未检查', notes=[]))
    t = config()["tolerance"]
    notes.append(f"面积为平面模型的房间轮廓面积（墙线内围合，外墙窄条计入，单列的飘窗不计）；误差带 ±max({t['abs_m2']:g} m², {t['rel']:.0%})")
    return rule_result("R8", "房间使用面积", items, notes, empty_finding="平面模型中没有可检查的卧室、起居室、厨房、卫生间", empty_brief='未识别出可检查的对象')


# ---------------------------------------------------------------- R11
def nearest_name(room, door):
    """开敞空间中离门最近的房间名（面内房间名文字的位置）。"""
    pts = room.get("name_points") or []
    if not pts:
        return None
    return min(pts, key=lambda q: ((q["x"] - door["x"]) ** 2 + (q["y"] - door["y"]) ** 2, q["name"]))["name"]


def corridor_width(door, room, room_id):
    """门外侧（room 一侧）的 (进深, 沿门洞方向净宽)，单位 m：从门外侧取样点沿门的法线、沿门洞方向两侧量到房间轮廓。读不出时为 None。"""
    from shapely.geometry import LineString, Point, Polygon
    pts = door.get("side_pts") or []
    ids = [sd.get("room") for sd in door.get("sides", [])]
    if len(pts) != 2 or room_id not in ids or not room.get("outline"):
        return None
    i = ids.index(room_id)
    q, o = pts[i], pts[1 - i]
    nx, ny = q[0] - o[0], q[1] - o[1]
    ln = (nx * nx + ny * ny) ** 0.5
    if ln < 1:
        return None
    nx, ny = nx / ln, ny / ln
    poly = Polygon(room["outline"])
    if not poly.contains(Point(q)):
        return None
    probe = config()["r11_corridor"]["probe_mm"]
    p0 = (q[0] + nx * probe, q[1] + ny * probe)             # 门外侧再进去一点，避开门洞两侧墙垛
    if not poly.contains(Point(p0)):
        p0 = q

    def ray(p, dx, dy):
        hit = LineString([p, (p[0] + dx * 50000, p[1] + dy * 50000)]).intersection(poly.exterior)
        if hit.is_empty:
            return None
        return min(Point(p).distance(g) for g in getattr(hit, "geoms", [hit]))
    depth = ray(q, nx, ny)
    left, right = ray(p0, -ny, nx), ray(p0, ny, -nx)
    if depth is None or left is None or right is None:
        return None
    return round((depth + 200) / 1000, 2), round((left + right) / 1000, 2)      # 取样点距墙面 200 mm


def walled_corridor(door, room, room_id, cabinets=()):
    """门外是否为两侧有界的过道（V0.2.3，D4 次卫门）：沿门的法线走两站（门外 probe_mm 与再往里 walled_min_len_mm），
    两站沿门洞方向的净宽都不大于 walled_max_width_m → 该净宽（m）；否则 None。
    cabinets：柜体矩形（V0.2.4，D4 中间户：门外两组柜体之间净宽 1.1 m），柜体也算边界。"""
    from shapely.geometry import LineString, Point, Polygon, box
    from shapely.ops import unary_union
    cfg = config()["r11_corridor"]
    pts = door.get("side_pts") or []
    ids = [sd.get("room") for sd in door.get("sides", [])]
    if len(pts) != 2 or room_id not in ids or not room.get("outline"):
        return None
    i = ids.index(room_id)
    q, o = pts[i], pts[1 - i]
    ln = ((q[0] - o[0]) ** 2 + (q[1] - o[1]) ** 2) ** 0.5
    if ln < 1:
        return None
    nx, ny = (q[0] - o[0]) / ln, (q[1] - o[1]) / ln
    poly = Polygon(room["outline"]).buffer(0)
    near = [box(*c) for c in cabinets if poly.intersects(box(*c))]
    if near:
        poly = poly.difference(unary_union(near)).buffer(0)

    def width(d):
        p0 = (q[0] + nx * d, q[1] + ny * d)
        if not poly.contains(Point(p0)):
            return None
        sides = []
        for dx, dy in ((-ny, nx), (ny, -nx)):
            hit = LineString([p0, (p0[0] + dx * 50000, p0[1] + dy * 50000)]).intersection(poly.boundary)
            if hit.is_empty:
                return None
            sides.append(min(Point(p0).distance(g) for g in getattr(hit, "geoms", [hit])))
        return sum(sides) / 1000
    w = [width(cfg["probe_mm"]), width(cfg["probe_mm"] + cfg["walled_min_len_mm"])]
    if None in w or max(w) > cfg["walled_max_width_m"] + 0.005:
        return None
    return round(max(w), 2)


def _r11_pair(d, bi, oi, ro, rb, other, v, cfg, presentation=None):
    """一樘卫生间门按两侧房间的类别做 R11 → (档位, 说明, 条文)。不含可信度封顶。"""
    brief = "卫生间门位置待核"
    ocats = {CATEGORY[c] for c in (ro.get("categories") or []) if c in CATEGORY} if oi["combined"] else {oi["cat"]}
    toilet = "便器" in bi["fixtures"]
    near = nearest_name(ro, d) if oi["combined"] else None
    ncat = CATEGORY.get(category_of(near)) if near else None
    if near and ncat is None and cfg.get("r11_dining_as_living") and category_of(near) == "餐厅":
        ncat = "起居室"                                    # V0.2.1 决定 5：最靠近"餐厅"视同起居室（厅）
    if oi["combined"] and ncat in ("厨房", "起居室"):       # 开敞空间：门最靠近的房间名是厨房 / 起居室时按它判（说明中注明）
        ocats, oi = {ncat}, {**oi, "combined": False}
        where = f"（开敞空间{'/'.join(ro['names'])}中，门最靠近“{near}”）"
    elif oi.get("confirmed") and oi.get("plan_cat") == "餐厅" and "起居室" not in ocats:
        ocats, where = {"起居室"}, "（门直接开向餐厅，视同起居室（厅））"
    else:
        where = ""
    if "厨房" in ocats:
        brief = "卫生间门直接开在厨房内"
        if oi["combined"]:
            brief = "门开向含厨房的开敞空间"
            st, f, cl = UNKNOWN, (f"门开向含厨房的开敞空间（{'/'.join(ro['names'])}），门最靠近“{near}”，"
                                  f"可能不在厨房一侧，请核对"), C_BATH
        elif toilet:
            st, f, cl = FAIL, f"布置便器的卫生间（{bi['fixtures']['便器'][0]}）的门直接开在厨房内{where}", C_BATH
        else:
            st, f, cl = UNKNOWN, f"卫生间的门直接开在厨房内{where}，未识别到便器，请核对卫生间是否布置便器", C_BATH
    elif "起居室" in ocats:
        if oi["combined"]:
            brief = "门开向含起居室的开敞空间"
            st, f, cl = UNKNOWN, (f"门开向含起居室（厅）的开敞空间（{'/'.join(ro['names'])}），门最靠近“{near}”，"
                                  f"可能经玄关、过道进入，请核对是否直接开向起居室（厅）"), C_BATH_DOOR_R
        else:
            cw = corridor_width(d, ro, other)
            lim = cfg["r11_corridor"]["max_width_m"]
            if cw is not None and min(cw) <= lim + 0.005:      # V0.2.1 决定 10：门开在起居室中的过道式区域（不大于 1.5 m，含等于）
                brief = "门开在起居室过道区"
                st, f, cl = UNKNOWN, (f"门开在起居室中的过道式区域（门外进深 {cw[0]:.2f} m、沿门洞方向净宽 {cw[1]:.2f} m，"
                                      f"不大于 {lim:g} m）{where}，请核对是否直接开向起居室（厅）"), C_BATH_DOOR_R
            elif (wc := walled_corridor(d, ro, other, v.get("cabinets") or [])) is not None:      # V0.2.3：两侧有界的过道（D4 次卫门净宽 1.1–1.8 m）
                brief = "门经过道进入"
                st, f, cl = UNKNOWN, (f"门开在两侧有墙或柜体的过道内（净宽约 {wc:.2f} m）{where}，"
                                      f"经过道进入，请核对是否直接开向起居室（厅）"), C_BATH_DOOR_R
            else:
                brief = "卫生间门直接开向起居室"
                st, f, cl = SUGGEST, f"无前室的卫生间的门直接开向起居室（厅）{where}", C_BATH_DOOR_R
    else:
        st, f, cl = PASS, f"门开向{ro.get('name') or oi.get('plan_cat') or oi['cat'] or '其他房间'}，不是厨房或起居室（厅）", C_BATH_DOOR_R
    if presentation is not None:
        presentation["brief"] = brief
    return st, f, cl


def run_r11(a, premise):
    ok, why = plan_state(a)
    if not ok:
        return rule_result("R11", "卫生间门的位置", [item("整体", UNKNOWN, f"平面模型不可用，无法确定门两侧的房间：{why}", brief='平面模型不可用，门两侧房间不明', notes=[])])
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    udoor_rules = (a.get("user") or {}).get("door_check_rules") or {}
    items, skipped = [], []
    cfg = config()
    for v in _views(a):
        rooms = {r["id"]: r for r in v["rooms"]}
        oid_to_rid = {r["object_id"]: r["id"] for r in v["rooms"] if r.get("object_id")}
        infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
        for d in v.get("doors", []):
            cd = uc_doors.get(d["id"])
            drule = None if cd else udoor_rules.get(d["id"])
            if cd:
                ids = [oid_to_rid.get(s, s) for s in cd["sides"]]
                orig_ids = [sd.get("room") for sd in d.get("sides", [])]
                orig_pts = d.get("side_pts") or []
                if len(orig_ids) == 2 and len(orig_pts) == 2 and set(ids) == set(orig_ids):
                    pts_eff = [orig_pts[orig_ids.index(rid)] for rid in ids]
                else:
                    pts_eff = []
                d_eff = {**d, "sides": [{"room": ids[0]}, {"room": ids[1]}], "side_pts": pts_eff}
            elif drule:
                ids = [oid_to_rid.get(s, s) for s in (drule.get("sides") or [])]
                orig_ids = [sd.get("room") for sd in d.get("sides", [])]
                orig_pts = d.get("side_pts") or []
                if len(orig_ids) == 2 and len(orig_pts) == 2 and set(ids) == set(orig_ids):
                    pts_eff = [orig_pts[orig_ids.index(rid)] for rid in ids]
                else:
                    pts_eff = []
                d_eff = {**d, "sides": [{"room": ids[0]}, {"room": ids[1]}], "side_pts": pts_eff}
            else:
                ids = [sd.get("room") for sd in d.get("sides", [])]
                d_eff = d
            baths = [x for x in ids if x in infos and infos[x]["cat"] == "卫生间" and infos[x]["conf"] != LOW
                     and not infos[x]["combined"]]
            if not baths:
                continue
            b = baths[0]
            other = next((x for x in ids if x != b), None) if len(ids) == 2 else None
            if other is None or (other not in infos and other not in ("室外", "柜体", "阳台/平台")):
                skipped.append(f"{v['title']} {rooms[b].get('name')}（{rooms[b]['id']}）的门另一侧未识别")
                continue
            if other in ("室外", "柜体", "阳台/平台"):
                continue
            oi = infos[other]
            if drule and drule.get("target") == "识别房间":
                ro = rooms[other]
                if not oi["cat"] and not ro.get("category") and not ro.get("name"):
                    skipped.append(f"{v['title']} {rooms[b].get('name')}（{rooms[b]['id']}）的门另一侧类别不确定")
                    continue
                if oi["conf"] == LOW:
                    oi = {**oi, "conf": HIGH, "conf_basis": door_check_rule_note(drule).strip("（）")}
            elif oi["conf"] == LOW:
                skipped.append(f"{v['title']} {rooms[b].get('name')}（{rooms[b]['id']}）的门另一侧类别不确定")
                continue
            bi, ro, rb = infos[b], rooms[other], rooms[b]
            sides = f"{rb.get('name') or bi['cat']} ↔ {ro.get('name') or oi.get('plan_cat') or oi['cat']}"
            presentation = {}
            st, f, cl = _r11_pair(d_eff, bi, oi, ro, rb, other, v, cfg, presentation)
            brief = presentation["brief"]
            original_status = st
            ai_side = [x for x in (bi, oi) if x.get("ai_only")]
            if ai_side:
                # V0.4.1：门一侧或两侧房间只有 AI 判断，按两侧可能类别的组合分别判断
                bc = bi["cands"] if bi.get("ai_only") else [bi["cat"]]
                oc = oi["cands"] if oi.get("ai_only") else [oi["cat"]]
                outs, parts = [], []
                for x, y in product(bc, oc):
                    if x is None or y is None:
                        outs.append(UNKNOWN)
                        parts.append(f"{cand_text(x)} ↔ {cand_text(y)} → 无法判断")
                    elif x != "卫生间":
                        outs.append(None)
                        parts.append(f"{x} ↔ {y} → 不适用")
                    else:
                        o2 = {**oi, "cat": y} if oi.get("ai_only") else oi
                        r2 = _r11_pair(d_eff, {**bi, "cat": x}, o2, ro, rb, other, v, cfg)[0]
                        outs.append(r2)
                        parts.append(f"{x} ↔ {y} → {r2}")
                desc = "；".join(parts)
                if st == PASS and all(o in (None, PASS) for o in outs):
                    f = f"{f}（{AI_ONLY_OK}：{desc}）"
                else:
                    orig = f"原判：{st}；" if st != UNKNOWN else ""
                    f, st = f"{f}（{orig}门一侧房间类别只有 AI 判断，可能的类别组合：{desc}；结论为需核对）", UNKNOWN
            conf = MID if MID in (bi["conf"], oi["conf"]) else HIGH
            rule_mid = [x for x in (bi, oi) if x["conf"] == MID and not x.get("ai_only")]
            info = {"conf": MID if rule_mid else HIGH, "conf_basis": "；".join(x["conf_basis"] for x in rule_mid)}
            st, f = _cap(st, f, info)
            f += ai_note(bi, oi)
            extra_rule = {}
            if cd:
                f += confirm_note("门的两侧", cd.get("carried_from"))
                up, ubasis = True, "门的两侧"
            elif drule:
                user_conf = [x for x in (bi, oi) if x.get("confirmed") and not x.get("check_rule")]
                rule_conf = [x["check_rule"] for x in (bi, oi) if x.get("check_rule")]
                if user_conf:
                    cf = next((x.get("carried_from") for x in user_conf if x.get("carried_from")), None)
                    f += confirm_note("功能分区", cf)
                    seen_rids = set()
                    for rc in rule_conf:
                        rid_k = rc.get("rule_id")
                        if rid_k not in seen_rids:
                            seen_rids.add(rid_k)
                            f += check_rule_note(rc)
                    f += door_check_rule_note(drule)
                    up, ubasis = True, "功能分区"
                else:
                    seen_rids = set()
                    for rc in rule_conf:
                        rid_k = rc.get("rule_id")
                        if rid_k not in seen_rids:
                            seen_rids.add(rid_k)
                            f += check_rule_note(rc)
                    f += door_check_rule_note(drule)
                    up, ubasis = True, "核对口径"
                    extra_rule = check_rule_fields(drule)
            elif bi.get("confirmed") or oi.get("confirmed"):
                user_conf = [x for x in (bi, oi) if x.get("confirmed") and not x.get("check_rule")]
                rule_conf = [x["check_rule"] for x in (bi, oi) if x.get("check_rule")]
                if user_conf:
                    cf = next((x.get("carried_from") for x in user_conf if x.get("carried_from")), None)
                    f += confirm_note("功能分区", cf)
                    seen_rids = set()
                    for rc in rule_conf:
                        rid_k = rc.get("rule_id")
                        if rid_k not in seen_rids:
                            seen_rids.add(rid_k)
                            f += check_rule_note(rc)
                    up, ubasis = True, "功能分区"
                else:
                    cr_info = rule_conf[0]
                    seen_rids = set()
                    for rc in rule_conf:
                        rid_k = rc.get("rule_id")
                        if rid_k not in seen_rids:
                            seen_rids.add(rid_k)
                            f += check_rule_note(rc)
                    up, ubasis = True, "核对口径"
                    extra_rule = check_rule_fields(cr_info)
            elif bi["user"] or oi["user"]:
                f += f"（{USER_NOTE}）"
                up, ubasis = True, None
            else:
                up, ubasis = False, None
            if rb.get("boundary_edit") or ro.get("boundary_edit"):
                f += edit_note(rb, ro)
                up, ubasis = True, ubasis or "修改的边界"
            loc = _location(v, rb, sides)
            loc.update(x=d["x"], y=d["y"])
            items.append(item(f"卫生间门（{sides}）", st, f, cl, loc, object_id=f"r11-{d['id']}", door_id=d["id"],
                              rooms=[b, other], confidence=conf, user_provided=up,
                              **({"user_basis": ubasis} if ubasis else {}), **extra_rule, **ai_fields(bi, oi), brief=brief, notes=room_notes(info, original_status) + room_notes(bi) + room_notes(oi)))
    if skipped:
        items.append(item("另一侧未识别的卫生间门", UNKNOWN, f"{len(skipped)} 樘卫生间门的另一侧未识别或类别不确定，未检查："
                          + "；".join(skipped[:6]) + ("等" if len(skipped) > 6 else ""), None, {}, object_id="R11-uncertain", count=len(skipped), brief=f'{len(skipped)} 樘卫生间门另一侧不明', notes=[]))
    return rule_result("R11", "卫生间门的位置", items, ["门两侧房间取自平面模型；经过道、前室、卧室进入卫生间的不算开向起居室（厅）或厨房"],
                       empty_finding="平面模型中没有识别出卫生间的门", empty_brief='未识别出可检查的对象')


# ---------------------------------------------------------------- 图纸概况（不判定）
def _unit_type_text(cats):
    n = {k: sum(1 for c in cats if c == k) for k in ("卧室", "起居室", "厨房", "卫生间")}
    return f"{n['卧室']}室{n['起居室']}厅{n['厨房']}厨{n['卫生间']}卫"


def overview(a):
    """图纸概况（V0.2，不判定，只汇总）：平面视图与楼层、每层户数与户型、各户房间清单与面积、门窗数量、类别不确定的房间数。每项标明可信度。"""
    plan = a.get("plan") or {}
    ok, why = plan_state(a)
    dwt = (a.get("tables") or {}).get("door_window", [])
    out = {"available": ok, "reason": why, "plan_status": plan.get("status"), "plan_seconds": plan.get("seconds"),
           "door_window_table": {"found": bool(dwt), "readable": any(t["status"] == "读出" for t in dwt),
                                 "codes": sum(len(t["rows"]) for t in dwt), "titles": sorted({t["title"] for t in dwt})},
           "ai": plan.get("ai") or {}, "views": [], "doors_total": len((a.get("doors") or {}).get("doors", [])),
           "note": "图纸概况只汇总平面模型的识别结果，不作判定；可信度：高 = 图上文字或几何直接得出，中 = 推测，低 = 不确定"}
    if not plan.get("views"):
        return out
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    udoor_rules = (a.get("user") or {}).get("door_check_rules") or {}
    for v in plan["views"]:
        infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
        rooms = [r for r in v["rooms"] if r.get("kind") == "房间" or r.get("kind") in ("楼梯间", "电梯井")]
        units = []
        from drawing.rules.r_batch2 import unit_area, unit_table_area
        for u in effective_units(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules, udoor_check_rules=udoor_rules or None):
            members = [r for r in v["rooms"] if infos[r["id"]]["unit"] == u["id"]]
            units.append({"id": u["id"], "type": _unit_type_text([infos[r["id"]]["cat"] for r in members]),
                          "confidence": MID if u.get("reliable") else LOW, "basis": u.get("reliable_basis", ""),
                          "area_m2": unit_area(members, infos)[0],                    # 套内使用面积（R10 口径：不含阳台、管井，10/30）
                          "table_area_m2": unit_table_area(a, members),        # 面积表数值（V0.2.3，供对照；没有面积表或对不上户型时为 null）
                          "rooms": [{"id": r["id"], "object_id": r["object_id"],
                                     "name": infos[r["id"]].get("user_name") or r.get("name") or "未识别",
                                     "category": infos[r["id"]]["cat"] or infos[r["id"]].get("plan_cat") or r.get("category"),
                                     "area_m2": r["area_m2"], "confidence": infos[r["id"]]["conf"]} for r in members]})
        out["views"].append({"title": v["title"], "floors": v.get("floors") or [], "status": v.get("status"), "reason": v.get("reason", ""),
                             "view_confidence": HIGH if v["title"] and not v["title"].startswith("（全图") else MID,
                             "units": units, "unit_count": len(units), "rooms": len(rooms),
                             "doors": len(v.get("doors", [])), "windows": v.get("window_blocks", 0),
                             "uncertain_rooms": sum(1 for r in rooms if infos[r["id"]]["conf"] == LOW),
                             "public_rooms": [{"id": r["id"], "name": infos[r["id"]].get("user_name") or r.get("name") or "未识别",
                                               "area_m2": r["area_m2"], "confidence": infos[r["id"]]["conf"]}
                                              for r in rooms if not infos[r["id"]]["unit"]]})
    return out


def stats(a):
    """开发集报告用：洁具、床识别数量（按房间计）。"""
    c = {k: 0 for k in FIXTURES}
    c.update(bathrooms=0, bedrooms=0, beds=0, double_beds=0)
    for v in _views(a):
        for r in v["rooms"]:
            cat = CATEGORY.get(r.get("category"))
            if cat == "卫生间":
                c["bathrooms"] += 1
                for k in detect_fixtures(r):
                    c[k] += 1
            elif cat == "卧室":
                c["bedrooms"] += 1
                beds = detect_beds(r)
                c["beds"] += bool(beds)
                c["double_beds"] += any(b[1] >= config()["bed"]["double_min_width_mm"] for b in beds)
    return c

