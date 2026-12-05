# -*- coding: utf-8 -*-
"""房间边界编辑：调整边界 / 切分 / 合并（阶段 3 任务 ⑤b，方案第 5 节）。

全部是确定性几何，不调用模型：
- **校正**（第 42 条 C）：用户画的每一条新边，离墙线 ≤ 250 mm 且大致平行时贴到墙的内侧面（只取一面墙里最靠房间内部的那一根线，
  双线墙不会被吸到外侧线；墙厚内画到墙中线、画出墙外、往里留缝都能收回墙内侧）；附近没有墙线的边不动，该房间注明"按你画的边界计算（附近没有墙线）"；
  与原识别边界重合的边不动（没改过的边不会被误吸）。
- **校验**：自相交 / 面积为 0 / 不足 1 m²、与其他房间重叠 > 0.5 m²、会让门脱离房间（门口取样点落到房间外）的修改不能提交，逐项给出对象与原因，前端据此高亮。
- **跨墙合并**（第 43 条 A）：两块之间隔着墙时合并后算一个房间、两块轮廓（outlines），面积为两块之和（不计隔墙）；块、标注、洁具、窗按两块分别重查后合并。

同一份函数既在接口层做提交前预检（只用读图明细，毫秒级，不重读 DWG），也在重建子进程里作用于平面模型结果（用 DWG 重查块与洁具）。
没有边界修改时不会被调用，结果与原来逐字节相同。
"""
import copy
import math
import re

from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree


SNAP_MM = 250.0              # 离墙线多远以内贴到墙内侧
WALL_SPAN_MM = 500.0         # 同一面墙的两根线（双线墙）之间最大间距
PARALLEL_SIN = 0.035         # 与墙线夹角正弦 ≤ 0.035（约 2°）视为平行
MIN_EDGE_MM = 200.0          # 短于此的边不做吸附
UNCHANGED_TOL_MM = 30.0      # 与原识别边界重合（≤ 30 mm）的边视为没改过
OVERLAP_MAX_M2 = 0.5         # 与相邻房间重叠超过 0.5 m² 不能提交
MIN_ROOM_M2 = 1.0            # 不足 1 m² 的面平面模型本来就不作房间
ADJACENT_MAX_MM = 800.0      # 合并的两个房间相距不超过 800 mm（隔一道墙）才算相邻
CLOSE_MM = 30.0              # 合并时两块之间的缝小于此视为贴在一起

NOTE_NO_WALL = "按你画的边界计算（附近没有墙线）"


def view_specs(analysis):
    """确认页视图编号与范围；总视图序号与平面 index 不可混用。"""
    raw = [v for s in (analysis.get("layout") or {}).get("sheets", []) for v in s.get("views", [])]
    raw += (analysis.get("layout") or {}).get("views_without_sheet") or []
    specs, used = {}, set()
    for pv in (analysis.get("plan") or {}).get("views", []):
        match = next((i for i, v in enumerate(raw) if i not in used and v.get("type") in (None, "平面")
                      and v.get("title") == pv.get("title") and (v.get("floors") or []) == (pv.get("floors") or [])), None)
        if raw and match is None:
            continue
        if match is not None:
            used.add(match)
        vid = f"view-{match if raw else pv['index']}"
        box = raw[match].get("box") if match is not None else pv.get("box")
        if not box:
            pts = [p for r in pv.get("rooms", []) for p in r.get("outline", [])]
            pts += [[d["x"], d["y"]] for d in pv.get("doors", []) if d.get("x") is not None and d.get("y") is not None]
            if pts:
                box = [min(p[0] for p in pts) - 1000, min(p[1] for p in pts) - 1000, max(p[0] for p in pts) + 1000, max(p[1] for p in pts) + 1000]
        specs[vid] = (pv, box)
    return specs


def split_part_oid(orig_oid, k):
    """切分出的第 k 块房间的稳定编号：原房间编号 + "-s" + 序号（前端据此在草稿里引用还没提交的新房间）。"""
    return f"{orig_oid}-s{k}"


class BoundaryError(ValueError):
    """边界修改不合规：errors 为 [{"object_id", "code", "message", ...}]，接口返回 422 invalid_boundary。"""

    def __init__(self, errors):
        super().__init__("；".join(e["message"] for e in errors))
        self.errors = errors


def err(object_id_, code, message, **extra):
    return {"object_id": object_id_, "code": code, "message": message, **extra}


