# -*- coding: utf-8 -*-
"""V0.3 疏散规则（第二批，docs/图纸自查规则_V0.3.md）：R13 安全出口数量、R14 前室使用面积与短边、R15 楼梯间与前室的门的开启方向、R16 疏散走道与首层疏散外门净宽。

数据：疏散模型（analysis["egress"]，drawing/egress/）与读图层的门（门块与墙洞）。限值与误差带在 egress_rules.json。
- 只适用于有公共楼梯的住宅；套内楼梯的低层住宅判"不适用"（前提选套内，或前提没有选"公共"且图上明确没有公共楼梯、电梯与公共走道）；
- 疏散模型不可用时四条规则都判"需核对"并写明原因；未建出平面模型的平面单独列一项"需核对"，不当作没有问题；
- 推测空间（系统补出的连廊、门厅）按规则正常判定（V0.3 第七节第 2 条），说明中注明；
- 建筑高度：用户填写 > 图中文字 > 由标高推算。结论不依赖高度时直接采用；依赖高度而高度是推算的，结论最多"需核对"；读不到时按可能的高度分档判断，结论一致才采用。
"""
import json
import re
from pathlib import Path

from drawing.rules.brief import ante_brief
from drawing.extract.openings import opening_mismatch
from drawing.rules.common import (FAIL, NOT_APPLICABLE, PASS, UNKNOWN, clause, item, rule_result)
from drawing.rules.r_levels import USER_NOTE
from drawing.rules.r_rooms import check_rule_fields, confirm_note, door_check_rule_note, edit_note

C_R13 = clause("GB 55037", "7.3.1")
C_SMOKE = clause("GB 55037", "7.1.8")
C_FIRE = clause("GB 55037", "2.2.8")
C_R15 = clause("GB 55037", "7.1.6")
C_R16 = clause("GB 55037", "7.1.4")
NAMES = {"R13": "安全出口数量", "R14": "前室使用面积与短边", "R15": "楼梯间与前室的门的开启方向", "R16": "疏散走道与首层疏散外门净宽"}
ASK_HEIGHT = "请补充建筑高度"
INFERRED_NOTE = "路线经过系统补出的空间"
NA_NOTE = "不适用：套内楼梯"
ASK_FIRE = "图上未标注是否为消防电梯，请核对"
REFUGE_NOTE = "避难层：门开向避难间"
ANTE_CATEGORIES = ("前室", "合用前室", "消防电梯前室")
_CFG = None


def config():
    global _CFG
    if _CFG is None:
        _CFG = json.loads(Path(__file__).with_name("egress_rules.json").read_text(encoding="utf-8"))
    return _CFG


# ---------------------------------------------------------------- 公共
def state(a):
    """→ (可用, 原因)。"""
    e = a.get("egress")
    if not e:
        return False, "读图明细中没有疏散模型结果（改版前的任务或未运行）"
    if e.get("status") != "完成":
        return False, f"疏散模型{e.get('status')}：{e.get('reason') or ''}".rstrip("：")
    return True, ""


def _views(a):
    return [v for v in (a.get("egress") or {}).get("views", []) if "skipped" not in v]


def _where(v, what, x=None, y=None):
    from drawing.sheets import floor_text
    fl = v.get("floors") or []
    loc = {"view": v["title"], "floors": fl, "rooms": what, "text": " / ".join([v["title"]] + ([floor_text(fl)] if fl else []) + [what])}
    if x is not None:
        loc.update(x=round(x), y=round(y))
    return loc


def skipped_item(a):
    """未建出平面模型的平面：没有检查，不当作没有问题。"""
    sk = [v for v in (a.get("egress") or {}).get("views", []) if "skipped" in v]
    if not sk:
        return []
    txt = "；".join(f"{v['title']}（{v['skipped']}）" for v in sk[:4]) + ("等" if len(sk) > 4 else "")
    return [item("未建出平面模型的平面", UNKNOWN, f"{len(sk)} 张平面没有建出平面模型，未检查：{txt}", None, {}, object_id="egress-skipped", count=len(sk), brief=f'{len(sk)} 张平面未建模型，未检查', notes=[])]


def not_applicable(a, premise):
    """套内楼梯的低层住宅。前提选"套内"直接认定；前提选"公共"不认定；"不确定"时图上要同时满足：有户、没有任何可走的公共空间与电梯、楼梯都不通公共空间、高度或层数明确是低层。"""
    st = getattr(premise, "stair_type", "不确定") if premise is not None else "不确定"
    if st == "套内":
        return True
    if st == "公共":
        return False
    views = _views(a)
    if not views or not any(v["unit_doors"] for v in views):
        return False
    if any(s["category"] != "楼梯间" for v in views for s in v["spaces"]):
        return False
    if any(not s["doors"] or set(s.get("door_sides") or []) == {"室外"} for v in views for s in v["stairs"]):
        return False
    cfg = config()["not_applicable"]
    h = height_of(a, premise)
    if h["value_m"] is not None and h["value_m"] <= cfg["max_height_m"]:
        return True
    top = ((a.get("levels") or {}).get("top_floor") or {})
    n = max([x for x in (top.get("plan"), top.get("table")) if x], default=None)
    return n is not None and n <= cfg["max_storeys"]


