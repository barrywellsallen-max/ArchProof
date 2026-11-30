# -*- coding: utf-8 -*-
"""图层普查（第一阶段）：逐份图纸统计图层构成、墙线画法、房间名、门窗与楼梯电梯的表达方式，给出建平面模型的初判。

只读调用 drawing.reader / world / sheets / whole / extract.*，不改变它们的输出。
统计口径：
- 图层图元数按"展开"计：块参照本身记一个 INSERT，块内图元按插入次数重复计入；块内 0 层图元继承块参照所在图层。
- "平面图范围"：图元代表点（直线中点、多段线首点、文字插入点、块插入点）经 Layout.view_of 归到楼层平面视图；
  图中没有识别出任何视图图名时按全图统计，并在结果中注明。
"""
import math
import re
import statistics
from collections import Counter, defaultdict

from drawing.dwgjson import pt
from drawing.extract.elevators import extract_elevators
from drawing.extract.stairs import extract_stairs
from drawing.model import Doc, apply, insert_matrix, mul, vec_len
from drawing.plan import layers as L
from drawing.reader import read_dwg
from drawing.scale import view_scales
from drawing.sheets import build_layout
from drawing.whole import whole_checks
from drawing.world import build_world

KIND_COLUMNS = ["LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "INSERT", "TEXT", "MTEXT",
                "ATTDEF", "DIMENSION", "HATCH", "SOLID", "POINT", "其他"]
LINE_KINDS = {"LINE", "LWPOLYLINE", "POLYLINE", "ARC"}
MAX_DEPTH = 8


def norm_kind(k):
    if k.startswith("DIMENSION"):
        return "DIMENSION"
    if k.startswith("POLYLINE"):
        return "POLYLINE"
    return k if k in KIND_COLUMNS else "其他"


def walk_eff(doc, with_dw=False):
    """展开模型空间，产出 (图元, 世界矩阵, 继承后的图层, 嵌套深度)。ATTRIB 随块参照产出（已是外层坐标）。
    with_dw=True 时多产出一项：图元是否位于 T3 门窗块之内（平面模型用，第二阶段）。"""
    ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    def eff(e, parent):
        return e.layer if e.layer not in ("0", "", "?") or parent is None else parent

    def rec(ents, m, parent, depth, in_dw):
        for e in ents:
            lay = eff(e, parent)
            yield (e, m, lay, depth, in_dw) if with_dw else (e, m, lay, depth)
            if e.kind in ("INSERT", "MINSERT"):
                for a in e.attribs:
                    yield (a, m, eff(a, lay), depth, in_dw) if with_dw else (a, m, eff(a, lay), depth)
                if depth >= MAX_DEPTH:
                    continue
                b = doc.blocks.get(e.block_ref)
                im = insert_matrix(e, b.base) if b is not None else None
                if im is None:
                    continue
                yield from rec(b.ents, mul(m, im), lay, depth + 1, in_dw or L.is_door_window_block(e.name))

    yield from rec(doc.model, ident, None, 0, False)


def rep_point(e, m):
    """图元代表点（世界坐标）。"""
    if e.kind == "LINE" and e.p and e.p2:
        a, b = apply(m, e.p), apply(m, e.p2)
        return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) if a and b else None
    if (e.kind == "LWPOLYLINE" or e.kind.startswith("POLYLINE")) and e.points:
        return apply(m, e.points[0])
    if e.kind.startswith("DIMENSION"):
        return apply(m, e.p) if e.p else None
    return apply(m, e.p) if e.p else None


def segs_of(e, m):
    if e.kind == "LINE" and e.p and e.p2:
        a, b = apply(m, e.p), apply(m, e.p2)
        return [(a, b)] if a and b and a != b else []
    if e.kind == "LWPOLYLINE" or e.kind.startswith("POLYLINE"):
        pts = [q for q in (apply(m, p) for p in e.points) if q]
        out = [(a, b) for a, b in zip(pts, pts[1:]) if a != b]
        if e.closed and len(pts) > 2 and pts[-1] != pts[0]:
            out.append((pts[-1], pts[0]))
        return out
    return []