# ------------------------------------------------------------------ 多边形基本检查
def polygon_of(outline):
    """顶点列表 → (Polygon, 问题文字)。问题：不是坐标、少于 3 个顶点、自相交、面积为 0。"""
    try:
        pts = [(float(p[0]), float(p[1])) for p in outline]
    except (TypeError, ValueError, IndexError):
        return None, "轮廓应为 [[x, y], ...]"
    if any(not (math.isfinite(x) and math.isfinite(y)) for x, y in pts):
        return None, "轮廓坐标不是有效数字"
    ded = []
    for p in pts:
        if not ded or math.dist(p, ded[-1]) > 1e-6:
            ded.append(p)
    if len(ded) > 1 and math.dist(ded[0], ded[-1]) <= 1e-6:
        ded.pop()
    if len(ded) < 3:
        return None, "少于 3 个顶点，围不成面"
    poly = Polygon(ded)
    (x0, y0), far = ded[0], max(ded[1:], key=lambda p: math.dist(p, ded[0]))
    ln = math.dist((x0, y0), far)
    if all(abs((far[0] - x0) * (p[1] - y0) - (far[1] - y0) * (p[0] - x0)) / ln < 1.0 for p in ded):
        return None, "面积为 0（顶点在一条直线上）"
    if not poly.is_valid:
        return None, "边界自相交（边画到了自己身上）"
    if poly.area < 1.0:
        return None, "面积为 0"
    return poly, None


def _ring(poly, ccw=True):
    c = list(poly.exterior.coords)[:-1]
    if poly.exterior.is_ccw != ccw:
        c.reverse()
    return c


def _round_pts(pts):
    return [[round(x), round(y)] for x, y in pts]


def outline_of(poly):
    """Polygon → 与平面模型一致的取整顶点列表。"""
    if poly.geom_type != "Polygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    return _round_pts(list(poly.exterior.coords)[:-1])


# ------------------------------------------------------------------ 校正：贴墙内侧
class WallIndex:
    """墙线（读图明细 views[].wall_segs：墙图层上的线 [x1, y1, x2, y2]）的索引。"""

    def __init__(self, segs):
        self.segs = [((s[0], s[1]), (s[2], s[3])) for s in (segs or []) if len(s) == 4 and (s[0], s[1]) != (s[2], s[3])]
        self.tree = STRtree([LineString(s) for s in self.segs]) if self.segs else None

    def near(self, a, b, dist):
        if self.tree is None:
            return []
        return [self.segs[int(j)] for j in self.tree.query(LineString([a, b]).buffer(dist))]


def _edge_candidates(a, b, walls, max_mm):
    """一条边（a→b）附近平行、沿边重叠 ≥ 40% 的墙线 → [沿外法线方向的偏移 mm]。"""
    ln = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / ln, (b[1] - a[1]) / ln
    nx, ny = uy, -ux                                       # 逆时针多边形的外法线
    out = []
    for p, q in walls.near(a, b, max_mm + WALL_SPAN_MM):
        lv = math.dist(p, q)
        if lv < MIN_EDGE_MM or abs(ux * (q[1] - p[1]) - uy * (q[0] - p[0])) / lv > PARALLEL_SIN:
            continue
        ta = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
        tb = (q[0] - a[0]) * ux + (q[1] - a[1]) * uy
        ov = min(max(ta, tb), ln) - max(min(ta, tb), 0.0)
        if ov < 0.4 * min(ln, lv):
            continue
        d = ((p[0] - a[0]) * nx + (p[1] - a[1]) * ny + (q[0] - a[0]) * nx + (q[1] - a[1]) * ny) / 2
        if abs(d) <= max_mm + WALL_SPAN_MM:
            out.append(d)
    return out


def _wall_inner_offset(offsets, max_mm):
    """附近各墙线的偏移 → 要贴到的墙内侧面的偏移；没有 ≤ max_mm 的墙返回 None。
    相距 ≤ 500 mm 的线算同一面墙（双线墙 / 带粉刷线的墙），墙内侧面 = 这面墙里偏移最小（最靠房间内部）的一根线；
    边到这面墙的距离 = 0（在墙厚之内）或到最近一根线的距离。"""
    if not offsets:
        return None
    offs = sorted(offsets)
    groups, cur = [], [offs[0]]
    for d in offs[1:]:
        if d - cur[-1] > WALL_SPAN_MM:
            groups.append(cur)
            cur = [d]
        else:
            cur.append(d)
    groups.append(cur)
    best = None
    for g in groups:
        lo, hi = g[0], g[-1]
        dist = 0.0 if lo <= 0 <= hi else min(abs(lo), abs(hi))
        if dist <= max_mm and (best is None or dist < best[0]):
            best = (dist, lo)
    return None if best is None else best[1]


