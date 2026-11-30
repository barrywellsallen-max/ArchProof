# -*- coding: utf-8 -*-
"""V0.2 第二次交付（10/30）：R9 卧室短边净宽、R10 套型，以及"图纸一致性"——R12 图上面积标注与图形是否一致、门窗表核对。

- R9、R10 是规范规则，计入规则结论与问题清单；可信度规则同 R8（中 → 最多需核对；低 → 不判，只汇总）。
- R12 与门窗表核对是图纸自身的一致性检查，没有条文：结果单列为 consistency（不计入规范问题数与四档汇总），有出入的一律"需核对"；
  图中没有可对账的内容时为"不适用"，读不出表格结构时如实说明。
数据：平面模型（analysis["plan"]）与表格（analysis["tables"]，drawing/extract/tables.py）。
"""
import re
from collections import Counter, defaultdict
from itertools import product
from statistics import median

from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from drawing.plan.ai.categories import category_of
from drawing.rules.common import (FAIL, NOT_APPLICABLE, PASS, SUGGEST, UNKNOWN, attach_refs, clause, item, rule_result)
from drawing.rules.r_rooms import (HIGH, LOW, MID, USER_NOTE, _cap, _location, _views, ai_fields, ai_note, ai_only_finding, build_infos, cand_text,
                                   check_rule_fields, check_rule_note, compare, config, confirm_note, edit_note, effective_units, over_candidates, plan_state)

C_R9 = clause("GB 55038", "4.1.1")
C_R10 = clause("GB 55038", "2.2.5")
C_R10_R = clause("GB 50096", "5.1.2")


# ---------------------------------------------------------------- R9 卧室短边净宽
def short_side(r):
    """→ (外接矩形短边 m, 是否矩形, 面积 / 外接矩形面积)。扣除并入的外墙窄条。"""
    poly = Polygon(r["outline"]).buffer(0)
    if r.get("strip_outlines"):
        poly = poly.difference(unary_union([Polygon(x).buffer(5) for x in r["strip_outlines"]])).buffer(0)
        if poly.geom_type == "MultiPolygon":
            poly = max(poly.geoms, key=lambda g: g.area)
    mrr = poly.minimum_rotated_rectangle
    xs = list(mrr.exterior.coords)
    a = Point(xs[0]).distance(Point(xs[1]))
    b = Point(xs[1]).distance(Point(xs[2]))
    ratio = poly.area / mrr.area if mrr.area else 0
    return round(min(a, b) / 1000, 3), ratio >= config()["r9"]["rect_ratio"], ratio


def _r9_eval(r, info, lim, tol):
    """一间卧室的短边判定 → (短边 m, 档位, 说明)。不含可信度封顶。"""
    short, rect, ratio = short_side(r)
    strip = "（已扣除并入的外墙窄条）" if r.get("strip_outlines") else ""
    if r.get("outlines"):
        # 跨墙合并的房间由两块组成（第 43 条 A），短边净宽没有唯一量法，一律判需核对
        return short, UNKNOWN, f"这间房由隔墙的 {len(r['outlines'])} 块合并而成，短边净宽没有唯一量法（较大一块外接矩形短边 {short:.2f} m），请核对" + strip
    if short < lim - tol:
        st, f = FAIL, f"短边净宽 {short:.2f} m < {lim:.2f} m" + ("" if rect else f"（非矩形房间，最小外接矩形的短边都小于限值）") + strip
    elif info["combined"]:
        st, f = UNKNOWN, (f"面内有多个房间名（{'/'.join(r['names'])}），外接矩形短边 {short:.2f} m，量不出卧室自身的短边净宽" + strip)
    elif not rect:
        st, f = UNKNOWN, (f"非矩形房间（面积为最小外接矩形的 {ratio:.0%}），短边净宽没有唯一量法；外接矩形短边 {short:.2f} m" + strip)
    elif abs(short - lim) <= tol:
        st, f = UNKNOWN, f"短边净宽 {short:.2f} m 与 {lim:.2f} m 之差在 ±{tol * 1000:.0f} mm 以内，处在量取误差范围内" + strip
    else:
        st, f = PASS, f"短边净宽 {short:.2f} m ≥ {lim:.2f} m" + strip
    return short, st, f