class _Grid:
    def __init__(self, segs, cell=1000.0):
        self.cell, self.segs, self.grid = cell, segs, defaultdict(list)
        for i, (a, b) in enumerate(segs):
            for k in self._cells(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])):
                self.grid[k].append(i)

    def _cells(self, x0, y0, x1, y1):
        c = self.cell
        for i in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for j in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                yield (i, j)

    def near(self, x0, y0, x1, y1):
        seen = set()
        for k in self._cells(x0, y0, x1, y1):
            for i in self.grid.get(k, ()):
                if i not in seen:
                    seen.add(i)
                    yield i


def _unit(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy)
    return (dx / n, dy / n, n) if n else (0.0, 0.0, 0.0)


def wall_pairs(segs, cfg):
    """双线墙检测：返回 (有配对的墙线长度占比, 有配对的墙线条数, 参与统计条数, 墙厚计数 Counter)。"""
    sin_tol = math.sin(math.radians(cfg["angle_deg"]))
    grid = _Grid(segs)
    paired_len = total_len = 0.0
    n_paired = n_total = 0
    thick = Counter()
    for i, (a, b) in enumerate(segs):
        ux, uy, ln = _unit(a, b)
        if ln < cfg["min_seg_mm"]:
            continue
        n_total += 1
        total_len += ln
        g = cfg["max_gap"]
        best = None
        for j in grid.near(min(a[0], b[0]) - g, min(a[1], b[1]) - g, max(a[0], b[0]) + g, max(a[1], b[1]) + g):
            if j == i:
                continue
            c, d = segs[j]
            vx, vy, lj = _unit(c, d)
            if lj < cfg["min_seg_mm"] / 2 or abs(ux * vy - uy * vx) > sin_tol:
                continue
            mx, my = (c[0] + d[0]) / 2 - a[0], (c[1] + d[1]) / 2 - a[1]
            dist = abs(ux * my - uy * mx)
            if not (cfg["min_gap"] <= dist <= cfg["max_gap"]):
                continue
            t0 = ux * (c[0] - a[0]) + uy * (c[1] - a[1])
            t1 = ux * (d[0] - a[0]) + uy * (d[1] - a[1])
            ov = min(max(t0, t1), ln) - max(min(t0, t1), 0.0)
            if ov < cfg["overlap"] * min(ln, lj):
                continue
            if best is None or dist < best:
                best = dist
        if best is not None:
            n_paired += 1
            paired_len += ln
            thick[int(round(best / 10.0) * 10)] += 1
    return (paired_len / total_len if total_len else 0.0), n_paired, n_total, thick


def opening_state(ins, grid, segs, cfg):
    """门窗块开口处墙线是否断开：断开 / 未断开 / 附近无平行墙线。"""
    a, b = apply(ins.m, (-0.5, 0.0)), apply(ins.m, (0.5, 0.0))
    if not a or not b:
        return "变换无效"
    ux, uy, ln = _unit(a, b)
    if ln < 1:
        return "变换无效"
    band = cfg["opening_band"]
    sin_tol = math.sin(math.radians(cfg["angle_deg"]))
    near_wall = False
    x0, y0 = min(a[0], b[0]) - ln - band, min(a[1], b[1]) - ln - band
    x1, y1 = max(a[0], b[0]) + ln + band, max(a[1], b[1]) + ln + band
    for j in grid.near(x0, y0, x1, y1):
        c, d = segs[j]
        vx, vy, lj = _unit(c, d)
        if lj < 1 or abs(ux * vy - uy * vx) > sin_tol:
            continue
        mx, my = (c[0] + d[0]) / 2 - a[0], (c[1] + d[1]) / 2 - a[1]
        if abs(ux * my - uy * mx) > band:
            continue
        t0 = (ux * (c[0] - a[0]) + uy * (c[1] - a[1])) / ln
        t1 = (ux * (d[0] - a[0]) + uy * (d[1] - a[1])) / ln
        lo, hi = min(t0, t1), max(t0, t1)
        if hi < -1.0 or lo > 2.0:
            continue
        near_wall = True
        if lo <= 0.3 and hi >= 0.7:
            return "未断开"
    return "断开" if near_wall else "附近无平行墙线"


