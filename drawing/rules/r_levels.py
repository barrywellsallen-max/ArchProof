# -*- coding: utf-8 -*-
"""R1 层高、R7 电梯设置（规则文档第四部分）。

用户在重新检查中修正的建筑信息（analysis["user"]["building"]，见 corrections.py）优先于读图结果，
受影响的检查项注明"依据用户提供的信息"。
"""
from drawing.rules.common import FAIL, PASS, UNKNOWN, clause, combine_candidates, item, rule_result

C_R1 = clause("GB 55038", "4.1.2")
C_R7 = clause("GB 55038", "4.2.4")
USER_NOTE = "依据用户提供的信息"


def _text_heights(lv):
    """层高文字 → ({层号: {数值}}, [楼层不明的 (数值, 原文, 位置)])。地下室、机房不计。"""
    by, loose = {}, []
    for x in lv.get("storey_heights_text", []):
        v = x.get("value_m")
        if v is None:
            continue
        f = x.get("floor") or {}
        a, b = f.get("from"), f.get("to")
        if a is None:
            loose.append((v, x.get("text", ""), x.get("location", {})))
            continue
        for n in range(a, (b if b is not None and b >= a else a) + 1):
            if n >= 1:
                by.setdefault(n, set()).add(round(v, 3))
    return by, loose


def user_building(a):
    return ((a.get("user") or {}).get("building")) or {}


CONTRADICTION = ("楼层平面图有", "说明写", "说明中有多个层数")     # top_floor 返回的"矛盾"说明（区别于"读不到层数"）


def top_floor(lv, ub=None):
    """地上层数：(层数或 None, 说明)。用户修正过层数时以修正值为准；图上（楼层平面 / 楼层标高表）与说明文字不一致时为 None。"""
    if ub and ub.get("storeys"):
        return ub["storeys"], USER_NOTE
    t = lv.get("top_floor") or {}
    plan, table = t.get("plan"), t.get("table")
    text = t.get("text") or []
    # 图中可能只画了部分楼层的平面（标准层不全画），平面图最高层低于标高表不算矛盾；高于标高表才矛盾
    if plan and table and plan > table:
        return None, f"楼层平面图有 {plan} 层，楼层标高表只到 {table} 层"
    drawn = max([x for x in (plan, table) if x], default=None)
    if drawn and text and set(text) != {drawn}:
        return None, f"说明写 {'、'.join(map(str, text))} 层，图纸为 {drawn} 层"
    if drawn:
        return drawn, ""
    if len(text) == 1:
        return text[0], "层数取自说明文字"
    if len(text) > 1:
        return None, f"说明中有多个层数：{'、'.join(map(str, text))}"
    return None, "读不到层数"


def merged_floors(lv, ub):
    """楼面标高（含用户修正）：{层号: (标高, 是否用户提供)}。"""
    floors = {int(k): (v["elev"], False) for k, v in (lv.get("floors") or {}).items()}
    for k, v in (ub.get("floor_elevs") or {}).items():
        floors[int(k)] = (v, True)
    return floors


def _plan_values(lv, f):
    """楼层 f 的平面图中出现的全部标高值。"""
    return {v for p in lv.get("plan_levels", []) if f in (p.get("floors") or []) for v, _ in p.get("values", [])}


def _text_unconfirmed(lv, floors, f, t, roof):
    """只有文字层高时与图中标高核对（10/22 产品确认）：本层楼面标高（确定值，否则本层平面图中的标高）与
    上层楼面标高（确定值，否则上层平面图中的标高；顶层用楼层标高表的屋面标高）都有候选、却没有任何一对之差等于文字层高时，
    返回说明文字（判"需核对"）；缺少可核对的标高时返回空串（仍按文字判定）。"""
    lo = {floors[f][0]} if f in floors else _plan_values(lv, f)
    hi = {floors[f + 1][0]} if f + 1 in floors else _plan_values(lv, f + 1)
    if not hi and len(roof) == 1:
        hi = {roof[0]}
    if not lo or not hi:
        return ""
    if any(abs((b - a) - t) <= 0.01 for a in lo for b in hi):
        return ""
    fl = f"{f} 层楼面 {next(iter(lo)):.3f} m" if len(lo) == 1 else f"{f} 层平面图标高 {'、'.join(f'{x:.3f}' for x in sorted(lo)[:4])} m"
    up = f"{f + 1} 层标高 {'、'.join(f'{x:.3f}' for x in sorted(hi)[:4])} m"
    return f"文字层高 {t:.2f} m 与图中标高不能互证（{fl}；{up}，均不相差 {t:.2f} m）"


