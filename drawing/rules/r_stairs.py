# -*- coding: utf-8 -*-
"""R5 楼梯踏步与级数、R6 楼梯梯段净宽。

R5：踏步宽取踏步标注（判为"踏步宽"的）；没有标注的楼梯，可用图形踏步线间距（等距、≥ 5 根、视图比例已确定，产品决定 5①）。
    踢面高取踏步标注（判为"踢面高"的）；层高 ÷ 总级数的推算暂未实现，没有踢面标注时"踢面高读不到"。
    级数（踏步级数 = 踢面数）：踢面标注直接给出；踏步宽标注给出踏面数，级数 = 踏面数 + 1。
R6：梯段宽取踏步线长度（图面值 ÷ 比例），按量出的宽度直接比较（10/21 产品决定不取余量，R6_MARGIN_MM 默认 0）；
    是否一侧临空读不出，因此"未发现问题"按较严限值、"问题 / 建议"按较宽限值，介于两者之间判"需核对"。
检修楼梯（通往机房、屋顶）列出并注明"未纳入检查"，不参与汇总（产品决定 5②）。
"""
from drawing.rules.common import (FAIL, NOT_INCLUDED, PASS, R6_MARGIN_MM, SUGGEST, UNKNOWN, clause, item,
                                  rule_result)

C_PUB_STEP = clause("GB 55038", "4.2.2")
C_COUNT = clause("GB 55031", "5.3.8")
C_PRI_STEP = clause("GB 50096", "5.7.4")
C_PUB_W = clause("GB 55038", "4.2.2")
C_PUB_W2 = clause("GB 55037", "7.1.4")
C_PRI_W = clause("GB 50096", "5.7.3")


def _both(stair_type, pub, pri):
    """pub / pri：(档位, 说明, 条文)。按前提楼梯类型取结论；不确定时两套都判（规则文档第二部分）。"""
    if stair_type == "公共":
        return pub
    if stair_type == "套内":
        return pri
    if pub[0] == PASS:
        return PASS, "楼梯类型不确定：满足公共楼梯限值；" + pub[1], pub[2]
    if pri[0] in (SUGGEST, FAIL):
        return pri[0], "楼梯类型不确定：连套内楼梯限值也不满足；" + pri[1], pri[2]
    if pub[2] is C_COUNT:       # 只针对公共楼梯的检查（梯段级数 2–18 级）：套内不检查，不确定时不满足判需核对
        return UNKNOWN, f"楼梯类型不确定：{pub[1]}（GB 55031 第 5.3.8 条只针对公共楼梯，套内楼梯不检查此项）", pub[2]
    return UNKNOWN, f"楼梯类型不确定：介于两套限值之间（公共：{pub[1]}；套内：{pri[1]}）", pub[2]


def _tread(v, count=None):
    risers = count + 1 if count is not None else None
    if v < 260:
        pub = (FAIL, f"踏步宽 {v:g} mm < 260 mm", C_PUB_STEP)
    elif risers is not None and not (2 <= risers <= 18):
        pub = (FAIL, f"踏步宽 {v:g} mm；该梯段 {count} 个踏面即 {risers} 级，超出 2–18 级", C_COUNT)
    else:
        pub = (PASS, f"踏步宽 {v:g} mm" + (f"，{risers} 级" if risers else ""), C_PUB_STEP)
    pri = (SUGGEST, f"踏步宽 {v:g} mm < 220 mm（推荐值）", C_PRI_STEP) if v < 220 else (PASS, f"踏步宽 {v:g} mm", C_PRI_STEP)
    return pub, pri


def _riser(v, count):
    if v > 175:
        pub = (FAIL, f"踢面高 {v:g} mm > 175 mm", C_PUB_STEP)
    elif not (2 <= count <= 18):
        pub = (FAIL, f"踢面高 {v:g} mm；该梯段 {count} 级，超出 2–18 级", C_COUNT)
    else:
        pub = (PASS, f"踢面高 {v:g} mm，{count} 级", C_PUB_STEP)
    pri = (SUGGEST, f"踢面高 {v:g} mm > 200 mm（推荐值）", C_PRI_STEP) if v > 200 else (PASS, f"踢面高 {v:g} mm", C_PRI_STEP)
    return pub, pri