def blanket(rid, status, finding):
    return {"id": rid, "name": NAMES[rid], "status": status, "counts": {}, "items": [item("整体", status, finding, brief='疏散模型不可用，无法检查', notes=[])], "notes": []}


def _guard(rid, a, premise):
    ok, why = state(a)
    if not ok:
        return blanket(rid, UNKNOWN, f"疏散模型不可用，无法检查：{why}")
    if not_applicable(a, premise):
        return blanket(rid, NOT_APPLICABLE, f"{NA_NOTE}（本条只适用于有公共楼梯的住宅）")
    return None


# ---------------------------------------------------------------- 建筑高度
def height_of(a, premise=None):
    """建筑高度与来源 → {value_m, source: 用户提供 | 文字 | 推算 | None, basis}。"""
    ub = (a.get("user") or {}).get("building") or {}
    v = ub.get("building_height_m")
    if v is None and premise is not None:
        v = getattr(premise, "building_height_m", None)
    if v is not None:
        return {"value_m": float(v), "source": "用户提供", "basis": USER_NOTE}
    return (a.get("egress") or {}).get("height") or {"value_m": None, "source": None, "basis": "读不到建筑高度"}


# ---------------------------------------------------------------- R13
YES, NO, NEAR = "须设", "不须设", "接近"


def _vs(value, limit, tol):
    if value > limit + tol:
        return YES
    if value < limit - tol:
        return NO
    return NEAR


def _area_case(u):
    """单元面积一款 → (须设 / 不须设 / 接近, 说明)。切分近似的面积接近限值（±5%）时不确定。"""
    c, t = config()["r13"], config()["tolerance"]
    lim = c["max_single_area_m2"]
    area = u.get("floor_area_m2")
    if area is None:
        return NEAR, f"单元面积读不出（{u.get('area_basis') or '没有闭合的外墙外轮廓'}）"
    split = "切分" in (u.get("area_basis") or "")
    tol = lim * c["split_area_rel"] if split else max(t["area_abs_m2"], t["area_rel"] * lim)
    r = _vs(area, lim, tol)
    return r, f"单元该层建筑面积 {area:.2f} m²" + ("（多单元相连，切分近似）" if split else "")


def _bands(height):
    """可能的高度档 → [(档名, 高度 ≤ 27、27–54、> 54 中的哪些)]。高度已知时只有一档；读不到时三档都有可能。"""
    c = config()["r13"]
    v = height["value_m"]
    if v is None:
        return ["low", "mid", "high"]
    return ["low"] if v <= c["height_mid_m"] else (["mid"] if v <= c["height_high_m"] else ["high"])


def _band_case(band, dist, unresolved):
    """按高度档与最远户门距离 → 须设 / 不须设 / 接近。"""
    c, t = config()["r13"], config()["tolerance"]
    if band == "high":
        return YES
    lim = c["distance_low_m"] if band == "low" else c["distance_mid_m"]
    if dist is None:
        return NEAR
    r = _vs(dist, lim, t["distance_m"])
    return NEAR if (r == NO and unresolved) else r       # 有户门路径未求出：已求出的都不超，也不能说不须设


def unit_facts(v, u, height):
    """一个单元一层的判断：是否须设 2 个安全出口。→ {must, dist, unresolved, far, area_case, area_text, dependent}。must：是 / 否 / 待定。"""
    hs = set(u["households"])
    ps = [p for p in v["paths"] if p["unit"] in hs]
    done = [p for p in ps if p["status"] == "已求出"]
    far = max(done, key=lambda p: (p["length_m"], p["door"]), default=None)
    unresolved = len(ps) - len(done) + sum(1 for d in v["unit_doors"] if d["unit"] in hs and d.get("status") != "已识别")
    dist = far["length_m"] if far else None
    area_case, area_text = _area_case(u)
    all_bands = [_band_case(b, dist, unresolved) for b in ("low", "mid", "high")]
    cases = [_band_case(b, dist, unresolved) for b in _bands(height)]
    if area_case == YES:
        must = "是"
    elif area_case == NEAR or NEAR in cases or len(set(cases)) > 1:
        must = "待定" if not (YES in cases and NEAR not in cases and len(set(cases)) == 1) else "是"
    else:
        must = "是" if cases[0] == YES else "否"
    # 这个结论是否依赖高度：三档结论都相同（或面积已决定）时不依赖
    dependent = area_case != YES and len(set(all_bands)) > 1
    return {"must": must, "dist": dist, "unresolved": unresolved, "far": far, "area_case": area_case, "area_text": area_text, "dependent": dependent}


def _height_text(h):
    if h["value_m"] is None:
        return "建筑高度读不到"
    return f"建筑高度 {h['value_m']:g} m（{ {'用户提供': USER_NOTE, '文字': '图中文字', '推算': '由标高推算'}.get(h['source'], '') }）"