def run_r1(a, premise, *, measurements=None):
    lv = a.get("levels", {})
    ub = user_building(a)
    notes = []
    if premise.project == "改造":
        return rule_result("R1", "层高", [item("整体", UNKNOWN, "R1 依据的条文只针对新建住宅（前提选择了改造）", C_R1, brief='改造住宅，层高规则不适用', notes=[])])
    floors = merged_floors(lv, ub)
    eh = {h["floor"]: (h["height_m"], False) for h in lv.get("storey_heights_by_elev", []) if h["floor"] >= 1}
    if ub.get("floor_elevs"):            # 用户改了楼面标高：受影响的相邻楼层层高重算
        for f in sorted(floors):
            if f >= 1 and f + 1 in floors and (floors[f][1] or floors[f + 1][1]):
                eh[f] = (round(floors[f + 1][0] - floors[f][0], 3), True)
    for k, v in (ub.get("storey_heights") or {}).items():
        eh[int(k)] = (v, True)
    roof = lv.get("roof_elev_table") or []
    th, loose = _text_heights(lv)
    n, why = top_floor(lv, ub)
    if n and n in floors and n not in eh and len(roof) == 1 and roof[0] > floors[n][0]:
        eh[n] = (round(roof[0] - floors[n][0], 3), floors[n][1])      # 顶层：楼层标高表中的屋面标高
    conflicts = {c["floor"] for c in lv.get("conflicts", [])}
    items = []
    if n is None:
        notes.append(why)
        n = max([f for f in list(floors) + list(eh) + list(th) if f >= 1], default=0)
        if n:
            items.append(item("层数", UNKNOWN, why + "；以下按读到的楼层逐层检查", C_R1, object_id="building-storeys", brief='读不到层数', notes=[]))
    for f in range(1, n + 1):
        loc = {"floors": [f], "text": f"{f} 层"}
        oid = f"floor-{f}"
        e, user = eh.get(f, (None, False))
        t = th.get(f, set())
        if user:          # 用户提供的层高 / 标高：以修正值为准，不再与图上文字比对
            if measurements is not None:
                measurements[oid] = (e, loc)
            st = FAIL if e < 3.0 else PASS
            items.append(item(f"{f} 层", st, f"层高 {e:.2f} m（{USER_NOTE}）" + ("，低于 3.00 m" if st == FAIL else ""), C_R1, loc,
                              object_id=oid, user_provided=True, brief=f'层高 {e:.2f} m'+('，低于 3.00 m' if st == FAIL else ''), notes=[]))
            continue
        if f in conflicts:
            items.append(item(f"{f} 层", UNKNOWN, "该层楼面标高在不同来源中不一致，层高无法确定", C_R1, loc, object_id=oid, brief='各处楼面标高不一致', notes=[]))
            continue
        if e is not None and t and any(abs(x - e) > 0.01 for x in t):
            items.append(item(f"{f} 层", UNKNOWN, f"文字层高 {'、'.join(f'{x:.2f}' for x in sorted(t))} m 与标高差 {e:.2f} m 不一致", C_R1, loc,
                              object_id=oid, brief='文字层高与标高差不一致', notes=[]))
            continue
        if e is None and len(t) > 1:
            items.append(item(f"{f} 层", UNKNOWN, f"说明中该层有多个层高：{'、'.join(f'{x:.2f}' for x in sorted(t))} m", C_R1, loc, object_id=oid, brief='同层有多个层高', notes=[]))
            continue
        if e is None and len(t) == 1:
            why_t = _text_unconfirmed(lv, floors, f, next(iter(t)), roof)
            if why_t:
                items.append(item(f"{f} 层", UNKNOWN, why_t, C_R1, loc, object_id=oid, brief='文字层高与图中标高不能互证', notes=[]))
                continue
        v = e if e is not None else (next(iter(t)) if t else None)
        if measurements is not None:
            measurements[oid] = (v, loc)
        src = "标高差" if e is not None else "层高文字"
        if e is not None and t:
            src = "标高差，与层高文字一致"
        if v is None:
            items.append(item(f"{f} 层", UNKNOWN, "读不到该层层高（缺楼面标高或层高文字）", C_R1, loc, object_id=oid, brief='读不到该层层高', notes=[]))
        elif v < 3.0:
            items.append(item(f"{f} 层", FAIL, f"层高 {v:.2f} m（{src}），低于 3.00 m", C_R1, loc, object_id=oid, brief=f'层高 {v:.2f} m，低于 3.00 m', notes=['按标高差' if e is not None else '按层高文字']))
        else:
            items.append(item(f"{f} 层", PASS, f"层高 {v:.2f} m（{src}）", C_R1, loc, object_id=oid, brief=f'层高 {v:.2f} m', notes=[]))
    for v, txt, loc in loose:
        if measurements is not None:
            measurements[f"loose-{len(measurements)}"] = (v, loc)
        if v < 3.0:
            items.append(item("说明中的层高", FAIL, f"说明写层高 {v:.2f} m（未写明楼层），低于 3.00 m：「{txt[:40]}」", C_R1, loc, brief=f'层高 {v:.2f} m，低于 3.00 m', notes=['按层高文字']))
    if ub.get("storeys"):
        notes.append(f"地上层数 {ub['storeys']} 层（{USER_NOTE}）")
    return rule_result("R1", "层高", items, notes, empty_finding="读不到楼层与层高", empty_brief='读不到楼层与层高')