def snap_polygon(poly, walls, ref=None, max_mm=SNAP_MM, cuts=None):
    """校正一个多边形 → (新多边形, {"snapped": 贴墙的新边数, "free": 附近没有墙线的新边数, "moved_mm": 最大移动量})。
    ref：原识别边界（Polygon）。与它重合的边不动。失败（贴墙后自相交 / 退化）时原样返回、snapped = 0。
    cuts：切分时切出的其他几块（Polygon 列表）；与它们公共的边是用户画的切分线，照常尝试贴墙，但附近没有墙线时不计入 free
    （只切分、外边没动时不注明"附近没有墙线"，V0.7.4）。"""
    pts = _ring(poly)
    n = len(pts)
    info = {"snapped": 0, "free": 0, "moved_mm": 0.0}
    if n < 3 or walls is None or walls.tree is None:
        info["free"] = sum(1 for i in range(n) if math.dist(pts[i], pts[(i + 1) % n]) >= MIN_EDGE_MM
                           and not _on_ref(pts[i], pts[(i + 1) % n], ref) and not _on_cut(pts[i], pts[(i + 1) % n], cuts))
        return poly, info
    lines, changed = [], []
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        ln = math.dist(a, b)
        if ln < MIN_EDGE_MM or _on_ref(a, b, ref):
            lines.append((a, b))
            changed.append(False)
            continue
        d = _wall_inner_offset(_edge_candidates(a, b, walls, max_mm), max_mm)
        if d is None:
            if not _on_cut(a, b, cuts):
                info["free"] += 1
            lines.append((a, b))
            changed.append(False)
            continue
        nx, ny = (b[1] - a[1]) / ln, -(b[0] - a[0]) / ln
        lines.append(((a[0] + nx * d, a[1] + ny * d), (b[0] + nx * d, b[1] + ny * d)))
        changed.append(abs(d) > 0.5)
        if abs(d) > 0.5:
            info["snapped"] += 1
        info["moved_mm"] = max(info["moved_mm"], abs(d))
    if not any(changed):
        return poly, info
    new = []
    for i in range(n):
        if not changed[i - 1] and not changed[i]:
            new.append(pts[i])
            continue
        (a1, b1), (a2, b2) = lines[i - 1], lines[i]
        dx1, dy1, dx2, dy2 = b1[0] - a1[0], b1[1] - a1[1], b2[0] - a2[0], b2[1] - a2[1]
        det = dx1 * dy2 - dy1 * dx2
        if abs(det) < 1e-6 * math.hypot(dx1, dy1) * math.hypot(dx2, dy2):
            v = a2 if changed[i] else b1                      # 相邻两边平行：取被移动那条边的端点
        else:
            t = ((a2[0] - a1[0]) * dy2 - (a2[1] - a1[1]) * dx2) / det
            v = (a1[0] + t * dx1, a1[1] + t * dy1)
        if math.dist(v, pts[i]) > 2 * (max_mm + WALL_SPAN_MM):
            v = pts[i]
        new.append(v)
    res = Polygon(new)
    if not res.is_valid:
        res = res.buffer(0)
    if res.is_empty or res.geom_type != "Polygon" or res.area < 1.0:
        return poly, {**info, "snapped": 0, "moved_mm": 0.0}
    return res, info


def _on_ref(a, b, ref):
    if ref is None:
        return False
    ring = ref.exterior
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return all(ring.distance(Point(p)) <= UNCHANGED_TOL_MM for p in (a, b, m))


def _on_cut(a, b, cuts):
    """这条边是不是与切出的其他块公共的（用户画的切分线）：两端点与中点都落在另一块的边界上。"""
    if not cuts:
        return False
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return any(all(c.exterior.distance(Point(p)) <= UNCHANGED_TOL_MM for p in (a, b, m)) for c in cuts)


# ------------------------------------------------------------------ 重查块 / 标注 / 洁具 / 窗（来自 DWG，重建子进程里有）
def make_ctx(drawing, cfg):
    """从平面模型绘图数据取出重查用的索引；没有（预检、旧数据）时返回 None。"""
    if not drawing or "blk_pts" not in drawing:
        return None
    blk, ft, fs = drawing["blk_pts"], drawing["furn_texts"], drawing["fix_segs"]
    return {"cfg": cfg, "blk": blk, "bidx": STRtree([Point(x[0]) for x in blk]) if blk else None,
            "ftexts": ft, "fidx_t": STRtree([Point(p) for p, _ in ft]) if ft else None,
            "fix_segs": fs, "fix_idx": STRtree([LineString(s_) for s_ in fs]) if fs else None,
            "win": [Point(p) for p in drawing.get("win_samples") or []], "mass": drawing.get("mass")}