def _confirm_ctx(a):
    """提取阶段 3 确认集合与平面房间/门映射；无确认与门口径时返回 None（不改变原判定路径）。"""
    u = a.get("user") or {}
    uconfirm = u.get("confirm") or {}
    uc_rooms = uconfirm.get("rooms") or {}
    uc_doors = uconfirm.get("doors") or {}
    udoor_rules = u.get("door_check_rules") or {}
    if not uc_rooms and not uc_doors and not udoor_rules:
        return None
    oid_by_rid, doors_of_room, door_sides, unit_rooms = {}, {}, {}, {}
    for v in (a.get("plan") or {}).get("views", []):
        if v.get("status") != "可处理":
            continue
        vi = v.get("index")
        oid_by_rid[vi] = {r["id"]: r.get("object_id") for r in v.get("rooms", []) if r.get("id")}
        rmap, dmap = {}, {}
        for d in v.get("doors", []):
            did = d.get("id")
            sids = [sd.get("room") for sd in (d.get("sides") or []) if sd.get("room")]
            dmap[did] = sids
            for rid in sids:
                rmap.setdefault(rid, set()).add(did)
        doors_of_room[vi] = rmap
        door_sides[vi] = dmap
        unit_rooms[vi] = {u_["id"]: list(u_.get("rooms") or []) for u_ in v.get("units", [])}
    return {
        "rooms": uc_rooms, "doors": uc_doors, "door_rules": udoor_rules,
        "oid_by_rid": oid_by_rid, "doors_of_room": doors_of_room,
        "door_sides": door_sides, "unit_rooms": unit_rooms,
    }


def _edited_rooms(a, vi, rids):
    """这张平面里被用户改过边界（调整 / 切分 / 合并）的房间，限于 rids（阶段 3 任务 ⑤b）。"""
    for pv in (a.get("plan") or {}).get("views", []):
        if pv.get("index") == vi:
            by = {r["id"]: r for r in pv.get("rooms", [])}
            return [by[x] for x in rids if x in by and by[x].get("boundary_edit")]
    return []


def _confirm_basis(ctx, vi, room_ids=(), door_ids=(), include_adj_rooms=False, include_room_doors=True, door_first=False):
    """判断一条疏散检查项是否受用户确认或门口径影响 → (user_provided, user_basis, carried_from, door_rule)。"""
    if ctx is None:
        return False, None, None, None
    uc_rooms, uc_doors, udoor_rules = ctx["rooms"], ctx["doors"], ctx.get("door_rules") or {}
    oids = ctx["oid_by_rid"].get(vi) or {}
    rmap = ctx["doors_of_room"].get(vi) or {}
    dmap = ctx["door_sides"].get(vi) or {}
    rset = {rid for rid in room_ids if rid}
    dset = {did for did in door_ids if did}
    if include_room_doors:
        for rid in list(rset):
            dset |= rmap.get(rid, set())
    if include_adj_rooms:
        for did in list(dset):
            rset |= set(dmap.get(did, ()))
    room_hits = [oids[rid] for rid in sorted(rset) if oids.get(rid) in uc_rooms]
    door_hits = [did for did in sorted(dset) if did in uc_doors]
    door_rule_hits = [did for did in sorted(dset) if did in udoor_rules and did not in uc_doors]
    if door_first and door_hits:
        cf = next((uc_doors[did].get("carried_from") for did in door_hits if uc_doors[did].get("carried_from")), None)
        return True, "门的两侧", cf, None
    if door_first and door_rule_hits:
        return True, "核对口径", None, udoor_rules[door_rule_hits[0]]
    if room_hits:
        cf = next((uc_rooms[oid].get("carried_from") for oid in room_hits if uc_rooms[oid].get("carried_from")), None)
        return True, "功能分区", cf, None
    if door_hits:
        cf = next((uc_doors[did].get("carried_from") for did in door_hits if uc_doors[did].get("carried_from")), None)
        return True, "门的两侧", cf, None
    if door_rule_hits:
        return True, "核对口径", None, udoor_rules[door_rule_hits[0]]
    return False, None, None, None


def run_r13(a, premise):
    g = _guard("R13", a, premise)
    if g:
        return g
    h = height_of(a, premise)
    ctx = _confirm_ctx(a)
    items = skipped_item(a)
    for v in _views(a):
        items += _r13_view(v, h, ctx)
    return rule_result("R13", NAMES["R13"], items, ["安全出口：标准层数疏散楼梯间，首层数直通室外的门；单元 = 共用同一部（或同一组）疏散楼梯的住户",
                                                    "剪刀楼梯本批不识别，按 1 部计；距离从户门沿可走路线量到最近安全出口"],
                       empty_finding="没有识别出住宅单元与户门", empty_brief='未识别出可检查的对象')


def _r13_view(v, h, ctx=None):
    items = []
    vi = v.get("index")
    orphan = sorted({d["unit"] for d in v["unit_doors"] if d.get("status") != "已识别"})
    for u in v["units"]:
        if not u["households"]:
            continue
        items.append(_r13_unit(v, u, h, ctx))
    if orphan:
        rids = {rid for hid in orphan for rid in ((ctx or {}).get("unit_rooms") or {}).get(vi, {}).get(hid, ())}
        c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=rids, include_adj_rooms=True, include_room_doors=True)
        f = f"{len(orphan)} 户没有找到通向公共空间的门（{'、'.join(orphan[:6])}），单元与疏散距离都未识别"
        if c_drule:
            f += door_check_rule_note(c_drule)
        elif c_up:
            f += confirm_note(c_basis, c_cf)
        items.append(item(f"{v['title']} 未归入单元的户", UNKNOWN, f, C_R13, _where(v, "未归入单元的户"),
                          object_id=f"r13-{v['index']}-orphan",
                          **({"user_provided": True, "user_basis": c_basis} if c_up else {}),
                          **(check_rule_fields(c_drule) if c_drule else {}), brief='户门未连通公共空间', notes=[]))
    if not v["units"] and not orphan and v["stairs"]:
        rids = {s["id"] for s in v["stairs"] if s.get("id")}
        dids = {did for s in v["stairs"] for did in (s.get("doors") or [])}
        c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=rids, door_ids=dids, include_adj_rooms=True, include_room_doors=True)
        f = f"有 {len(v['stairs'])} 部楼梯，但没有识别出通向它们的公共空间和户门"
        if c_drule:
            f += door_check_rule_note(c_drule)
        elif c_up:
            f += confirm_note(c_basis, c_cf)
        items.append(item(f"{v['title']} 单元未识别", UNKNOWN, f, C_R13, _where(v, "楼梯间"),
                          object_id=f"r13-{v['index']}-none",
                          **({"user_provided": True, "user_basis": c_basis} if c_up else {}),
                          **(check_rule_fields(c_drule) if c_drule else {}), brief='未识别出楼梯的公共空间和户门', notes=[]))
    return items