def run_r9(a, premise):
    ok, why = plan_state(a)
    if not ok:
        return rule_result("R9", "卧室短边净宽", [item("整体", UNKNOWN, f"平面模型不可用，无法量取卧室短边：{why}")])
    cfg = config()["r9"]
    lim, tol = cfg["min_m"], cfg["tol_m"]
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    items, low = [], []
    for v in _views(a):
        infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
        for r in v["rooms"]:
            info = infos[r["id"]]
            ai_only = bool(info.get("ai_only")) and "卧室" in info["cands"] and r.get("kind") == "房间"
            if not ai_only and (r.get("kind") != "房间" or info["cat"] != "卧室"):
                if info["conf"] == LOW and r.get("kind") == "房间" and not r.get("name"):
                    low.append(f"{v['title']} 未识别（{r['id']}）")
                continue
            if info["conf"] == LOW:
                low.append(f"{v['title']} {r.get('name')}（{r['id']}，{info['conf_basis']}）")
                continue
            short, st, f = _r9_eval(r, info, lim, tol)
            if ai_only:
                # V0.4.1：只有 AI 判断的房间，按可能类别集合分别判断（只有卧室适用 R9）
                comb, desc = over_candidates(info["cands"], lambda c: st if c == "卧室" else None)
                st, f = ai_only_finding(st, f, comb, desc, info)
            else:
                st, f = _cap(st, f, info)
            extra_rule = {}
            if info.get("confirmed"):
                if info.get("check_rule"):
                    cr_info = info["check_rule"]
                    f += check_rule_note(cr_info)
                    up, ubasis = True, "核对口径"
                    extra_rule = check_rule_fields(cr_info)
                else:
                    f += confirm_note("功能分区", info.get("carried_from"))
                    up, ubasis = True, "功能分区"
            elif info["user"]:
                f += f"（{USER_NOTE}）"
                up, ubasis = True, None
            else:
                up, ubasis = False, None
            if r.get("boundary_edit"):
                f += edit_note(r)
                up, ubasis = True, ubasis or "修改的边界"
            items.append(item(f"{r.get('name') or '卧室'}（{r['id']}）短边 {short:.2f} m", st, f, C_R9, _location(v, r),
                              object_id=r["object_id"], room_id=r["id"], short_m=short, confidence=info["conf"],
                              user_provided=up, **({"user_basis": ubasis} if ubasis else {}), **extra_rule, **ai_fields(info)))
    if low:
        items.append(item("类别不确定的房间", UNKNOWN, f"{len(low)} 间房间类别不确定，未检查：" + "；".join(low[:6]) + ("等" if len(low) > 6 else ""),
                          None, {}, object_id="R9-uncertain", count=len(low)))
    return rule_result("R9", "卧室短边净宽", items, ["短边净宽取房间轮廓（墙线内）的最小外接矩形短边；非矩形房间判需核对"],
                       empty_finding="平面模型中没有可检查的卧室")


# ---------------------------------------------------------------- R10 套型
def unit_rooms(v, infos, uid):
    return [r for r in v["rooms"] if infos[r["id"]]["unit"] == uid]


def _room_cat_for_area(r, infos=None):
    if infos and r.get("id") in infos and infos[r["id"]].get("confirmed"):
        return infos[r["id"]].get("plan_cat") or infos[r["id"]].get("cat")
    if r.get("confirmed"):
        return r.get("category")
    return category_of(r.get("name"))


def unit_area(rooms, infos=None):
    """套内使用面积：户内房间面积之和，不含阳台、管井、室外（飘窗本来就不计入房间面积）。"""
    ex = set(config()["r10"]["exclude_categories"])
    inc = [r for r in rooms if _room_cat_for_area(r, infos) not in ex]
    return round(sum(r["area_m2"] for r in inc), 2), [r for r in rooms if r not in inc]


def area_line_check(v, rooms_of_unit):
    """套型面积线核对户归组：→ {户编号: 说明}（不一致的才列）。房间按代表点归入包含它的最小面积线。"""
    outs = [(Polygon(x["outline"]).buffer(0), x) for x in v.get("area_outlines", [])]
    if not outs:
        return {}
    outs.sort(key=lambda t: t[0].area)

    def line_of(r):
        pt = Polygon(r["outline"]).representative_point()
        return next((i for i, (p, _) in enumerate(outs) if p.contains(pt)), None)
    owner = defaultdict(set)
    res = {}
    for uid, rooms in rooms_of_unit.items():
        ids = {line_of(r) for r in rooms}
        for i in ids:
            owner[i].add(uid)
        if None in ids:
            res[uid] = "有房间不在任何套型面积线内"
        elif len(ids) > 1:
            res[uid] = f"房间分属 {len(ids)} 条套型面积线"
    for i, us in owner.items():
        if i is not None and len(us) > 1:
            for uid in us:
                res.setdefault(uid, f"同一条套型面积线（{outs[i][1]['area_m2']} m²）内有 {len(us)} 户")
    return res


R10_MAX_COMBOS = 64