def _requery(r, pieces, ctx):
    """按新边界（一块或隔墙的几块）重查房间内的块、家具标注、洁具图形与窗数，写回 r。"""
    from drawing.plan import model as plan_mod
    cfg, eps = ctx["cfg"], ctx["cfg"]["snap_mm"]
    blocks, labels, shapes, rects, wins = [], set(), [], [], 0
    for poly in pieces:
        inner = poly.buffer(-eps)
        if ctx["bidx"] is not None:
            for j in sorted(int(j) for j in ctx["bidx"].query(inner, predicate="contains")):
                x = ctx["blk"][j]
                blocks.append([x[1], *(x[2] or (None, None))])
        if ctx["fidx_t"] is not None:
            labels |= {ctx["ftexts"][int(j)][1] for j in ctx["fidx_t"].query(inner, predicate="contains")}
        if ctx["fix_idx"] is not None:
            sh, rc = plan_mod._fixture_shapes(poly, ctx["fix_idx"], ctx["fix_segs"], cfg)
            shapes += sh
            rects += rc
        near = poly.buffer(0)
        wins += sum(1 for p in ctx["win"] if near.contains(p))
    r["blocks"] = sorted(blocks, key=lambda x: (x[0], x[1] or 0, x[2] or 0))[:60]
    r["labels"] = sorted(labels)[:20]
    r["shapes"], r["shape_rects"] = shapes[:20], rects[:20]
    r["windows"] = wins


def _set_geometry(r, pieces, ctx, single_outline=None):
    """把房间 r 的轮廓、面积、墙中线与重查结果换成 pieces（Polygon 列表：一块，或跨墙合并后的几块）。"""
    from drawing.plan import model as plan_mod
    pieces = sorted(pieces, key=lambda g: -g.area)
    main = pieces[0]
    r["outline"] = single_outline or outline_of(main)
    if len(pieces) > 1:
        r["outlines"] = [outline_of(p) for p in pieces]
    else:
        r.pop("outlines", None)
    r["area_m2"] = round(sum(p.area for p in pieces) / 1e6, 2)
    for k in ("strip_outlines", "strips_m2", "area_before_strips_m2", "strips", "merged_spaces"):
        r.pop(k, None)
    if ctx is not None:
        _requery(r, pieces, ctx)
        mass = ctx.get("mass")
        r["midline_outline"] = plan_mod._midline_outline(main, None, mass, ctx["cfg"]) if (mass is not None and len(pieces) == 1) else None
    else:
        r["midline_outline"] = None if len(pieces) > 1 else r.get("midline_outline")


def room_polys(r):
    """房间的几何块（普通房间一块；跨墙合并的房间两块）。"""
    outs = r.get("outlines") or [r["outline"]]
    return [Polygon(o).buffer(0) for o in outs if len(o) >= 3]


# ------------------------------------------------------------------ 三类修改
def _short_name(category):
    return (category or "").split("/")[0] or None


def _snap_piece(outline, oid, label, walls, ref, errors, cuts=None):
    """校验 + 校正一块轮廓 → (Polygon, info)；有问题时 errors 追加并返回 (None, None)。cuts：切分时切出的其他几块（见 snap_polygon）。"""
    poly, why = polygon_of(outline)
    if poly is None:
        errors.append(err(oid, "invalid_polygon", f"{label}：{why}"))
        return None, None
    new, info = snap_polygon(poly, walls, ref, cuts=cuts)
    if new.area / 1e6 < MIN_ROOM_M2:
        errors.append(err(oid, "too_small", f"{label}：面积 {new.area / 1e6:.2f} m² 不足 {MIN_ROOM_M2:g} m²（平面模型的最小房间面积），画得太小了"))
        return None, None
    return new, info


def _edit_info(kind, orig_area, area, infos, extra=None, carried_from=None):
    free = sum(i["free"] for i in infos if i)
    out = {"kind": kind, "orig_area_m2": orig_area, "area_m2": area, "no_wall": free > 0,
           "snapped_edges": sum(i["snapped"] for i in infos if i)}
    out.update(extra or {})
    if carried_from is not None:                        # 沿用上一版的修改（V0.7.4）：只在沿用时才出现，其余输出逐字节不变
        out["carried_from"] = carried_from
    return out


