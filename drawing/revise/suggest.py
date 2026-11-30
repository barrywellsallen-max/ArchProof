# -*- coding: utf-8 -*-
"""虚线修改建议（V0.4，docs/图纸自查规则_V0.4.md 第六节）：对每个"问题""建议"检查项算出"墙 / 门应改到这里"的图元，写进检查项的 suggestion。

只读规则结果与读图明细，不改动档位、量值与限值；也不修改用户的图纸（图元只进批注文件）。
三档：
- 直接画：R4 门宽、R15 门的开启方向、R16 走道净宽（含首层疏散外门）、R9 卧室短边、R14 前室短边；
- 有条件画：R8 房间面积、R14 前室面积——对每面可移动的内墙试算，隔壁房间按同一套规则重新判定，只保留不让隔壁新出问题的方案，最多 2 个，按移动距离从小到大；
- 不画：R10、R11、R13、其他规则与所有"需核对"，只写原因。
移墙、加宽的距离 = 达到限值所需距离 + 该规则的误差带（短边、净宽 +20 mm；面积按 ±max(0.05 m², 1%) 换算），再向上取整到 10 mm（V0.4.1），
照建议修改后重新检查为"未发现问题"；R4 门宽没有误差带，加宽到限值。方向按相邻房间或对象写（"向卧室一侧""向门轴一侧"），不写上下左右。图元一律世界坐标，与原图、定位图同一坐标系。参数在 revise_config.json。
"""
import json
import math
import re
from pathlib import Path

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box

from drawing.extract.openings import opening_mismatch
from drawing.rules.common import FAIL, SEVERITY, SUGGEST, UNKNOWN

CFG = json.loads(Path(__file__).with_name("revise_config.json").read_text(encoding="utf-8"))
DIRECT, CONDITIONAL, NOT_DRAWN = "直接画", "有条件画", "不画"
NONE_REASONS = {
    "R10": "需调整套型布局，未给出图形建议",
    "R11": "需调整卫生间门的位置或布局，未给出图形建议",
    "R13": "需增设安全出口或调整布局，未给出图形建议",
}
NO_LAYOUT = "需调整布局，未给出图形建议"


def ceil_mm(v):
    """向上取整到 round_mm（10 mm）。"""
    step = CFG["round_mm"]
    return int(math.ceil(round(v, 3) / step - 1e-9) * step)


def _none(tier, reason, excluded=None):
    out = {"tier": tier, "type": "none", "available": False, "schemes": [], "reason": reason}
    if excluded:
        out["excluded"] = excluded
    return out


def _door_side_name(d, loc, side, cap=None):
    """门洞加宽的一侧 → 文字（V0.4.1：不写上下左右）。单扇门按门轴（开启弧线的圆心）分"门轴一侧 / 门把手一侧"；
    读不到时按两侧墙段写"墙段较长的一侧 / 墙段较短的一侧"，两侧一样时写"任一侧"。"""
    arcs = d.get("swing_arcs") or []
    if len(arcs) == 1 and arcs[0].get("hinge"):
        th = loc.ts(arcs[0]["hinge"])[0]
        if abs(th) > 1:
            return "门轴一侧" if th * side > 0 else "门把手一侧"
    if cap:
        a, b = cap[side][0], cap[-side][0]
        if abs(a - b) >= 1:
            return "墙段较长的一侧" if a > b else "墙段较短的一侧"
    return "任一侧"


def _line(a, b):
    return {"kind": "line", "pts": [[round(a[0]), round(a[1])], [round(b[0]), round(b[1])]]}


def _dim(a, b, text):
    """尺寸标注（"+100"）：一条带文字的线段，文字在线段中点。"""
    return {"kind": "dim", "pts": [[round(a[0]), round(a[1])], [round(b[0]), round(b[1])]], "text": text,
            "at": [round((a[0] + b[0]) / 2), round((a[1] + b[1]) / 2)]}


