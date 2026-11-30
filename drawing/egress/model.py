# -*- coding: utf-8 -*-
"""疏散模型（V0.3 接入检查流程）：由读图明细 analysis 与平面模型绘图数据 drawings 生成每张楼层平面的公共空间、户门、安全出口、单元、路径与前室。

约定：
- 距离从户门量到最近安全出口（GB 55037 第 7.3.1 条）：有前室的（防烟楼梯间）量到前室入口门，其余量到楼梯间门；户门直接开向前室的量到楼梯间门；沿可走路线量。
  户内（户内最远点 → 户门）不量：目前没有有效的数值限值（产品 10/31 决定不做）。
- 首层（判定见 config.json）住户的安全出口只取直通室外的门，楼梯不算。
- 单元= 共用同一部（或同一组）疏散楼梯的住户：公共走道连通的分组，再按共用的楼梯合并；有"X 单元"文字时以文字为准，文字数对不上时记未识别；电梯分组只作参考。
- 前室：门同时开向楼梯间与电梯的是合用前室；既不通楼梯间、也不通电梯的是公共走道。
- 建筑高度取文字，读不到时由最高楼面 / 屋面标高推算并标"推算"。
- 任何一项识别不出都写进 unrecognized 并说明原因，不补默认值。
"""
import json
import re
from collections import defaultdict
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from drawing.egress.inferred import infer
from drawing.egress.paths import Graph, add_room, clearances, inner_walls, narrowest, to_poly

CONFIG = json.loads((Path(__file__).with_name("config.json")).read_text(encoding="utf-8"))
HIGH, MID, LOW = "高", "中", "低"
STAIR, SHAFT = "楼梯间", "电梯井"
UNNAMED = "未命名公共区域"
OUTDOOR = "室外"


class EgressTimeout(Exception):
    """疏散模型超过时间上限（drawing/egress/integrate.py）。"""


def _no_check():
    return None


def categorize(name):
    for c in CONFIG["space_categories"]:
        if name and re.search(c["pattern"], name):
            return c["category"]
    return None


def building_height(a):
    """→ {value_m, source: 文字 | 推算 | None, basis}。推算的结论以后一律判需核对（口径 2）。"""
    lv = a.get("levels") or {}
    txt = [t for t in (lv.get("height_text") or []) if t.get("value_m")]
    if len({t["value_m"] for t in txt}) == 1:
        return {"value_m": txt[0]["value_m"], "source": "文字", "basis": txt[0].get("text", "")[:80]}
    roof = lv.get("roof_elev_table") or []
    floors = lv.get("floors") or {}
    elevs = [f.get("elev") for f in floors.values() if isinstance(f, dict) and f.get("elev")]
    od = (lv.get("outdoor") or {}).get("outdoor_elev")
    less = f"，减室外地坪 {od:g} m" if od is not None else ""
    conflict = f"图中建筑高度文字不一致（{'、'.join(sorted({str(t['value_m']) for t in txt}))} m）；" if txt else ""
    if roof:
        return {"value_m": round(max(roof) - (od or 0), 3), "source": "推算", "basis": conflict + "楼层标高表中的屋面标高" + less}
    if elevs and max(elevs) > 0:
        return {"value_m": round(max(elevs) - (od or 0), 3), "source": "推算", "basis": conflict + "最高楼面标高" + less}
    if conflict:
        return {"value_m": None, "source": None, "basis": conflict.rstrip("；")}
    return {"value_m": None, "source": None, "basis": "读不到建筑高度，也读不到楼面标高"}


def _door_center(d):
    return (float(d["x"]), float(d["y"]))


def _pt(p):
    return (float(p[0]), float(p[1]))