def user_stairs(a):
    """楼梯（含用户修正）：kind=检修 → 不纳入；kind=公共/套内 → 该楼梯按此类型判定；one_side_open → R6 限值。"""
    uobj = (a.get("user") or {}).get("objects") or {}
    out = []
    for s in (a.get("stairs") or {}).get("stairs", []):
        u = uobj.get(s.get("object_id"))
        if u:
            s = dict(s)
            if u.get("kind") == "检修":
                s["service"] = "用户指定为检修楼梯"
            elif u.get("kind") in ("公共", "套内"):
                s["service"], s["_type"] = "", u["kind"]
            if "one_side_open" in u:
                s["_open"] = u["one_side_open"]
        out.append(s)
    return out


def measurable_runs(s, metric):
    """R5 / R6 与我的规则共用的量取前提，不改变官方对象顺序。"""
    if metric == "width_mm":
        return [r for r in s.get("runs", []) if r.get("width_mm") is not None and not r.get("implausible") and not r.get("crossed")]
    return [r for r in s.get("runs", []) if r.get("tread_mm") is not None and not r.get("implausible")]


def run_r5(a, premise):
    sd = a.get("stairs", {})
    stairs, dims = user_stairs(a), sd.get("step_dims", [])
    st_type = premise.stair_type
    items, have_riser, have_count = [], False, False
    for i, d in enumerate(dims):
        loc = d.get("location", {})
        name = f"踏步标注 {d['raw']}"
        if d.get("service"):
            items.append(item(name, NOT_INCLUDED, f"检修楼梯（{d['service']}），未纳入检查", None, loc, object_id=d["object_id"], brief='检修楼梯，未纳入检查', notes=[]))
            continue
        if not d.get("usable_view"):
            continue
        s = stairs[d["stair"]] if d.get("stair") is not None else None
        if s is not None and s.get("service"):
            items.append(item(name, NOT_INCLUDED, f"检修楼梯（{s['service']}），未纳入检查", None, loc, object_id=d["object_id"], brief='检修楼梯，未纳入检查', notes=[]))
            continue
        stt = (s or {}).get("_type") or premise.stair_type
        if s is not None and s.get("fan_or_spiral"):
            items.append(item(name, UNKNOWN, "所属楼梯有扇形或螺旋踏步（STAIR 图层有半径 ≥ 0.5 m 的弧线）", C_PUB_STEP, loc, object_id=d["object_id"], brief='有扇形或螺旋踏步', notes=[]))
            continue
        if d["role"] == "区分不了":
            items.append(item(name, UNKNOWN, f"区分不了踏步宽与踢面高：{d['role_reason']}", C_PUB_STEP, loc, object_id=d["object_id"], brief='区分不了踏步宽与踢面高', notes=[]))
            continue
        if not d["consistent"]:
            # 标注常见四舍五入（149X13=1924，实为 148.0）：单级尺寸与"总长 ÷ 级数"两种取值都判，结论相同才采用
            alt = round(d["total_mm"] / d["count"], 1)
            fn = _tread if d["role"] == "踏步宽" else _riser
            r1 = _both(stt, *fn(d["size_mm"], d["count"]))
            r2 = _both(stt, *fn(alt, d["count"]))
            if r1[0] != r2[0]:
                items.append(item(name, UNKNOWN, f"标注文字自身不自洽（{d['size_mm']:g} × {d['count']} ≠ {d['total_mm']:g}），"
                                                 f"按 {d['size_mm']:g} 与 {alt:g} 判定的结论不同", C_PUB_STEP, loc, brief='踏步标注自身不自洽', notes=[]))
                continue
            have_count = True
            have_riser = have_riser or d["role"] == "踢面高"
            items.append(item(name, r1[0], r1[1] + f"（标注自身不自洽：按 {alt:g} 判定结论相同；{d['role_reason']}）", r1[2], loc, object_id=d["object_id"], brief='踏步标注自身不自洽', notes=[]))
            continue
        if d["measurement_check"].startswith("不一致"):
            items.append(item(name, UNKNOWN, f"标注文字与尺寸测量值{d['measurement_check']}", C_PUB_STEP, loc, object_id=d["object_id"], brief='踏步标注与尺寸测量值不一致', notes=[]))
            continue
        if d["role"] == "踏步宽":
            have_count = True
            r = _both(stt, *_tread(d["size_mm"], d["count"]))
        else:
            have_riser = have_count = True
            r = _both(stt, *_riser(d["size_mm"], d["count"]))
        items.append(item(name, r[0], r[1] + f"（{d['role_reason']}）", r[2], loc, object_id=d["object_id"], brief='楼梯类型不确定，结论不一' if r[0] == UNKNOWN else '踏步尺寸或级数不满足限值', notes=[]))
    for s in stairs:
        loc = s.get("location", {})
        if s.get("service"):
            if s.get("runs") or s.get("dims"):
                items.append(item(f"楼梯（{s['view'] or '未归属视图'}）", NOT_INCLUDED, f"检修楼梯（{s['service']}），未纳入检查", None, loc,
                                  object_id=s["object_id"], brief='检修楼梯，未纳入检查', notes=[]))
            continue
        if s.get("dims") or s.get("view_type") != "平面":
            continue
        runs = measurable_runs(s, "tread_mm")
        if not runs:
            continue
        good = [r for r in runs if r["lines"] >= 5 and r.get("equal")]
        name = f"楼梯踏步线（{s['view'] or '未归属视图'}）"
        if s.get("fan_or_spiral"):
            items.append(item(name, UNKNOWN, "有扇形或螺旋踏步（STAIR 图层有半径 ≥ 0.5 m 的弧线）", C_PUB_STEP, loc, object_id=s["object_id"], brief='有扇形或螺旋踏步', notes=[]))
            continue
        if not good:
            items.append(item(name, UNKNOWN, "没有踏步标注，踏步线不足 5 根或不等距，不能用图形判定", C_PUB_STEP, loc, object_id=s["object_id"], brief='踏步线不足，无法判定', notes=[]))
            continue
        v = min(r["tread_mm"] for r in good)
        r = _both(s.get("_type") or st_type, *_tread(v))
        items.append(item(name, r[0], r[1] + f"（无踏步标注，按踏步线间距量取，比例 k={s['scale_k']:g}）", r[2], loc, object_id=s["object_id"], brief='楼梯类型不确定，结论不一' if r[0] == UNKNOWN else '踏步宽不满足限值', notes=['按踏步线量取']))
    counted = [i for i in items if i["status"] != NOT_INCLUDED]
    if counted and not have_riser:
        items.append(item("踢面高", UNKNOWN, "未读到踢面高度标注（层高 ÷ 级数的推算暂未实现）", C_PUB_STEP if st_type != "套内" else C_PRI_STEP, brief='未读到踢面高度', notes=[]))
    if counted and st_type != "套内" and not have_count:
        items.append(item("梯段级数", UNKNOWN, "未读到梯段级数", C_COUNT, brief='未读到梯段级数', notes=[]))
    return rule_result("R5", "楼梯踏步与级数", items, [], empty_finding="未读到楼梯踏步标注或踏步线", empty_brief='未读到踏步')