# ---------------------------------------------------------------- 读图明细的索引
class Context:
    """一份图纸的索引：门、房间、平面（含墙线索引）、疏散模型。按需建，同一份结果只建一次。"""

    def __init__(self, analysis):
        self.a = analysis
        self.doors = {d.get("object_id"): d for d in (analysis.get("doors") or {}).get("doors", [])}
        plan = analysis.get("plan") or {}
        self.views = [v for v in plan.get("views", []) if v.get("status") == "可处理"] if plan.get("status") == "完成" else []
        self.room_at, self.door_view = {}, {}
        for v in self.views:
            for r in v.get("rooms", []):
                self.room_at[r["id"]] = (v, r)
            for d in v.get("doors", []):
                self.door_view[d["id"]] = v
        self._walls, self._infos, self._polys = {}, {}, {}
        self.egress = {v["index"]: v for v in (analysis.get("egress") or {}).get("views", []) if "skipped" not in v}

    def walls(self, v):
        """平面的墙线索引 → (线段列表, STRtree)。"""
        k = v["index"]
        if k not in self._walls:
            segs = [((s[0], s[1]), (s[2], s[3])) for s in v.get("wall_segs") or []]
            self._walls[k] = (segs, STRtree([LineString(s) for s in segs]) if segs else None)
        return self._walls[k]

    def near_walls(self, v, bbox):
        segs, tree = self.walls(v)
        if tree is None:
            return []
        return [segs[int(i)] for i in sorted(tree.query(box(*bbox)))]

    def infos(self, v):
        """房间的判定用信息（类别、可信度、所属户，含用户修正），与 R8 同一入口。"""
        from drawing.rules.r_rooms import build_infos, unit_facts
        k = v["index"]
        if k not in self._infos:
            uobj = (self.a.get("user") or {}).get("objects") or {}
            infos = build_infos(v, uobj)
            self._infos[k] = (infos, unit_facts(v, infos))
        return self._infos[k]

    def polys(self, v):
        k = v["index"]
        if k not in self._polys:
            self._polys[k] = {r["id"]: Polygon(r["outline"]).buffer(0) for r in v["rooms"] if r.get("outline")}
        return self._polys[k]


# ---------------------------------------------------------------- 门洞加宽（R4、R16 首层疏散外门）
class DoorLocal:
    """门的局部坐标：t 沿门方向（门中心为 0），s 沿墙厚方向。"""

    def __init__(self, frame):
        self.c, self.u = frame["c"], frame["u"]
        self.n = (-self.u[1], self.u[0])

    def ts(self, p):
        dx, dy = p[0] - self.c[0], p[1] - self.c[1]
        return dx * self.u[0] + dy * self.u[1], dx * self.n[0] + dy * self.n[1]

    def world(self, t, s):
        return (self.c[0] + self.u[0] * t + self.n[0] * s, self.c[1] + self.u[1] * t + self.n[1] * s)


def _cover_end(spans, start, side, gap):
    """从洞口边 start 向 side（±1）方向，墙面线段首尾相接能走到多远。没有接上时返回 start。"""
    if side > 0:
        reach = start
        for t0, t1 in sorted(spans):
            if t0 > reach + gap:
                break
            reach = max(reach, t1)
        return reach
    reach = start
    for t0, t1 in sorted(spans, key=lambda x: -x[1]):
        if t1 < reach - gap:
            break
        reach = min(reach, t0)
    return reach


def _wall_faces(segs, loc, cfg, lim):
    """门附近的墙线 → (墙面 {侧: [(t0, t1, |s|)]}, 垂直线 [(t, smin, smax)])。"""
    sin_max = math.sin(math.radians(cfg["parallel_deg"]))
    faces, cross = {1: [], -1: []}, []
    for a, b in segs:
        ta, sa = loc.ts(a)
        tb, sb = loc.ts(b)
        ln = math.hypot(tb - ta, sb - sa)
        if ln < 1:
            continue
        if abs(sb - sa) / ln <= sin_max:
            s = (sa + sb) / 2
            if 1 <= abs(s) <= cfg["band_mm"] and max(ta, tb) >= -lim and min(ta, tb) <= lim:
                faces[1 if s > 0 else -1].append((min(ta, tb), max(ta, tb), abs(s)))
        elif abs(tb - ta) / ln <= sin_max:
            cross.append(((ta + tb) / 2, min(sa, sb), max(sa, sb)))
    return faces, cross


def _other_openings(ctx, v, d, loc, half_t, lim):
    """同一段墙上的其他门洞、窗洞、柱 → [(t0, t1, 说明)]。"""
    out = []
    for o in ctx.doors.values():
        if o.get("object_id") == d.get("object_id") or not o.get("frame") or not o.get("width_mm"):
            continue
        t, s = loc.ts(o["frame"]["c"])
        if abs(s) <= half_t + 50 and abs(t) <= lim + o["width_mm"]:
            out.append((t - o["width_mm"] / 2, t + o["width_mm"] / 2, "相邻门洞"))
    for q in (v or {}).get("window_quads") or []:
        ps = [loc.ts(p) for p in q]
        if min(abs(p[1]) for p in ps) <= half_t + 50 and min(abs(p[0]) for p in ps) <= lim:
            out.append((min(p[0] for p in ps), max(p[0] for p in ps), "相邻窗洞"))
    for q in (v or {}).get("cols") or []:
        ps = [loc.ts(p) for p in q]
        if min(p[1] for p in ps) <= half_t and max(p[1] for p in ps) >= -half_t and min(abs(p[0]) for p in ps) <= lim:
            out.append((min(p[0] for p in ps), max(p[0] for p in ps), "柱"))
    return out