def _r13_unit(v, u, h, ctx=None):
    fx = unit_facts(v, u, h)
    n = u["exit_count"]
    far = fx["far"]
    parts = [f"{len(u['households'])} 户", f"安全出口 {n} 个（{'直通室外的门' if v.get('ground') else '疏散楼梯间'}）", fx["area_text"]]
    if far:
        parts.append(f"最远户门 {far['length_m']:.2f} m（{far['exit_kind']}）")
    if fx["unresolved"]:
        parts.append(f"{fx['unresolved']} 条户门路径未求出")
    head = "，".join(parts)
    guessed = far is not None and bool(far.get("inferred_spaces"))
    user = False
    if n >= 2:
        st, f = PASS, f"已有 {n} 个安全出口。{head}"
    elif n == 0:
        st, f = UNKNOWN, f"这个单元这一层没有识别出安全出口。{head}"
    elif fx["must"] == "是":
        st, f = FAIL, f"须设 2 个安全出口，只有 1 个（{_why_must(fx, h)}）。{head}"
        if fx["dependent"] and h["source"] == "推算":
            st, f = UNKNOWN, f"{f}（原判：问题；{_height_text(h)}，由推算得出的结论最多为需核对，{ASK_HEIGHT}）"
        user = fx["dependent"] and h["source"] == "用户提供"
    elif fx["must"] == "否":
        st, f = PASS, f"不须设 2 个安全出口（{_height_text(h)}，距离与面积都未到限值）。{head}"
        if fx["dependent"] and h["source"] == "推算":
            st, f = UNKNOWN, f"{f}（原判：未发现问题；{_height_text(h)}，由推算得出的结论最多为需核对，{ASK_HEIGHT}）"
        user = fx["dependent"] and h["source"] == "用户提供"
    else:
        st, f = UNKNOWN, f"只有 1 个安全出口，是否须设 2 个无法确定：{_why_pending(fx, h)}。{head}"
        user = h["source"] == "用户提供" and fx["dependent"]
    if u.get("maybe_scissors") and n == 1 and st != PASS:
        if st == FAIL:
            st, f = UNKNOWN, f"{f}（原判：问题）"
        f += "；可能为剪刀楼梯，请核对（本批按 1 部计）"
    if v.get("unit_check", {}).get("status") == "未识别" and st == FAIL:
        st, f = UNKNOWN, f"{f}（原判：问题；单元文字与连通分组对不上，单元划分不确定）"
    if guessed:
        f += f"；{INFERRED_NOTE}"
    vi = v.get("index")
    hs = set(u.get("households") or [])
    rids = set(u.get("spaces") or []) | set(u.get("stairs") or []) | {
        rid for hid in hs for rid in ((ctx or {}).get("unit_rooms") or {}).get(vi, {}).get(hid, ())
    }
    dids = set(u.get("exit_doors") or []) | {
        p.get("door") for p in v.get("paths", []) if p.get("unit") in hs and p.get("door")
    } | {
        d.get("door") for d in v.get("unit_doors", []) if d.get("unit") in hs and d.get("door")
    }
    c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=rids, door_ids=dids, include_adj_rooms=True, include_room_doors=True)
    if c_drule:
        f += door_check_rule_note(c_drule)
        up, ubasis = True, c_basis
    elif c_up:
        f += confirm_note(c_basis, c_cf)
        up, ubasis = True, c_basis
    else:
        up, ubasis = user, None
    x, y = (far["points"][0] if far else (None, None))
    return item(f"{u['id']}（{len(u['households'])} 户，{n} 个安全出口）", st, f, C_R13, _where(v, u["id"], x, y), object_id=f"r13-{v['index']}-{u['id']}", unit=u["id"],
                exit_count=n, floor_area_m2=u.get("floor_area_m2"), farthest_m=fx["dist"], user_provided=up,
                **({"user_basis": ubasis} if ubasis else {}),
                **(check_rule_fields(c_drule) if c_drule else {}), brief=('未识别出安全出口' if n == 0 else ('缺建筑高度，出口数无法判定' if h['value_m'] is None else ('安全出口数不足' if fx['must'] == '是' else '安全出口数是否满足尚不确定'))) , notes=(['请补充建筑高度'] if h['value_m'] is None else []) + (['路线经补出空间'] if guessed else []) + (['可能为剪刀楼梯'] if u.get('maybe_scissors') and n == 1 and st != PASS else []))