def swing_side(door, quad, kind):
    """门开向哪一侧 → 房间编号 / 室外 / 阳台/平台 / None（无开启弧线、读不出）；有用户覆盖时优先取用户指定的开向。"""
    if door.get("user_opens_to"):
        return door["user_opens_to"]
    pts = door.get("side_pts") or []
    if not quad or len(pts) != 2 or (kind or "").startswith("无开启") or kind is None:
        return None
    cx, cy = sum(p[0] for p in quad) / len(quad), sum(p[1] for p in quad) / len(quad)
    a, b = pts
    nx, ny = b[0] - a[0], b[1] - a[1]
    ln = (nx * nx + ny * ny) ** 0.5
    if ln < 1:
        return None
    off = (cx - door["x"]) * nx / ln + (cy - door["y"]) * ny / ln
    if abs(off) < CONFIG["swing_min_offset_mm"]:
        return None
    side = door["sides"][1 if off > 0 else 0]
    return side.get("room")


def _spaces(view):
    """公共空间分类。不属于任何户的房间按名称归类；无名且经门与公共空间相连的记未命名公共区域。"""
    rooms = {r["id"]: r for r in view["rooms"]}
    in_unit = {x for u in view.get("units", []) for x in u["rooms"]}
    cat = {}
    for r in view["rooms"]:
        if r.get("egress_override"):
            c = r.get("egress_category")
        else:
            c = r.get("egress_category") or categorize(r.get("name"))
        if not c:
            continue
        if r["id"] in in_unit and c not in (STAIR, SHAFT, "公共走道", "前室", "合用前室", "消防电梯前室", "电梯厅", "门厅"):
            continue
        cat[r["id"]] = c
    walk = set(CONFIG["walkable"])
    changed = True
    while changed:
        changed = False
        for d in view.get("doors", []):
            ids = [s.get("room") for s in d.get("sides", [])]
            if len(ids) != 2:
                continue
            for x, y in (ids, ids[::-1]):
                r = rooms.get(y)
                if cat.get(x) in walk and r is not None and y not in cat and y not in in_unit and not r.get("name") \
                        and not r.get("egress_override") \
                        and r["area_m2"] >= CONFIG["unnamed_min_area_m2"] and len(r.get("doors") or []) >= CONFIG["unnamed_min_doors"]:
                    cat[y] = UNNAMED
                    changed = True
    _reclassify(cat, view.get("doors", []))
    return cat


def _reclassify(cat, doors):
    """前室与走道（第二轮口径）：门同时开向楼梯间与电梯的是合用前室；不通楼梯间、也不通电梯的不是前室，是公共走道。消防电梯前室的名称只在没有楼梯门时保留。"""
    near = defaultdict(set)
    for d in doors:
        ids = [s.get("room") for s in d.get("sides", [])]
        if len(ids) == 2:
            near[ids[0]].add(cat.get(ids[1]))
            near[ids[1]].add(cat.get(ids[0]))
    for rid in sorted(cat):
        if cat[rid] not in CONFIG["antechamber"]:
            continue
        if STAIR in near[rid] and SHAFT in near[rid]:
            cat[rid] = "合用前室"
        elif STAIR not in near[rid] and SHAFT not in near[rid]:
            cat[rid] = "公共走道"


def is_ground(view, cat, rooms):
    """→ (是否首层, 依据)。"""
    title = view.get("title") or ""
    if re.search(CONFIG["ground_title"], title):
        return True, f"图名“{title}”"
    if 1 in (view.get("floors") or []):
        return True, "平面代表的楼层含 1 层"
    for d in view.get("doors", []):
        ids = [s.get("room") for s in d.get("sides", [])]
        o = next((x for x in ids if x != "室外"), None)
        if "室外" in ids and o in cat and re.search(CONFIG["ground_lobby_names"], (rooms.get(o) or {}).get("name") or ""):
            return True, f"{rooms[o]['name']}有门直通室外"
    return False, ""


def _components(cat, doors):
    """可走公共空间经门连通的分组，按最小房间编号排序。"""
    walk = set(CONFIG["walkable"])
    parent = {x: x for x, c in cat.items() if c in walk}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for d in doors:
        ids = [s.get("room") for s in d.get("sides", [])]
        if len(ids) == 2 and ids[0] in parent and ids[1] in parent:
            a, b = sorted((find(ids[0]), find(ids[1])))
            parent[b] = a
    groups = defaultdict(list)
    for x in sorted(parent):
        groups[find(x)].append(x)
    return [groups[k] for k in sorted(groups)]