def door_capacity(ctx, v, d, bounds, need):
    """门洞两侧各能加宽多少 → {侧: (可加宽 mm, 受限原因)} 与墙厚（两面墙线的 s）。"""
    cfg = CFG["door"]
    loc = DoorLocal(d["frame"])
    lim = max(abs(bounds[0]), abs(bounds[1])) + need + cfg["band_mm"] * 3
    bb = (loc.c[0] - lim - cfg["band_mm"], loc.c[1] - lim - cfg["band_mm"], loc.c[0] + lim + cfg["band_mm"], loc.c[1] + lim + cfg["band_mm"])
    faces, cross = _wall_faces(ctx.near_walls(v, bb), loc, cfg, lim)
    near = {k: [x for x in fs if x[2] <= min(y[2] for y in fs) + 30] if fs else [] for k, fs in faces.items()}
    sp = min((x[2] for x in near[1]), default=None)
    sn = min((x[2] for x in near[-1]), default=None)
    half = cfg["default_wall_mm"] / 2
    s_pos = sp if sp is not None else (sn if sn is not None else half)
    s_neg = sn if sn is not None else (sp if sp is not None else half)
    others = _other_openings(ctx, v, d, loc, max(s_pos, s_neg), lim)
    out = {}
    for side, edge in ((-1, bounds[0]), (1, bounds[1])):
        spans = [[(x[0], x[1]) for x in near[k]] for k in (1, -1) if near[k]]
        if not spans:
            out[side] = (0, "没有墙线")
            continue
        ends = [_cover_end(sp_, edge, side, cfg["cover_gap_mm"]) for sp_ in spans]
        reach = min(ends) if side > 0 else max(ends)
        why = "墙段到头"
        limit = reach
        for t, s0, s1 in cross:
            # 垂直线跨入或贴到墙厚范围（墙角、丁字墙）：现有洞口边线不算
            if (t - edge) * side > cfg["jamb_margin_mm"] and s0 <= s_pos + cfg["jamb_margin_mm"] and s1 >= -s_neg - cfg["jamb_margin_mm"]:
                if (t - limit) * side < 0:
                    limit, why = t, "墙角"
        for t0, t1, what in others:
            t = t0 if side > 0 else t1
            if (t - edge) * side > 0 and (t - limit) * side < 0:
                limit, why = t, what
        out[side] = (max(0.0, (limit - edge) * side - cfg["min_pier_mm"]), why)
    return out, (s_pos, s_neg), loc


def door_widen(ctx, d, target_mm, tier=DIRECT):
    """把门洞加宽到 target_mm 的建议。门块与墙洞不一致时，以门块宽度与限值中较大者为目标（画出与门块一致的洞口）。"""
    if not d.get("frame"):
        return _none(tier, "读不到门的方向，未给出图形建议")
    v = ctx.door_view.get(d.get("object_id"))
    if v is None or not v.get("wall_segs"):
        return _none(tier, "这张平面没有可用的墙线，未给出图形建议")
    w, op = d.get("width_mm"), d.get("opening") or {}
    bounds = op.get("bounds") if op.get("width_mm") is not None and op.get("bounds") else [-w / 2, w / 2]
    cur = bounds[1] - bounds[0]
    small = opening_mismatch(d)
    if small is not None and op.get("width_mm", 0) >= target_mm and w < target_mm:
        # 墙洞已够宽、门块偏窄：不用动墙，换门块
        return {"tier": tier, "type": "door_block", "available": False, "schemes": [],
                "reason": f"墙洞宽 {op['width_mm']} mm 已不小于 {target_mm} mm，门块宽 {w} mm 偏窄，把门块换成与墙洞一致即可，未给出图形建议"}
    goal = max(target_mm, w) if small is not None else target_mm
    if goal <= cur:
        return _none(tier, "门洞总宽已满足，需调整门扇分配，未给出图形建议")
    need = ceil_mm(goal - cur)
    cap, (s_pos, s_neg), loc = door_capacity(ctx, v, d, bounds, need)
    usable = [s for s in (-1, 1) if cap[s][0] >= need]
    if not usable:
        return _none(tier, "两侧墙段不足，需调整墙体或门的位置", [{"wall": _door_side_name(d, loc, s), "why": f"只能加宽 {round(cap[s][0])} mm（{cap[s][1]}）"} for s in (-1, 1)])
    side = max(usable, key=lambda s: (cap[s][0], s))        # 优先墙段更充足的一侧
    edge = bounds[0] if side < 0 else bounds[1]
    t_new = edge + side * need
    ents = [_line(loc.world(t_new, -s_neg), loc.world(t_new, s_pos)), _line(loc.world(edge, -s_neg), loc.world(edge, s_pos)),
            _line(loc.world(edge, s_pos), loc.world(t_new, s_pos)), _line(loc.world(edge, -s_neg), loc.world(t_new, -s_neg)),
            _dim(loc.world(edge, s_pos + 150), loc.world(t_new, s_pos + 150), f"+{need}")]
    direction = "向" + _door_side_name(d, loc, side, cap)
    return {"tier": tier, "type": "door_widen", "available": True, "reason": "",
            "schemes": [{"no": 1, "direction": direction, "distance_mm": need, "target_mm": goal,
                         "summary": f"{direction}加宽 {need} mm", "entities": ents, "notes": []}]}


