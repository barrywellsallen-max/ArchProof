# -*- coding: utf-8 -*-
"""R4 门宽。

门的类别按门服务的房间确定（10/21 产品决定）：两侧都是户内房间时取"更私密"的一侧——
卫生间 > 厨房 > 卧室 > 起居室（含餐厅）；户内与公共空间之间为户门；公共空间与室外之间为公共出入口外门。
房间读不到、读不准或名称有歧义（"门厅""走道""楼梯"可能是户内也可能是公共）时，列出所有可能的类别，
各自判定：结论一致才采用，不一致判"需核对"——不能因识别错误套用更宽松的限值。
宽度取门块宽度，直接作为通行净宽（产品决定），结果注明"按门块宽度判定，未扣除门框与门扇"。
门块与墙洞（V0.2.5）：墙洞量得出且与门块相差超过容差（drawing/extract/door_opening.json）时门块宽度不再可信，按两者较小值判定，
判为"问题"的照判，其余一律"需核对"；墙洞量不出时维持按门块宽度判定。

门两侧的房间（V0.2，10/29）：优先取平面模型的"门两侧房间"（analysis["plan"]，可处理的平面）；平面模型给不出时退回原方法
（drawing/extract/doors.py 沿法线找最近房间名）；两种方法都给出且类别不一致时列出全部候选类别。平面模型一侧可信度为"中"
（推测）时结论最多为"需核对"；为"低"（未识别）时该侧按类别不确定处理。结果写明门类别的来源。
"""
from itertools import product

from drawing.extract.doors import room_category
from drawing.extract.openings import opening_mismatch
from drawing.rules.common import (FAIL, NOT_CHECKED, PASS, SUGGEST, UNKNOWN, clause, combine_candidates, item,
                                  rule_result)

C_55038 = clause("GB 55038", "4.1.14")
C_PUB = clause("GB 55038", "4.2.7")
C_50096 = clause("GB 50096", "5.8.7")
NOTE = "按门块宽度判定，未扣除门框与门扇"
NOTE_MIN = "按门块与墙洞的较小值判定，未扣除门框与门扇"

PRIORITY = {"卫生间": 5, "厨房": 4, "卧室": 3, "起居室": 2, "餐厅": 2}
SERVED = {"卫生间": "卫生间门", "厨房": "厨房门", "卧室": "卧室门", "起居室": "起居室门", "餐厅": "起居室门"}
CHECKED = ("户门", "卧室门", "厨房门", "卫生间门", "起居室门", "公共出入口外门")


def limits(cat, project):
    """→ (强制限值 mm 或 None, 强制条文, 推荐限值 mm, 推荐条文)。"""
    if cat == "户门":
        return (800 if project == "改造" else 900), C_55038, 1000, C_50096
    if cat == "卧室门":
        return 800, C_55038, 900, C_50096
    if cat == "厨房门":
        return 700, C_55038, 800, C_50096
    if cat == "卫生间门":
        return 700, C_55038, 700, C_50096
    if cat == "起居室门":
        return None, None, 900, C_50096
    if cat == "公共出入口外门":
        return 1100, C_PUB, 1200, C_50096
    raise ValueError(cat)


def expand(side, stair_type):
    """一侧 → 可能的空间：('户内', 房间类) / ('户内', None)=未知户内房间 / '公共' / '室外'。"""
    public_ok = stair_type != "套内"
    if not side or not side.get("room") or side.get("uncertain"):
        cands = set(side.get("candidates") or []) if side and side.get("uncertain") else set()
        out = set()
        for c in cands:
            out |= expand({"room": c, "category": c}, stair_type)
        if not side or not side.get("room"):
            out |= {("户内", None), "室外"} | ({"公共"} if public_ok else set())
        return out or {("户内", None), "室外"}
    c = side["category"]
    if c == "公共":
        return {"公共"} if public_ok else {("户内", "楼梯")}
    if c in ("门厅", "走道", "楼梯"):
        return {("户内", c)} | ({"公共"} if public_ok else set())
    return {("户内", c)}