# ---------------- R7 ----------------

def _plan_for(ev, n):
    rows = [r for r in ev.get("by_view", []) if r.get("view_kind") == "楼层平面"]
    hit = [r for r in rows if n in (r.get("floors") or [])]
    if hit:
        return hit
    rows = [r for r in rows if r.get("floors")]
    if not rows:
        return []
    top = max(max(r["floors"]) for r in rows)
    return [r for r in rows if top in r["floors"]]


def _public_r7(a):
    lv, ev = a.get("levels", {}), a.get("elevators", {})
    ub = user_building(a)
    uobj = (a.get("user") or {}).get("objects") or {}
    used_user = bool(ub.get("storeys") or ub.get("top_entry_elev_m") is not None or ub.get("outdoor_elev_m") is not None
                     or ub.get("floor_elevs"))
    n, why = top_floor(lv, ub)
    if n is None:
        return UNKNOWN, why, {}
    floors = merged_floors(lv, ub)
    elev = ub["top_entry_elev_m"] if ub.get("top_entry_elev_m") is not None else (floors.get(n) or (None,))[0]
    od = lv.get("outdoor") or {}
    if ub.get("outdoor_elev_m") is not None:
        diff, dsrc = -ub["outdoor_elev_m"], f"室外地坪 {ub['outdoor_elev_m']:.3f} m"
    elif od.get("text"):
        diff, dsrc = (od["text"][0] if len(od["text"]) == 1 else None), "说明中的室内外高差"
    elif od.get("outdoor_elev") is not None:
        diff, dsrc = -od["outdoor_elev"], "\"室外地坪\"处的标高"
    else:
        diff, dsrc = None, ""
    lo = elev if elev is not None else None
    hi = (elev + (diff if diff is not None else 1.5)) if elev is not None else None
    if elev is not None and diff is not None:
        lo = hi = elev + diff

    def need(nf, h):
        if n >= nf:
            return True
        if lo is None:
            return None
        if lo > h:
            return True
        if hi <= h:
            return False
        return None
    n1, n2 = need(4, 9.0), need(12, 33.0)
    dist = (f"最高入户层 {n} 层，楼面标高 {elev:.3f} m" if elev is not None else f"最高入户层 {n} 层（楼面标高读不到）") + \
        (f"，室内外高差 {diff:.2f} m（{dsrc}）" if diff is not None else "")
    if used_user:
        dist += f"（{USER_NOTE}）"
    if n1 is False and n2 is False:
        return PASS, dist + "；按现有层数和标高不需设置电梯", {}
    if n1 is None or (n1 and n2 is None):
        return UNKNOWN, dist + "；无法确定是否达到设置电梯的条件", {}
    need_n = 2 if n2 else 1
    if ub.get("elevator_units"):
        units = ub["elevator_units"]
        short = [c for c in units if c < need_n]
        return (FAIL if short else PASS), dist + f"，每单元须设 {need_n} 部及以上电梯；各单元电梯 {'、'.join(f'{c} 部' for c in units)}" \
            f"（{USER_NOTE}）" + (f"，有 {len(short)} 个单元不足" if short else ""), {}
    rows = _plan_for(ev, n)
    if not rows:
        return UNKNOWN, dist + "；没有可用于统计电梯的楼层平面图", {}
    r = rows[0]
    loc = r.get("location", {})
    if r.get("uncertain"):
        return UNKNOWN, dist + f"；{r['view']}：{r.get('note')}", loc
    groups = [dict(g, count=uobj.get(g.get("object_id"), {}).get("count", g["count"])) for g in r.get("groups", [])]
    if any(g.get("object_id") in uobj for g in r.get("groups", [])):
        dist += f"（电梯台数{USER_NOTE}）"
    units_txt = ev.get("units") or []
    if not groups:
        if ev.get("elevator_elsewhere"):
            return UNKNOWN, dist + f"，须设电梯；{r['view']}中未识别出电梯，但图中其他位置有电梯（{ev['elevator_elsewhere']}），可能未能识别", loc
        if r.get("stairs_in_view"):
            return FAIL, dist + f"，须设电梯；{r['view']}中楼梯间附近未见电梯", loc
        return UNKNOWN, dist + f"，须设电梯；{r['view']}中没有读到电梯，也没有读到楼梯，无法按单元判断", loc
    if units_txt and len(units_txt) != len(groups):
        return UNKNOWN, dist + f"；图中有 {len(units_txt)} 个单元文字，电梯分为 {len(groups)} 组，无法按单元对应", loc
    if r.get("stairs_without_elevator"):
        return FAIL, dist + f"，须设电梯；{r['view']}中有 {len(r['stairs_without_elevator'])} 个楼梯间 15 m 内未见电梯", loc
    short = [g for g in groups if g["count"] < need_n]
    desc = "、".join(f"{g['count']} 部" for g in groups)
    if short:
        return FAIL, dist + f"，每单元须设 {need_n} 部及以上电梯；{r['view']}中电梯分 {len(groups)} 组（{desc}），有 {len(short)} 组不足", loc
    return PASS, dist + f"，每单元须设 {need_n} 部及以上电梯；{r['view']}中电梯分 {len(groups)} 组（{desc}），每组按一个单元计", loc