def _why_must(fx, h):
    c = config()["r13"]
    out = []
    if fx["area_case"] == YES:
        out.append(f"单元该层建筑面积大于 {c['max_single_area_m2']} m²")
    if h["value_m"] is not None and h["value_m"] > c["height_high_m"]:
        out.append(f"建筑高度大于 {c['height_high_m']} m")
    if out:
        return "；".join(out)
    if h["value_m"] is None:
        return f"最远户门距离超过 {c['distance_low_m']} m，无论建筑高度是多少都须设 2 个"
    lim = c["distance_low_m"] if h["value_m"] <= c["height_mid_m"] else c["distance_mid_m"]
    return f"{_height_text(h)}，最远户门疏散距离大于 {lim} m"


def _why_pending(fx, h):
    out = []
    if h["value_m"] is None and fx["dependent"]:
        out.append(f"建筑高度读不到（{h.get('basis') or ''}），按可能的高度分档结论不一致，{ASK_HEIGHT}")
    if fx["area_case"] == NEAR:
        out.append(f"单元面积接近或读不出（{fx['area_text']}）")
    if fx["unresolved"]:
        out.append("有户门路径未求出")
    if not out or (h["value_m"] is not None and fx["dist"] is not None):
        c, t = config()["r13"], config()["tolerance"]
        lim = c["distance_low_m"] if (h["value_m"] or 0) <= c["height_mid_m"] else c["distance_mid_m"]
        if abs(fx["dist"] - lim) <= t["distance_m"] if fx["dist"] is not None else False:
            out.append(f"最远户门 {fx['dist']:.2f} m 与 {lim} m 之差在 ±{t['distance_m']:.2f} m 以内")
    return "；".join(out) or "距离或面积接近限值"


# ---------------------------------------------------------------- R14
def ante_kind(x):
    """前室类别（按门的连接关系）→ (类别文字, 面积限值, 短边限值, 判断不了消防电梯时的提示)。"""
    c = config()["r14"]
    fire = x.get("fire_elevator")
    stair, elev = x.get("to_stair"), x.get("to_elevator")
    if fire is True and (stair or x.get("category") == "合用前室"):
        if stair:
            return "合用前室", c["shared_area_m2"], c["short_side_m"], ""
        return "消防电梯前室", c["fire_area_m2"], c["short_side_m"], ""
    if fire is True:
        return "消防电梯前室", c["fire_area_m2"], c["short_side_m"], ""
    if stair and not elev:
        return "防烟楼梯间前室", c["smoke_area_m2"], None, ""
    if stair and fire is False:
        return "防烟楼梯间前室（所通电梯不是消防电梯）", c["smoke_area_m2"], None, ""
    if elev and fire is False:
        return None, None, None, ""
    return "前室（判断不了是否通消防电梯）", c["smoke_area_m2"], None, "判断不了所通电梯是否为消防电梯"


def _area_tol(limit):
    t = config()["tolerance"]
    return max(t["area_abs_m2"], t["area_rel"] * limit)


def judge_ante(x):
    """→ (档位, 说明, 条文) 或 None（普通电梯厅，不检查）。"""
    c, t = config()["r14"], config()["tolerance"]
    kind, lim, short_lim, unsure = ante_kind(x)
    if kind is None:
        return None
    area, short = x["area_m2"], x["short_side_m"]
    cl = C_FIRE if kind == "消防电梯前室" else C_SMOKE
    tol = _area_tol(lim)
    if area < lim - tol:
        st, f = FAIL, f"{kind}使用面积 {area:.2f} m² < {lim:g} m²"
    elif area <= lim + tol:
        st, f = UNKNOWN, f"{kind}使用面积 {area:.2f} m² 与 {lim:g} m² 之差在 ±{tol:.2f} m² 以内"
    elif unsure and area < c["shared_area_m2"] - _area_tol(c["shared_area_m2"]):
        st, f = UNKNOWN, f"{unsure}：使用面积 {area:.2f} m²，按防烟楼梯间前室（{c['smoke_area_m2']:g} m²）满足，按合用前室（{c['shared_area_m2']:g} m²）不满足"
    elif unsure and area <= c["shared_area_m2"] + _area_tol(c["shared_area_m2"]):
        st, f = UNKNOWN, f"{unsure}：使用面积 {area:.2f} m² 接近合用前室限值 {c['shared_area_m2']:g} m²"
    else:
        st, f = PASS, f"{kind}使用面积 {area:.2f} m² ≥ {max(lim, c['shared_area_m2'] if unsure else lim):g} m²"
    rect = (x.get("rect_ratio") or 0) >= c["rect_ratio"]
    # 短边：合用、消防电梯前室查 2.4 m；判断不了是否通消防电梯时，不足 2.4 m 只能需核对。最小外接矩形的短边都不足，实际短边一定不足
    want_short = short_lim or (c["short_side_m"] if unsure else None)
    if want_short is not None:
        tw = t["width_m"]
        extra = None
        if short < want_short - tw:
            if short_lim and st != FAIL:
                st, extra = FAIL, f"短边 {short:.2f} m < {want_short:g} m"
            elif short_lim:
                extra = f"短边 {short:.2f} m < {want_short:g} m"
            else:
                st, extra = (UNKNOWN if st == PASS else st), f"{unsure}：短边 {short:.2f} m，按合用前室（{want_short:g} m）不满足"
        elif short <= want_short + tw:
            st, extra = (UNKNOWN if st == PASS else st), f"短边 {short:.2f} m 与 {want_short:g} m 之差在 ±{tw * 1000:.0f} mm 以内"
        elif not rect:
            st, extra = (UNKNOWN if st == PASS else st), f"非矩形前室（面积为最小外接矩形的 {x.get('rect_ratio') or 0:.0%}），最小外接矩形短边 {short:.2f} m，实际短边可能更小"
        else:
            extra = f"短边 {short:.2f} m ≥ {want_short:g} m"
        if extra:
            f = f"{f}；{extra}"
        if short_lim and short < want_short - tw and area >= lim - tol:
            cl = C_FIRE
    if unsure and st == UNKNOWN:
        f = _ask_fire(area, short) or f
    return st, f, cl


