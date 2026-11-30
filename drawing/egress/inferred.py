# -*- coding: utf-8 -*-
"""把平面模型里没有围合的公共空间补成可走空间（第二轮）。补出的空间一律标"推测"，参数见 config.json 的 inferred。

两种方法（依据：核对 D4 南入户、D5、D6 时指出的路线）：
1. 有名字、墙体有小缺口的空间（D4 南入户的"大堂"）：墙体与已有房间做小幅闭运算后，取名称文字所在的闭合区域；
2. 没有名字或一侧只有栏杆的连廊（D5、D6）：从公共空间或楼梯间通向"室外"的门出发，沿门的法线走，碰到对面的同类门，
   或碰到另一个公共空间的边界（边界最多是一条单线，不是墙），两者之间就是连廊；两侧边界取平行的长线（墙线或栏杆线）。
碰到户内房间、墙体或走到上限都不算连廊。补不出时门外仍是"室外"，后面照常记未识别，不猜。
"""
import math
import re

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from drawing.egress.paths import to_poly


def _pieces(g):
    return [x for x in getattr(g, "geoms", [g]) if not x.is_empty]


def _span(ray, geom):
    """射线与 geom 的相交段 → 沿射线的 [(起, 止)]，按起点排序。"""
    hit = ray.intersection(geom)
    out = []
    for x in _pieces(hit):
        cs = list(x.coords)
        ds = sorted(ray.project(Point(c)) for c in cs)
        out.append((ds[0], ds[-1]))
    return sorted(out)


def _is_open(side):
    return side.get("room") in ("室外", None)


def _outward(d):
    """门外（室外或未识别的一侧）→ (序号, 单位法向量)。两侧都是或都不是时 None。"""
    sides, pts = d.get("sides") or [], d.get("side_pts") or []
    if len(sides) != 2 or len(pts) != 2 or _is_open(sides[0]) == _is_open(sides[1]):
        return None
    i = 0 if _is_open(sides[0]) else 1
    a, b = pts[1 - i], pts[i]
    ln = math.dist(a, b)
    return (i, ((b[0] - a[0]) / ln, (b[1] - a[1]) / ln)) if ln > 1 else None


def _lateral(start, end, half_door, bg, mass, cfg):
    """连廊两侧边界：离中线最近的、与连廊平行且覆盖其长度一半以上的线，或墙体。→ (左距, 右距) 或 None。"""
    ln = math.dist(start, end)
    ux, uy = (end[0] - start[0]) / ln, (end[1] - start[1]) / ln
    nx, ny = -uy, ux
    sin_max = math.sin(math.radians(cfg["parallel_deg"]))
    lo, hi = half_door - cfg["door_edge_slack_mm"], cfg["max_width_mm"]
    best = {1: None, -1: None}
    for a, b in bg:
        sl = math.dist(a, b)
        if sl < cfg["side_min_len_mm"] or abs((b[0] - a[0]) * uy - (b[1] - a[1]) * ux) / sl > sin_max:
            continue
        s = ((a[0] + b[0]) / 2 - start[0]) * nx + ((a[1] + b[1]) / 2 - start[1]) * ny
        t0, t1 = sorted(((p[0] - start[0]) * ux + (p[1] - start[1]) * uy) for p in (a, b))
        if min(t1, ln) - max(t0, 0.0) < cfg["side_overlap"] * ln or not lo <= abs(s) <= hi:
            continue
        k = 1 if s > 0 else -1
        if best[k] is None or abs(s) < best[k]:
            best[k] = abs(s)
    return (best[1], best[-1]) if best[1] and best[-1] else None


def _rect(start, end, left, right):
    ln = math.dist(start, end)
    ux, uy = (end[0] - start[0]) / ln, (end[1] - start[1]) / ln
    nx, ny = -uy, ux
    return Polygon([(start[0] + nx * left, start[1] + ny * left), (end[0] + nx * left, end[1] + ny * left),
                    (end[0] - nx * right, end[1] - ny * right), (start[0] - nx * right, start[1] - ny * right)])