def run_r7(a, premise):
    if premise.project == "改造":
        return rule_result("R7", "电梯设置", [item("整体", UNKNOWN, "R7 依据的条文只针对新建住宅（前提选择了改造）", C_R7, brief='改造住宅，电梯规则不适用', notes=[])])
    private = (PASS, "独栋、联排、双拼（套内楼梯）的最高入户层为首层，不需设置电梯", {})
    # 10/22 产品确认：规则文档 R7 的需核对条件优先——层数文字与图纸矛盾时先判需核对，再套用"套内楼梯最高入户层为首层"
    n, why = top_floor(a.get("levels", {}), user_building(a))
    if n is None and why.startswith(CONTRADICTION):
        return rule_result("R7", "电梯设置", [item("电梯设置", UNKNOWN, f"层数文字与图纸矛盾：{why}", C_R7, object_id="building-elevator", brief='层数文字与图纸矛盾', notes=[])])
    if premise.stair_type == "套内":
        st, f, loc = private
    else:
        st, f, loc = _public_r7(a)
        if premise.stair_type == "不确定":
            if st == FAIL:
                st, f = UNKNOWN, "楼梯类型不确定：按套内楼梯不需设置电梯，按公共楼梯不满足——" + f
            elif st == PASS:
                f = "楼梯类型不确定：按公共楼梯与套内楼梯均满足——" + f
            st = combine_candidates([st, PASS]) if st != UNKNOWN else UNKNOWN
    return rule_result("R7", "电梯设置", [item("电梯设置", st, f, C_R7, loc, object_id="building-elevator",
                                             user_provided=USER_NOTE in f, brief='达到设置条件，未读到电梯' if st == FAIL else ('读不到层数' if n is None else '无法确定是否须设电梯'), notes=[])])