# ---------------------------------------------------------------- 门的开启方向（R15）
def door_swing(d, want_name):
    arcs = d.get("swing_arcs") or []
    if not arcs or not d.get("frame"):
        return _none(DIRECT, "门块没有开启弧线，未给出图形建议")
    loc = DoorLocal(d["frame"])

    def mirror(p):
        t, s = loc.ts(p)
        return loc.world(t, -s)
    ents = []
    for arc in arcs:
        pts = [mirror(p) for p in arc["pts"]]
        hinge = mirror(arc["hinge"])
        end = max((pts[0], pts[-1]), key=lambda p: abs(loc.ts(p)[1]))
        ents.append(_line(hinge, end))
        ents.append({"kind": "polyline", "pts": [[round(p[0]), round(p[1])] for p in pts]})
    to = want_name or "疏散方向一侧"
    return {"tier": DIRECT, "type": "door_swing", "available": True, "reason": "",
            "schemes": [{"no": 1, "direction": f"向{to}开启", "distance_mm": None, "summary": f"改为向{to}开启", "entities": ents, "notes": []}]}


# ---------------------------------------------------------------- 移墙（R8、R9、R14、R16）
def room_edges(poly, min_len):
    """房间多边形的边（共线的合并）→ [{a, b, len, n（向外的法线）}]，按长度从大到小、坐标排序。"""
    g = poly.simplify(5, preserve_topology=True)
    if g.geom_type != "Polygon":
        g = max(g.geoms, key=lambda x: x.area)
    cs = list(g.exterior.coords)[:-1]
    if not g.exterior.is_ccw:
        cs = cs[::-1]
    out = []
    for i, a in enumerate(cs):
        b = cs[(i + 1) % len(cs)]
        ln = math.dist(a, b)
        if ln < min_len:
            continue
        out.append({"a": a, "b": b, "len": ln, "n": ((b[1] - a[1]) / ln, -(b[0] - a[0]) / ln)})
    return sorted(out, key=lambda e: (-e["len"], e["a"]))


def _band(e, d0, d1, inset=0.0):
    """边 e 向外 d0–d1 的矩形（沿边两端各让开 inset）。"""
    a = (e["a"][0] + (e["b"][0] - e["a"][0]) / e["len"] * inset, e["a"][1] + (e["b"][1] - e["a"][1]) / e["len"] * inset)
    b = (e["b"][0] - (e["b"][0] - e["a"][0]) / e["len"] * inset, e["b"][1] - (e["b"][1] - e["a"][1]) / e["len"] * inset)
    nx, ny = e["n"]
    return Polygon([(a[0] + nx * d0, a[1] + ny * d0), (b[0] + nx * d0, b[1] + ny * d0), (b[0] + nx * d1, b[1] + ny * d1), (a[0] + nx * d1, a[1] + ny * d1)])


def neighbors_of(ctx, v, room, e):
    """边外面的隔壁房间 → (隔壁 [(房间, 墙厚)], 不能移的原因或 None)。"""
    cfg = CFG["wall"]
    polys = ctx.polys(v)
    probe = _band(e, 1, cfg["probe_mm"], min(cfg["corner_inset_mm"], e["len"] / 4))
    rooms = {r["id"]: r for r in v["rooms"]}
    found, cover = [], 0.0
    line = LineString([e["a"], e["b"]])
    for rid in sorted(polys):
        if rid == room["id"] or not polys[rid].intersects(probe):
            continue
        part = polys[rid].intersection(probe)
        if part.area < 1000:
            continue
        found.append((rooms[rid], line.distance(polys[rid])))
        # 隔壁沿这条边的覆盖长度：交集投影到边上
        ux, uy = (e["b"][0] - e["a"][0]) / e["len"], (e["b"][1] - e["a"][1]) / e["len"]
        ts = [(x - e["a"][0]) * ux + (y - e["a"][1]) * uy for x, y in (part.exterior.coords if part.geom_type == "Polygon" else part.envelope.exterior.coords)]
        cover += max(ts) - min(ts)
    if not found:
        return [], "外墙或墙外没有房间"
    if cover < cfg["min_cover"] * (e["len"] - 2 * min(cfg["corner_inset_mm"], e["len"] / 4)):
        return found, "墙外有一部分不是房间（可能是外墙）"
    pat = re.compile(cfg["fixed_pattern"])
    for r, _ in found:
        names = " ".join([r.get("name") or ""] + (r.get("names") or []))
        if pat.search(names) or r.get("kind") in ("楼梯间", "电梯井"):
            return found, f"与{r.get('name') or r.get('kind')}之间的墙不移"
    return found, None