def category(x, y, stair_type):
    """两侧空间 → 可能的门类别集合。"""
    if isinstance(x, str) and isinstance(y, str):
        if {x, y} == {"公共", "室外"}:
            return {"公共出入口外门"}
        return {NOT_CHECKED}
    if isinstance(x, str) or isinstance(y, str):
        return {"户门"}                     # 户内 ↔ 公共 / 室外
    rx, ry = x[1], y[1]
    known = [r for r in (rx, ry) if r is not None]
    if len(known) == 2:
        best = max(known, key=lambda r: PRIORITY.get(r, 0))
        return {SERVED.get(best, NOT_CHECKED)}
    base = known[0] if known else None
    p = PRIORITY.get(base, 0) if base else 0
    # 未知的一侧可能是任何户内房间：服务的房间为已知一侧或比它更私密的房间
    out = {SERVED[r] for r, q in PRIORITY.items() if q >= p and (base is None or q > p or r == base)}
    if base in SERVED:
        out.add(SERVED[base])
    else:
        out.add(NOT_CHECKED)
    return out


def door_categories(door, stair_type):
    sides = door.get("sides") or [None, None]
    a = expand(sides[0] if len(sides) > 0 else None, stair_type)
    b = expand(sides[1] if len(sides) > 1 else None, stair_type)
    cats = set()
    for x, y in product(a, b):
        cats |= category(x, y, stair_type)
    return cats


def plan_doors(a):
    """平面模型中可处理平面上的门：object_id → 门（两侧房间带名称、类别与可信度）。"""
    plan = a.get("plan") or {}
    if plan.get("status") != "完成":
        return {}
    return {d["id"]: d for v in plan.get("views", []) if v.get("status") == "可处理" for d in v.get("doors", [])}


PLAN_DOOR_SPACE = {
    "卧室": "卧室", "起居室/客厅": "起居室", "起居室": "起居室", "餐厅": "餐厅", "厨房": "厨房", "卫生间": "卫生间",
    "阳台": "阳台", "套内过道": "套内过道", "储物间": "储藏", "衣帽间": "储藏", "设备/管井": "管井", "其他": "其他",
    "楼梯间": "公共", "电梯井": "公共", "电梯前室": "公共", "公共走道": "公共", "庭院/室外": "室外",
}


def plan_side_spaces(sd, stair_type):
    """平面模型的一侧 → 可能的空间集合（同 expand 的取值）；该侧给不出（未识别 / 可信度低）时返回 None。
    阶段 3：有用户确认（sd['confirmed']）时按用户的类别映射，不按房间名称正则反推；无确认时保持原逻辑不变。"""
    if not sd or sd.get("confidence") == "低" or not sd.get("room"):
        return None
    if sd["room"] == "室外":
        return {"室外"}
    if sd["room"] == "阳台/平台":
        return {"阳台/平台"}
    if sd["room"] == "柜体":
        return {"柜体"}
    if sd.get("confirmed") and sd.get("category") in PLAN_DOOR_SPACE:
        dc = PLAN_DOOR_SPACE[sd["category"]]
        if dc == "室外":
            return {"室外"}
        if dc == "公共":
            return {("户内", "楼梯")} if sd["category"] == "楼梯间" and stair_type == "套内" else {"公共"}
        return {("户内", dc)}
    out = set()
    for n in (sd.get("names") or [sd.get("name")]):
        if n:
            out |= expand({"room": n, "category": room_category(n)}, stair_type)
    return out or None


def _cats(sp, stair_type):
    cats = set()
    for x, y in product(*sp):
        cats |= category(x, y, stair_type)
    return cats


def plan_categories(pd, stair_type):
    """→ (类别集合, 两侧名称文字, 推测一侧当作未知时的类别集合或 None)；平面模型给不出两侧时返回 None。"""
    if not pd or len(pd.get("sides") or []) != 2:
        return None
    sp = [plan_side_spaces(sd, stair_type) for sd in pd["sides"]]
    if None in sp:
        return None
    names = " ↔ ".join((sd.get("name") or "室外") + ("?" if sd.get("confidence") == "中" else "") for sd in pd["sides"])
    guessed = [sd.get("confidence") == "中" or x == {"柜体"} for sd, x in zip(pd["sides"], sp)]     # 柜门 / 检修门也是推测
    loose = _cats([expand(None, stair_type) if g else x for x, g in zip(sp, guessed)], stair_type) if any(guessed) else None
    if {"阳台/平台"} in sp:
        return {NOT_CHECKED}, names, None
    if {"柜体"} in sp:
        return {NOT_CHECKED}, names, loose
    return _cats(sp, stair_type), names, loose


def _old_definite(d):
    sides = d.get("sides") or []
    return len(sides) == 2 and all(s.get("room") and not s.get("uncertain") for s in sides)