def _heights_known(a):
    """(最高入户层距室外地面是否 > 15 m, 建筑高度是否 > 18 m)：True / False / None（不知道）。用于一侧临空时的公共楼梯限值。"""
    from drawing.rules.r_levels import merged_floors, top_floor, user_building
    lv, ub = a.get("levels") or {}, user_building(a)
    n, _ = top_floor(lv, ub)
    elev = ub.get("top_entry_elev_m")
    if elev is None and n:
        elev = (merged_floors(lv, ub).get(n) or (None,))[0]
    out_e = ub.get("outdoor_elev_m")
    if out_e is None:
        out_e = (lv.get("outdoor") or {}).get("outdoor_elev")
    if elev is None:
        e15 = None
    else:
        lo, hi = elev - (out_e if out_e is not None else 0), elev - (out_e if out_e is not None else -1.5)
        e15 = True if lo > 15 else (False if hi <= 15 else None)
    hs = [ub["building_height_m"]] if ub.get("building_height_m") else [x["value_m"] for x in lv.get("height_text", []) if x.get("value_m")]
    h18 = (hs[0] > 18) if len(set(hs)) == 1 else None
    return e15, h18


def _r6_public(w, open_flag, hk, base):
    """公共楼梯：一侧临空与否已知时按对应限值；未知时未发现问题按 1.10、问题按 1.00。"""
    e15, h18 = hk
    if open_flag is False:
        lim = 1100
        why = "两侧为墙，限值 1.10 m"
    elif open_flag is True and e15 is False and h18 is False:
        lim, why = 1000, "一侧临空，最高入户层 ≤ 15 m、建筑高度 ≤ 18 m，限值 1.00 m"
    elif open_flag is True and (e15 or h18):
        lim, why = 1100, "一侧临空，但最高入户层 > 15 m 或建筑高度 > 18 m，限值 1.10 m"
    elif e15 or h18:
        # 规则文档 R6：最高入户层 > 15 m（GB 55038 4.2.2）或建筑高度 > 18 m（GB 55037 7.1.4）时，不论是否临空均 ≥ 1.10 m（10/22，只会更严）
        lim, why = 1100, "最高入户层 > 15 m 或建筑高度 > 18 m，不论是否临空，限值 1.10 m"
    else:
        lim, why = None, ""
    if lim:
        return (PASS if w >= lim else FAIL), base + f"，{why}", C_PUB_W
    if w >= 1100:
        return PASS, base + "，≥ 1.10 m", C_PUB_W
    if w < 1000:
        return FAIL, base + "，已小于 1.00 m", C_PUB_W
    return UNKNOWN, base + "，介于 1.00–1.10 m，一侧是否临空读不出（一侧临空限值 1.00 m、两侧为墙 1.10 m）", C_PUB_W