def _named_regions(view, drawing, polys, cfg):
    """方法 1：名称文字所在的闭合区域。"""
    out = []
    b = drawing.get("bounds")
    mass = drawing.get("mass")
    if not b or mass is None:
        return out
    names = [n for n in drawing.get("names_outside") or [] if re.search(cfg["names"], n["name"])]
    if not names:
        return out
    c = cfg["closing_mm"]
    frame = box(*b)
    barrier = unary_union([mass] + list(polys.values())).buffer(c, join_style="mitre").buffer(-c, join_style="mitre")
    free = _pieces(frame.difference(barrier))
    for n in sorted(names, key=lambda x: (x["x"], x["y"], x["name"])):
        p = Point(n["x"], n["y"])
        hit = next((g for g in free if g.distance(p) < 1), None)
        if hit is None or hit.geom_type != "Polygon" or hit.distance(frame.exterior) < 1:
            continue                 # 碰到视图边界：没有闭合
        if not cfg["min_area_m2"] <= hit.area / 1e6 <= cfg["max_area_m2"]:
            continue
        if any(hit.equals(g["poly"]) for g in out):
            continue
        out.append({"poly": hit, "name": n["name"], "method": "名称", "basis": f"文字“{n['name']}”所在区域，墙体闭运算 {c} mm 后闭合"})
    return out


def _galleries(view, drawing, polys, public, cfg):
    """方法 2：相对的门之间、门与公共空间之间的连廊。"""
    mass = drawing.get("mass")
    if mass is None:
        return [], []
    bg = [s for s in drawing.get("bg") or [] if s[0] != s[1]]
    doors = sorted(view.get("doors", []), key=lambda d: d["id"])
    seeds = []
    for d in doors:
        o = _outward(d)
        if o is None:
            continue
        inside = d["sides"][1 - o[0]].get("room")
        if inside in public:
            seeds.append((d, o))
    out, seen = [], set()
    others = [(rid, p) for rid, p in sorted(polys.items())]
    for d, (i, n) in seeds:
        c = (float(d["x"]), float(d["y"]))
        out_pt = d["side_pts"][i]
        ray = LineString([c, (c[0] + n[0] * cfg["max_length_mm"], c[1] + n[1] * cfg["max_length_mm"])])
        skip = math.dist(c, out_pt)
        # 第一个碰到的房间与墙体
        room_hits = sorted((sp[0], rid) for rid, p in others for sp in _span(ray, p)[:1] if sp[0] > skip)
        mass_hits = [s for s in _span(ray, mass) if s[1] > skip]
        # 对面的门：门外法向相反、门洞中心在射线上
        opp = None
        for e, (j, m) in seeds:
            if e["id"] == d["id"] or n[0] * m[0] + n[1] * m[1] > -0.99:
                continue
            q = (float(e["x"]), float(e["y"]))
            t = (q[0] - c[0]) * n[0] + (q[1] - c[1]) * n[1]
            if t > skip and abs((q[0] - c[0]) * -n[1] + (q[1] - c[1]) * n[0]) <= cfg["door_align_mm"] and (opp is None or t < opp[0]):
                opp = (t, e)
        room_t, room_id = room_hits[0] if room_hits else (None, None)
        end_t, end_rec = None, None
        if opp is not None and (room_t is None or opp[0] <= room_t):
            wall = next((s for s in mass_hits if s[1] - s[0] > cfg["open_line_max_mm"] and s[0] < opp[0] - cfg["door_end_slack_mm"]), None)
            if wall is None:
                end_t, end_rec = opp[0], {"door": opp[1]["id"]}
        elif room_id in public and room_t is not None:
            wall = next((s for s in mass_hits if s[1] - s[0] > cfg["open_line_max_mm"] and s[0] < room_t + cfg["open_line_max_mm"]), None)
            if wall is None:
                end_t, end_rec = room_t, {"room": room_id}
        if end_t is None:
            continue
        key = tuple(sorted((d["id"], end_rec.get("door") or end_rec.get("room"))))
        if key in seen:
            continue
        seen.add(key)
        end = (c[0] + n[0] * end_t, c[1] + n[1] * end_t)
        half = (d.get("width_mm") or 1000) / 2
        lat = _lateral(c, end, half, bg, mass, cfg)
        if lat is None:
            continue
        rect = _rect(c, end, *lat)
        if any(rect.intersection(p).area > cfg["max_overlap_m2"] * 1e6 for rid, p in others if rid not in public):
            continue
        out.append({"poly": rect, "name": None, "method": "连廊", "door": d["id"], "end": end_rec, "end_pt": end, "normal": n,
                    "basis": ("两端都是公共空间的门" if end_rec.get("door") else f"一端是门，另一端是公共空间 {end_rec['room']} 的开口") + "，两侧取平行的墙线或栏杆线"})
    return out, seeds