def door_source(d, pd, stair_type):
    """门类别的来源（10/29）→ (类别集合, 来源说明, 两侧名称文字, 推测一侧当作未知时的类别集合或 None)。"""
    old = door_categories(d, stair_type)
    pc = plan_categories(pd, stair_type)
    old_names = " ↔ ".join((s.get("room") or "（未读到）") + ("?" if s.get("uncertain") else "") for s in d.get("sides", []))
    if pc is None:
        why = "平面模型没有这樘门" if not pd else "平面模型给不出两侧房间"
        return old, f"原方法（{why}）", old_names, None
    cats, names, guessed = pc            # guessed：推测一侧当作未知时的类别集合（没有推测的一侧时为 None）
    if _old_definite(d):
        if cats == old:
            return cats, "平面模型与原方法一致", names, guessed
        return cats | old, (f"平面模型与原方法不一致（平面模型：{'、'.join(sorted(cats))}；原方法：{'、'.join(sorted(old))}），"
                            f"列出全部候选"), names, guessed
    return cats, "平面模型", names, guessed


def judge(cat, door, project):
    w = door.get("width_mm")
    f, fc, s, sc = limits(cat, project)
    if cat == "公共出入口外门":
        if f and w < f:
            return FAIL, f"公共出入口外门 {w} mm < {f} mm", fc
        kind, leaves = door.get("kind", ""), door.get("leaves_mm") or []
        if kind in ("双扇平开", "子母门"):
            if max(leaves) < 800:
                return FAIL, f"双扇门中没有一扇 ≥ 800 mm（单扇 {'/'.join(map(str, leaves))} mm）", fc
        elif kind != "单扇平开":
            return UNKNOWN, f"公共出入口外门为{kind}，读不出单扇宽度", fc
    elif f and w < f:
        return FAIL, f"{cat} {w} mm < {f} mm", fc
    if w < s:
        return SUGGEST, f"{cat} {w} mm < {s} mm（推荐值）", sc
    return PASS, f"{cat} {w} mm", sc