def _r10_judge(cats, u, rooms, area, excluded, cfg, premise):
    """一户按给定的房间类别集合做 R10 → (档位, 说明, 条文, 是否为跨层提示)；没有卧室也没有起居室（不是住宅套型）时为 None。不含可信度封顶。"""
    living = "起居室" in cats
    kind = "普通套型" if living else "最小套型（没有起居室，按兼起居的卧室处理）"
    only_living = living and "卧室" not in cats       # V0.2.2：有起居室、没有卧室（D2 A 户型"一房"）：可能是兼起居的最小套型
    if "卧室" not in cats and not living:
        return None
    missing = [x for x in ("厨房", "卫生间") if x not in cats]
    checks = []
    # V0.2.2：套内楼梯或户门通向楼梯，户可能跨层（D3 二层本层没有厨房），一张平面上的缺项与面积都不能代表整户
    floors_apart = getattr(premise, "stair_type", "") == "套内" or any("楼梯" in str(e.get("to") or "") for e in u.get("entry_doors", []))
    if floors_apart and (missing or not living):
        return (UNKNOWN, f"户可能跨层（套内楼梯或户门通向楼梯），这张平面上{'没有' + '、'.join(missing) if missing else '没有起居室'}，"
                         f"套内面积 {area:.2f} m² 也只是这一层，请结合其他楼层核对", C_R10, True)
    if missing:
        checks.append((FAIL, f"套内没有{'、'.join(missing)}（每套住宅应有卧室、起居室、厨房和卫生间等基本功能空间）", C_R10))
    limit = cfg["normal_min_m2"] if living and not only_living else cfg["minimal_min_m2"]
    res, w = compare(area, limit)
    ex = f"（不含{'、'.join(r.get('name') or '' for r in excluded)}）" if excluded else ""
    strips = round(sum(r.get("strips_m2") or 0 for r in rooms if r not in excluded), 2)
    if strips and res == "ok" and compare(area - strips, limit)[0] != "ok":
        # V0.2.3：并入的外墙窄条可能不是使用面积（D2 B 户型窗外带空调符号的 1.22 m²），不计时不满足限值，不能判未发现问题
        res, w = "near", (f"{area:.2f} m² 含并入的外墙窄条 {strips:.2f} m²，不计窄条时 {area - strips:.2f} m² < {limit:g} m²，"
                          f"请核对窄条是否计入使用面积")
    if only_living:
        kind = "户内有起居室、没有卧室的套型"
        if res == "ok" and area <= cfg["normal_min_m2"] + _tol(cfg["normal_min_m2"]):
            res, w = "near", (f"{area:.2f} m²：按兼起居的最小套型（{cfg['minimal_min_m2']:g} m²）满足，按普通套型（{cfg['normal_min_m2']:g} m²）"
                              f"不满足，图上没有卧室，请核对套型")
    if res == "below":
        checks.append((SUGGEST, f"{kind}套内使用面积 {w}{ex}", C_R10_R))
    elif res == "near":
        checks.append((UNKNOWN, f"{kind}套内使用面积 {w}{ex}", C_R10_R))
    else:
        checks.append((PASS, f"{kind}套内使用面积 {w}{ex}", C_R10_R))
    st = max((c[0] for c in checks), key=lambda s: {FAIL: 3, UNKNOWN: 2, SUGGEST: 1, PASS: 0}[s])
    cl = next(c[2] for c in checks if c[0] == st)
    f = "；".join(c[1] for c in checks if c[0] == st) if st != PASS else "；".join(c[1] for c in checks)
    if floors_apart and st == SUGGEST:
        f, st = f"{f}（户可能跨层，这只是一层的面积，请结合其他楼层核对）", UNKNOWN
    return st, f, cl, False