def _short(poly):
    xs = list(poly.minimum_rotated_rectangle.exterior.coords)
    return min(Point(xs[0]).distance(Point(xs[1])), Point(xs[1]).distance(Point(xs[2])))


def _largest(g):
    return max(g.geoms, key=lambda x: x.area) if g.geom_type != "Polygon" else g


def rejudge_neighbor(ctx, v, nb, e, wall_t, move_mm, own_unit=None):
    """隔壁房间移墙后按同一套规则重新判定（面积、短边、走道净宽）。→ 新出的问题说明；没有新问题时 None。"""
    from drawing.rules import r_batch2, r_egress, r_rooms
    infos, units = ctx.infos(v)
    info = infos[nb["id"]]
    name = nb.get("name") or "隔壁房间"
    if info["conf"] == r_rooms.LOW or (not nb.get("name") and not info["cat"]):
        return f"{name}的类别不确定，无法判定移墙后是否满足"
    poly = ctx.polys(v)[nb["id"]]
    cut = _band({**e}, 0, wall_t + move_mm).buffer(1)
    after = poly.difference(cut)
    if after.is_empty or after.area < 1:
        return f"{name}被占满"
    after = _largest(after.buffer(0))
    area, short = round(after.area / 1e6, 2), _short(after)
    moved = {**nb, "area_m2": area, "outline": [[round(x), round(y)] for x, y in list(after.exterior.coords)[:-1]]}
    if info["cat"] in ("卧室", "起居室", "厨房", "卫生间"):
        def worst_of(room):
            cs = r_rooms.judge_room(room, info, units)
            return max((SEVERITY[c[0]] for c in cs), default=0), "；".join(c[1] for c in cs if c[0] != "未发现问题")
        (s0, _), (s1, why) = worst_of(nb), worst_of(moved)
        if s1 > s0:
            return f"{name}面积变为 {area:.2f} m²：{why}"
    if info["cat"] == "卧室":
        lim = r_rooms.config()["r9"]["min_m"]
        s_before, s_after = _short(poly) / 1000, short / 1000
        if s_after < lim + r_rooms.config()["r9"]["tol_m"] and s_before >= s_after and s_before >= lim - r_rooms.config()["r9"]["tol_m"] and round(s_before, 3) != round(s_after, 3):
            return f"{name}短边净宽变为 {s_after:.2f} m"
    ex = next((x for ev in [ctx.egress.get(v["index"])] if ev for x in ev["antechambers"] if x["id"] == nb["id"]), None)
    if ex is not None:
        old, new = r_egress.judge_ante(ex), r_egress.judge_ante({**ex, "area_m2": area, "short_side_m": round(short / 1000, 3)})
        if old and new and SEVERITY[new[0]] > SEVERITY[old[0]]:
            return f"{name}（前室）面积或短边变为不满足：{new[1]}"
    ev = ctx.egress.get(v["index"])
    if ev is not None:
        lim = r_egress.config()["r16"]["min_width_m"]
        tol = r_egress.config()["tolerance"]["width_m"]
        for c in r_egress.corridor_mins(ev):
            if c["space"] != nb["id"]:
                continue
            dx, dy = c["seg"][1][0] - c["seg"][0][0], c["seg"][1][1] - c["seg"][0][1]
            ln = math.hypot(dx, dy) or 1.0
            w1 = c["width_m"] - move_mm / 1000 if abs(dx / ln * e["n"][0] + dy / ln * e["n"][1]) > CFG["wall"]["same_dir"] else c["width_m"]
            if SEVERITY[r_egress._width_status(w1, lim, tol)] > SEVERITY[r_egress._width_status(c["width_m"], lim, tol)]:
                return f"{name}净宽变为 {w1:.2f} m，小于 {lim:.2f} m"
    u = units.get(info["unit"]) if info["unit"] else None
    if u and u["reliable"] and info["unit"] != own_unit:     # 同一户内移墙，套内面积不变
        members = [r for r in v["rooms"] if infos[r["id"]]["unit"] == info["unit"]]
        a0 = r_batch2.unit_area(members)[0]
        loss = nb["area_m2"] - area
        rcfg = r_rooms.config()["r10"]
        limit = rcfg["normal_min_m2"] if u["living"] else rcfg["minimal_min_m2"]
        rank = {"ok": 0, "near": 1, "combined": 1, "below": 2}
        if rank[r_rooms.compare(a0 - loss, limit)[0]] > rank[r_rooms.compare(a0, limit)[0]]:
            return f"{name}所在套型的套内使用面积变为 {a0 - loss:.2f} m²，小于 {limit:g} m²"
    if short < CFG["wall"]["min_neighbor_width_mm"]:
        return f"{name}最窄处只剩 {round(short)} mm"
    return None