def _confirm_door_source(d, pd, cd, uc_rooms, room_by_oid, room_by_vid_rid, view_by_did, stair_type, ucheck_rules=None, udoor_rule=None):
    """阶段 3 / 4：门或相邻房间有用户确认或核对口径时覆盖平面模型两侧再推门类别 → (cats, src, sides, guessed, basis, carried_from, rule_info) | None。"""
    from drawing.rules.r_rooms import HIGH, check_rule_note, door_check_rule_note
    if not cd and not udoor_rule and not (pd and (uc_rooms or ucheck_rules)):
        return None
    v_idx = view_by_did.get(d.get("object_id"))
    if cd:
        syn = []
        for s in cd["sides"]:
            if s in ("室外", "柜体", "阳台/平台"):
                syn.append({"room": s, "name": s, "category": s, "confidence": HIGH})
            else:
                r = room_by_oid.get(s)
                if r is None:
                    syn.append({"room": None, "name": None, "category": None, "confidence": "低"})
                    continue
                cr = uc_rooms.get(s)
                rule = None if cr else (ucheck_rules or {}).get(s)
                if cr:
                    pcat = cr.get("category") or r.get("category")
                    nm = cr.get("name") or pcat
                    syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                                "categories": [pcat], "confidence": HIGH, "confirmed": True})
                elif rule:
                    pcat = rule.get("category") or r.get("category")
                    nm = r.get("name") or pcat
                    syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                                "categories": [pcat], "confidence": HIGH, "confirmed": True})
                else:
                    syn.append({"room": r["id"], "name": r.get("name"), "names": r.get("names") or ([r["name"]] if r["name"] else []),
                                "category": r.get("category"), "categories": r.get("categories") or [], "confidence": r.get("confidence")})
        pd_eff = {**(pd or {"id": d.get("object_id")}), "sides": syn}
        names = " ↔ ".join((sd.get("name") or "未识别") + ("?" if sd.get("confidence") == "中" else "") for sd in syn)
        if "阳台/平台" in (cd.get("sides") or []):
            return {NOT_CHECKED}, "依据你确认的门的两侧", names, None, "门的两侧", cd.get("carried_from"), None
        pc = plan_categories(pd_eff, stair_type)
        if pc is None:
            sp = [plan_side_spaces(sd, stair_type) or expand(None, stair_type) for sd in syn]
            return _cats(sp, stair_type), "依据你确认的门的两侧（其中一侧房间类别尚未识别）", names, None, "门的两侧", cd.get("carried_from"), None
        cats, names, guessed = pc
        return cats, "依据你确认的门的两侧", names, guessed, "门的两侧", cd.get("carried_from"), None

    if udoor_rule:
        syn = []
        used_room_rules = []
        kept_oid = udoor_rule.get("kept_side")
        for s in udoor_rule.get("sides") or []:
            if s in ("室外", "柜体", "阳台/平台"):
                syn.append({"room": s, "name": s, "category": s, "confidence": HIGH})
            else:
                r = room_by_oid.get(s)
                if r is None:
                    syn.append({"room": None, "name": None, "category": None, "confidence": "低"})
                    continue
                cr = uc_rooms.get(s)
                rule = None if cr else (ucheck_rules or {}).get(s)
                if cr:
                    pcat = cr.get("category") or r.get("category")
                    nm = cr.get("name") or pcat
                    syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                                "categories": [pcat], "confidence": HIGH, "confirmed": True})
                elif rule:
                    used_room_rules.append(rule)
                    pcat = rule.get("category") or r.get("category")
                    nm = r.get("name") or pcat
                    syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                                "categories": [pcat], "confidence": HIGH, "confirmed": True})
                elif s != kept_oid and udoor_rule.get("target") == "识别房间":
                    pcat = r.get("category")
                    nm = r.get("name") or pcat or "未识别"
                    syn.append({"room": r["id"], "name": nm,
                                "names": r.get("names") or ([nm] if pcat or r.get("name") else []),
                                "category": pcat, "categories": [pcat] if pcat else [],
                                "confidence": HIGH, "confirmed": True})
                else:
                    syn.append({"room": r["id"], "name": r.get("name"), "names": r.get("names") or ([r["name"]] if r["name"] else []),
                                "category": r.get("category"), "categories": r.get("categories") or [], "confidence": r.get("confidence")})
        pd_eff = {**(pd or {"id": d.get("object_id")}), "sides": syn}
        names = " ↔ ".join((sd.get("name") or "未识别") + ("?" if sd.get("confidence") == "中" else "") for sd in syn)
        note_parts = []
        seen_rids = set()
        for rr in used_room_rules:
            rid_k = rr.get("rule_id")
            if rid_k not in seen_rids:
                seen_rids.add(rid_k)
                note_parts.append(check_rule_note(rr))
        note_parts.append(door_check_rule_note(udoor_rule))
        src_note = "平面模型" + "".join(note_parts)
        rinfo = {**udoor_rule, "kind": "door"}
        if udoor_rule.get("target") in ("阳台/平台", "柜体"):
            return {NOT_CHECKED}, src_note, names, None, "核对口径", None, rinfo
        pc = plan_categories(pd_eff, stair_type)
        if pc is None:
            sp = [plan_side_spaces(sd, stair_type) or expand(None, stair_type) for sd in syn]
            return _cats(sp, stair_type), f"{src_note}（其中一侧房间类别尚未识别）", names, None, "核对口径", None, rinfo
        cats, names, _ = pc
        return cats, src_note, names, None, "核对口径", None, rinfo

    # 仅房间被用户确认或核对口径命中：更新该门对应的两侧信息
    touched = False
    user_confirmed = False
    used_rules = []
    cf = None
    syn = []
    for sd in pd.get("sides") or []:
        rid = sd.get("room")
        r = room_by_vid_rid.get((v_idx, rid)) if rid and v_idx is not None else None
        oid = r.get("object_id") if r else None
        cr = uc_rooms.get(oid) if oid else None
        rule = None if cr else ((ucheck_rules or {}).get(oid) if oid else None)
        if cr:
            touched = True
            user_confirmed = True
            cf = cf or cr.get("carried_from")
            pcat = cr.get("category") or r.get("category")
            nm = cr.get("name") or pcat
            syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                        "categories": [pcat], "confidence": HIGH, "confirmed": True})
        elif rule:
            touched = True
            used_rules.append(rule)
            pcat = rule.get("category") or r.get("category")
            nm = r.get("name") or pcat
            syn.append({"room": r["id"], "name": nm, "names": [pcat], "category": pcat,
                        "categories": [pcat], "confidence": HIGH, "confirmed": True})
        else:
            syn.append(sd)
    if not touched:
        return None
    pd_eff = {**pd, "sides": syn}
    pc = plan_categories(pd_eff, stair_type)
    names = " ↔ ".join((sd.get("name") or "未识别") + ("?" if sd.get("confidence") == "中" else "") for sd in syn)
    if user_confirmed:
        basis, rinfo = "功能分区", None
        src_base = "平面模型（依据你确认的功能分区）"
        seen_rids = set()
        for rc in used_rules:
            rid_k = rc.get("rule_id")
            if rid_k not in seen_rids:
                seen_rids.add(rid_k)
                src_base += check_rule_note(rc)
    else:
        basis, rinfo = "核对口径", used_rules[0]
        src_base = f"平面模型{check_rule_note(rinfo)}"
    if pc is None:
        sp = [plan_side_spaces(sd, stair_type) or expand(None, stair_type) for sd in syn]
        src = f"{src_base}（其中一侧房间类别尚未识别）" if not user_confirmed else src_base
        return _cats(sp, stair_type), src, names, None, basis, cf, rinfo
    cats, names, guessed = pc
    return cats, src_base, names, guessed, basis, cf, rinfo