def apply_edits(view, pg, ctx=None, label_of=None):
    """在一张可处理的平面视图（compact 之后的字典）上应用边界修改，就地改 view["rooms"] / view["doors"]。
    pg = {"adjust": [{object_id, outline}], "split": [{object_id, split: [outline, ...], categories: [cat, ...]}],
          "merge": [{object_ids: [a, b, ...], category, outlines?: [outline, ...]}]}；
    → (errors, affected)。affected：{旧房间 id → 新房间 id 或 None}（None = 已被切分替换）。有 errors 时 view 可能处于半成品状态，调用方应丢弃。"""
    vi = view["index"]
    rooms = view["rooms"]
    by_oid = {r["object_id"]: r for r in rooms if r.get("object_id")}
    walls = WallIndex(view.get("wall_segs"))
    errors, used = [], set()
    orig_poly = {r["id"]: room_polys(r) for r in rooms}
    label = label_of or (lambda r: f"房间 {r.get('name') or r['id']}")
    affected, edited_ids = {}, []       # edited_ids：本次改过的房间 id（含切分出的新房间）
    orig_oid_of = {r['id']: r['object_id'] for r in rooms if r.get('object_id')}

    def take(oid, what):
        r = by_oid.get(oid)
        if r is None:
            errors.append(err(oid, "unknown_room", f"没有编号为 {oid} 的房间，不能{what}"))
            return None
        if oid in used:
            errors.append(err(oid, "duplicate", f"{label(r)}同时出现在多项边界修改里，一个房间一次只能做一种修改"))
            return None
        used.add(oid)
        return r

    for it in pg.get("adjust") or []:
        r = take(it.get("object_id"), "调整边界")
        if r is None:
            continue
        ref = Polygon(r["outline"]).buffer(0)
        poly, info = _snap_piece(it.get("outline"), r["object_id"], label(r), walls, ref, errors)
        if poly is None:
            continue
        orig_area = r["area_m2"]
        _set_geometry(r, [poly], ctx)
        r.pop("bay_windows_m2", None)
        r["boundary_edit"] = _edit_info("adjust", orig_area, r["area_m2"], [info], carried_from=it.get("carried_from"))
        affected[r["id"]] = r["id"]
        edited_ids.append(r["id"])

    new_rooms, replaced = {}, set()
    for it in pg.get("split") or []:
        r = take(it.get("object_id"), "切分")
        if r is None:
            continue
        outs, cats = it.get("split") or [], it.get("categories") or []
        if len(outs) < 2 or len(outs) != len(cats) or not all(cats):
            errors.append(err(r["object_id"], "split_category", f"{label(r)}：切分出的每个新房间都要选类别（{len(outs)} 块、{len(cats)} 个类别）"))
            continue
        ref = Polygon(r["outline"]).buffer(0)
        parts, ok = [], True
        raws = [polygon_of(o)[0] for o in outs]
        for k, (o, cat) in enumerate(zip(outs, cats), 1):
            cuts = [x for j, x in enumerate(raws) if j != k - 1 and x is not None]
            poly, info = _snap_piece(o, r["object_id"], f"{label(r)}切出的第 {k} 块", walls, ref, errors, cuts=cuts)
            if poly is None:
                ok = False
                continue
            parts.append((k, cat, poly, info))
        if not ok:
            continue
        group = []
        for k, cat, poly, info in parts:
            nr = copy.deepcopy(r)
            nr["id"] = f"{r['id']}-S{k}"
            nr["object_id"] = split_part_oid(r["object_id"], k)
            nm = _short_name(cat)
            nr["name"], nr["names"], nr["names_in_face"] = nm, [nm] if nm else [], [nm] if nm else []
            nr["name_points"] = [q for q in (r.get("name_points") or []) if poly.contains(Point(q["x"], q["y"]))]
            for key in ("dropped_names", "bay_windows_m2", "handle", "instances"):
                nr.pop(key, None)
            _set_geometry(nr, [poly], ctx)
            nr["boundary_edit"] = _edit_info("split", r["area_m2"], nr["area_m2"], [info], {"from": r["object_id"], "part": k, "category": cat},
                                                carried_from=it.get("carried_from"))
            group.append(nr)
        # 切出的各块之间互相重叠 > 0.5 m² 也不行
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                inter = sum(a.intersection(b).area for a in room_polys(group[i]) for b in room_polys(group[j])) / 1e6
                if inter > OVERLAP_MAX_M2:
                    errors.append(err(r["object_id"], "overlap", f"{label(r)}切出的第 {i + 1}、{j + 1} 块互相重叠 {inter:.2f} m²（超过 {OVERLAP_MAX_M2:g} m²）"))
        new_rooms[r["id"]] = group
        replaced.add(r["id"])
        affected[r["id"]] = None
        edited_ids += [g["id"] for g in group]

    merged_into = {}
    merges = []
    for it in pg.get("merge") or []:
        oids = it.get("object_ids") or []
        rs = [take(o, "合并") for o in oids]
        if len(oids) < 2 or any(x is None for x in rs):
            if len(oids) < 2:
                errors.append(err(oids[0] if oids else None, "merge_count", "合并至少要选两个房间"))
            continue
        cat = it.get("category")
        if not cat:
            errors.append(err(oids[0], "merge_category", f"合并后的房间要重新选类别（{'、'.join(label(x) for x in rs)}）"))
            continue
        outlines = it.get("outlines") or [x["outline"] for x in rs]
        if len(outlines) != len(rs):
            errors.append(err(oids[0], "invalid_polygon", "合并的 outlines 要与 object_ids 一一对应"))
            continue
        pieces, infos, ok = [], [], True
        for x, o in zip(rs, outlines):
            if it.get("outlines") is not None and o != x["outline"]:
                poly, info = _snap_piece(o, x["object_id"], label(x), walls, Polygon(x["outline"]).buffer(0), errors)
            else:
                poly, info = (Polygon(o).buffer(0), None) if o is not None else (None, None)
            if poly is None:
                ok = False
            else:
                pieces.append(poly)
                infos.append(info)
        if not ok:
            continue
        # 相邻检查：按相距 ≤ 800 mm 连成一片
        comp, rest = [0], set(range(1, len(pieces)))
        while rest and comp:
            i = comp.pop()
            for j in list(rest):
                if pieces[i].distance(pieces[j]) <= ADJACENT_MAX_MM:
                    rest.discard(j)
                    comp.append(j)
        if rest:
            far = sorted(rest)[0]
            errors.append(err(rs[far]["object_id"], "not_adjacent", f"{label(rs[far])}与要合并的其他房间不相邻（相距超过 {ADJACENT_MAX_MM / 1000:g} m），不能合并"))
            continue
        # 贴在一起的并成一块，隔着墙的保留两块（面积 = 两块之和，不计隔墙）
        closed = unary_union([p.buffer(CLOSE_MM, join_style="mitre") for p in pieces])
        geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]
        merged_pieces = []
        for g in geoms:
            members = [p for p in pieces if g.buffer(1).contains(p.representative_point())]
            if len(members) == 1:
                merged_pieces.append(members[0])
            else:
                u = unary_union(members).buffer(CLOSE_MM, join_style="mitre").buffer(-CLOSE_MM, join_style="mitre").buffer(0)
                merged_pieces.append(u if u.geom_type == "Polygon" else max(u.geoms, key=lambda q: q.area))
        base = rs[0]
        orig_area = round(sum(x["area_m2"] for x in rs), 2)
        mr = copy.deepcopy(base)
        nm = _short_name(cat)
        mr["name"], mr["names"], mr["names_in_face"] = nm, [nm] if nm else [], [nm] if nm else []
        mr["name_points"] = [q for x in rs for q in (x.get("name_points") or [])]
        for key in ("dropped_names", "bay_windows_m2", "handle", "instances"):
            mr.pop(key, None)
        if ctx is None:                                    # 没有 DWG 重查数据（预检）：块 / 标注 / 洁具图形按各房间原有的合并
            mr["blocks"] = [list(b) for b in sorted({tuple(b) for x in rs for b in (x.get("blocks") or [])})][:60]
            mr["labels"] = sorted({lb for x in rs for lb in (x.get("labels") or [])})[:20]
            mr["shapes"] = [s for x in rs for s in (x.get("shapes") or [])][:20]
            mr["shape_rects"] = [s for x in rs for s in (x.get("shape_rects") or [])][:20]
            mr["windows"] = sum(x.get("windows", 0) for x in rs)
        _set_geometry(mr, merged_pieces, ctx)
        mr["boundary_edit"] = _edit_info("merge", orig_area, mr["area_m2"], infos, {"from": [x["object_id"] for x in rs], "category": cat,
                                                                                 "across_wall": len(merged_pieces) > 1},
                                           carried_from=it.get("carried_from"))
        merges.append((rs, mr))
        for x in rs:
            affected[x["id"]] = mr["id"]
            merged_into[x["id"]] = mr["id"]
        edited_ids.append(mr["id"])

    # 用新房间替换旧房间
    out, done_merge = [], set()
    for r in rooms:
        if r["id"] in new_rooms:
            out += new_rooms[r["id"]]
        elif r["id"] in merged_into:
            if merged_into[r["id"]] not in done_merge:
                done_merge.add(merged_into[r["id"]])
                out.append(next(mr for rs, mr in merges if mr["id"] == merged_into[r["id"]]))
        else:
            out.append(r)
    # V0.12：删除原识别房间，新增房间只扣未被本次修改的原房间。
    deleted = []
    def record_deleted(r, reason, by=None):
        rec = {"object_id": r["object_id"], "view_id": pg.get("_view_id", f"view-{vi}"),
               "label": r.get("name") or r.get("category") or r["id"],
               "category": r.get("category"), "area_m2": r.get("area_m2"), "reason": reason}
        if by:
            rec["by"] = by
        deleted.append(rec)
        affected[r["id"]] = None

    for it in pg.get("delete") or []:
        r = take(it.get("object_id"), "删除")
        if r is not None:
            out = [x for x in out if x["id"] != r["id"]]
            record_deleted(r, "deleted")
    additions = []
    for k, it in enumerate(pg.get("add") or [], 1):
        oid = f"{it['view_id']}-a{k}"
        poly, info = _snap_piece(it.get("outline"), oid, "新增的房间", walls, None, errors)
        if poly is None:
            continue
        box = it.get("_view_box") or view.get("box")
        if not box or not Polygon([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]).covers(poly):
            errors.append(err(oid, "outside_view", "新增的房间必须落在一张平面图范围内"))
            continue
        cat = it["category"]
        nr = {"id": oid, "object_id": oid, "name": it.get("name") or _short_name(cat),
              "names": [], "name_status": "确定", "category": cat, "categories": [cat],
              "confidence": "高", "confidence_basis": "你已确认", "kind": "房间",
              "doors": [], "windows": 0, "blocks": [], "labels": [], "shapes": [], "unit": None}
        _set_geometry(nr, [poly], ctx)
        nr["boundary_edit"] = _edit_info("add", 0, nr["area_m2"], [info], {"category": cat}, it.get("carried_from"))
        additions.append(nr)
        edited_ids.append(oid)
    for r in list(out):
        if r["object_id"] in used:
            continue
        geom = unary_union(room_polys(r))
        cutters = [n for n in additions if geom.intersection(unary_union(room_polys(n))).area > 0]
        if not cutters:
            continue
        by = [n["object_id"] for n in cutters]
        rest = geom.difference(unary_union([p for n in cutters for p in room_polys(n)]))
        parts = [rest] if rest.geom_type == "Polygon" else list(getattr(rest, "geoms", []))
        parts = [p for p in parts if p.geom_type == "Polygon" and p.area >= MIN_ROOM_M2 * 1e6]
        if len(parts) > 1:
            errors.append(err(r["object_id"], "clip_split", f"新增的房间把「{label(r)}」切成了几块，请先切分或删除它"))
        elif not parts:
            record_deleted(r, "covered", by)
            out.remove(r)
        elif parts[0].interiors:
            # 当前模型只支持外环，不能静默填回被扣掉的孔洞。
            errors.append(err(r["object_id"], "invalid_polygon", "扣除后房间含内洞，请先切分或删除它"))
        else:
            orig_area = r["area_m2"]
            _set_geometry(r, parts, ctx)
            r["boundary_edit"] = _edit_info("clipped", orig_area, r["area_m2"], [], {"by": by})
            affected[r["id"]] = r["id"]
            edited_ids.append(r["id"])
    out += additions
    if deleted:
        view["deleted_rooms"] = deleted
        gone = {rid for rid, target in affected.items() if target is None and any(d["object_id"] == orig_oid_of.get(rid) for d in deleted)}
        for d in view.get("doors", []):
            for i, side in enumerate(d.get("sides") or []):
                if side.get("room") in gone:
                    d["sides"][i] = {"room": None, "name": None, "category": None, "categories": [],
                                     "confidence": "低", "deleted_room": True, "basis": "这扇门连着你删除的房间，请确认这一侧是什么"}
    view["rooms"] = out
    rooms = out
    edited = {r["id"]: r for r in rooms if r["id"] in set(edited_ids)}

    # 校验一：与其他房间重叠（同一次切分切出的各块互相的重叠上面已查过）
    def err_oid(r):
        be = r.get("boundary_edit") or {}
        f = be.get("from")
        return (f[0] if isinstance(f, list) else f) or r["object_id"]

    seen_pairs = set()
    for r in edited.values():
        for o in rooms:
            if o["id"] == r["id"] or (r["id"], o["id"]) in seen_pairs or (o["id"], r["id"]) in seen_pairs:
                continue
            seen_pairs.add((r["id"], o["id"]))
            be_r, be_o = r.get("boundary_edit") or {}, o.get("boundary_edit") or {}
            if be_r.get("kind") == "split" and be_o.get("kind") == "split" and be_r.get("from") == be_o.get("from"):
                continue
            geo = [a.intersection(b) for a in room_polys(r) for b in room_polys(o)]
            inter = sum(g.area for g in geo) / 1e6
            if inter > OVERLAP_MAX_M2:
                p = unary_union(geo).representative_point()
                errors.append(err(err_oid(r), "overlap", f"{label(r)}与{label(o)}重叠 {inter:.2f} m²（超过 {OVERLAP_MAX_M2:g} m²），请把边界缩回自己的范围",
                                   other=o.get("object_id"), point=[round(p.x), round(p.y)]))

    # 校验二 + 重算门两侧：门口取样点落到房间外 → 丢门
    _reassign_doors(view, affected, edited, errors, orig_oid_of, err_oid)
    if deleted:
        for d in view.get("doors", []):
            if any(s.get("deleted_room") for s in d.get("sides", [])):
                d["deleted_room_side"] = True
    return errors, affected