def _merge_components(comps, stairs):
    """共用楼梯的连通分组合并为一个单元 → [[分组序号, ...], ...]，按最小序号排序（D5 两翼共用一部楼梯，是 1 个单元）。"""
    parent = list(range(len(comps)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for s in stairs:
        cs = [c for c in s["components"] if c is not None]
        for c in cs[1:]:
            a, b = sorted((find(cs[0]), find(c)))
            parent[b] = a
    groups = defaultdict(list)
    for i in range(len(comps)):
        groups[find(i)].append(i)
    return [groups[k] for k in sorted(groups)]


def _fire_elevator(rid, door_rooms, rooms, cat):
    """前室通的是不是消防电梯 → True / False / None（判断不了）。依据房间名与电梯井内的文字（"消防"）；电梯编号、设计说明没有接入，读不到时为 None。"""
    def words(r):
        return " ".join([r.get("name") or ""] + list(r.get("names") or []) + [str(x) for x in (r.get("labels") or [])])
    if "消防" in words(rooms[rid]):
        return True
    shafts = [rooms[x] for x in sorted(door_rooms[rid], key=str) if cat.get(x) == SHAFT]
    if any("消防" in words(r) for r in shafts):
        return True
    if shafts and all(re.search(CONFIG["non_fire_elevator"], words(r)) for r in shafts):
        return False
    return None


def build_view(view, a, drawing, check=_no_check, opens_map=None):
    """一张楼层平面的疏散模型。check：时间检查（超时抛 EgressTimeout）。"""
    check()
    view = infer(view, drawing, categorize, set(CONFIG["walkable"]), STAIR, CONFIG["inferred"])
    rooms = {r["id"]: r for r in view["rooms"]}
    oid_to_rid = {r["object_id"]: r["id"] for r in view["rooms"] if r.get("object_id")}
    polys = {rid: to_poly(r["outline"]) for rid, r in rooms.items()}
    cat = _spaces(view)
    doors = view.get("doors", [])
    door_by_id = {d["id"]: d for d in doors}
    read_doors = {d["object_id"]: d for d in (a.get("doors") or {}).get("doors", [])}
    ante = set(CONFIG["antechamber"])
    walk = set(CONFIG["walkable"])
    un = []
    conf_of = lambda r: r.get("confidence") or LOW  # noqa: E731

    def space_rec(rid):
        r = rooms[rid]
        c = cat[rid]
        rec = {"id": rid, "name": r.get("name"), "category": c, "area_m2": r["area_m2"],
               "confidence": LOW if c == UNNAMED else conf_of(r), "outline": r["outline"]}
        if r.get("inferred"):
            rec.update(inferred=True, basis=r.get("basis", ""))
        return rec
    spaces = [space_rec(x) for x in sorted(cat)]

    # ---- 单元：可走公共空间的连通分组 ----
    comps = _components(cat, doors)
    comp_of = {x: i for i, g in enumerate(comps) for x in g}

    def door_rec(d):
        rd = read_doors.get(d["id"]) or {}
        return {"id": d["id"], "x": d["x"], "y": d["y"], "width_mm": d.get("width_mm"), "kind": rd.get("kind")}

    # ---- 安全出口 ----
    exits, stairs, outdoor_doors = [], [], []
    ground, ground_basis = is_ground(view, cat, rooms)
    for rid in sorted(x for x, c in cat.items() if c == STAIR):
        ds = [d for d in doors if rid in [s.get("room") for s in d.get("sides", [])]]
        st = {"id": rid, "name": rooms[rid].get("name"), "area_m2": rooms[rid]["area_m2"], "doors": [d["id"] for d in ds], "form": None, "basis": "", "components": [],
              "door_sides": sorted({str(x) for d in ds for x in (s.get("room") for s in d["sides"]) if x != rid})}
        stairs.append(st)
        others = []
        for d in ds:
            ids = [s.get("room") for s in d["sides"]]
            other = next((x for x in ids if x != rid), None)
            others.append((d, other, cat.get(other)))
            if ground and other == OUTDOOR:   # 首层楼梯间直通室外的门：R15、R16、首层出口数用；路径仍只走公共空间
                outdoor_doors.append({"door": d["id"], "x": d["x"], "y": d["y"], "width_mm": d.get("width_mm"), "room": rid, "room_name": rooms[rid].get("name"), "via": STAIR, "component": None, "stair": rid})
        antes = [(d, o) for d, o, c in others if c in ante]
        direct = [(d, o) for d, o, c in others if c in walk and c not in ante]
        if antes:
            st["form"] = "防烟"
            st["basis"] = "楼梯间门开向" + "、".join(sorted({rooms[o].get("name") or o for _, o in antes}))
            st["form_confidence"] = HIGH if all(conf_of(rooms[o]) == HIGH for _, o in antes) else MID
            for d, o in antes:
                st["components"] = sorted(set(st["components"]) | {comp_of.get(o)})
                entries = [e for e in doors if o in [s.get("room") for s in e.get("sides", [])] and e["id"] != d["id"]]
                # 前室入口门：前室通向其他可走公共空间的门；电梯门、户门不算
                ent = [e for e in entries if any(cat.get(s.get("room")) in walk and s.get("room") != o for s in e["sides"])]
                for e in ent:
                    exits.append({"id": e["id"], "x": e["x"], "y": e["y"], "kind": "前室入口门", "stair": rid, "antechamber": o, "form": "防烟",
                                  "component": comp_of.get(o), "stair_door": d["id"], "door": door_rec(e)})
                exits.append({"id": d["id"], "x": d["x"], "y": d["y"], "kind": "楼梯间门（前室内）", "stair": rid, "antechamber": o, "form": "防烟",
                              "component": comp_of.get(o), "stair_door": d["id"], "door": door_rec(d), "inner": True})
                if not ent:
                    un.append({"type": "安全出口", "id": rid, "reason": f"{rooms[o].get('name') or o} 没有通向其他公共空间的门，读不出前室入口门"})
        elif direct:
            st["form"] = "封闭"
            st["basis"] = "楼梯间有门开向" + "、".join(sorted({rooms[o].get("name") or o for _, o in direct})) + "，门外不是前室"
            st["form_confidence"] = HIGH if all(conf_of(rooms[o]) == HIGH for _, o in direct) else MID
            for d, o in direct:
                st["components"] = sorted(set(st["components"]) | {comp_of.get(o)})
                exits.append({"id": d["id"], "x": d["x"], "y": d["y"], "kind": "楼梯间门", "stair": rid, "form": "封闭", "component": comp_of.get(o), "door": door_rec(d)})
        else:
            why = "楼梯间没有门" if not ds else "楼梯间的门外不是已识别的公共空间：" + "、".join(sorted({(rooms[o].get("name") if o in rooms else None) or str(o) for _, o, _c in others}))
            st["basis"] = why
            un.append({"type": "楼梯间", "id": rid, "reason": why + "，形式（敞开 / 封闭 / 防烟）读不出"})
    if ground:
        for d in doors:
            ids = [s.get("room") for s in d.get("sides", [])]
            if "室外" in ids:
                o = next((x for x in ids if x != "室外"), None)
                if cat.get(o) in walk:
                    exits.append({"id": d["id"], "x": d["x"], "y": d["y"], "kind": "首层直通室外的门", "stair": None, "form": "室外", "component": comp_of.get(o), "door": door_rec(d)})
                    outdoor_doors.append({"door": d["id"], "x": d["x"], "y": d["y"], "width_mm": d.get("width_mm"), "room": o, "room_name": rooms[o].get("name"), "via": cat.get(o), "component": comp_of.get(o), "stair": None})

    # ---- 路径图 ----
    g = Graph()
    pts_in = defaultdict(set)
    crossing = {}
    for d in doors:
        ids = [s.get("room") for s in d.get("sides", [])]
        pts = d.get("side_pts") or []
        if len(ids) != 2 or len(pts) != 2:
            continue
        c = _door_center(d)
        for rid, p in zip(ids, pts):
            if cat.get(rid) in walk:
                # 取样点落在房间内才有效；门洞中心到取样点算一段直线
                q = _pt(p)
                if polys[rid].buffer(1).contains(Point(q)):
                    pts_in[rid].add(q)
                    g.add_edge(c, q)
                    crossing[(d["id"], rid)] = q
    for rid in sorted(pts_in):
        check()
        add_room(g, polys[rid], sorted(pts_in[rid]))

    # ---- 户门与路径 ----
    unit_doors, paths = [], []
    if ground:                         # 首层：楼梯不作为这层住户的安全出口
        for e in exits:
            if e["kind"] != "首层直通室外的门":
                e["ground_stair"] = True
    outer_exits = [e for e in exits if not e.get("inner") and not e.get("ground_stair")]
    door_pts = {_door_center(d) for d in doors}
    walk_polys = [(r, polys[r]) for r in sorted(pts_in)]
    cfg_path = CONFIG["path"]
    wall_lines = (drawing or {}).get("wall_lines") or []
    room_walls = {r: x for r, x in ((r, inner_walls(p, wall_lines, cfg_path["clearance_inner_wall_min_mm"], cfg_path["clearance_inner_wall_inset_mm"])) for r, p in walk_polys) if x is not None}
    for u in view.get("units", []):
        check()
        rs = set(u["rooms"])
        cands = []
        for d in doors:
            ids = [s.get("room") for s in d.get("sides", [])]
            if len(ids) != 2 or not (ids[0] in rs) ^ (ids[1] in rs):
                continue
            other = ids[1] if ids[0] in rs else ids[0]
            if cat.get(other) in walk:
                cands.append((d, other))
        if not cands:
            outs = [e.get("to") for e in u.get("entry_doors", [])]
            un.append({"type": "户门", "id": u["id"], "reason": ("没有通向公共空间的门；门外：" + "、".join(sorted({str(x) for x in outs}))) if outs
                       else "没有通向公共空间的门，平面模型也没有找到户门"})
            unit_doors.append({"unit": u["id"], "door": None, "status": "未识别", "x": None, "y": None})
            continue
        for d, other in sorted(cands, key=lambda t: t[0]["id"]):
            rec = {"unit": u["id"], "door": d["id"], "x": d["x"], "y": d["y"], "width_mm": d.get("width_mm"), "to": other, "to_name": rooms[other].get("name"),
                   "to_category": cat[other], "status": "已识别", "component": comp_of.get(other)}
            unit_doors.append(rec)
            comp = comp_of.get(other)
            # 同一单元内的出口；户门开在前室内时只能量到楼梯间门
            inner = [e for e in exits if e["component"] == comp and e.get("antechamber") == other and e.get("inner") and not e.get("ground_stair")]
            if cat[other] in ante and inner:
                targets, note = inner, "户门直接开向前室，量到楼梯间门"
            else:
                targets, note = [e for e in outer_exits if e["component"] == comp], ""
                if cat[other] in ante:
                    note = "户门直接开向前室，前室没有楼梯间门，经公共空间量到楼梯间门"
            start = _door_center(d)
            if not targets:
                reason = "这组公共空间内没有识别出安全出口" if not ground else "首层：这组公共空间内没有识别出直通室外的门（楼梯不算）"
                un.append({"type": "路径", "id": d["id"], "reason": reason})
                paths.append({"unit": u["id"], "door": d["id"], "status": "未识别", "reason": reason})
                continue
            tmap = {_door_center(e): e for e in sorted(targets, key=lambda e: e["id"])}
            hit = g.shortest(start, tmap.keys())
            if hit is None:
                reason = "户门到安全出口之间没有连通的可走路线（门取样点不在房间内或空间未连通）"
                un.append({"type": "路径", "id": d["id"], "reason": reason})
                paths.append({"unit": u["id"], "door": d["id"], "status": "未识别", "reason": reason})
                continue
            end, pts, length = hit
            e = tmap[end]
            used = [polys[r] for r in sorted(pts_in) if cat[r] in ("公共走道", UNNAMED, "电梯厅", CONFIG["inferred"]["gallery_category"])]
            cfg = cfg_path
            nar = narrowest(pts, used, cfg["clearance_probe_step_mm"], cfg["clearance_end_skip_mm"]) if used else None
            on_path = [q for q in pts if q in door_pts]
            clear = clearances(pts, walk_polys, cfg["clearance_probe_step_mm"], cfg["clearance_end_skip_mm"], on_path, cfg["clearance_door_skip_mm"], room_walls)
            route = LineString(pts) if len(pts) > 1 else None
            guessed = sorted(r for r in pts_in if rooms[r].get("inferred") and route is not None and route.intersection(polys[r]).length > 1)
            paths.append({"unit": u["id"], "door": d["id"], "status": "已求出", "exit": e["id"], "exit_kind": e["kind"], "stair": e.get("stair"), "form": e.get("form"),
                          "length_m": round(length / 1000, 2), "points": [[round(x), round(y)] for x, y in pts],
                          "corridor_min_width_m": round(nar[0] / 1000, 2) if nar else None, "corridor_min_at": list(nar[1]) if nar else None, "note": note,
                          "inferred_spaces": guessed, "clearances": {k: {"width_m": round(x["width_mm"] / 1000, 3), "at": x["at"], "seg": x["seg"], "inner_wall": x["inner_wall"]} for k, x in clear.items()}})

    # ---- 单元汇总与面积 ----
    outer = _building_outlines(drawing)
    units = []
    for n, members in enumerate(_merge_components(comps, stairs)):
        ms = set(members)
        gp = [x for i in members for x in comps[i]]
        hs = sorted({x["unit"] for x in unit_doors if x.get("component") in ms})
        st_ = [s for s in stairs if ms & set(s["components"])]
        ex = [e for e in outer_exits if e["component"] in ms]
        out_doors = [x for x in outdoor_doors if x["component"] in ms or x["stair"] in {s["id"] for s in st_}]
        uid = f"单元{n + 1}"
        for x in unit_doors:
            if x.get("component") in ms:
                x["unit_group"] = uid
        # R13 的安全出口数：标准层数楼梯间，首层数直通室外的门（V0.3 第四节 R13）
        units.append({"id": uid, "spaces": gp, "components": members, "households": hs, "stairs": sorted(s["id"] for s in st_), "stair_count": len(st_),
                      "exit_count": len(out_doors) if ground else len(st_), "exit_doors": [e["id"] for e in ex],
                      "forms": sorted({s["form"] + ("" if s.get("form_confidence") == HIGH else "（门外房间名为推测）") for s in st_ if s["form"]}),
                      "maybe_scissors": [s["id"] for s in st_ if re.search("剪刀", rooms[s["id"]].get("name") or "") or (not ground and len(s["doors"]) >= 2 and s["area_m2"] >= CONFIG["scissors_min_area_m2"])]})
    _unit_areas(units, view, polys, outer, un)
    elev = next((r for r in (a.get("elevators") or {}).get("by_view", []) if r.get("view") == view["title"]), None)
    n_txt = len((a.get("elevators") or {}).get("units") or [])
    groups = len(elev["groups"]) if elev else None
    served = [u for u in units if u["households"] or u["stairs"]]
    # 口径 1：单元 = 公共走道连通的一组住户；有单元文字时以文字为准，电梯分组只作参考（不再因此记未识别）
    unit_check = {"components": len(served), "elevator_groups": groups, "unit_text": n_txt, "status": "按连通分组"}
    if n_txt and n_txt != len(served):
        unit_check["status"] = "未识别"
        un.append({"type": "单元", "id": view["title"], "reason": f"图中有 {n_txt} 个单元文字，公共走道连通分为 {len(served)} 组，对不上；单元以文字为准，但读不出每户属于哪个单元"})
    elif n_txt:
        unit_check["status"] = "与单元文字一致"

    # ---- 前室与门的开启方向 ----
    door_rooms = defaultdict(set)
    for d in doors:
        ids = [s.get("room") for s in d.get("sides", [])]
        if len(ids) == 2:
            door_rooms[ids[0]].add(ids[1])
            door_rooms[ids[1]].add(ids[0])
    antechambers = []
    for rid in sorted(x for x, c in cat.items() if c in ante):
        mrr = polys[rid].minimum_rotated_rectangle
        xs = list(mrr.exterior.coords)
        side = sorted(Point(xs[i]).distance(Point(xs[i + 1])) for i in (0, 1))
        rect = polys[rid].area / mrr.area if mrr.area else 0
        if rooms[rid].get("inferred"):
            continue
        antechambers.append({"id": rid, "name": rooms[rid].get("name"), "category": cat[rid], "area_m2": rooms[rid]["area_m2"],
                             "short_side_m": round(side[0] / 1000, 2), "rect_ratio": round(rect, 2), "confidence": conf_of(rooms[rid]),
                             "x": round(polys[rid].centroid.x), "y": round(polys[rid].centroid.y), "object_id": rooms[rid].get("object_id"), "outline": rooms[rid]["outline"],
                             "to_stair": any(cat.get(x) == STAIR for x in door_rooms[rid]), "to_elevator": any(cat.get(x) == SHAFT for x in door_rooms[rid]),
                             "fire_elevator": _fire_elevator(rid, door_rooms, rooms, cat)})
    def _door_swing_target(d, rd):
        if opens_map and d["id"] in opens_map:
            ov = opens_map[d["id"]]
            d_eff = {**d, "user_opens_to": oid_to_rid.get(ov, ov)}
        else:
            d_eff = d
        return swing_side(d_eff, rd.get("quad"), rd.get("kind"))

    swings = []
    seen = set()
    for e in exits:
        if e["id"] in seen or e["kind"] == "首层直通室外的门":
            continue
        seen.add(e["id"])
        d = door_by_id[e["id"]]
        if d.get("inferred"):
            continue                   # 开口没有门块
        rd = read_doors.get(d["id"]) or {}
        to = _door_swing_target(d, rd)
        # 疏散方向：前室入口门朝前室，楼梯间门朝楼梯间；首层从楼梯间往外走，楼梯间门朝楼梯间外
        want = e.get("antechamber") if e["kind"] == "前室入口门" else e.get("stair")
        if ground and e["kind"] != "前室入口门":
            want = next((s.get("room") for s in d["sides"] if s.get("room") != e.get("stair")), None)
        st_ = "未识别" if to is None else ("朝疏散方向" if to == want else "与疏散方向相反")
        swings.append(_swing_rec(d, e["kind"], rd, to, want, st_, rooms, bool(ground and e["kind"] != "前室入口门")))
        if to is None and not (d.get("user_opens_to") or (opens_map and d["id"] in opens_map)):
            un.append({"type": "门开启方向", "id": d["id"], "reason": f"门块没有可用的开启弧线（{rd.get('kind') or '读图层没有这樘门'}）"})
    for x in outdoor_doors:           # 首层楼梯间通室外的门：应向室外开（V0.3 R15）
        if x["via"] != STAIR or x["door"] in seen:
            continue
        seen.add(x["door"])
        d = door_by_id[x["door"]]
        rd = read_doors.get(d["id"]) or {}
        to = _door_swing_target(d, rd)
        st_ = "未识别" if to is None else ("朝疏散方向" if to == OUTDOOR else "与疏散方向相反")
        swings.append(_swing_rec(d, "楼梯间通室外的门", rd, to, OUTDOOR, st_, rooms, False))
    return {"index": view["index"], "title": view["title"], "floors": view.get("floors") or [], "ground": ground, "ground_basis": ground_basis,
            "rooms_box": _rooms_box(view), "spaces": spaces, "unit_doors": unit_doors, "stairs": stairs,
            "exits": exits, "outdoor_doors": outdoor_doors, "units": units, "unit_check": unit_check, "paths": paths, "antechambers": antechambers, "door_swings": swings,
            "unrecognized": sorted(un, key=lambda x: (x["type"], str(x["id"]), x["reason"]))}


def _swing_rec(d, kind, rd, to, want, direction, rooms, ground_lobby):
    """一樘门的开启方向记录。want_pt：应开向一侧的门取样点（定位图画箭头用）；ground_lobby：首层楼梯间通门厅、走道的门（向门厅一侧开为正确，V0.3.1 第 63 条）。"""
    ids = [s.get("room") for s in d.get("sides", [])]
    pts = d.get("side_pts") or []
    want_pt = next((list(p) for r, p in zip(ids, pts) if r == want), None)
    return {"door": d["id"], "x": d["x"], "y": d["y"], "kind": kind, "door_kind": rd.get("kind"), "opens_to": to, "opens_to_name": (rooms[to].get("name") if to in rooms else to),
            "direction": direction, "want": want, "want_name": (rooms[want].get("name") if want in rooms else want), "want_pt": want_pt, "ground_lobby": ground_lobby}


def _rooms_box(view):
    pts = [p for r in view["rooms"] for p in r["outline"]]
    return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)] if pts else None