def _r6_private(w, open_flag, base):
    if open_flag is not None:
        lim = 750 if open_flag else 900
        why = "一侧临空，推荐值 0.75 m" if open_flag else "两侧有墙，推荐值 0.90 m"
        return (PASS if w >= lim else SUGGEST), base + f"，{why}", C_PRI_W
    if w >= 900:
        return PASS, base + "，≥ 0.90 m", C_PRI_W
    if w < 750:
        return SUGGEST, base + "，已小于 0.75 m（推荐值）", C_PRI_W
    return UNKNOWN, base + "，介于 0.75–0.90 m，一侧是否临空读不出（一侧临空 0.75 m、两侧有墙 0.90 m）", C_PRI_W


def run_r6(a, premise):
    m = R6_MARGIN_MM
    items, unrec = [], {}
    hk = _heights_known(a)
    for s in user_stairs(a):
        loc = s.get("location", {})
        name = f"楼梯梯段（{s['view'] or '未归属视图'}）"
        if s.get("service"):
            if s.get("runs"):
                items.append(item(name, NOT_INCLUDED, f"检修楼梯（{s['service']}），未纳入检查", None, loc, object_id=s["object_id"], brief='检修楼梯，未纳入检查', notes=[]))
            continue
        if s.get("view_type") not in ("平面", ""):
            continue
        runs = s.get("runs", [])
        usable = measurable_runs(s, "width_mm")
        if not usable:
            if not runs and s.get("segments", 0) >= 20:
                unrec.setdefault(s["view"] or "未归属视图", []).append(loc)
                continue
            if runs:
                why = "；".join(sorted({r.get("note") or ("有线段从踏步线中部穿过，线长不能当作梯段宽" if r.get("crossed") else "")
                                         for r in runs} - {""})) or "梯段宽读不到"
                items.append(item(name, UNKNOWN, why, C_PUB_W, loc, object_id=s["object_id"], brief='梯段宽读不到', notes=[]))
            continue
        w = min(r["width_mm"] for r in usable)
        net = w - m
        base = (f"梯段宽 {w} mm（图上量至墙线与踏步线端点，未扣除墙面装饰层与扶手）" if not m else
                f"梯段宽图面值 {w} mm（量至墙线与踏步线端点，扣除余量 {m:g} mm 后为 {net:.0f} mm）")
        open_flag = s.get("_open")
        if open_flag is None and all(r.get("walls_both_sides") for r in usable):
            open_flag = False            # 10/22：梯段两侧都确认是墙 → 按两侧为墙的限值（只会更严；读不出时不推断临空）
        pub = _r6_public(net, open_flag, hk, base)
        pri = _r6_private(net, open_flag, base)
        r = _both(s.get("_type") or premise.stair_type, pub, pri)
        items.append(item(name, r[0], r[1], r[2], loc, object_id=s["object_id"], brief=f'楼梯类型不确定，梯段宽 {w:g} mm' if (s.get('_type') or premise.stair_type) == '不确定' else f'梯段宽 {w:g} mm，核查净宽', notes=['量至墙线与踏步线', '未扣装饰层与扶手']))
    for v, locs in unrec.items():
        items.append(item(f"楼梯图形（{v}）", UNKNOWN, f"{len(locs)} 组楼梯图形中未能识别出踏步线，梯段宽读不到", C_PUB_W, locs[0], brief='未识别出踏步线', notes=[]))
    notes = ["量取方式：图上量至墙线与踏步线端点，不扣余量（产品 10/21 决定）；规范量至墙体装饰面和扶手中心线，图面值可能略大于实际净宽"
             if not m else f"量法余量 {m:g} mm（环境变量 DRAWING_R6_MARGIN_MM）"]
    if premise.stair_type != "套内":
        notes.append("公共楼梯同时查 GB 55037 第 7.1.4 条第 2 款（≤ 18 m 且一边设栏杆 ≥ 1.0 m，其他 ≥ 1.1 m），限值与上面相同")
    return rule_result("R6", "楼梯梯段净宽", items, notes, empty_finding="未读到楼梯梯段", empty_brief='未读到楼梯梯段')