def infer(view, drawing, category_of, walkable, stair, cfg):
    """→ 补上推测空间后的新 view（原 view 不变）。category_of(name) 为名称归类。"""
    rooms = [dict(r) for r in view["rooms"]]
    doors = [{**d, "sides": [dict(s) for s in d.get("sides", [])]} for d in view.get("doors", [])]
    new = {**view, "rooms": rooms, "doors": doors}
    if not drawing:
        return new
    polys = {r["id"]: to_poly(r["outline"]) for r in rooms}
    in_unit = {x for u in view.get("units", []) for x in u["rooms"]}
    n = 0

    def add(g, cat):
        nonlocal n
        n += 1
        rid = f"V{view['index']:02d}-G{n:02d}"
        outline = [[round(x), round(y)] for x, y in list(g["poly"].exterior.coords)[:-1]]
        rooms.append({"id": rid, "name": g["name"], "names": [], "outline": outline, "area_m2": round(g["poly"].area / 1e6, 2), "confidence": "推测",
                      "kind": "推测空间", "doors": [], "inferred": True, "egress_category": cat, "basis": g["basis"]})
        polys[rid] = to_poly(outline)
        for d in doors:
            for s, p in zip(d.get("sides", []), d.get("side_pts") or []):
                if _is_open(s) and polys[rid].buffer(1).contains(Point(p)):
                    s.update(room=rid, name=g["name"], inferred=True)
        return rid
    for g in _named_regions(new, drawing, polys, cfg):
        add(g, category_of(g["name"]) or "公共走道")

    def public_ids():
        cat_map = {"楼梯间": "楼梯间", "电梯井": "电梯井", "电梯前室": "前室", "公共走道": "公共走道"}
        out = set()
        for r in rooms:
            if r.get("inferred"):
                out.add(r["id"])
                continue
            if r["id"] in in_unit:
                continue
            if r.get("egress_override"):
                c = r.get("egress_category")
            elif r.get("user_category"):
                c = r.get("egress_category") or cat_map.get(r["user_category"])
            else:
                c = category_of(r.get("name"))
            if c in walkable or c == stair:
                out.add(r["id"])
        return out
    gal, _ = _galleries(new, drawing, polys, public_ids(), cfg)
    names = [x for x in drawing.get("names_outside") or [] if re.search(cfg["names"], x["name"])]
    for g in gal:
        hit = next((x["name"] for x in sorted(names, key=lambda x: (x["x"], x["y"])) if g["poly"].contains(Point(x["x"], x["y"]))), None)
        g["name"] = hit
        if hit:
            g["basis"] += f"；区域内有文字“{hit}”"
        rid = add(g, cfg["gallery_category"])
        if g["end"].get("room"):       # 与公共空间之间没有门：开口算一樘没有门块的"门"，取样点在两侧各退 200 mm
            q, nr = g["end_pt"], g["normal"]
            s = cfg["opening_sample_mm"]
            doors.append({"id": f"{rid}-开口", "x": round(q[0]), "y": round(q[1]), "width_mm": None, "kind": "开口（无门块）", "inferred": True,
                          "sides": [{"room": rid, "inferred": True}, {"room": g["end"]["room"]}],
                          "side_pts": [[q[0] - nr[0] * s, q[1] - nr[1] * s], [q[0] + nr[0] * s, q[1] + nr[1] * s]]})
    return new