def _wall_scheme(ctx, v, room, e, nbs, move):
    """一面墙移动 move mm 的图元与说明。"""
    t = min((x[1] for x in nbs), default=CFG["door"]["default_wall_mm"])
    nx, ny = e["n"]
    offs = lambda p, d: (p[0] + nx * d, p[1] + ny * d)        # noqa: E731
    mid = ((e["a"][0] + e["b"][0]) / 2, (e["a"][1] + e["b"][1]) / 2)
    ents = [_line(offs(e["a"], move), offs(e["b"], move)), _line(offs(e["a"], move + t), offs(e["b"], move + t)), _dim(mid, offs(mid, move), f"+{move}")]
    names = list(dict.fromkeys(r.get("name") or "隔壁房间" for r, _ in nbs))
    notes = []
    wall = _band(e, -50, t + 50)
    if any(Polygon(q).buffer(0).intersects(wall) for q in v.get("cols") or [] if len(q) >= 3):
        notes.append("这段墙上有柱，柱不随墙移动，请结合结构核对")
    if any(nb["id"] in [s.get("room") for s in d.get("sides", [])] and room["id"] in [s.get("room") for s in d.get("sides", [])] for nb, _ in nbs for d in v.get("doors", [])):
        notes.append("这段墙上有门，门随墙移动")
    who = "、".join(names)
    return {"direction": f"向{who}一侧", "distance_mm": move, "neighbor": who, "wall_mm": round(t),
            "summary": f"把与{who}之间的墙向{who}一侧移动 {move} mm", "entities": ents, "notes": notes}


def _wall_name(nbs, fixed):
    """一面墙的称呼（V0.4.1：按隔壁房间，不写上下左右）。"""
    names = list(dict.fromkeys(r.get("name") or "隔壁房间" for r, _ in nbs))
    if names:
        return f"与{'、'.join(names)}之间的墙"
    m = re.search(r"隔壁为([^，。；（]+)", fixed or "")
    return f"与{m.group(1)}之间的墙" if m else "外墙或墙外未围合的墙"


def wall_schemes(ctx, v, room, need, tier, candidates=None):
    """试算各面墙。need(edge) → 这面墙要移动的距离（mm，None 表示这面墙不解决问题）。→ suggestion。"""
    cfg = CFG["wall"]
    poly = ctx.polys(v).get(room["id"])
    if poly is None:
        return _none(tier, "这间房没有轮廓，未给出图形建议")
    edges = candidates if candidates is not None else room_edges(poly, cfg["min_edge_mm"])
    schemes, excluded = [], []
    for e in edges:
        move = need(e)
        if move is None:
            continue
        move = ceil_mm(move)
        nbs, fixed = neighbors_of(ctx, v, room, e)
        where = _wall_name(nbs, fixed)
        if move > cfg["max_move_mm"]:
            excluded.append({"wall": where, "why": f"需移动 {move} mm，超过 {cfg['max_move_mm']} mm"})
            continue
        if fixed:
            excluded.append({"wall": where, "why": fixed})
            continue
        bad = next((w for w in (rejudge_neighbor(ctx, v, nb, e, t, move, ctx.infos(v)[0][room["id"]]["unit"]) for nb, t in nbs) if w), None)
        if bad:
            excluded.append({"wall": where, "move_mm": move, "why": f"隔壁新出问题：{bad}"})
            continue
        schemes.append(_wall_scheme(ctx, v, room, e, nbs, move))
    schemes.sort(key=lambda s: (s["distance_mm"], s["direction"]))
    schemes = schemes[:cfg["max_schemes"]]
    for i, s in enumerate(schemes):
        s["no"] = i + 1
    if not schemes:
        return _none(tier, NO_LAYOUT, excluded)
    out = {"tier": tier, "type": "wall_move", "available": True, "schemes": schemes, "reason": ""}
    if excluded:
        out["excluded"] = excluded
    return out