class _GeomDoc(Doc):
    """只用于取填充边界：在 Doc 的基础上把 HATCH 的边界环存入 points（[[(x, y), ...], ...]，块内局部坐标）。
    Doc 本身不保存填充边界；这里另建一份，不改变读图层的输出。"""

    def _make(self, o, k):
        e = super()._make(o, k)
        if k == "HATCH":
            loops, curved = [], 0
            for path in o.get("paths") or []:
                if not isinstance(path, dict):
                    continue
                pts = [pt(q.get("point")) for q in path.get("polyline_paths") or [] if isinstance(q, dict)]
                if not pts and path.get("segs"):
                    for sg in path["segs"]:
                        if not isinstance(sg, dict):
                            continue
                        if sg.get("curve_type") != 1:
                            curved += 1
                        pts.append(pt(sg.get("first_endpoint")))
                pts = [q for q in pts if q]
                if len(pts) >= 3:
                    loops.append(pts)
            e.points, e.radius = loops, curved      # radius 借用：曲线边界段数
        return e


def poly_area(pts):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))) / 2.0


def point_in_poly(p, pts):
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def room_contours(doc, items, cls, in_plan, view_at, has_views, plans, names, areas, cfg):
    """天正房间对象轮廓：房间类图层上的多段线 + 房间填充层上的填充边界；与房间名、面积文字逐一对应。"""
    rc = cfg["room_contours"]
    pl_re, fill_re = re.compile(rc["polyline_layers"], re.I), re.compile(rc["fill_layers"], re.I)
    contours = []        # [点列, 图层, 来源, 是否闭合]
    for e, m, lay in items:
        if (e.kind == "LWPOLYLINE" or e.kind.startswith("POLYLINE")) and len(e.points) >= 3 and pl_re.search(lay) and not fill_re.search(lay):
            pts = [q for q in (apply(m, p) for p in e.points) if q]
            closed = bool(e.closed) or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1.0)
            if closed and math.dist(pts[0], pts[-1]) < 1.0:
                pts = pts[:-1]
            contours.append([pts, lay, "多段线", closed])
    curved = 0
    if any(fill_re.search(k) for k in cls):
        gd = _GeomDoc(doc.jd, trust_text=True, names=doc.names)
        for e, m, lay in ((e, m, lay) for e, m, lay, _ in walk_eff(gd)):
            if e.kind == "HATCH" and fill_re.search(lay):
                curved += e.radius or 0
                for loop in e.points:
                    pts = [q for q in (apply(m, p) for p in loop) if q]
                    contours.append([pts, lay, "填充边界", True])
    kept = []
    for c in contours:
        pts = c[0]
        if len(pts) < 3:
            continue
        cen = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        if not in_plan(cen):
            continue
        a = poly_area(pts) / 1e6
        if a < rc["min_area_m2"]:
            continue
        kept.append((pts, c[1], c[2], c[3], a, view_at(cen) if has_views else None))
    one = none = multi = 0
    name_hits = Counter()
    diffs = []
    per_view = defaultdict(lambda: Counter())
    for pts, lay, src, closed, a, v in kept:
        inside = [i for i, (q, _, _, _) in enumerate(names) if point_in_poly(q, pts)] if closed else []
        for i in inside:
            name_hits[i] += 1
        k = len(inside)
        one += k == 1
        none += k == 0
        multi += k > 1
        pv = per_view[id(v) if v is not None else None]
        pv["contours"] += 1
        pv["closed"] += closed
        pv["one_name"] += k == 1
        avs = [av for q, av, _ in areas if closed and point_in_poly(q, pts)]
        if len(avs) == 1 and avs[0] > 0:
            diffs.append((a - avs[0]) / avs[0])
    rows = []
    for v in plans:
        pv = per_view.get(id(v))
        if pv:
            rows.append([v.title, pv["contours"], pv["closed"], pv["one_name"]])
    if None in per_view:
        pv = per_view[None]
        rows.append(["（全图，未识别视图）" if not has_views else "（不在楼层平面内）", pv["contours"], pv["closed"], pv["one_name"]])
    n_names = len(names)
    names_once = sum(1 for i in range(n_names) if name_hits.get(i) == 1)
    ok = sum(1 for d in diffs if abs(d) <= rc["area_ok_ratio"])
    return {"contours": len(kept), "closed": sum(1 for x in kept if x[3]),
            "sources": dict(sorted(Counter(x[2] for x in kept).items())),
            "layers": [[k, n] for k, n in sorted(Counter(x[1] for x in kept).items(), key=lambda x: (-x[1], x[0]))],
            "with_one_name": one, "with_no_name": none, "with_multi_names": multi,
            "names_total": n_names, "names_in_exactly_one": names_once,
            "name_coverage": _pct(names_once, n_names),
            "area_pairs": len(diffs), "area_within_ok": ok,
            "area_diff_median": round(statistics.median(diffs), 4) if diffs else None,
            "curved_boundary_segments": curved, "per_view": rows}