def _ask_fire(area, short):
    """判断不了是否为消防电梯、结论需核对时的说明（第 65 条）：如果是消防电梯，哪些不满足合用前室的要求。都满足时 → None（用原说明）。"""
    c, t = config()["r14"], config()["tolerance"]
    lim, slim = c["shared_area_m2"], c["short_side_m"]
    bad_area, bad_short = area < lim - _area_tol(lim), short < slim - t["width_m"]
    if not (bad_area or bad_short):
        return None
    what = "面积与短边均" if bad_area and bad_short else ("面积" if bad_area else "短边")
    return f"{ASK_FIRE}；如是，{what}不满足合用前室的要求（使用面积 {area:.2f} m²，短边 {short:.2f} m；合用前室 {lim:g} m²、{slim:g} m）"


def _proven_ante(x, user):
    """房间名是推测（可信度中），但门同时通楼梯间与电梯，是前室没有疑问，下面两种情况不封顶（V0.3.1）：
    面积小于防烟楼梯间前室限值（不管是否与消防电梯合用都不满足，G04）；用户已说明电梯是否为消防电梯。"""
    if x.get("confidence") != "中" or not (x.get("to_stair") and x.get("to_elevator")):
        return False
    lim = config()["r14"]["smoke_area_m2"]
    return user or x["area_m2"] < lim - _area_tol(lim)


def run_r14(a, premise):
    g = _guard("R14", a, premise)
    if g:
        return g
    ctx = _confirm_ctx(a)
    items = skipped_item(a)
    found = False
    uobj = (a.get("user") or {}).get("objects") or {}
    for v in _views(a):
        vi = v.get("index")
        for x in v["antechambers"]:
            found = True
            user = "fire_elevator" in (uobj.get(x.get("object_id")) or {})
            if user:
                x = {**x, "fire_elevator": uobj[x["object_id"]]["fire_elevator"]}
            res = judge_ante(x)
            if res is None:
                continue
            st, f, cl = res
            conf = x.get("confidence")
            if st == FAIL and conf in ("中", "低") and not _proven_ante(x, user):
                st, f = UNKNOWN, f"{f}（原判：问题；房间名称为推测，结论最多为需核对）"
            elif st == PASS and conf == "低":
                st, f = UNKNOWN, f"{f}（房间类别不确定）"
            c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=[x["id"]], include_adj_rooms=True, include_room_doors=True)
            if c_drule:
                f = f"{f}{door_check_rule_note(c_drule)}"
                up, ubasis = True, c_basis
            elif c_up:
                f = f"{f}{confirm_note(c_basis, c_cf)}"
                up, ubasis = True, c_basis
            elif user:
                f = f"{f}（{USER_NOTE}）"
                up, ubasis = True, None
            else:
                up, ubasis = False, None
            ed = _edited_rooms(a, vi, [x["id"]])
            if ed:
                f += edit_note(*ed)
                up, ubasis = True, ubasis or "修改的边界"
            name = x.get("name") or x["category"]
            items.append(item(f"{name}（{x['id']}）{x['area_m2']:.2f} m²，短边 {x['short_side_m']:.2f} m", st, f, cl, _where(v, f"{name}（{x['id']}）", x["x"], x["y"]),
                              object_id=f"r14-{x.get('object_id') or x['id']}", room_id=x["id"], area_m2=x["area_m2"], short_m=x["short_side_m"], confidence=conf,
                              user_provided=up, **({"user_basis": ubasis} if ubasis else {}),
                              **(check_rule_fields(c_drule) if c_drule else {}), brief=ante_brief(x)[0], notes=ante_brief(x)[1] + (['原判 问题·推测封顶'] if res[0] == FAIL and st == UNKNOWN else [])))
    r = rule_result("R14", NAMES["R14"], items, ["前室类别按门的连接关系判定；使用面积取平面模型的墙线内面积；短边取最小外接矩形短边，非矩形前室只有明显不足时判问题"],
                    empty_finding="没有识别出前室", empty_brief='未识别出可检查的对象')
    if not found and not any(i["status"] == UNKNOWN and i["item"] != "整体" for i in r["items"]):
        # 图上没有前室（封闭或敞开楼梯间的住宅）：没有检查对象，不是看不出
        return {"id": "R14", "name": NAMES["R14"], "status": PASS, "counts": {PASS: 1},
                "items": [item("整体", PASS, "图中没有识别出前室（楼梯间不是防烟楼梯间，没有消防电梯前室），没有需要检查的前室", None, {}, object_id="R14-整体", brief='没有需要检查的前室', notes=[])], "notes": r["notes"]}
    return r