def run_r10(a, premise):
    ok, why = plan_state(a)
    if not ok:
        return rule_result("R10", "套型", [item("整体", UNKNOWN, f"平面模型不可用，无法确定套型：{why}")])
    cfg = config()["r10"]
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    udoor_rules = (a.get("user") or {}).get("door_check_rules") or {}
    items, skipped = [], []
    for v in _views(a):
        infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
        rooms_of = {u["id"]: unit_rooms(v, infos, u["id"]) for u in v.get("units", [])}
        line_bad = area_line_check(v, rooms_of)
        for u in effective_units(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules, udoor_check_rules=udoor_rules or None):
            rooms = rooms_of[u["id"]]
            user = any(infos[r["id"]]["unit_user"] for r in rooms)
            conf_rooms = [infos[r["id"]] for r in rooms if infos[r["id"]].get("confirmed")]
            door_fixed = bool(u.get("_confirmed_doors_used"))
            door_rules_u = u.get("_door_check_rules") or []
            if not (u.get("reliable") or user):
                skipped.append(f"{v['title']} {u['id']}（{u.get('reliable_basis', '')}）")
                continue
            cats = {infos[r["id"]]["cat"] for r in rooms}
            area, excluded = unit_area(rooms, infos)
            head = f"{u['id']}（{'、'.join(sorted(c for c in cats if c)) or '房间类别不明'}）套内 {area:.2f} m²"
            loc = {"view": v["title"], "floors": v.get("floors") or [], "rooms": u["id"],
                   "text": " / ".join(x for x in (v["title"], u["id"]) if x)}
            if rooms:
                c = unary_union([Polygon(r["outline"]).buffer(0) for r in rooms]).centroid
                loc.update(x=round(c.x), y=round(c.y))
            extra = dict(object_id=u.get("object_id") or f"unit-{v['index']}-{u['id']}", unit_id=u["id"], area_m2=area,
                         rooms=[r["id"] for r in rooms])
            if u["id"] in line_bad:
                items.append(item(head, UNKNOWN, f"户归组与套型面积线不一致：{line_bad[u['id']]}，请核对这一户包含哪些房间", C_R10, loc, **extra))
                continue
            ai_rooms = [r for r in rooms if infos[r["id"]].get("ai_only")]
            res0 = _r10_judge(cats, u, rooms, area, excluded, cfg, premise)
            if ai_rooms:
                # V0.4.1：套内有只有 AI 判断的房间，按这些房间的可能类别组合分别判断，全部未发现问题（或不判）才采用
                fixed = [infos[r["id"]]["cat"] for r in rooms if not infos[r["id"]].get("ai_only")]
                combos = list(product(*[infos[r["id"]]["cands"] for r in ai_rooms]))
                outs = []
                for cb in combos[:R10_MAX_COMBOS]:
                    if None in cb:
                        outs.append(UNKNOWN)
                        continue
                    rj = _r10_judge(set(fixed) | set(cb), u, rooms, area, excluded, cfg, premise)
                    outs.append(None if rj is None else rj[0])
                if len(combos) > R10_MAX_COMBOS:
                    outs.append(UNKNOWN)
                if res0 is None and all(o is None for o in outs):
                    continue
                st, f, cl, early = res0 if res0 is not None else (PASS, "按 AI 给出的类别不是住宅套型", C_R10, False)
                desc = "；".join(f"{r.get('name') or r['id']}：{'/'.join(cand_text(c) for c in infos[r['id']]['cands'])}" for r in ai_rooms[:4])
                if all(o in (None, PASS) for o in outs) and st == PASS:
                    f = f"{f}（套内房间类别有的只有 AI 判断，按可能的类别分别判断结论一致：{desc}）"
                else:
                    orig = f"原判：{st}；" if st != UNKNOWN else ""
                    f, st = f"{f}（{orig}套内有类别只有 AI 判断的房间，可能的类别（{desc}）下结论不一致或无法判断，结论为需核对）", UNKNOWN
            else:
                if res0 is None:
                    continue                                   # 没有卧室也没有起居室：不是住宅套型，不判
                st, f, cl, early = res0
            mids = [r for r in rooms if infos[r["id"]]["conf"] == MID]
            if mids and st in (FAIL, SUGGEST):
                f, st = f"{f}（原判：{st}；套内有类别为推测的房间：{'、'.join(r.get('name') or r['id'] for r in mids[:3])}，结论最多为需核对）", UNKNOWN
            f += ai_note(*[infos[r["id"]] for r in rooms])
            up, ubasis = user, None
            extra_rule = {}
            user_conf_rooms = [x for x in conf_rooms if not x.get("check_rule")]
            rule_conf_rooms = [x for x in conf_rooms if x.get("check_rule")]
            if user_conf_rooms or door_fixed:
                ubasis = "功能分区" if user_conf_rooms else "门的两侧"
                cf = next((x.get("carried_from") for x in user_conf_rooms if x.get("carried_from")), None) if user_conf_rooms else u.get("_door_carried_from")
                up = True
                if not early:
                    f += confirm_note(ubasis, cf)
                    if rule_conf_rooms:
                        seen_rids = set()
                        for x in rule_conf_rooms:
                            rid_k = x["check_rule"].get("rule_id")
                            if rid_k not in seen_rids:
                                seen_rids.add(rid_k)
                                f += check_rule_note(x["check_rule"])
                    if door_rules_u:
                        from drawing.rules.r_rooms import door_check_rule_note
                        seen_drids = set()
                        for dr in door_rules_u:
                            rid_k = dr.get("rule_id")
                            if rid_k not in seen_drids:
                                seen_drids.add(rid_k)
                                f += door_check_rule_note(dr)
            elif rule_conf_rooms or door_rules_u:
                ubasis = "核对口径"
                up = True
                first_rule = rule_conf_rooms[0]["check_rule"] if rule_conf_rooms else door_rules_u[0]
                extra_rule = check_rule_fields(first_rule)
                if not early:
                    seen_rids = set()
                    for x in rule_conf_rooms:
                        rid_k = x["check_rule"].get("rule_id")
                        if rid_k not in seen_rids:
                            seen_rids.add(rid_k)
                            f += check_rule_note(x["check_rule"])
                    if door_rules_u:
                        from drawing.rules.r_rooms import door_check_rule_note
                        seen_drids = set()
                        for dr in door_rules_u:
                            rid_k = dr.get("rule_id")
                            if rid_k not in seen_drids:
                                seen_drids.add(rid_k)
                                f += door_check_rule_note(dr)
            elif user and not early:
                f += f"（{USER_NOTE}）"
            if any(r.get("boundary_edit") for r in rooms):
                if not early:
                    f += edit_note(*rooms)
                up, ubasis = True, ubasis or "修改的边界"
            items.append(item(head, st, f, cl, loc, user_provided=up, **({"user_basis": ubasis} if ubasis else {}), **extra_rule, **extra,
                              **({"ai_only": True, "ai_categories": [infos[r["id"]].get("ai_cat") for r in ai_rooms],
                                  "candidates": [[cand_text(c) for c in infos[r["id"]]["cands"]] for r in ai_rooms]} if ai_rooms else {}),
                              **{k: v for k, v in ai_fields(*[infos[r["id"]] for r in rooms]).items() if k.startswith("ai_inferred") or k == "ai_evidence"}))
    if skipped:
        items.append(item("户归组不可靠的套型", UNKNOWN, f"{len(skipped)} 户户归组不可靠，未检查：" + "；".join(skipped[:5]) + ("等" if len(skipped) > 5 else ""),
                          None, {}, object_id="R10-unreliable", count=len(skipped)))
    return rule_result("R10", "套型", items, ["只对户归组可靠的套型判定；套内使用面积含过道、储藏，不含阳台、管井、飘窗"],
                       empty_finding="平面模型中没有识别出户")