def run_r4(a, premise):
    from drawing.rules.r_rooms import check_rule_fields, check_rule_note, confirm_note, door_check_rule_note
    doors = a.get("doors", {}).get("doors", [])
    numbered = any(d.get("code_form") == "含尺寸" for d in doors)
    uobj = (a.get("user") or {}).get("objects") or {}
    uconfirm = (a.get("user") or {}).get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    ucheck_rules = (a.get("user") or {}).get("check_rules") or {}
    udoor_rules = (a.get("user") or {}).get("door_check_rules") or {}
    pdoors = plan_doors(a)
    room_by_oid, room_by_vid_rid, view_by_did = {}, {}, {}
    if uc_rooms or uc_doors or ucheck_rules or udoor_rules:
        for v in (a.get("plan") or {}).get("views", []):
            if v.get("status") != "可处理":
                continue
            vi = v.get("index")
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    room_by_oid[r["object_id"]] = r
                room_by_vid_rid[(vi, r["id"])] = r
            for pd in v.get("doors", []):
                view_by_did[pd["id"]] = vi
    items = []
    for d in doors:
        loc = d.get("location", {})
        oid = d.get("object_id")
        ucat = uobj.get(oid, {}).get("category")
        cd = uc_doors.get(oid)
        drule = None if (cd or ucat) else udoor_rules.get(oid)
        c_src = _confirm_door_source(
            d, pdoors.get(oid), cd, uc_rooms, room_by_oid, room_by_vid_rid, view_by_did,
            premise.stair_type, ucheck_rules=ucheck_rules, udoor_rule=drule,
        )
        c_basis, c_carried, c_rule = None, None, None
        if c_src is not None:
            cats, src, sides, guessed, c_basis, c_carried, c_rule = c_src
        else:
            cats, src, sides, guessed = door_source(d, pdoors.get(oid), premise.stair_type)
        if ucat and not cd:
            cats, src, guessed = {ucat}, "用户提供", None
            c_rule = None
            if c_basis == "核对口径":
                c_basis = None
        elif guessed is not None:
            guessed |= cats
        if not src.startswith("原方法") and loc.get("rooms") != sides:     # 定位文字中的两侧房间换成平面模型的结果
            old_r = loc.get("rooms") or ""
            text = (loc.get("text") or "").replace(old_r, sides) if old_r else " / ".join(x for x in (loc.get("text"), sides) if x)
            loc = {**loc, "rooms": sides, "text": text}
        head = f"门 {d.get('width_mm')} mm（{sides}）"
        tail = f"门类别来源：{src}"
        if c_rule:
            cnote = door_check_rule_note(c_rule) if c_rule.get("kind") == "door" else check_rule_note(c_rule)
            tail_note = "" if cnote in src else cnote
            cfields = {"user_provided": True, "user_basis": c_basis, **check_rule_fields(c_rule)}
        else:
            cnote = confirm_note(c_basis, c_carried) if c_basis else ""
            # 门类别来源已写明"依据你确认的…"时，末尾不再重复追加同一句注明（沿用版本号仍保留）
            tail_note = (f"（沿用第 {c_carried} 版）" if c_carried else "") if (c_basis and f"依据你确认的{c_basis}" in src) else cnote
            cfields = {"user_provided": True, "user_basis": c_basis} if c_basis else {}
        has_balcony = (
            ("阳台/平台" in (cd.get("sides") or [])) if cd else (
                (drule.get("target") == "阳台/平台") if drule else any(
                    sd.get("room") == "阳台/平台" for sd in ((pdoors.get(oid) or {}).get("sides") or [])
                )
            )
        )
        checked = sorted(c for c in cats if c != NOT_CHECKED)
        op = dict(opening_mm=(d.get("opening") or {}).get("width_mm"), opening_status=(d.get("opening") or {}).get("status"))
        if not checked and has_balcony:
            bal_note = cnote or "（依据你确认的门的两侧）"
            items.append(item(head, NOT_CHECKED, f"阳台门，不检查门宽{bal_note}", None, loc,
                              object_id=oid, category_source=src, **op, **(cfields or {"user_provided": True, "user_basis": "门的两侧"}), brief='阳台门，不检查门宽', notes=[]))
            continue
        if d.get("width_mm") is None:
            items.append(item(head, UNKNOWN, "门块宽度读不到" + cnote, C_55038, loc, object_id=oid, category_source=src, **cfields, brief='门块宽度读不到', notes=[]))
            continue
        small = opening_mismatch(d)
        dj = {**d, "width_mm": small} if small is not None else d      # 判定用的门宽
        mism = f"门块宽 {d['width_mm']} mm 与墙洞宽 {d['opening']['width_mm']} mm 不一致" if small is not None else ""
        note = NOTE if small is None else NOTE_MIN
        if not checked and guessed is not None and d.get("width_mm") is not None:
            # 平面模型判为不检查、但依据的一侧是推测：推测的一侧换成其他房间时可能属于检查范围且结论不是"未发现问题"，仍判需核对
            loose = {c: judge(c, dj, premise.project)[0] for c in sorted(x for x in guessed if x != NOT_CHECKED)}
            if any(v != PASS for v in loose.values()):
                desc = "；".join(f"{c} → {v}" for c, v in loose.items())
                items.append(item(head, UNKNOWN, f"按平面模型不属于 R4 检查的门，但门一侧房间为推测；推测的一侧换成其他房间时可能为：{desc}。"
                                                 f"{note}。{tail}{tail_note}", C_55038, loc, object_id=oid, category_source=src, **op, **cfields, brief='一侧房间为推测，可能需检查', notes=door_notes(src, small, cfields)))
                continue
        if not checked:      # 先判类别：不在检查范围的门不做编号自检
            items.append(item(head, NOT_CHECKED, f"不属于 R4 检查的门（如阳台门、储藏间门、公共空间之间的门）。{tail}{tail_note}", None, loc,
                              object_id=oid, category_source=src, **op, **cfields, brief='不属于门宽检查范围', notes=[]))
            continue
        small_fail = small is not None and any(judge(c, dj, premise.project)[0] == FAIL for c in checked)   # 按较小值判为问题的照判
        if numbered and d.get("code_check") not in ("一致", "自定义编号，跳过自检") and not small_fail:
            extra = "；" + "；".join(d["notes"]) if d.get("notes") else ""
            items.append(item(head, UNKNOWN, f"编号自检：{d.get('code_check')}（图中门编号含尺寸，这樘门的编号无法与门宽核对{extra}）。"
                              + (f"{mism}，请核对。" if mism else "") + f"{note}。{tail}{tail_note}",
                              C_55038, loc, object_id=oid, category_source=src, **op, **cfields, brief='门缺编号，无法核对门宽' if d.get('code_check') == '缺编号' else '门编号与门宽不一致', notes=door_notes(src, small, cfields)))
            continue
        res = [(c, *judge(c, dj, premise.project)) for c in checked]
        if NOT_CHECKED in cats:
            res.append((NOT_CHECKED, PASS, "不在检查范围", None))
        st = combine_candidates([r[1] for r in res])
        original_status = st
        cap = ""
        if guessed is not None and st in (FAIL, SUGGEST):        # 平面模型一侧为推测：最多需核对
            cfields["_brief_cap"] = st
            cap, st = f"（原判：{st}；门一侧房间为推测，结论最多为需核对）", UNKNOWN
        elif guessed is not None and st == PASS:
            # 推测的一侧当作未知后结论不同：不据推测判"未发现问题"（错误通过 = 0）
            loose = [judge(c, dj, premise.project)[0] for c in sorted(x for x in guessed if x != NOT_CHECKED)]
            if NOT_CHECKED in guessed:
                loose.append(PASS)
            if combine_candidates(loose) != PASS:
                cap, st = "（门一侧房间为推测，推测的一侧换成其他房间时结论不同，不据推测判未发现问题）", UNKNOWN
        if small is not None:             # 门块与墙洞不一致：按较小值判为问题的照判，其余需核对
            cap += f"。{mism}，按两者中较小值判定为{st}" + ("" if st == FAIL else "，请核对")
            st = st if st == FAIL else UNKNOWN
        if len(res) == 1:
            c, s_, why, cl = res[0]
            items.append(item(head, st, f"类别：{c}；{why}{cap}。{note}。{tail}{tail_note}", cl, loc, category=c, object_id=oid,
                              category_source=src, **op, **cfields, brief=door_brief(c, dj, premise.project, guessed, small), notes=door_notes(src, small, cfields)))
        else:
            desc = "；".join(f"{c} → {s_}" for c, s_, _, _ in res)
            cl = next((r[3] for r in res if r[1] == FAIL), None) or next((r[3] for r in res if r[3]), C_55038)
            items.append(item(head, st, f"门的类别不确定，可能为：{desc}" + ("" if st != UNKNOWN or cap else "，结论不一致") + f"{cap}。{note}。{tail}{tail_note}",
                              cl, loc, category="/".join(c for c, *_ in res), object_id=oid, category_source=src, **op, **cfields, brief='门类别不确定，结论不一', notes=door_notes(src, small, cfields)))
    notes = [NOTE]
    unmeasured = sum(1 for d in doors if d.get("width_mm") is not None and "opening" in d and (d["opening"] or {}).get("width_mm") is None)
    if unmeasured:
        notes.append(f"{unmeasured} 樘门量不出墙洞宽度，只按门块宽度判定")
    if not pdoors:
        from drawing.plan.integrate import unavailable_reason
        notes.append("门两侧房间按原方法（沿法线找最近房间名）：" + (unavailable_reason(a.get("plan")) or "平面模型中没有可处理的门"))
    if not numbered:
        notes.append("图中没有含尺寸的门编号，跳过编号自检，只用门块宽度")
    ex = a.get("doors", {}).get("stats", {}).get("excluded_by_view") or {}
    if ex:
        notes.append("大样、立面、屋顶等视图中的门不参与统计：" + "、".join(f"{k} {v} 樘" for k, v in ex.items()))
    for it in items:
        pd = pdoors.get(it.get("object_id")) or {}
        if pd.get("deleted_room_side") and not pd.get("user_sides_confirmed") and not uc_doors.get(it.get("object_id")):
            it["status"] = UNKNOWN
            it["finding"] += "（这扇门连着你删除的房间，请确认这一侧是什么）"
            it["brief"] = "删除房间后的门侧待确认"
        cap_status = it.pop("_brief_cap", None)
        if cap_status and it.get("notes") is not None:
            it["notes"] = [f"原判 {cap_status}·推测封顶", *it["notes"]][:4]
    return rule_result("R4", "门宽", items, notes, empty_finding="未读到 T3 门块", empty_brief='未读到 T3 门块')