# ---------------------------------------------------------------- R15
def run_r15(a, premise):
    g = _guard("R15", a, premise)
    if g:
        return g
    ctx = _confirm_ctx(a)
    items = skipped_item(a)
    for v in _views(a):
        for s in v["door_swings"]:
            items.append(_r15_door(v, s, ctx))
    return rule_result("R15", NAMES["R15"], items, ["检查疏散楼梯间的门、前室的门；户门不查（V0.3 第七节第 4 条）；开启方向由门块的开启弧线判断"],
                       empty_finding="没有识别出疏散楼梯间与前室的门", empty_brief='未识别出可检查的对象')


def refuge_exempt(v, s):
    """避难层例外（第 70 条）：图名含"避难"且楼梯间门开向前室（前室兼作避难间），或门开向名称含"避难"的房间，都不算反向。走道等其他空间不算。"""
    if not s["kind"].startswith("楼梯间门"):
        return False
    pat = config()["r15"]["refuge_pattern"]
    if re.search(pat, s.get("opens_to_name") or ""):
        return True
    cat = next((x["category"] for x in v["spaces"] if x["id"] == s.get("opens_to")), None)
    return bool(re.search(pat, v.get("title") or "")) and cat in ANTE_CATEGORIES


def _r15_door(v, s, ctx=None):
    opens, want = s.get("opens_to_name") or s.get("opens_to"), s.get("want_name") or s.get("want")
    if s["direction"] == "未识别":
        st, f = UNKNOWN, f"{s['kind']}的开启方向读不出（{s.get('door_kind') or '没有门块'}：没有开启弧线、是推拉门或弧线不明确）"
    elif s.get("ground_lobby"):
        if s["direction"] == "朝疏散方向":
            st, f = PASS, f"{s['kind']}开向{opens}（首层从楼梯间往外走的方向）"
        else:
            st, f = FAIL, f"首层{s['kind']}开向{opens}，与疏散方向相反（首层人员从楼梯间向外疏散，应开向{want}）"
    elif s["direction"] == "朝疏散方向":
        st, f = PASS, f"{s['kind']}开向{opens}，与疏散方向一致"
    elif refuge_exempt(v, s):
        st, f = PASS, f"{REFUGE_NOTE}（{s['kind']}开向{opens}）"
    else:
        st, f = FAIL, f"{s['kind']}开向{opens}，与疏散方向相反（应开向{want}）"
    vi = v.get("index")
    side_rids = ((ctx or {}).get("door_sides") or {}).get(vi, {}).get(s["door"], ())
    c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=side_rids, door_ids=[s["door"]], include_adj_rooms=False, include_room_doors=False, door_first=True)
    if c_drule:
        f += door_check_rule_note(c_drule)
    elif c_up:
        f += confirm_note(c_basis, c_cf)
    return item(f"{s['kind']}（开向{opens or '读不出'}）", st, f, C_R15, _where(v, f"{s['kind']}", s["x"], s["y"]), object_id=f"r15-{s['door']}", door_id=s["door"], opens_to=opens, should_open_to=want,
                **({"user_provided": True, "user_basis": c_basis} if c_up else {}),
                **(check_rule_fields(c_drule) if c_drule else {}), brief='开启方向读不出' if s['direction'] == '未识别' else ('首层楼梯间门开向反了' if s.get('ground_lobby') else '疏散门开向反了'), notes=[])


# ---------------------------------------------------------------- R16
def _width_status(w, lim, tol):
    if w < lim - tol:
        return FAIL
    return UNKNOWN if w <= lim + tol else PASS


def corridor_mins(v):
    """每个公共空间在所有户门路线上的最窄净宽 → [{space, width_m, at, seg, name, category, inferred, confidence}]。"""
    sp = {s["id"]: s for s in v["spaces"]}
    best = {}
    for p in v["paths"]:
        for rid, c in (p.get("clearances") or {}).items():
            if rid not in best or c["width_m"] < best[rid]["width_m"]:
                best[rid] = {**c, "space": rid}
    return [{**x, "name": sp[r].get("name"), "category": sp[r]["category"], "inferred": bool(sp[r].get("inferred")), "confidence": sp[r].get("confidence")}
            for r, x in sorted(best.items()) if r in sp]