# ---------------------------------------------------------------- 图纸一致性
NOTE_CONSISTENCY = "图纸一致性检查没有条文依据，不计入规范问题数；有出入的一律需核对"


def _tol(v):
    t = config()["tolerance"]
    return max(t["abs_m2"], t["rel"] * v)


def _not_applicable(rid, name, finding, notes):
    """图中没有可核对的内容：整条为"不适用"（rule_result 会把只有不计数项的规则补成需核对，这里不用它）。"""
    return {"id": rid, "name": name, "status": NOT_APPLICABLE, "counts": {},
            "items": [item("整体", NOT_APPLICABLE, finding, object_id=f"{rid}-整体")], "notes": notes}


def _room_at(a, x, y):
    pt = Point(x, y)
    for v in _views(a):
        for r in v["rooms"]:
            if r.get("kind") == "房间" and Polygon(r["outline"]).buffer(0).contains(pt):
                return v, r
    return None, None


def midline_area(rooms, infos=None):
    """户的墙中线面积（m²）：各房间墙中线轮廓合并；有房间缺轮廓（改版前的任务）时为 None。"""
    ex = set(config()["r10"]["exclude_categories"])
    inc = [r for r in rooms if _room_cat_for_area(r, infos) not in ex]
    if not inc or any(not r.get("midline_outline") for r in inc):
        return None
    return round(unary_union([Polygon(r["midline_outline"]).buffer(0) for r in inc]).area / 1e6, 2)


def _table_rows(a):
    rows = {}
    for tb in (a.get("tables") or {}).get("area", []):
        for row in tb["rows"]:
            rows.setdefault(row["type"], row)
    return rows


def _unit_table_type(rooms, rows, labels):
    """户内的户型标注 → 户型编号（标注不唯一或没有时为 None）。"""
    shape = unary_union([Polygon(r["outline"]).buffer(300) for r in rooms])
    types = sorted({lb["type"] for lb in labels if lb["type"] in rows and shape.contains(Point(lb["x"], lb["y"]))})
    return (types[0], shape) if len(types) == 1 else (None, shape)


def unit_table_area(a, rooms):
    """图纸概况用：该户在面积表中的套内使用面积。"""
    rows = _table_rows(a)
    if not rows or not rooms:
        return None
    tp, _ = _unit_table_type(rooms, rows, (a.get("tables") or {}).get("type_labels", []))
    return rows[tp].get("use_m2") if tp else None


def _merge_common_diffs(diffs):
    """面积表对账的差值方向一致、相对差相近的户合并为一项（V0.2.2）；偏离普遍差值的户仍逐户列出。"""
    cfg = config()["consistency"]["area_common"]
    if len(diffs) < cfg["min_units"]:
        return [d["item"] for d in diffs]
    med = median(d["rel"] for d in diffs)
    common = [d for d in diffs if d["rel"] * med > 0 and abs(d["rel"] - med) <= cfg["band_rel"]]
    if len(common) < max(cfg["min_units"], cfg["min_share"] * len(diffs)):
        return [d["item"] for d in diffs]
    by_type = defaultdict(list)
    for d in common:
        by_type[d["type"]].append(d["diff"])
    dist = "；".join(f"{tp} {min(v):+.2f}" + (f"～{max(v):+.2f}" if round(min(v), 2) != round(max(v), 2) else "") + f" m²（{len(v)} 户）"
                     for tp, v in sorted(by_type.items()))
    head = common[0]["item"]
    x = median(d["diff"] for d in common)
    merged = item("面积表与图上合计普遍相差", UNKNOWN,
                  f"面积表与图上合计普遍相差约 {abs(x):.1f} m²（共 {len(common)} 户，图上合计{'小于' if x < 0 else '大于'}面积表），可能是计算口径不同，"
                  f"请核对面积表的计算口径。差值分布：{dist}", None, dict(head["location"]), object_id=head["object_id"], units=len(common))
    return [merged] + [d["item"] for d in diffs if d not in common]


def _table_items(units, notes):
    """面积表对账（V0.2.3）：多数户与墙中线面积吻合 → 墙中线口径，只逐户列超出误差带的；否则口径无法判断，净面积差值走 V0.2.2 的合并。"""
    mc = config()["consistency"]["midline"]
    tol_mid = lambda use: max(mc["tol_abs_m2"], mc["tol_rel"] * use)   # noqa: E731
    known = [x for x in units if x["mid"] is not None]
    fit = [x for x in known if abs(x["mid"] - x["use"]) <= tol_mid(x["use"])]

    def unit_item(x, finding):
        u, v = x["unit"], x["view"]
        return item(f"{x['type']} 户型套内使用面积（{v['title']} {u['id']}）", UNKNOWN, finding, None,
                    {"view": v["title"], "text": f"{v['title']} / {u['id']}", "x": x["x"], "y": x["y"]}, object_id=u.get("object_id") or f"unit-{u['id']}")
    if units and len(fit) >= mc["min_match_share"] * len(units):
        notes.append(f"面积表按墙中线口径对账：{len(fit)} / {len(units)} 户的墙中线面积与表中套内使用面积相差在 ±max({mc['tol_abs_m2']:g} m², {mc['tol_rel']:.1%}) 以内（墙中线面积不含并入的外墙窄条；口径由比对得出，表头没有写明）")
        out = []
        for x in units:
            if x["mid"] is None:
                out.append(unit_item(x, f"面积表 {x['type']} {x['use']:.2f} m²，净面积 {x['area']:.2f} m²，读不出这一户的墙中线面积"))
            elif abs(x["mid"] - x["use"]) > tol_mid(x["use"]):
                out.append(unit_item(x, f"面积表 {x['type']} 套内使用面积 {x['use']:.2f} m²（墙中线口径），图上墙中线面积 {x['mid']:.2f} m²（净面积 {x['area']:.2f} m²），"
                                        f"相差 {x['mid'] - x['use']:+.2f} m²"))
        return out
    diffs = []
    for x in units:
        if abs(x["area"] - x["use"]) > _tol(x["use"]):
            u = x["unit"]
            diffs.append({"type": x["type"], "diff": x["area"] - x["use"], "rel": (x["area"] - x["use"]) / x["use"], "item": unit_item(
                x, f"面积表 {x['type']} 套内使用面积 {x['use']:.2f} m²，图上该户房间面积合计 {x['area']:.2f} m²，相差 {x['area'] - x['use']:+.2f} m²"
                + ("" if u.get("reliable") else f"（户归组不可靠：{u.get('reliable_basis', '')}）"))})
    return _merge_common_diffs(diffs)