def _reassign_doors(view, affected, edited, errors, orig_oid_of, err_oid):
    """用新边界重判被改房间相关的门的两侧；原来有房间的一侧现在落在所有改过的房间之外 → 丢门（errors）。"""
    from drawing.plan.integrate import _side_from_room
    from drawing.plan.model import NOT_ROOM
    if not affected and not edited:
        return
    rooms = view["rooms"]
    edited_polys = {rid: unary_union(room_polys(r)) for rid, r in edited.items()}
    by_id = {r["id"]: r for r in rooms}
    has_add = any(r.get("boundary_edit", {}).get("kind") == "add" for r in edited.values())
    for d in view.get("doors", []):
        pts = d.get("side_pts") or []
        sides = d.get("sides") or []
        if len(pts) != 2 or len(sides) != 2:
            continue
        for i, sd in enumerate(sides):
            old = sd.get("room")
            if (old in NOT_ROOM and not has_add) or (old is not None and old not in affected and not has_add):
                continue
            q = Point(pts[i])
            hit = next((rid for rid, g in edited_polys.items() if g.contains(q) or g.distance(q) < 1.0), None)
            if hit is None:
                if old is not None and old in affected:      # 未改房间只是尝试被新增房间接管，不报丢门
                    owner = by_id.get(affected.get(old) or "")
                    oid = err_oid(owner) if owner else orig_oid_of.get(old, old)
                    errors.append(err(oid, "lost_door",
                                       f"门（位置 {d.get('x')}, {d.get('y')}）的一侧不在任何房间里：修改后的边界没有把门口圈进房间，请把边界拉到门的位置",
                                       door=d["id"], point=[d.get("x"), d.get("y")]))
                continue
            side = _side_from_room(by_id[hit])
            sides[i] = side


def sync_door_lists(view):
    """重建每个房间的 doors 列表（按门的两侧）。"""
    from drawing.plan.model import NOT_ROOM
    df = {}
    for d in view.get("doors", []):
        for sd in d.get("sides", []):
            rid = sd.get("room")
            if rid and rid not in NOT_ROOM:
                df.setdefault(rid, set()).add(d["id"])
    for r in view.get("rooms", []):
        r["doors"] = sorted(df.get(r["id"], set()))


def preflight(analysis, overrides):
    """提交前预检：只用读图明细（墙线、房间轮廓、门取样点），不重读 DWG；→ 错误列表（空 = 通过）。
    与重建子进程里用的是同一个 apply_edits，所以预检通过的修改重建时不会再出这类错误。"""
    errors = []
    for v in (analysis.get("plan") or {}).get("views", []):
        if v.get("status") != "可处理":
            continue
        vs = (overrides or {}).get("views") or {}
        pg = (vs.get(str(v["index"])) or {}).get("polygons")
        if not pg:
            continue
        errs, _ = apply_edits(copy.deepcopy(v), pg, None)
        errors += [{**e, "view": v["index"]} for e in errs]
    return errors