def door_notes(source, small, fields):
    notes = ['按两者较小值' if small is not None else '按门块宽度', '未扣门框门扇']
    if fields.get('user_basis') == '核对口径':
        notes.append('按核对口径')
    elif fields.get('user_basis'):
        notes.append('依据你的确认')
    else:
        notes.append('类别来源：平面' if source.startswith('平面') else '类别来源：原方法')
    return notes


def door_brief(category, door, project, guessed, small):
    if small is not None:
        return '门块宽与墙洞宽不一致'
    category = '外门' if category == '公共出入口外门' else category
    width = door['width_mm']
    required, _, recommended, _ = limits('公共出入口外门' if category == '外门' else category, project)
    if required and width < required:
        return f'{category} {width:g} mm，小于 {required:g} mm'
    if category == '外门':
        if door.get('kind') not in ('单扇平开', '双扇平开', '子母门'):
            return '无开启弧线，读不出单扇宽'
        if door.get('kind') in ('双扇平开', '子母门') and max(door.get('leaves_mm') or [0]) < 800:
            return '双扇门没有一扇达到 800 mm'
    if recommended and width < recommended:
        return f'{category} {width:g} mm，小于推荐 {recommended:g} mm'
    if guessed is not None:
        return f'{category} {width:g} mm，一侧为推测'
    return f'{category} {width:g} mm'