def run_r12(a, premise=None):
    """R12 图上面积标注与图形是否一致：房间面积文字 ↔ 轮廓面积；面积表套内使用面积 ↔ 按户合计；套型面积线 ↔ 面积表套型建筑面积。"""
    tabs = a.get("tables") or {}
    ok, why = plan_state(a)
    items, notes, compared = [], [], 0
    if not ok:
        notes.append(f"平面模型不可用（{why}），只列出读到的面积标注，不对账")
    # (1) 房间面积文字
    for t in tabs.get("area_texts", []) if ok else []:
        v, r = _room_at(a, t["x"], t["y"])
        if r is None:
            continue
        compared += 1
        if abs(r["area_m2"] - t["value_m2"]) > _tol(t["value_m2"]):
            items.append(item(f"{r.get('name') or '房间'}（{r['id']}）面积标注", UNKNOWN,
                              f"图上面积标注 {t['value_m2']:.2f} m²，房间轮廓面积 {r['area_m2']:.2f} m²，相差 {r['area_m2'] - t['value_m2']:+.2f} m²",
                              None, _location(v, r), object_id=r["object_id"], room_id=r["id"]))
    # (2) 面积表套内使用面积 ↔ 按户合计；(3) 套型面积线 ↔ 套型建筑面积
    rows = {}
    for tb in tabs.get("area", []):
        if tb["status"] != "读出":
            items.append(item("面积表", UNKNOWN, f"找到面积表表头（{tb['x']}, {tb['y']}），但读不出表格结构：{tb['note']}", None,
                              {"x": tb["x"], "y": tb["y"], "text": "面积表"}, object_id=f"area-table-{tb['x']}-{tb['y']}"))
        for row in tb["rows"]:
            rows.setdefault(row["type"], row)
    labels = tabs.get("type_labels", [])
    table_units = []
    if rows and ok:
        uobj = (a.get("user") or {}).get("objects") or {}
        uconfirm = (a.get("user") or {}).get("confirm") or {}
        uc_rooms = uconfirm.get("rooms") or {}
        uc_doors = uconfirm.get("doors") or {}
        ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
        matched = set()
        for v in _views(a):
            infos = build_infos(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules)
            for u in effective_units(v, uobj, uc_rooms, uc_doors, ucheck_rules=ucheck_rules):
                rooms = unit_rooms(v, infos, u["id"])
                if not rooms:
                    continue
                tp, shape = _unit_table_type(rooms, rows, labels)
                if tp is None:
                    continue
                matched.add(tp)
                use = rows[tp].get("use_m2")
                if use is None:
                    continue
                compared += 1
                area, _ = unit_area(rooms, infos)
                c = shape.centroid
                table_units.append({"type": tp, "area": area, "use": use, "mid": midline_area(rooms, infos), "unit": u, "view": v, "x": round(c.x), "y": round(c.y)})
            for x in v.get("area_outlines", []):
                poly = Polygon(x["outline"]).buffer(0)
                types = sorted({lb["type"] for lb in labels if lb["type"] in rows and poly.contains(Point(lb["x"], lb["y"]))})
                if len(types) == 1 and rows[types[0]].get("build_m2"):
                    compared += 1
                    b = rows[types[0]]["build_m2"]
                    if abs(x["area_m2"] - b) > _tol(b):
                        c = poly.centroid
                        items.append(item(f"{types[0]} 套型面积线", UNKNOWN,
                                          f"套型面积线围合 {x['area_m2']:.2f} m²，面积表 {types[0]} 套型建筑面积 {b:.2f} m²，相差 {x['area_m2'] - b:+.2f} m²",
                                          None, {"view": v["title"], "text": v["title"], "x": round(c.x), "y": round(c.y)},
                                          object_id=f"area-line-{round(c.x)}-{round(c.y)}"))
        miss = sorted(set(rows) - matched)
        if miss:
            notes.append(f"面积表中的户型 {'、'.join(miss)} 在平面图上没有找到对应的户型标注，未对账")
    elif any(v.get("area_outlines") for v in _views(a)):
        notes.append("图中有套型面积线，但没有面积表，未对账套型建筑面积")
    items += _table_items(table_units, notes)
    if not items and not compared:
        return _not_applicable("R12", "图上面积标注与图形是否一致", "图中没有可对账的房间面积标注、面积表或套型面积线", [NOTE_CONSISTENCY] + notes)
    st_items = items or [item("整体", PASS, f"对账 {compared} 处，差值都在误差范围内")]
    return rule_result("R12", "图上面积标注与图形是否一致", st_items, [NOTE_CONSISTENCY] + notes)