# ---------------------------------------------------------------- 各规则
def _short_dir(poly):
    xs = list(poly.minimum_rotated_rectangle.exterior.coords)
    a, b, c = xs[0], xs[1], xs[2]
    d1, d2 = math.dist(a, b), math.dist(b, c)
    p, q, ln = (a, b, d1) if d1 <= d2 else (b, c, d2)
    return ((q[0] - p[0]) / (ln or 1.0), (q[1] - p[1]) / (ln or 1.0))


AREA_MARGIN_M2 = 0.01
AREA_LT = re.compile(r"([\d.]+) m² < ([\d.]+) m²")
SHORT_LT = re.compile(r"短边 ([\d.]+) m < ([\d.]+) m")


def _area_need(finding):
    """说明中的"A m² < L m²" → 取最严的一组 (面积, 限值)。"""
    got = [(float(a), float(b)) for a, b in AREA_LT.findall(finding or "")]
    return max(got, key=lambda x: x[1]) if got else None


def tol_len_mm(need_mm, tol_mm):
    """V0.4.1：达到限值所需距离 + 该规则的误差带，再多 1 mm（误差带边界上仍判需核对）；向上取整在 wall_schemes / door_widen 中做。"""
    return need_mm + tol_mm + 1


def _r_room(ctx, it, tier, area=None, short=None, area_tol=0.0, short_tol=0.0):
    """按面积（area=(当前, 限值)，m²）或短边（short=(当前, 限值)，m）试算。短边不足时只有垂直于短边的墙能解决。
    area_tol（m²）、short_tol（m）：该规则的误差带（V0.4.1）。移动后面积须大于"限值 + 误差带"（另留 AREA_MARGIN_M2，防止面积取两位小数后落回带内），
    短边须大于"限值 + 误差带"，这样照建议修改后重新检查为"未发现问题"。"""
    got = ctx.room_at.get(it.get("room_id"))
    if got is None:
        return _none(tier, "平面模型中找不到这间房，未给出图形建议")
    v, room = got
    if not v.get("wall_segs"):
        return _none(tier, "这张平面没有可用的墙线，未给出图形建议")
    poly = ctx.polys(v).get(room["id"])
    sd = _short_dir(poly) if poly is not None else None
    same = CFG["wall"]["same_dir"]

    def need(e):
        along_short = sd is not None and abs(e["n"][0] * sd[0] + e["n"][1] * sd[1]) > same
        vals = []
        if short is not None:
            if not along_short:
                return None
            vals.append(tol_len_mm((short[1] - short[0]) * 1000, short_tol * 1000))
        if area is not None:
            vals.append((area[1] + area_tol + AREA_MARGIN_M2 - area[0]) * 1e6 / e["len"])
        return max(vals) if vals else None
    cand = None
    if short is not None and poly is not None:
        # 短边不足：同一朝向的墙只试最长的一段（room_edges 按长度排序），否则同一侧折成两段时会给出两个重复方案
        cand, seen = [], set()
        for e in room_edges(poly, CFG["wall"]["min_edge_mm"]):
            key = (round(e["n"][0], 2), round(e["n"][1], 2))
            if key not in seen:
                seen.add(key)
                cand.append(e)
    return wall_schemes(ctx, v, room, need, tier, cand)


def _r4(ctx, it, premise):
    from drawing.rules.r_doors import limits
    d = ctx.doors.get(it.get("object_id"))
    if d is None:
        return _none(DIRECT, "找不到这樘门，未给出图形建议")
    width = opening_mismatch(d) or d.get("width_mm")
    project = (premise or {}).get("project") or "新建"
    targets = []
    for c in str(it.get("category") or "").split("/"):
        if not c or c == "不检查":
            continue
        f, _, s, _ = limits(c, project)
        if it["status"] == FAIL and f and width < f:
            targets.append(f)
        elif it["status"] == SUGGEST and width < s:
            targets.append(s)
    if not targets:
        return _none(DIRECT, "门洞总宽已满足，需调整门扇分配，未给出图形建议")
    return door_widen(ctx, d, max(targets))


def _r15(ctx, it):
    d = ctx.doors.get(it.get("door_id"))
    if d is None:
        return _none(DIRECT, "找不到这樘门，未给出图形建议")
    return door_swing(d, it.get("should_open_to"))