def run_r16(a, premise):
    g = _guard("R16", a, premise)
    if g:
        return g
    cfg, tol = config()["r16"], config()["tolerance"]["width_m"]
    lim = cfg["min_width_m"]
    ctx = _confirm_ctx(a)
    items = skipped_item(a)
    doors = {d["object_id"]: d for d in (a.get("doors") or {}).get("doors", [])}
    for v in _views(a):
        vi = v.get("index")
        for c in corridor_mins(v):
            w = c["width_m"]
            st = _width_status(w, lim, tol)
            name = c["name"] or c["category"]
            f = f"{name}最窄净宽 {w:.2f} m" + (f" < {lim:.2f} m" if st == FAIL else (f" 与 {lim:.2f} m 之差在 ±{tol * 1000:.0f} mm 以内" if st == UNKNOWN else f" ≥ {lim:.2f} m"))
            if st == FAIL and c["confidence"] == "低":
                st, f = UNKNOWN, f"{f}（原判：问题；这块公共区域没有房间名，类别不确定）"
            if c.get("inner_wall"):
                f += "；量到走道内的墙线（这段墙与四周墙体没有围合）"
            if c["inferred"]:
                f += f"；{INFERRED_NOTE}"
            c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=[c["space"]], include_adj_rooms=True, include_room_doors=True)
            if c_drule:
                f += door_check_rule_note(c_drule)
            elif c_up:
                f += confirm_note(c_basis, c_cf)
            ed = _edited_rooms(a, vi, [c["space"]])
            if ed:
                f += edit_note(*ed)
                c_up, c_basis = True, c_basis or "修改的边界"
            items.append(item(f"{name}（{c['space']}）净宽 {w:.2f} m", st, f, C_R16, _where(v, f"{name}（{c['space']}）", c["at"][0], c["at"][1]), object_id=f"r16-{c['space']}", width_m=w, inferred=c["inferred"],
                              **({"user_provided": True, "user_basis": c_basis} if c_up else {}),
                              **(check_rule_fields(c_drule) if c_drule else {}), brief=f'走道净宽 {w:g} m，核查净宽', notes=[]))
        for x in v.get("outdoor_doors", []):
            items.append(_r16_door(v, x, doors.get(x["door"]) or {}, lim, tol, ctx))
    return rule_result("R16", NAMES["R16"], items, ["走道量到墙线，不扣装饰层，不计家具；门洞处不按走道量；首层疏散外门按门块宽度（门块与墙洞不一致时取较小值），未扣除门框与门扇"],
                       empty_finding="没有识别出疏散走道与首层疏散外门", empty_brief='未识别出可检查的对象')


def _r16_door(v, x, d, lim, tol, ctx=None):
    w = x.get("width_mm")
    small = opening_mismatch(d) if d else None
    where = _where(v, f"{x.get('room_name') or x['via']}通室外的门", x["x"], x["y"])
    head = f"首层疏散外门（{x.get('room_name') or x['via']}）"
    vi = v.get("index")
    c_up, c_basis, c_cf, c_drule = _confirm_basis(ctx, vi, room_ids=[x.get("room")] if x.get("room") else (), door_ids=[x["door"]], include_adj_rooms=False, include_room_doors=False, door_first=True)
    extra = dict(object_id=f"r16-{x['door']}", door_id=x["door"], width_mm=w,
                 **({"user_provided": True, "user_basis": c_basis} if c_up else {}),
                 **(check_rule_fields(c_drule) if c_drule else {}))
    note_tail = door_check_rule_note(c_drule) if c_drule else (confirm_note(c_basis, c_cf) if c_up else "")
    if w is None:
        f = f"{head}的门块宽度读不出" + note_tail
        return item(f"{head}宽度读不出", UNKNOWN, f, C_R16, where, **extra, brief='首层疏散外门宽度读不出', notes=[])
    m = (small if small is not None else w) / 1000
    st = _width_status(m, lim, tol)
    if small is not None:
        desc = f"门块宽 {w} mm 与墙洞宽 {d['opening']['width_mm']} mm 不一致，按较小值 {small} mm"
        if st != FAIL:
            st = UNKNOWN
    else:
        desc = f"门宽 {w} mm"
    f = f"{head}{desc}" + (f" < {lim * 1000:.0f} mm" if st == FAIL else (f"，请核对" if small is not None else (f" 与 {lim * 1000:.0f} mm 之差在 ±{tol * 1000:.0f} mm 以内" if st == UNKNOWN else f" ≥ {lim * 1000:.0f} mm")))
    if note_tail:
        f += note_tail
    return item(f"{head} {w} mm", st, f, C_R16, where, **extra, brief='门块宽与墙洞宽不一致' if small is not None else f'疏散外门宽 {w:g} mm', notes=[])


# ---------------------------------------------------------------- 图纸概况（不判定）
def egress_overview(a, premise_dict=None):
    """疏散概况：每张平面每个单元的户数、楼梯数与形式、安全出口数、该层建筑面积、最远户门疏散距离、是否属于须设 2 个安全出口的情形。"""
    from types import SimpleNamespace
    premise = SimpleNamespace(**premise_dict) if premise_dict else None
    ok, why = state(a)
    e = a.get("egress") or {}
    h = height_of(a, premise)
    out = {"available": ok, "reason": why, "seconds": e.get("seconds"), "height": {k: h.get(k) for k in ("value_m", "source", "basis")}, "not_applicable": False, "units": [],
           "note": "只汇总疏散模型的识别结果；是否须设 2 个安全出口为 是 / 否 / 待定，待定通常是建筑高度未知或距离接近限值"}
    if not ok:
        return out
    if not_applicable(a, premise):
        out.update(not_applicable=True, reason=NA_NOTE)
        return out
    for v in _views(a):
        for u in v["units"]:
            if not u["households"]:
                continue
            fx = unit_facts(v, u, h)
            out["units"].append({"view": v["title"], "floors": v.get("floors") or [], "ground": bool(v.get("ground")), "unit": u["id"], "households": len(u["households"]), "stairs": u["stair_count"],
                                 "forms": u["forms"], "exits": u["exit_count"], "floor_area_m2": u.get("floor_area_m2"), "area_basis": u.get("area_basis", ""), "farthest_m": fx["dist"], "must_two": fx["must"],
                                 "via_inferred": bool(fx["far"] and fx["far"].get("inferred_spaces"))})
    return out