def _floor_heights(a):
    """楼层 → 层高（m）：标高差优先，其次层高文字。"""
    lv = a.get("levels") or {}
    out = {}
    for x in lv.get("storey_heights_text") or []:
        fl = x.get("floor") or {}
        if isinstance(fl.get("from"), int) and isinstance(fl.get("to"), int):
            for f in range(fl["from"], fl["to"] + 1):
                out[f] = x.get("value_m")
    for x in lv.get("storey_heights_by_elev") or []:
        out[x.get("floor")] = x.get("height_m")
    return out


def _view_offset(blocks_a, blocks_b, min_votes):
    """两张楼层平面在图纸上的相对位置：同编号门窗块的坐标差投票（取整到 100 mm），票数最多且不少于 min_votes 的差值；否则 None。"""
    by_code = defaultdict(list)
    for b in blocks_b:
        by_code[b["code"]].append(b)
    votes = Counter()
    for x in blocks_a:
        for y in by_code.get(x["code"], []):
            votes[(round((y["x"] - x["x"]) / 100), round((y["y"] - x["y"]) / 100))] += 1
    if not votes:
        return None
    (dx, dy), n = votes.most_common(1)[0]
    return (dx * 100, dy * 100) if n >= min_votes else None


def _cross_floor_merged(a, code, row, blocks, codes):
    """跨层的高窗（V0.2.2）：门窗表高度大于所在楼层层高时，上下相邻楼层平面中位置相同的同编号门窗只计一次。
    → (少计的樘数, 说明)。层高读不到、相对位置投票不足时不合并。"""
    h = row.get("height_mm")
    if not h:
        return 0, ""
    cfg = config()["consistency"]
    heights = _floor_heights(a)
    single = [b for b in blocks if len(b["floors"]) == 1 and b.get("x") is not None]
    merged, pairs, used = 0, [], set()
    for b in sorted(single, key=lambda z: z["floors"][0]):
        f = b["floors"][0]
        if not heights.get(f) or h <= heights[f] * 1000:
            continue
        for c in single:
            if c["floors"][0] != f + 1 or id(c) in used:
                continue
            off = _view_offset([x for x in codes if x.get("view") == b["view"] and x.get("x") is not None],
                               [x for x in codes if x.get("view") == c["view"] and x.get("x") is not None], cfg["cross_floor_min_votes"])
            if off and abs(c["x"] - off[0] - b["x"]) <= cfg["cross_floor_tol_mm"] and abs(c["y"] - off[1] - b["y"]) <= cfg["cross_floor_tol_mm"]:
                used.add(id(c))
                merged += 1
                pairs.append(f"{f}、{f + 1} 层（高 {h} mm > {f} 层层高 {heights[f]:.2f} m，两层平面位置相同）")
                break
    return merged, (f"{code} 跨 " + "；".join(pairs) + "，跨层门窗按一樘计") if merged else ""