def _pct(a, b):
    return round(a / b, 4) if b else None


def census(path):
    """对一份 DWG 做图层普查，返回可 JSON 序列化的字典（键与列表均已排序，同一份图重复运行结果相同）。"""
    cfg = L.config()
    rr = read_dwg(path)
    out = {"file": rr.file_name, "dwg_version": rr.version, "read_issues": list(rr.issues),
           "text_stats": dict(sorted(rr.text_stats.items())), "seconds_read": rr.seconds}
    if rr.doc is None:
        out["whole"] = whole_checks(rr, None)["status"]
        return out
    doc = rr.doc
    world = build_world(doc)
    whole = whole_checks(rr, world)
    out["whole"] = whole["status"]
    out["whole_reasons"] = [r for i in whole["issues"] for r in i.get("reasons", [])]
    layout = build_layout(world)
    plans = [v for v in layout.views if v.is_floor_plan]
    has_views = bool(layout.views)
    out["views"] = {"total": len(layout.views), "floor_plans": [v.title for v in plans],
                    "note": "" if has_views else "图中没有识别出视图图名，平面图范围按全图统计"}

    vcache = {}

    def view_at(p):
        k = (round(p[0] / 100), round(p[1] / 100))
        if k not in vcache:
            vcache[k] = layout.view_of(p)
        return vcache[k]

    def in_plan(p):
        if p is None:
            return False
        if not has_views:
            return True
        v = view_at(p)
        return v is not None and v.is_floor_plan

    # ---- 1. 图层清单（展开计数）与归类 ----
    kinds = defaultdict(Counter)
    top = defaultdict(Counter)
    door_win = Counter()
    room_txt = Counter()
    plan_lines = Counter()            # 平面图范围内线类图元，按图层
    items = []
    for e, m, lay, depth in walk_eff(doc):
        if e.kind in ("BLOCK", "ENDBLK", "SEQEND") or e.kind.startswith("VERTEX"):
            continue
        k = norm_kind(e.kind)
        kinds[lay][k] += 1
        if depth == 0 and e.space != "attrib":
            top[lay][k] += 1
        if e.kind in ("INSERT", "MINSERT") and L.is_door_window_block(e.name):
            door_win[lay] += 1
        if e.kind in ("TEXT", "MTEXT") and e.text and L.is_room_name(e.text):
            room_txt[lay] += 1
        items.append((e, m, lay))
    layer_rows = []
    cls = {}
    for lay in sorted(kinds):
        big, small, why = L.classify(lay, kinds[lay], door_win[lay], room_txt[lay])
        cls[lay] = (big, small)
        layer_rows.append({"layer": lay, "category": big, "subcategory": small, "basis": why,
                           "entities": sum(kinds[lay].values()), "top_level": sum(top[lay].values()),
                           "kinds": dict(sorted(kinds[lay].items())), "door_window_blocks": door_win[lay],
                           "room_name_texts": room_txt[lay]})
    out["layers"] = layer_rows
    total_ents = sum(r["entities"] for r in layer_rows)
    by_cat = Counter()
    for r in layer_rows:
        by_cat[r["category"]] += r["entities"]
    out["category_entities"] = dict(sorted(by_cat.items()))
    out["entities_total"] = total_ents
    out["unclassified"] = sorted(([r["layer"], r["entities"]] for r in layer_rows if r["category"] == "无法归类"),
                                 key=lambda x: (-x[1], x[0]))

    # ---- 平面图范围内的图元 ----
    wall_segs, wall_kinds, col_kinds = [], Counter(), Counter()
    col_poly_closed = col_poly_open = 0
    stair_kinds, evtr_kinds = Counter(), Counter()
    names, areas = [], []
    unclassified_lines = all_lines = 0
    for e, m, lay in items:
        p = rep_point(e, m)
        if not in_plan(p):
            continue
        big, small = cls[lay]
        k = norm_kind(e.kind)
        if k in LINE_KINDS:
            all_lines += 1
            plan_lines[lay] += 1
            if big == "无法归类":
                unclassified_lines += 1
        if small == "墙":
            wall_kinds[k] += 1
            wall_segs.extend(segs_of(e, m))
        elif small == "柱":
            col_kinds[k] += 1
            if k in ("LWPOLYLINE", "POLYLINE"):
                closed = e.closed or (len(e.points) > 2 and e.points[0] == e.points[-1])
                col_poly_closed += closed
                col_poly_open += not closed
        elif small == "楼梯":
            stair_kinds[k] += 1
        elif small == "电梯":
            evtr_kinds[k] += 1
        if e.kind in ("TEXT", "MTEXT") and e.text and e.text_status in ("ok", "merged"):
            if L.is_room_name(e.text):
                names.append((p, re.sub(r"\s+", "", e.text), lay, view_at(p) if has_views else None))
            av = L.area_value(e.text)
            if av is not None:
                areas.append((p, av, lay))
    out["plan_unclassified_line_share"] = _pct(unclassified_lines, all_lines)
    out["plan_unclassified_lines_top"] = sorted(([lay, n] for lay, n in plan_lines.items() if cls[lay][0] == "无法归类"),
                                                key=lambda x: (-x[1], x[0]))[:8]

    # ---- 3. 墙线画法 ----
    wcfg = cfg["walls"]
    share, n_paired, n_total, thick = wall_pairs(wall_segs, wcfg)
    grid = _Grid(wall_segs)
    openings = Counter()
    door_states = Counter()
    plan_doors = [d for d in world.doors if d.p and in_plan(d.p) and d.m is not None]
    plan_wins = [d for d in world.windows if d.p and in_plan(d.p) and d.m is not None]
    for d in plan_doors:
        st = opening_state(d, grid, wall_segs, wcfg)
        openings[st] += 1
        door_states[st] += 1
    for d in plan_wins:
        openings[opening_state(d, grid, wall_segs, wcfg)] += 1
    out["walls"] = {"kinds": dict(sorted(wall_kinds.items())), "segments": len(wall_segs),
                    "double_line_length_share": round(share, 4), "paired_segments": n_paired, "counted_segments": n_total,
                    "thickness_top": [[t, n] for t, n in sorted(thick.items(), key=lambda x: (-x[1], x[0]))[:6]],
                    "thickness_common_share": _pct(sum(n for t, n in thick.items() if t in wcfg["common_thickness"]), sum(thick.values())),
                    # 填充没有插入点，无法归到视图：按全图统计墙层上的填充
                    "hatch_on_wall_layers": sum(kinds[lay].get("HATCH", 0) + kinds[lay].get("SOLID", 0) for lay in kinds if cls[lay][1] == "墙"),
                    "openings": dict(sorted(openings.items())), "door_openings": dict(sorted(door_states.items()))}
    out["columns"] = {"kinds": dict(sorted(col_kinds.items())), "polylines_closed": col_poly_closed, "polylines_open": col_poly_open}

    # ---- 4. 房间名与面积文字 ----
    name_layers = Counter(lay for _, _, lay, _ in names)
    per_view = Counter(id(v) for _, _, _, v in names if v is not None)
    rel = []
    for p, av, lay in areas:
        best = None
        for q, nm, _, _ in names:
            d = math.dist(p, q)
            if d <= cfg["area_text"]["near_name_mm"] and (best is None or d < best[0]):
                best = (d, p[0] - q[0], p[1] - q[1])
        if best:
            rel.append(best[1:])
    below = sum(1 for dx, dy in rel if dy < 0 and abs(dx) < 1000)
    out["rooms"] = {"names": len(names), "name_layers": [[k, n] for k, n in sorted(name_layers.items(), key=lambda x: (-x[1], x[0]))],
                    "name_layer_categories": dict(sorted(Counter(f"{cls[k][0]} / {cls[k][1]}" for _, _, k, _ in names).items())),
                    "distinct_names": len({n for _, n, _, _ in names}),
                    "plans_without_names": [v.title for v in plans if per_view.get(id(v), 0) == 0],
                    "plans_with_names": sum(1 for v in plans if per_view.get(id(v), 0) > 0),
                    "area_texts": len(areas), "area_layers": dict(sorted(Counter(l for _, _, l in areas).items())),
                    "area_near_name": len(rel), "area_below_name": below,
                    "area_dy_median": round(statistics.median(dy for _, dy in rel)) if rel else None,
                    "area_dx_median": round(statistics.median(dx for dx, _ in rel)) if rel else None}

    # ---- 4b. 天正房间对象轮廓 ----
    out["room_objects"] = room_contours(doc, items, cls, in_plan, view_at, has_views, plans, names, areas, cfg)

    # ---- 5. 门窗、楼梯、电梯 ----
    dw_layers = Counter(d.layer for d in plan_doors + plan_wins)
    on_win = sum(n for lay, n in dw_layers.items() if L.classify(lay, kinds.get(lay, Counter()), door_win[lay], room_txt[lay])[1] == "门窗")
    scales = view_scales(world, layout)
    stairs = extract_stairs(world, layout, scales)
    elev = extract_elevators(world, layout, stairs["stairs"])
    out["doors_windows"] = {"doors_all": len(world.doors), "windows_all": len(world.windows),
                            "doors_in_plans": len(plan_doors), "windows_in_plans": len(plan_wins),
                            "layers": [[k, n] for k, n in sorted(dw_layers.items(), key=lambda x: (-x[1], x[0]))],
                            "on_door_window_layers": on_win,
                            "nested": dict(sorted(Counter(len(d.path) for d in plan_doors + plan_wins).items())),
                            "door_widths_top": [[w, n] for w, n in sorted(Counter(int(round(vec_len(d.m, (1.0, 0.0)) / 10) * 10)
                                                                           for d in plan_doors).items(), key=lambda x: (-x[1], x[0]))[:6]]}
    out["stairs"] = {"kinds_on_stair_layers": dict(sorted(stair_kinds.items())), "stairs_found": len(stairs["stairs"]),
                     "stair_segments_world": len(world.stair_segs)}
    out["elevators"] = {"kinds_on_elevator_layers": dict(sorted(evtr_kinds.items())),
                        "max_per_floor_plan": max([r.get("count", 0) for r in elev["by_view"] if r.get("view_kind") == "楼层平面"] or [0]),
                        "evtr_segments_world": len(world.evtr_segs),
                        "blocks_named_elevator": sum(1 for wi in world.inserts if re.search(r"电梯|LIFT|EVTR|ELEVATOR", wi.name or "", re.I))}
    out["verdict"] = verdict(out, cfg["verdict"], has_views, len(plans))
    return out