def _r14(ctx, it):
    from drawing.rules import r_egress
    f = it.get("finding") or ""
    m_short = SHORT_LT.search(f)
    area = _area_need(f)
    short = (float(m_short.group(1)), float(m_short.group(2))) if m_short else None
    tier = CONDITIONAL if area else DIRECT
    if area is None and short is None:
        return _none(tier, NO_LAYOUT)
    t = r_egress.config()["tolerance"]
    return _r_room(ctx, it, tier, area=area, short=short, area_tol=r_egress._area_tol(area[1]) if area else 0.0, short_tol=t["width_m"])


def _r16(ctx, it):
    from drawing.rules import r_egress
    lim = r_egress.config()["r16"]["min_width_m"]
    tol = r_egress.config()["tolerance"]["width_m"]
    if it.get("door_id"):
        d = ctx.doors.get(it["door_id"])
        if d is None:
            return _none(DIRECT, "找不到这樘门，未给出图形建议")
        return door_widen(ctx, d, ceil_mm(tol_len_mm(lim * 1000, tol * 1000)))
    rid = str(it.get("object_id") or "").removeprefix("r16-")
    got = ctx.room_at.get(rid)
    if got is None:
        return _none(DIRECT, "这块公共区域没有房间轮廓，未给出图形建议")
    v, room = got
    ev = ctx.egress.get(v["index"])
    c = next((x for x in r_egress.corridor_mins(ev) if x["space"] == rid), None) if ev else None
    if c is None:
        return _none(DIRECT, "没有量到走道最窄处，未给出图形建议")
    if c.get("inner_wall"):
        return _none(DIRECT, "最窄处量到的墙线没有围合，需先核对这段墙，未给出图形建议")
    if not v.get("wall_segs"):
        return _none(DIRECT, "这张平面没有可用的墙线，未给出图形建议")
    a, b = c["seg"]
    ln = math.dist(a, b) or 1.0
    d = ((b[0] - a[0]) / ln, (b[1] - a[1]) / ln)
    poly = ctx.polys(v).get(rid)
    edges = room_edges(poly, CFG["wall"]["min_edge_mm"]) if poly is not None else []
    same = CFG["wall"]["same_dir"]
    cand = []
    for e in edges:      # 最窄处两端所在的边：边的外法线朝量取线的方向
        line = LineString([e["a"], e["b"]])
        if abs(e["n"][0] * d[0] + e["n"][1] * d[1]) > same and min(line.distance(Point(p)) for p in (a, b)) < 20:
            cand.append(e)
    want = tol_len_mm((lim - c["width_m"]) * 1000, tol * 1000)
    return wall_schemes(ctx, v, room, lambda e: want, DIRECT, cand)


def suggestion_for(ctx, rid, it, premise):
    st = it.get("status")
    if st == UNKNOWN:
        return _none(NOT_DRAWN, "需核对的条目不给修改建议")
    if st not in (FAIL, SUGGEST):
        return None
    if rid in NONE_REASONS:
        return _none(NOT_DRAWN, NONE_REASONS[rid])
    if rid == "R4":
        return _r4(ctx, it, premise)
    if rid == "R15":
        return _r15(ctx, it)
    if rid == "R16":
        return _r16(ctx, it)
    if rid == "R9":
        from drawing.rules.r_rooms import config
        if it.get("short_m") is None:
            return _none(DIRECT, NO_LAYOUT)
        return _r_room(ctx, it, DIRECT, short=(it["short_m"], config()["r9"]["min_m"]), short_tol=config()["r9"]["tol_m"])
    if rid == "R8":
        from drawing.rules.r_rooms import tol as area_tol
        area = _area_need(it.get("finding"))
        if area is None:
            return _none(CONDITIONAL, NO_LAYOUT)
        return _r_room(ctx, it, CONDITIONAL, area=area, area_tol=area_tol(area[1]))
    if rid == "R14":
        return _r14(ctx, it)
    return _none(NOT_DRAWN, "本条不在图形建议范围内，未给出图形建议")


def attach_suggestions(result, analysis):
    """给每个"问题""建议""需核对"检查项写 suggestion。任何一项算不出都不影响判定结果，写明原因。"""
    ctx = Context(analysis)
    premise = result.get("premise")
    for r in result.get("rules", []):
        for it in r.get("items", []):
            try:
                s = suggestion_for(ctx, r["id"], it, premise)
            except Exception as ex:  # noqa: BLE001  建议算不出不影响检查结论
                s = _none(NOT_DRAWN, f"建议生成出错（{type(ex).__name__}），未给出图形建议")
            if s is not None:
                it["suggestion"] = s
    for sec in ((result.get("consistency") or {}).get("sections") or []):
        for it in sec.get("items", []):
            if it.get("status") == UNKNOWN:
                it["suggestion"] = _none(NOT_DRAWN, "图纸一致性检查项只需核对，不给修改建议")
    return result