def run_dw(a, premise=None):
    """门窗表核对：门窗表中各编号的数量与宽度 ↔ 楼层平面图上同编号门窗块（按视图代表的楼层数计）。"""
    tabs = a.get("tables") or {}
    tables = tabs.get("door_window", [])
    cons = config()["consistency"]
    tol = cons["door_width_tol_mm"]
    if not tables:
        return _not_applicable("DW", "门窗表核对", "图中没有识别到门窗表", [NOTE_CONSISTENCY])
    items, notes = [], [NOTE_CONSISTENCY]
    rows = {}
    for tb in tables:
        if tb["status"] != "读出":
            items.append(item(tb["title"], UNKNOWN, f"找到{tb['title']}表头，但读不出表格结构：{tb['note']}", None,
                              {"x": tb["x"], "y": tb["y"], "text": tb["title"]}, object_id=f"dw-table-{tb['x']}-{tb['y']}"))
        for r in tb["rows"]:
            rows.setdefault(r["code"], {**r, "_x": tb["x"], "_title": tb["title"], "_has_qty": tb.get("has_qty"), "_has_size": tb.get("has_size")})
        if tb.get("note") and tb["status"] == "读出":
            notes.append(tb["note"])
    if not rows:
        return rule_result("DW", "门窗表核对", items, notes)
    plan = defaultdict(list)
    codes = tabs.get("plan_codes", [])
    has_view = any(c.get("view") for c in codes)
    outside = [c for c in codes if has_view and not c.get("view")]
    for c in codes:
        if c in outside:
            continue                         # 图中识别出了楼层平面视图时，不在任何视图内的门窗块（多为图框外的示意、大样）不计
        plan[re.sub(r"\s+", "", c["code"]).upper()].append(c)
    if outside:
        notes.append(f"{len(outside)} 个门窗块不在任何楼层平面视图内，未计入图上数量")
    # 图上门窗编号读不全（V0.2.2）：不逐项列"图上没有"，也不核对数量
    totals = tabs.get("plan_totals") or {}
    in_view = [c for c in codes if c not in outside]
    coded = totals.get("coded", sum(max(1, len(c["floors"])) for c in in_view))
    table_sum = sum(r.get("qty") or 0 for r in rows.values())
    denom = max(totals.get("blocks", 0), table_sum)
    read_low = bool(denom) and coded / denom < cons["min_code_read_ratio"]
    if read_low:
        items.append(item("图上门窗编号读不全", UNKNOWN, f"图上门窗编号读出 {coded} / {denom} 樘（图上门窗块 {totals.get('blocks', coded)} 樘，门窗表合计 {table_sum} 樘），"
                          f"低于 {cons['min_code_read_ratio']:.0%}，未逐项核对数量", None, {"text": "门窗表 / 楼层平面图"}, object_id="dw-code-read-low", coded=coded, total=denom))
    unread = [(c, "数量" if r.get("_has_qty") and r.get("qty") is None else "洞口尺寸")
              for c, r in sorted(rows.items()) if (r.get("_has_qty") and r.get("qty") is None) or (r.get("_has_size") and not r.get("width_mm"))]
    if unread:
        items.append(item("门窗表中读不出的格子", UNKNOWN, "门窗表中这些编号的格子读不出，未核对：" + "、".join(f"{c} 的{w}" for c, w in unread),
                          None, {"text": "门窗表"}, object_id="dw-unread-cells", codes=[c for c, _ in unread]))
    unknown_floor, cross_notes = False, []
    for code, r in sorted(rows.items()):
        blocks = plan.get(code, [])
        tbl = {"table_row": {"x": r["_x"], "y": r.get("y"), "title": r["_title"], "handle": r.get("handle"), "instances": r.get("instances"), "cells": r.get("cells") or {}}}
        loc = ({"view": blocks[0]["view"], "floors": blocks[0]["floors"], "x": blocks[0]["x"], "y": blocks[0]["y"],
                "text": f"{r['_title']} {code} 行 / {blocks[0]['view']}"} if blocks else {"text": f"{r['_title']} {code} 行", "x": r["_x"], "y": r.get("y")})
        oid = blocks[0]["object_id"] if blocks else f"dw-{code}"
        if not blocks:
            if not read_low:
                items.append(item(f"{code}（表中有、图上没有）", UNKNOWN, f"门窗表有 {code}" + (f"（{r['qty']} 樘）" if r.get("qty") else "")
                                  + "，楼层平面图上没有找到同编号的门窗块", None, loc, object_id=oid, code=code, **tbl))
            continue
        n, parts = 0, defaultdict(int)
        for b in blocks:
            k = max(1, len(b["floors"]))
            unknown_floor |= not b["floors"]
            n += k
            parts[b["view"] or "（未识别视图）"] += k
        less, why = _cross_floor_merged(a, code, r, blocks, in_view)
        n -= less
        if why:
            cross_notes.append(why)
        probs = []
        if r.get("qty") is not None and r["qty"] != n and not read_low:
            probs.append(f"数量：门窗表 {r['qty']} 樘，图上 {n} 樘（" + "、".join(f"{vw} {c}" for vw, c in parts.items()) + "）" + (f"（{why}）" if why else ""))
        widths = sorted({b["width_mm"] for b in blocks if b.get("width_mm")})
        if r.get("width_mm") and any(abs(w - r["width_mm"]) > tol for w in widths):
            probs.append(f"宽度：门窗表 {r['width_mm']} mm，图上门窗块 {'、'.join(map(str, widths))} mm")
        if probs:
            items.append(item(code, UNKNOWN, "；".join(probs), None, loc, object_id=oid, code=code, **tbl))
    for code, blocks in sorted(plan.items()):
        if code not in rows:
            b = blocks[0]
            items.append(item(f"{code}（图上有、表中没有）", UNKNOWN, f"楼层平面图上有 {len(blocks)} 个 {code} 门窗块，门窗表中没有这个编号", None,
                              {"view": b["view"], "floors": b["floors"], "x": b["x"], "y": b["y"], "text": f"{b['view']} / {code}"},
                              object_id=b["object_id"], code=code))
    if unknown_floor:
        notes.append("有的楼层平面没有识别出所代表的楼层，图上数量按 1 层计")
    notes += cross_notes
    notes.append("图上数量 = 各楼层平面中同编号门窗块数 × 该平面代表的楼层数；只核对宽度（平面图上的门窗块没有高度）")
    if not items:
        extra = "；".join(cross_notes)
        items = [item("整体", PASS, f"门窗表 {len(rows)} 个编号的数量与宽度都与图上一致" + (f"（{extra}）" if extra else ""))]
    return rule_result("DW", "门窗表核对", items, notes)


def consistency(a):
    """图纸一致性（单列，不计入规范问题数）。"""
    return {"note": NOTE_CONSISTENCY, "sections": attach_refs([run_r12(a), run_dw(a)], a)}