def verdict(c, v, has_views, n_plans):
    """初判：适合 / 部分适合 / 不适合，附原因（逐项）。"""
    hard, soft = [], []
    if c.get("read_issues"):
        hard.append("读取不全：" + "；".join(c["read_issues"]))
    if c.get("whole") == "导出不完整":
        hard.append("导出不完整（" + "、".join(c.get("whole_reasons", [])[:3]) + "）")
    if c.get("whole") == "格式不支持":
        hard.append("不是天正 T3 导出图")
    w = c.get("walls", {})
    if w.get("segments", 0) < v["min_plan_wall_segments"]:
        hard.append(f"平面图范围内墙线只有 {w.get('segments', 0)} 段")
    if has_views and n_plans == 0:
        hard.append("没有识别出楼层平面图")
    if w.get("double_line_length_share", 0) < v["double_line_share"]:
        soft.append(f"双线墙占墙线长度 {w.get('double_line_length_share', 0):.0%}，低于 {v['double_line_share']:.0%}")
    dw = c.get("doors_windows", {})
    nd = dw.get("doors_in_plans", 0) + dw.get("windows_in_plans", 0)
    if dw.get("doors_in_plans", 0) < v["min_plan_doors"]:
        soft.append(f"平面图内 T3 门块只有 {dw.get('doors_in_plans', 0)} 个")
    elif nd and dw.get("on_door_window_layers", 0) < v["door_on_window_layer_share"] * nd:
        soft.append(f"门窗块在门窗层的只有 {dw.get('on_door_window_layers', 0)}/{nd}")
    r = c.get("rooms", {})
    if r.get("names", 0) < v["min_room_names"]:
        soft.append(f"平面图内房间名只有 {r.get('names', 0)} 个")
    elif n_plans and r.get("plans_with_names", 0) < v["room_name_view_share"] * n_plans:
        soft.append(f"有房间名的平面图 {r.get('plans_with_names', 0)}/{n_plans}")
    ul = c.get("plan_unclassified_line_share")
    if ul is not None and ul > v["max_unclassified_line_share"]:
        soft.append(f"平面图内无法归类图层的线类图元占 {ul:.0%}")
    if hard:
        return {"result": "不适合", "reasons": hard + soft}
    return {"result": "部分适合" if soft else "适合", "reasons": soft}