def _building_outlines(drawing):
    """墙体外轮廓：闭运算连上门窗缺口后取每块的外环，洞填满。"""
    mass = (drawing or {}).get("mass")
    if mass is None or mass.is_empty:
        return []
    c = CONFIG["area"]["closing_mm"]
    closed = mass.buffer(c, join_style="mitre").buffer(-c, join_style="mitre")
    gs = getattr(closed, "geoms", [closed])
    return sorted((Polygon(g.exterior) for g in gs if g.geom_type == "Polygon" and g.area > 1e7), key=lambda p: (round(p.bounds[0]), round(p.bounds[1])))


def _unit_areas(units, view, polys, outer, un):
    """每层单元建筑面积：一块外轮廓只含一个单元时取外轮廓面积；一块含多个单元时按户内与公共房间外扩后切分（近似，标"切分"）。"""
    grow = CONFIG["area"]["unit_grow_mm"]
    rooms_of = {u["id"]: u["rooms"] for u in view.get("units", [])}
    shapes = {}
    for u in units:
        ids = list(u["spaces"]) + list(u["stairs"]) + [x for h in u["households"] for x in rooms_of.get(h, [])]
        ids = [x for x in ids if x in polys]
        shapes[u["id"]] = unary_union([polys[x].buffer(grow, join_style="mitre") for x in ids]) if ids else None
    for u in units:
        s = shapes[u["id"]]
        u["floor_area_m2"], u["area_basis"] = None, ""
        if s is None or not (u["households"] or u["stairs"]):
            continue
        host = next((p for p in outer if p.contains(s.representative_point())), None)
        if host is None:
            u["area_basis"] = "读不出外墙外轮廓"
            un.append({"type": "单元面积", "id": u["id"], "reason": "单元不在任何闭合的外墙外轮廓内"})
            continue
        sharing = [k for k, x in shapes.items() if x is not None and k != u["id"] and host.contains(x.representative_point())
                   and next(v for v in units if v["id"] == k)["households"]]
        if not sharing:
            u["floor_area_m2"], u["area_basis"] = round(host.area / 1e6, 2), "外墙外轮廓"
        else:
            cut = host.intersection(s)
            u["floor_area_m2"], u["area_basis"] = round(cut.area / 1e6, 2), f"外墙外轮廓与其他 {len(sharing)} 个单元相连，按房间外扩 {grow} mm 切分（近似）"


def build(a, drawings, check=_no_check, overrides=None):
    """一份图纸的疏散模型。drawings：平面模型的绘图数据（build_plan 第二个返回值），按 index 对应。"""
    plan = a.get("plan") or {}
    views = []
    procs = [v for v in plan.get("views", [])]
    vs_ov = (overrides or {}).get("views") or {}
    for i, v in enumerate(procs):
        if v.get("status") != "可处理":
            views.append({"index": v["index"], "title": v["title"], "floors": v.get("floors") or [], "skipped": v.get("reason") or "平面模型不可处理"})
            continue
        dr = drawings[i] if i < len(drawings) else None
        vo = vs_ov.get(str(v["index"])) or vs_ov.get(v["index"]) or vs_ov.get(v.get("title")) or {}
        opens_map = {did: dspec["opens_to"] for did, dspec in (vo.get("doors") or {}).items() if dspec.get("opens_to")} or None
        views.append(build_view(v, a, dr, check, opens_map=opens_map))
    return {"plan_status": plan.get("status"), "height": building_height(a), "views": views}
