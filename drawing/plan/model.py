# -*- coding: utf-8 -*-
"""平面模型原型（第二阶段）：墙线与门窗围出房间 → 房间名归属 → 门连接两侧房间 → 按户、楼梯间、电梯井归组。

只读调用 drawing.reader / world / sheets / extract.doors，不改变它们的输出，不接入规则与接口。
阈值与推测依据在 plan_rules.json；结果分"确定 / 推测 / 未识别"三类（10/24 产品口径）。
同一份图重复运行输出完全相同：输入按读图顺序，几何坐标取整，所有列表按坐标或编号排序。
"""
import json
import math
import re
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from shapely import STRtree
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.ops import unary_union

from drawing.extract.doors import extract_doors
from drawing.geom import object_id
from drawing.model import apply, insert_matrix, mul, vec_len
from drawing.plan import layers as L
from drawing.plan.census import norm_kind, rep_point, segs_of, walk_eff
from drawing.reader import read_dwg
from drawing.sheets import build_layout
from drawing.world import build_world

RULES_PATH = Path(__file__).with_name("plan_rules.json")
LINE_KINDS = {"LINE", "LWPOLYLINE", "POLYLINE"}
CONFIRMED, GUESSED, UNKNOWN = "确定", "推测", "未识别"
NOT_ROOM = {"室外", "柜体", "阳台/平台"}       # 门一侧不是房间的取值（第四轮：柜门 / 检修门的一侧为"柜体"；第 112 条：门两侧加"阳台/平台"）
PUBLIC_CATEGORIES = frozenset(("楼梯间", "电梯井", "电梯前室", "公共走道", "设备/管井"))
DWELLING_CATEGORIES = frozenset(("卧室", "起居室/客厅", "起居室", "餐厅", "厨房", "卫生间"))


class PlanTimeout(RuntimeError):
    """平面模型超过时间上限（10/29 接入读图流程：在图纸检查子进程中运行，超时后结果作废，依赖它的规则判"需核对"）。"""


def _check(deadline):
    if deadline is not None and time.time() >= deadline:
        raise PlanTimeout("平面模型超过时间上限")


def _bbox_of_block(doc, ref, cache, depth=0):
    """块定义的局部外包矩形 (x0, y0, x1, y1)（含嵌套块，最多 4 层）；读不出时为 None。用于洁具、床块的尺寸（10/29，R8）。"""
    if ref in cache:
        return cache[ref]
    cache[ref] = None
    b = doc.blocks.get(ref)
    if b is None or depth > 4:
        return None
    xs, ys = [], []

    def add(q):
        if q and all(math.isfinite(v) for v in q):
            xs.append(q[0])
            ys.append(q[1])
    for e in b.ents:
        k = e.kind
        if k == "LINE":
            add(e.p)
            add(e.p2)
        elif k == "LWPOLYLINE" or k.startswith("POLYLINE"):
            for q in e.points or []:
                add(q)
        elif k in ("ARC", "CIRCLE") and e.p and e.radius and abs(e.radius) < 1e5:
            add((e.p[0] - abs(e.radius), e.p[1] - abs(e.radius)))
            add((e.p[0] + abs(e.radius), e.p[1] + abs(e.radius)))
        elif k in ("INSERT", "MINSERT"):
            sub = doc.blocks.get(e.block_ref)
            bb = _bbox_of_block(doc, e.block_ref, cache, depth + 1)
            im = insert_matrix(e, sub.base) if sub is not None else None
            if bb and im:
                for q in ((bb[0], bb[1]), (bb[2], bb[1]), (bb[0], bb[3]), (bb[2], bb[3])):
                    add(apply(im, q))
    if xs:
        cache[ref] = (min(xs), min(ys), max(xs), max(ys))
    return cache[ref]


def block_size(doc, e, m, cache):
    """块参照在世界坐标中的 (短边, 长边) mm；读不出时为 None。"""
    b = doc.blocks.get(e.block_ref)
    bb = _bbox_of_block(doc, e.block_ref, cache) if b is not None else None
    im = insert_matrix(e, b.base) if b is not None else None
    if not bb or im is None:
        return None
    w = mul(m, im)
    o, px, py = apply(w, (bb[0], bb[1])), apply(w, (bb[2], bb[1])), apply(w, (bb[0], bb[3]))
    if not (o and px and py):
        return None
    a, c = math.dist(o, px), math.dist(o, py)
    return (round(min(a, c)), round(max(a, c)))


@lru_cache(maxsize=1)
def rules():
    cfg = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    cfg["_public"] = re.compile(cfg["public_rooms"])
    cfg["_name_ex"] = re.compile(cfg["name_exclude"])
    cfg["_dwelling"] = re.compile(cfg["dwelling_rooms"])
    cfg["_sill"] = re.compile(cfg["outer_strip"]["sill_text"])
    cfg["_ac_text"] = re.compile(cfg["outer_strip"]["ac_text"])
    cfg["_ac_block"] = re.compile(cfg["outer_strip"]["ac_block"])
    cfg["_area_line"] = re.compile(cfg["area_line_layers"], re.I)
    for r in cfg["inference"]["rules"]:
        r["_kw"] = re.compile(r["block_keywords"], re.I) if r.get("block_keywords") else None
        r["_tk"] = re.compile(r["text_keywords"]) if r.get("text_keywords") else None
    return cfg


# ---------------------------------------------------------------- 文字位置
def text_center(e, m):
    """房间名文字的大致中心（世界坐标）：按对齐方式、字高与字数估算；读不到对齐信息时取插入点。"""
    h = abs(e.height or 0) or 300.0
    s = re.sub(r"\s+", "", e.text or "")
    if e.kind == "MTEXT":
        col, row = (e.attach - 1) % 3 if e.attach else 0, (e.attach - 1) // 3 if e.attach else 0
        w = len(s) * h
        if e.rect_w and 0 < e.rect_w < w:
            w = e.rect_w
        dx, dy = w / 2 * (1 - col), h / 2 * (row - 1)
        rot, base = e.xdir_rot, e.p
    else:
        w = len(s) * h * (e.width_factor or 1.0)
        base = e.p_align if (e.halign or e.valign) and e.p_align else e.p
        dx = {0: w / 2, 1: 0.0, 2: -w / 2, 4: 0.0}.get(e.halign, 0.0)
        dy = 0.0 if e.halign == 4 else {0: h / 2, 1: h / 2, 2: 0.0, 3: -h / 2}.get(e.valign, h / 2)
        rot = e.rotation or 0.0
    if base is None:
        return None
    c, sn = math.cos(rot), math.sin(rot)
    return apply(m, (base[0] + dx * c - dy * sn, base[1] + dx * sn + dy * c))


# ---------------------------------------------------------------- 门窗洞口
def _frame(ins):
    """门窗块的局部坐标系：中心、开口方向单位向量、法线单位向量、开口宽度、块 Y 向尺寸。"""
    m = ins.m
    c = apply(m, (0.0, 0.0))
    ux, uy = m[0], m[2]
    nx, ny = m[1], m[3]
    w = math.hypot(ux, uy)
    t = math.hypot(nx, ny)
    if not c or w < 1 or t < 1e-6:
        return None
    return c, (ux / w, uy / w), (nx / t, ny / t), w, t


def wall_faces(fr, walls_idx, wall_lines, cfg):
    """开口两侧最近的平行墙线到开口中线的距离 (正侧, 负侧)；找不到为 None。"""
    c, u, n, w, _ = fr
    band = cfg["opening"]["band_mm"]
    q = box(c[0] - w - band, c[1] - w - band, c[0] + w + band, c[1] + w + band)
    pos = neg = None
    for i in walls_idx.query(q):
        (a, b) = wall_lines[i]
        vx, vy = b[0] - a[0], b[1] - a[1]
        lv = math.hypot(vx, vy)
        if lv < 1 or abs(u[0] * vy - u[1] * vx) / lv > 0.035:     # 方向差 > 2°
            continue
        da = (a[0] - c[0]) * n[0] + (a[1] - c[1]) * n[1]
        db = (b[0] - c[0]) * n[0] + (b[1] - c[1]) * n[1]
        d = (da + db) / 2
        if abs(d) > band or abs(d) < 20:
            continue
        ta = ((a[0] - c[0]) * u[0] + (a[1] - c[1]) * u[1]) / w
        tb = ((b[0] - c[0]) * u[0] + (b[1] - c[1]) * u[1]) / w
        if max(ta, tb) < -1.5 or min(ta, tb) > 1.5:              # 不在洞口附近
            continue
        if d > 0 and (pos is None or d < pos):
            pos = d
        if d < 0 and (neg is None or d > neg):
            neg = d
    return pos, neg


def closure(fr, faces, cfg):
    """洞口封口矩形（世界坐标多边形）与说明。"""
    c, u, n, w, t = fr
    pos, neg = faces
    note = ""
    if pos is None and neg is None:
        half = t / 2 if 50 <= t <= 600 else cfg["opening"]["default_thickness_mm"] / 2
        pos, neg = half, -half
        note = "洞口两侧没找到平行墙线，按门窗块厚度封口" if 50 <= t <= 600 else "洞口两侧没找到平行墙线，按默认墙厚封口"
    elif pos is None:
        pos = -neg
        note = "洞口一侧没找到墙线，按另一侧对称封口"
    elif neg is None:
        neg = -pos
        note = "洞口一侧没找到墙线，按另一侧对称封口"
    e = cfg["opening"]["extend_mm"]
    pts = []
    for x, y in ((-w / 2 - e, neg), (w / 2 + e, neg), (w / 2 + e, pos), (-w / 2 - e, pos)):
        pts.append((c[0] + u[0] * x + n[0] * y, c[1] + u[1] * x + n[1] * y))
    return Polygon(pts), pos, neg, note


# ---------------------------------------------------------------- 主流程
def _rid(view_idx, k):
    return f"V{view_idx + 1:02d}-R{k + 1:03d}"


def _round_poly(p):
    p = p.simplify(5, preserve_topology=True)
    if p.geom_type != "Polygon":
        p = max(getattr(p, "geoms", [p]), key=lambda g: g.area)
    return [[round(x), round(y)] for x, y in list(p.exterior.coords)[:-1]]


def build_plan(path, code="", ignore_room_names=False, rr=None, world=None, layout=None, doors=None, deadline=None):
    """返回 (平面模型字典, 绘图数据)。绘图数据供叠加图使用，不进 JSON。
    ignore_room_names=True：不读房间名文字（第四轮"规则盲测基线"用，与 AI 盲测同口径：去掉房间名词表命中的全部文字）。
    rr / world / layout / doors：图纸检查流程中已读取的结果（10/29 接入读图流程），给出时直接复用，不重复转换 DWG；
    doors 为 extract_doors 的结果（{"doors": [...]}）。都不给时与原型阶段完全相同。
    deadline：time.time() 的截止时刻，超过时抛 PlanTimeout（按视图与图元批次检查）。"""
    t0 = time.time()
    cfg = rules()
    rr = rr or read_dwg(path)
    out = {"file": Path(path).name if path else "", "code": code, "dwg_version": rr.version, "read_issues": list(rr.issues), "views": []}
    if rr.doc is None or rr.issues:
        out["status"] = "读取不全，不建模"
        out["seconds"] = round(time.time() - t0, 1)
        return out, []
    doc = rr.doc
    world = world or build_world(doc)
    layout = layout or build_layout(world)
    existing = {d["object_id"]: d for d in (doors or extract_doors(world, layout, doc.blocks))["doors"]}

    # 图层归类（与普查同一套规则）
    kinds, dw_blocks, room_txt = defaultdict(Counter), Counter(), Counter()
    items = []
    for e, m, lay, depth, in_dw in walk_eff(doc, with_dw=True):
        if e.kind in ("BLOCK", "ENDBLK", "SEQEND") or e.kind.startswith("VERTEX"):
            continue
        if len(items) % 20000 == 0:
            _check(deadline)
        kinds[lay][norm_kind(e.kind)] += 1
        if e.kind in ("INSERT", "MINSERT") and L.is_door_window_block(e.name):
            dw_blocks[lay] += 1
        if e.kind in ("TEXT", "MTEXT") and e.text and L.is_room_name(e.text):
            room_txt[lay] += 1
        items.append((e, m, lay, in_dw, depth))
    small = {lay: L.classify(lay, kinds[lay], dw_blocks[lay], room_txt[lay])[1] for lay in kinds}
    # "不打印"图层（flag0 打印位为 0、Defpoints）：屏幕上可见、打印不出现，不参与墙线与围合（10/26），只作底图
    noplot = {lay for lay, st in (getattr(doc, "layer_state", None) or {}).items() if st["noplot"]}

    plans = [v for v in layout.views if v.is_floor_plan]
    pseudo = not layout.views
    views = plans if plans else ([None] if pseudo else [])
    if not views:
        out["status"] = "图中没有楼层平面图"
        out["seconds"] = round(time.time() - t0, 1)
        return out, []
    vcache = {}

    def view_at(p):
        if pseudo:
            return None
        k = (round(p[0] / 100), round(p[1] / 100))
        if k not in vcache:
            vcache[k] = _view_of(layout, p)
        return vcache[k]

    # 按视图收集
    per = {id(v): defaultdict(list) for v in views}
    bcache = {}
    for n_, (e, m, lay, in_dw, depth) in enumerate(items):
        if n_ % 20000 == 0:
            _check(deadline)
        k = e.kind
        sm = small[lay]
        if k in ("TEXT", "MTEXT") and e.text and e.text_status in ("ok", "merged") and e.p and e.text.strip().upper() in ("A", "C"):
            pt = text_center(e, m) or apply(m, e.p)
            vt = view_at(pt) if pt else None
            if id(vt) in per:
                per[id(vt)]["ac_letters"].append((pt, e.text.strip().upper()))       # D2 的"AC"是两段单字母文字
        if k in ("TEXT", "MTEXT") and e.text and e.text_status in ("ok", "merged") and e.p and cfg["_ac_text"].search(re.sub(r"\s+", "", e.text).upper()):
            pt = text_center(e, m) or apply(m, e.p)
            vt = view_at(pt) if pt else None
            if id(vt) in per:
                per[id(vt)]["ac_marks"].append((pt, re.sub(r"\s+", "", e.text)))      # 空调符号（V0.2.4）
        if k in ("TEXT", "MTEXT"):
            if e.text and e.text_status in ("ok", "merged") and e.p and cfg["_sill"].search(re.sub(r"\s+", "", e.text)):
                pt = text_center(e, m) or apply(m, e.p)
                vt = view_at(pt) if pt else None
                if pt and id(vt) in per:
                    per[id(vt)]["sill_texts"].append((pt, re.sub(r"\s+", "", e.text), lay))     # 窗台高度 / 标高 / 飘窗标注（第三轮）
            if (sm in ("家具", "洁具") and e.text and e.text_status in ("ok", "merged") and e.p
                    and not (ignore_room_names and L.is_room_name(e.text))):
                pf = apply(m, e.p)
                vf = view_at(pf) if pf else None
                if pf and id(vf) in per:
                    per[id(vf)]["furn_texts"].append((pf, re.sub(r"\s+", "", e.text)))     # 家具尺寸 / 设备标注（推测依据）
            if (not ignore_room_names and e.text and e.text_status in ("ok", "merged") and L.is_room_name(e.text)
                    and not cfg["_name_ex"].search(re.sub(r"\s+", "", e.text))):
                c = text_center(e, m) or apply(m, e.p)
                p0 = apply(m, e.p) if e.p else None
                if c is None:
                    continue
                v = view_at(c)
                if id(v) in per:
                    h = abs(e.height or 0) * math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))
                    per[id(v)]["names"].append((c, p0, re.sub(r"\s+", "", e.text), lay, round(h, 1), sm in ("家具", "洁具"), depth))
            continue
        p = rep_point(e, m)
        if p is None:
            continue
        v = view_at(p)
        if id(v) not in per:
            continue
        bucket = per[id(v)]
        nk = norm_kind(k)
        if nk in ("LWPOLYLINE", "POLYLINE") and cfg["_area_line"].search(lay) and e.points:
            pts_ = [q for q in (apply(m, x if len(x) == 2 else x[:2]) for x in e.points) if q]
            if len(pts_) >= 3 and (e.closed or math.dist(pts_[0], pts_[-1]) < 1):
                bucket["area_lines"].append((pts_, lay))      # 套型面积线（R10 核对户归组、R12 对账，10/30）
        if nk in LINE_KINDS:
            segs = segs_of(e, m)
            if not pseudo and len(views) > 1:
                # 第四轮（S2 四层平面图）：两端落在不同视图的长线（如连接四层平面与下方屋顶平面角点的 PUB_WALL 斜线）不属于任何一个视图，
                # 按代表点归属会把它当作本视图的墙线，切出斜边与成片的"不是房间"
                cross = [s_ for s_ in segs if view_at(s_[0]) is not view_at(s_[1])]
                if cross:
                    bucket["cross_view"].extend(cross)
                    segs = [s_ for s_ in segs if view_at(s_[0]) is view_at(s_[1])]
            bucket["bg"].extend(segs)
            if lay in noplot:
                pass
            elif sm == "墙":
                bucket["walls"].extend(segs)
                bucket["wall_only"].extend(segs)       # 只含墙图层的线（第三轮：判断墙体夹缝是否为成对墙线）
            elif sm == "门窗" and not in_dw and cfg["plain_opening_lines"]:
                bucket["plain_dw"].extend(segs)    # 不是 T3 门窗块、用普通线条画的门窗（窗的平行线、推拉门扇），并入墙体封住洞口；
                bucket["plain_openings"].append(p)  # 只有一条长线、没有平行线的是无门扇的洞口线（第四轮），在 _build_view 中区分
            elif sm == "柱":
                pts = [q for q in (apply(m, x) for x in e.points) if q] if nk != "LINE" else []
                closed = nk != "LINE" and (e.closed or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1))
                if closed and len(pts) >= 3:
                    bucket["cols"].append(pts)
                else:
                    bucket["walls"].extend(segs)
        elif k == "ARC" and e.radius and e.points and abs(e.radius) < 5000:
            a0, a1 = e.points[0]
            if a1 < a0:
                a1 += 2 * math.pi
            n = max(4, int((a1 - a0) / (math.pi / 12)))
            arc = [apply(m, (e.p[0] + e.radius * math.cos(a0 + (a1 - a0) * i / n), e.p[1] + e.radius * math.sin(a0 + (a1 - a0) * i / n)))
                   for i in range(n + 1)]
            bucket["bg"].extend((a, b) for a, b in zip(arc, arc[1:]) if a and b)
            if sm in ("家具", "洁具") and not in_dw:
                bucket["fix_segs"].extend((a, b) for a, b in zip(arc, arc[1:]) if a and b)
        elif k == "CIRCLE" and e.radius and e.p and 20 < abs(e.radius) < 1500 and sm in ("家具", "洁具") and not in_dw:
            circ = [apply(m, (e.p[0] + e.radius * math.cos(2 * math.pi * i / 16), e.p[1] + e.radius * math.sin(2 * math.pi * i / 16)))
                    for i in range(17)]
            bucket["fix_segs"].extend((a, b) for a, b in zip(circ, circ[1:]) if a and b)
        elif k == "ELLIPSE" and e.p and e.p2 and e.radius and e.points and sm in ("家具", "洁具") and not in_dw:   # V0.2.3：D6 的椭圆形洗面器
            a0, a1 = e.points[0]
            if a1 <= a0:
                a1 += 2 * math.pi
            ax, ay = e.p2[0], e.p2[1]
            ell = [apply(m, (e.p[0] + ax * math.cos(t) - ay * e.radius * math.sin(t), e.p[1] + ay * math.cos(t) + ax * e.radius * math.sin(t)))
                   for t in (a0 + (a1 - a0) * i / 24 for i in range(25))]
            bucket["fix_segs"].extend((a, b) for a, b in zip(ell, ell[1:]) if a and b)
        if nk in LINE_KINDS and sm in ("家具", "洁具") and not in_dw:
            bucket["fix_segs"].extend(s_ for s_ in segs_of(e, m) if s_[0] != s_[1])      # 洁具图形聚类用（V0.2.1）
        if sm in ("楼梯", "电梯", "洁具", "阳台"):
            bucket["marks_" + sm].append(p)
        if k in ("INSERT", "MINSERT") and e.name and not L.is_door_window_block(e.name):
            bdef = doc.blocks.get(e.block_ref)
            nm_ = (bdef.true_name if bdef is not None and getattr(bdef, "true_name", "") else "") or e.name   # 动态块用原始块名（V0.2.1）
            bucket["blocks"].append((p, nm_, block_size(doc, e, m, bcache)))
            if cfg["_ac_block"].search(nm_.upper()):
                bucket["ac_marks"].append((p, f"块 {nm_}"))

    result_views, drawings = [], []
    for vi, v in enumerate(views):
        _check(deadline)
        b = per[id(v)]
        vd, dr = _build_view(vi, v, b, world, layout, existing, view_at, pseudo, cfg)
        result_views.append(vd)
        drawings.append(dr)
    out["views"] = result_views
    out["stats"] = _stats(result_views)
    out["seconds"] = round(time.time() - t0, 1)
    return out, drawings


def _build_view(vi, v, b, world, layout, existing, view_at, pseudo, cfg):
    title = v.title if v is not None else "（全图，未识别视图图名）"
    vd = {"index": vi + 1, "title": title, "floors": list(v.floors) if v is not None else [],
          "rooms": [], "doors": [], "units": [], "cores": [], "unrecognized": [], "dropped_faces": {}}
    in_view = (lambda p: view_at(p) is v) if not pseudo else (lambda p: True)
    doors = [d for d in world.doors if d.p and d.m is not None and in_view(d.p)]
    wins = [d for d in world.windows if d.p and d.m is not None and in_view(d.p)]
    keep_dw, holes = _plain_openings([s for s in b["plain_dw"] if s[0] != s[1]], doors + wins, wins, cfg)
    base_walls = [s for s in b["walls"] if s[0] != s[1]] + keep_dw
    if holes:                                  # 洞口线两侧都须是围合的空间；一侧在建筑外部或没有围合的（外墙上的洞口、窗）照旧封口
        mass0, _ = _mass(base_walls + holes, b["cols"], doors + wins, cfg)
        outer = _outer_free(mass0)
        ok = [h for h in holes if _between_spaces(h, mass0, outer)]
        base_walls += [h for h in holes if h not in ok]
        holes = ok
    walls = base_walls
    vd["wall_segments"] = len(walls)
    vd["window_blocks"] = len(wins)
    vd["cross_view_lines"] = len(b["cross_view"])          # 两端落在不同视图、不参与本视图的线段数
    vd["opening_lines"] = [{"from": [round(a[0]), round(a[1])], "to": [round(c[0]), round(c[1])]} for a, c in holes]
    # 完全重叠的同名门块只算一樘（与 doors.py 一致）
    seen, uniq = set(), []
    for d in doors:
        key = (d.name, round(d.p[0] / 10), round(d.p[1] / 10))
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    doors = uniq
    drawing = {"title": title, "bg": b["bg"], "rooms": [], "doors": [], "bounds": None}
    pr = cfg["processable"]
    if len(walls) < pr["min_wall_segments"]:
        vd["status"] = "不可处理"
        vd["reason"] = f"墙线只有 {len(walls)} 段"
        return vd, drawing

    # ---- 墙体：墙线、柱、洞口封口各自外扩后合并 ----
    eps = cfg["snap_mm"]
    mass, openings = _mass(walls, b["cols"], doors + wins, cfg)

    # ---- 闭合面：外包矩形减去墙体后的各块空白；与外框相连的一块是室外，其余为候选房间（墙体孤岛被正确扣除） ----
    fc = cfg["faces"]
    env = box(*mass.bounds).buffer(1000, join_style="mitre")
    free = env.difference(mass)
    comps = sorted(getattr(free, "geoms", [free]), key=lambda g: (round(g.bounds[0]), round(g.bounds[1]), round(g.area)))
    edge = env.exterior
    outside = [g for g in comps if g.intersects(edge)]
    out_ids = {id(g) for g in outside}
    faces, dropped, narrow, tiny = [], Counter(), [], []
    for g in comps:
        if id(g) in out_ids or g.area / 1e6 < 0.05:
            continue
        if g.buffer(-fc["narrow_half_mm"]).is_empty:
            dropped["墙体夹缝或过窄（最窄处 < 350 mm）"] += 1
            narrow.append(g)
            continue
        room = g.buffer(eps, join_style="mitre")
        if room.area / 1e6 < fc["min_area_m2"]:
            dropped["面积过小（< 1 m²）"] += 1
            tiny.append(room)
            continue
        faces.append(room)
    vd["dropped_faces"] = dict(sorted(dropped.items()))
    faces.sort(key=lambda p: (-round(p.centroid.y / 100), round(p.centroid.x / 100)))
    footprint = env.difference(unary_union(outside)) if outside else env
    hull = mass.convex_hull
    fidx = STRtree(faces)

    def face_of(pt):
        P = Point(pt)
        hits = [int(i) for i in fidx.query(P, predicate="intersects")]
        return hits[0] if len(hits) == 1 else (min(hits) if hits else None)

    # ---- 房间名归属 ----
    names_in = defaultdict(list)
    name_out = []
    for c, p0, s, lay, h, furn, depth in sorted(b["names"], key=lambda x: (round(x[0][0]), round(x[0][1]), x[2])):
        i = face_of(c)
        if i is None and p0 is not None:
            i = face_of(p0)
        if i is None:
            where = "墙体内" if mass.contains(Point(c)) else ("建筑外轮廓以外（多为引线标注或图外文字）" if not footprint.contains(Point(c))
                                                          else "未围合区域（房间没围严或被剔除的面）")
            if not furn:
                name_out.append({"name": s, "layer": lay, "x": round(c[0]), "y": round(c[1]), "reason": f"房间名落在{where}"})
        else:
            names_in[i].append((s, lay, h, furn, c))
    rooms = []
    nr = cfg["name_rank"]
    hole_lines = [LineString(_extend(a, c, cfg["opening"]["extend_mm"] + eps)) for a, c in holes]
    for i, f in enumerate(faces):
        cand = names_in.get(i, [])
        rid = _rid(vi, i)
        r = {"id": rid, "area_m2": round(f.area / 1e6, 2), "outline": _round_poly(f)}
        side = _opening_sides(f, hole_lines)       # 无门洞口把这个面分成的几部分（第四轮）：较小部分里的房间名降为附属名
        if side:
            r["merged_spaces"] = [{"area_m2": round(g.area / 1e6, 2), "names": sorted({x[0] for x in cand if g.contains(Point(x[4]))})}
                                  for g in side[1:]]
        maxh = max((x[2] for x in cand), default=0)
        primary, minor = [], []
        for s_, lay, h, furn, c in cand:
            why = []
            if side and not side[0].contains(Point(c)):
                why.append(f"位于无门洞口另一侧的小空间（{next(g.area for g in side[1:] if g.contains(Point(c))) / 1e6:.2f} m²），并入较大的一侧")
            if furn:
                why.append(f"在家具 / 洁具图层（{lay}）")
            if maxh and h < nr["min_height_ratio"] * maxh:
                why.append(f"字高 {h:g}，仅为同面最大字高的 {h / maxh:.0%}")
            (minor if why else primary).append((s_, "；".join(why)))
        if primary:
            chosen = sorted({x for x, _ in primary})
            r["name"], r["name_status"] = "/".join(chosen), CONFIRMED
            r["basis"] = "面内房间名" + ("（面内有多个房间名）" if len(chosen) > 1 else "")
        elif minor:
            chosen = sorted({x for x, _ in minor})
            r["name"], r["name_status"] = "/".join(chosen), GUESSED
            r["basis"] = "面内只有附属标注（" + "；".join(sorted({f"“{x}”{w}" for x, w in minor})) + "），按其推测"
        else:
            chosen = []
        r["names_in_face"] = chosen
        r["name_points"] = [{"name": s_, "x": round(c[0]), "y": round(c[1])} for s_, lay, h, furn, c in cand if s_ in chosen]
        if primary and minor:
            r["dropped_names"] = sorted({f"{x}（{w}）" for x, w in minor})
        rooms.append(r)

    # ---- 门：两侧取样 ----
    ds = cfg["door_side_mm"]
    door_faces = defaultdict(list)
    door_recs = []
    for ins in sorted(doors, key=lambda d: (round(d.p[0]), round(d.p[1]), d.name)):
        oid = object_id("door", ins.p[0], ins.p[1], ins.name)
        op = openings.get(id(ins))
        rec = {"id": oid, "block": ins.name, "x": round(ins.p[0]), "y": round(ins.p[1]),
               "width_mm": round(vec_len(ins.m, (1.0, 0.0))), "code": (existing.get(oid) or {}).get("code")}
        if op is None:
            rec.update(sides=[], status=UNKNOWN, reason="门块变换无效")
            door_recs.append(rec)
            continue
        fr, pos, neg, note, _ = op
        c, u, n, w, t = fr
        if note:
            rec["opening_note"] = note
        sides, pts = [], []
        for d, sgn in ((pos + ds, 1), (neg - ds, -1)):
            q = (c[0] + n[0] * d, c[1] + n[1] * d)
            pts.append(q)
            i = face_of(q)
            if i is not None:
                sides.append({"room": rooms[i]["id"]})
                door_faces[i].append(oid)
            elif not footprint.contains(Point(q)) and not hull.contains(Point(q)):
                sides.append({"room": "室外", "name": "室外", "status": CONFIRMED, "basis": "在建筑外轮廓与凸包以外"})
            elif mass.contains(Point(q)):
                sides.append({"room": None, "status": UNKNOWN, "reason": "该侧取样点落在墙体内"})
            elif any(g.contains(Point(q)) for g in tiny):     # 第四轮：门开向不到 1 m² 的封闭小空间（D5 厨房角的柜体）
                g = next(g for g in tiny if g.contains(Point(q)))
                sides.append({"room": "柜体", "name": "柜体 / 检修口", "status": GUESSED,
                              "basis": f"该侧是 {g.area / 1e6:.2f} m² 的封闭小空间（< {fc['min_area_m2']} m²），推测为柜门或检修门，不是房间门"})
                rec["kind"] = "柜门 / 检修门（推测）"
            else:
                sides.append(_open_side(q, (n[0] * sgn, n[1] * sgn), name_out, mass, cfg))
        rec["sides"], rec["_pts"] = sides, pts
        door_recs.append(rec)

    # ---- 窗：记录每个房间边上的窗（推测"有外窗"用） ----
    win_rooms = Counter()
    win_samples = []                     # 窗两侧取样点（阶段 3 任务 ⑤b：改边界后重算房间边上的窗数；只进绘图数据，不进读图明细）
    for ins in wins:
        op = openings.get(id(ins))
        if op is None:
            continue
        fr, pos, neg, _, _ = op
        c, u, n, w, t = fr
        for d in (pos + ds, neg - ds):
            q_ = (c[0] + n[0] * d, c[1] + n[1] * d)
            win_samples.append(q_)
            i = face_of(q_)
            if i is not None:
                win_rooms[i] += 1

    # ---- 无名房间推测 ----
    inf_rules = cfg["inference"]["rules"]
    marks = {k[6:]: STRtree([Point(p) for p in b[k]]) if b[k] else None for k in list(b.keys()) if k.startswith("marks_")}
    blk_pts = b["blocks"]
    bidx = STRtree([Point(x[0]) for x in blk_pts]) if blk_pts else None
    fix_segs = [s_ for s_ in b["fix_segs"]]
    fix_idx = STRtree([LineString(s_) for s_ in fix_segs]) if fix_segs else None
    ftexts = b["furn_texts"]
    fidx_t = STRtree([Point(p) for p, _ in ftexts]) if ftexts else None
    bg = [s_ for s_ in b["bg"] if s_[0] != s_[1]]
    bgidx = STRtree([LineString(s_) for s_ in bg]) if bg else None
    for i, r in enumerate(rooms):
        # 每个房间内的块（名称与尺寸）与家具 / 洁具图层上的标注（10/29：R8 洁具、床块识别用；有名字的房间也记录）
        inner_ = faces[i].buffer(-eps)
        js = sorted(int(j) for j in bidx.query(inner_, predicate="contains")) if bidx is not None else []
        r["blocks"] = sorted(([blk_pts[j][1], *(blk_pts[j][2] or (None, None))] for j in js), key=lambda x: (x[0], x[1] or 0, x[2] or 0))[:60]
        r["labels"] = sorted({ftexts[int(j)][1] for j in fidx_t.query(inner_, predicate="contains")})[:20] if fidx_t is not None else []
        r["shapes"], r["shape_rects"] = _fixture_shapes(faces[i], fix_idx, fix_segs, cfg) if fix_idx is not None else ([], [])
        if r.get("name"):
            continue
        f = faces[i]
        inner = f.buffer(-eps)
        blocks = [x[0] for x in r["blocks"]]
        labels = [ftexts[int(j)][1] for j in fidx_t.query(inner, predicate="contains")] if fidx_t is not None else []
        for rule in inf_rules:
            why = []
            if rule.get("symbol") == "elevator":
                hit = _elevator_symbol(f, inner, bg, bgidx, rule)
                if hit:
                    r["name"], r["name_status"] = rule["name"], GUESSED
                    r["basis"] = rule["basis"] + "：" + hit
                    break
                continue
            if rule.get("layer_small"):
                idx = marks.get(rule["layer_small"])
                n_in = len(idx.query(inner, predicate="contains")) if idx is not None else 0
                if n_in >= rule["layer_min"]:
                    why.append(f"{rule['layer_small']}图层图元 {n_in} 个")
            if rule.get("_kw"):
                hit = sorted({nm for nm in blocks if rule["_kw"].search(nm)})
                if hit:
                    why.append("块 " + "、".join(hit[:3]))
            if rule.get("size_label"):
                hit = sorted({t for t in labels if _size_match(t, rule["size_label"])})
                if hit:
                    why.append("尺寸标注 " + "、".join(hit[:3]))
            if rule.get("_tk"):
                hit = sorted({t for t in labels if rule["_tk"].search(t)})
                if hit:
                    why.append("标注 " + "、".join(hit[:3]))
            # 证据条件（图层、块名、尺寸标注、标注文字）给了几个就至少满足一个；只有面积 / 门 / 窗条件的规则直接往下判断
            ok = bool(why) or not (rule.get("layer_small") or rule.get("_kw") or rule.get("size_label") or rule.get("_tk"))
            if ok and "max_area_m2" in rule and r["area_m2"] > rule["max_area_m2"]:
                ok = False
            if ok and "min_area_m2" in rule and r["area_m2"] < rule["min_area_m2"]:
                ok = False
            if ok and rule.get("doors") is not None and len(door_faces.get(i, [])) != rule["doors"]:
                ok = False
            if ok and rule.get("needs_window") and not win_rooms.get(i):
                ok = False
            if ok:
                if rule.get("min_area_m2") is not None:
                    why.append(f"面积 {r['area_m2']} m²，门 {len(door_faces.get(i, []))} 樘，窗 {win_rooms.get(i, 0)} 樘")
                r["name"], r["name_status"] = rule["name"], GUESSED
                r["basis"] = rule["basis"] + "：" + "；".join(why)
                break
        if not r.get("name"):
            r["name"], r["name_status"] = None, UNKNOWN
            r["basis"] = "面内没有房间名，也没有可用的推测依据"
        r["fixtures"] = sorted(set(blocks))[:8]
        r["_marks"] = sum(len(idx.query(inner, predicate="contains")) for k_, idx in marks.items() if idx is not None and k_ in ("楼梯", "电梯", "洁具"))
    _infer_corridors(rooms, door_recs, cfg)
    _infer_lobby_storage(rooms, faces, door_recs, door_faces, win_rooms, cfg)
    wl = [s_ for s_ in b["wall_only"] if s_[0] != s_[1]]
    ctx = {"outside": unary_union(outside) if outside else None, "sill_texts": b["sill_texts"], "ac_marks": b["ac_marks"] + _ac_letter_marks(b["ac_letters"], cfg),
           "wall_lines": wl, "wall_idx": STRtree([LineString(s_) for s_ in wl]) if wl else None}
    bays, strips = _attach_strips(vi, rooms, faces, door_faces, narrow, ctx, cfg)
    vd["bay_windows"] = bays
    vd["area_outlines"] = []
    for pts_, lay in b["area_lines"]:
        poly = Polygon(pts_).buffer(0)
        if poly.area / 1e6 >= cfg["area_line_min_m2"]:
            vd["area_outlines"].append({"layer": lay, "area_m2": round(poly.area / 1e6, 2), "outline": _round_poly(poly)})
    vd["area_outlines"].sort(key=lambda x: (x["outline"][0][0], x["outline"][0][1]))
    vd["merged_strips"] = strips
    vd["cabinets"] = _cabinets(fix_segs, cfg)
    n_gap = sum(1 for x in strips + bays if x.get("source") == "窄空隙")
    if n_gap:
        k_ = "墙体夹缝或过窄（最窄处 < 350 mm）"
        vd["dropped_faces"][k_] -= n_gap
        vd["dropped_faces"]["（第三轮）外墙窄空隙，不再剔除"] = n_gap
        vd["dropped_faces"] = dict(sorted((k, v) for k, v in vd["dropped_faces"].items() if v))
    bay_set = {x["id"] for x in bays} | {x["id"] for x in strips}
    nrc = cfg["non_room"]
    vd["non_room_faces"] = []
    for i, r in enumerate(rooms):
        if r["name_status"] != UNKNOWN or door_faces.get(i) or r["id"] in bay_set:
            continue
        if r["area_m2"] < nrc["max_area_m2"]:
            why = f"没有名字、没有门、面积 {r['area_m2']} m² < {nrc['max_area_m2']} m²：多为管井、风道、空调板，不作为房间"
        else:
            xs = list(faces[i].minimum_rotated_rectangle.exterior.coords)
            w_, l_ = sorted((math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])))
            if not (w_ <= nrc["strip_max_width_mm"] and l_ >= nrc["strip_min_aspect"] * w_):
                continue
            why = (f"没有名字、没有门、宽 {w_ / 1000:.2f} m、长 {l_ / 1000:.1f} m 的长条：多为檐沟、女儿墙之间或屋面上的长条，不作为房间（第四轮，S2 四层平面）")
        vd["non_room_faces"].append({"id": r["id"], "area_m2": r["area_m2"], "outline": r["outline"], "reason": why})
    for r in rooms:
        if r["name_status"] == UNKNOWN:
            vd["unrecognized"].append({"type": "房间名", "id": r["id"], "reason": r["basis"]})
    for i, r in enumerate(rooms):
        r["doors"] = sorted(door_faces.get(i, []))
        r["windows"] = win_rooms.get(i, 0)
        r["kind"] = "楼梯间" if r.get("name") and "楼梯" in r["name"] else "电梯井" if r.get("name") and re.search("电梯井|^电梯$", r["name"]) else "房间"
        r.pop("_marks", None)
    bay_ids = bay_set | {x["id"] for x in vd["non_room_faces"]}
    keep = [i for i, r in enumerate(rooms) if r["id"] not in bay_ids]      # 窄条与飘窗并入所属房间、非房间小块不再单列（编号保留，便于与第一轮对照）
    faces = [faces[i] for i in keep]
    rooms = [rooms[i] for i in keep]
    vd["unrecognized"] = [u for u in vd["unrecognized"] if u["id"] not in bay_ids]

    # ---- 门的结论 ----
    by_id = {r["id"]: r for r in rooms}
    for rec in door_recs:
        for sd in rec["sides"]:
            if sd.get("room") and sd["room"] not in NOT_ROOM:
                rr_ = by_id[sd["room"]]
                sd["name"] = rr_.get("name")
                if rr_.get("names_in_face") and len(rr_["names_in_face"]) > 1:
                    sd["names"] = rr_["names_in_face"]
                sd["status"] = rr_["name_status"]
                sd["basis"] = rr_["basis"]
        st = [sd.get("status") for sd in rec["sides"]]
        if rec.get("status") != UNKNOWN:
            rec["status"] = UNKNOWN if (len(st) < 2 or UNKNOWN in st) else (GUESSED if GUESSED in st else CONFIRMED)
        names = [(sd.get("name") or "（未识别）") + ("?" if sd.get("status") == GUESSED else "") for sd in rec["sides"]]
        rec["connects"] = " ↔ ".join(names)
        if rec["status"] == UNKNOWN:
            why = [sd.get("reason") or "该侧房间没有名字" for sd in rec["sides"] if sd.get("status") == UNKNOWN] or [rec.get("reason", "")]
            rec["reason"] = "；".join(dict.fromkeys(why)) + ("（两侧）" if len(why) == 2 and why[0] == why[1] else "")
            vd["unrecognized"].append({"type": "门", "id": rec["id"], "reason": rec["reason"]})
        rec["compare"] = _compare(rec, existing.get(rec["id"]))
    # ---- 归组（尝试） ----
    vd["units"], vd["cores"] = _group(rooms, door_recs, faces, cfg)
    strips_of = defaultdict(list)
    for x in vd.get("merged_strips", []):
        strips_of[x.get("room")].append(Polygon(x["outline"]).buffer(5))
    for r in rooms:                      # V0.2.3：墙中线轮廓（面积表按墙中线口径对账用），不含并入的外墙窄条
        r["midline_outline"] = _midline_outline(Polygon(r["outline"]).buffer(0), strips_of.get(r["id"]), mass, cfg)
    vd["rooms"] = rooms
    vd["names_outside"] = name_out
    n_names = sum(1 for lst in names_in.values() for x in lst if not x[3]) + len(name_out)   # 家具 / 洁具图层上的标注不计
    vd["furniture_labels_in_rooms"] = sum(1 for lst in names_in.values() for x in lst if x[3])
    vd["names_total"], vd["names_enclosed"] = n_names, n_names - len(name_out)
    ok = len(rooms) >= pr["min_rooms"] and (n_names == 0 or vd["names_enclosed"] / n_names >= pr["min_name_enclosure"])
    vd["status"] = "可处理" if ok else "不可处理"
    if not ok:
        vd["reason"] = "没有围出闭合房间" if not rooms else f"房间名只有 {vd['names_enclosed']}/{n_names} 落在闭合房间内"
    for d in door_recs:            # 门两侧取样点（V0.2.1：R11 过道式区域按门的法线方向量净宽）
        if d.get("_pts"):
            d["side_pts"] = [[round(p[0]), round(p[1])] for p in d["_pts"]]
    vd["doors"] = [{k: v for k, v in d.items() if not k.startswith("_")} for d in door_recs]
    # V0.4 虚线修改建议（drawing/revise/）用：墙线、柱与窗的位置进读图明细（重新检查时不再读图）
    vd["wall_segs"] = sorted({tuple(round(v) for v in (*s_[0][:2], *s_[1][:2])) for s_ in wl})
    vd["cols"] = [[[round(p[0]), round(p[1])] for p in pts] for pts in b["cols"]]
    vd["window_quads"] = [w.quad for w in wins if w.quad]
    drawing.update(bays=[(Polygon(x["outline"]), x["room"]) for x in vd["bay_windows"]],
                   strips=[Polygon(x["outline"]) for x in vd["merged_strips"]], strip_rejected=ctx.get("rejected", []),
                   non_rooms=[Polygon(x["outline"]) for x in vd["non_room_faces"]],
                   rooms=[(faces[i], rooms[i]) for i in range(len(rooms))],
                   doors=[(d, d.get("_pts")) for d in door_recs], names_outside=name_out,
                   bounds=mass.bounds, mass=mass, narrow=narrow, outside=outside, wall_lines=wl,
                   blk_pts=blk_pts, furn_texts=ftexts, fix_segs=fix_segs, win_samples=win_samples)    # 后四项：边界编辑重查块 / 标注 / 洁具 / 窗（任务 ⑤b）
    return vd, drawing


def _wall_thickness(p, n, mass, mc, eps):
    """从房间轮廓上的点 p 沿外法线 n 量墙厚：墙多为双线，墙体只包住每根线两侧 eps，穿过线间的空隙量到最外一根线。不贴墙时为 None。"""
    start = (p[0] - n[0] * 3, p[1] - n[1] * 3)
    hit = LineString([start, (p[0] + n[0] * mc["max_wall_mm"], p[1] + n[1] * mc["max_wall_mm"])]).intersection(mass)
    spans = []
    for g in getattr(hit, "geoms", [hit]):
        if not g.is_empty and g.geom_type == "LineString":
            c = list(g.coords)
            spans.append(sorted(math.dist(start, q) - 3 for q in (c[0], c[-1])))
    spans.sort()
    if not spans or spans[0][0] > 15:
        return None
    end = spans[0][1]
    for sp_ in spans[1:]:
        if sp_[0] - end > mc["max_gap_mm"]:
            break
        end = sp_[1]
    return max(0.0, min(end - eps, mc["max_wall_mm"]))


def _midline_outline(poly, strips, mass, cfg):
    """房间轮廓分段外扩到所围墙体的中线（每 sample_mm 一段，外扩量 = 该段墙厚的一半），再做一次闭运算补上转角。"""
    mc, eps = cfg["midline"], cfg["snap_mm"]
    if strips:
        poly = poly.difference(unary_union(strips)).buffer(0)
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    if poly.is_empty or poly.geom_type != "Polygon":
        return None
    near = mass.intersection(poly.buffer(mc["max_wall_mm"] + 50))
    ring = list(poly.exterior.coords)
    ccw = poly.exterior.is_ccw
    pieces = [poly]
    for a, b in zip(ring, ring[1:]):
        ln = math.dist(a, b)
        if ln < 20:
            continue
        ux, uy = (b[0] - a[0]) / ln, (b[1] - a[1]) / ln
        nx, ny = (uy, -ux) if ccw else (-uy, ux)
        k = max(1, int(ln // mc["sample_mm"]))
        for j in range(k):
            s0, s1 = ln * j / k, ln * (j + 1) / k
            sm_ = (s0 + s1) / 2
            t = _wall_thickness((a[0] + ux * sm_, a[1] + uy * sm_), (nx, ny), near, mc, eps)
            if t:
                h = t / 2
                e0, e1 = s0 - (h if j == 0 else 0), s1 + (h if j == k - 1 else 0)      # 边的两端各延长 h，补上凸角
                A, B = (a[0] + ux * e0, a[1] + uy * e0), (a[0] + ux * e1, a[1] + uy * e1)
                pieces.append(Polygon([A, B, (B[0] + nx * h, B[1] + ny * h), (A[0] + nx * h, A[1] + ny * h)]).buffer(0.5))
    out = unary_union(pieces).buffer(mc["closing_mm"], join_style="mitre").buffer(-mc["closing_mm"], join_style="mitre").buffer(0)
    if out.geom_type == "MultiPolygon":
        out = max(out.geoms, key=lambda g: g.area)
    return _round_poly(out) if out.geom_type == "Polygon" and not out.is_empty else None


def _fixture_shapes(face, idx, segs, cfg):
    """房间内家具 / 洁具图层上的线条按相连关系聚成若干图形，返回 (每个图形最小外接矩形的 [短边, 长边]（mm）, 同序的凸包角点)。
    只对面积不大于 fixture_shapes.max_room_m2 的房间计算（卫生间、厨房一类）；V0.2.1 洁具识别用，规则在 drawing/rules/area_config.json；
    凸包角点供 V0.2.2 把座圈与水箱两块图形合并成一个便器。"""
    fc = cfg["fixture_shapes"]
    if face.area / 1e6 > fc["max_room_m2"]:
        return [], []
    inner = face.buffer(-fc["inset_mm"])
    lines = [LineString(segs[int(j)]) for j in idx.query(inner, predicate="intersects")]
    lines = [ln.intersection(inner) for ln in lines]
    lines = [ln for ln in lines if not ln.is_empty and ln.length > 1]
    if not lines:
        return [], []
    blob = unary_union([ln.buffer(fc["join_mm"]) for ln in lines])
    out, rects = [], []
    for g in sorted(getattr(blob, "geoms", [blob]), key=lambda g: (round(g.bounds[0]), round(g.bounds[1]))):
        mrr = g.minimum_rotated_rectangle
        xs = list(mrr.exterior.coords)
        a, b = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
        short, long_ = round(min(a, b) - 2 * fc["join_mm"]), round(max(a, b) - 2 * fc["join_mm"])
        if long_ >= fc["min_long_mm"]:
            out.append([short, long_])
            rects.append([[round(x), round(y)] for x, y in g.convex_hull.simplify(5).exterior.coords[:-1]])
    return out[:20], rects[:20]


def _view_of(layout, p, max_dist=80000.0, above_penalty=3.0):
    """平面模型自用的视图归属（第四轮）：与 layout.view_of 相同（同一图纸内、图名一般在图下方、竖向距离按 0.7 折算），
    但图名在点上方时（容差 1.5 m 以内）距离另加 above_penalty 倍的高差——S2 四层平面图名下方 1.1 m 处是屋顶平面的上沿，
    原规则把它归入四层平面。规则层仍用 layout.view_of，不受影响。"""
    s = layout.sheet_of(p)
    cands = [v for v in layout.views if (v.sheet == (s.idx if s else None))] if layout.sheets else layout.views
    best, bd = None, None
    for v in cands:
        if v.type == "表" or v.p[1] > p[1] + 1500:
            continue
        d = math.hypot(v.p[0] - p[0], (v.p[1] - p[1]) * 0.7) + max(0.0, v.p[1] - p[1]) * above_penalty
        if d <= max_dist and (bd is None or d < bd):
            best, bd = v, d
    return best


def _mass(walls, cols, blocks, cfg):
    """墙体：墙线、柱、门窗洞口封口各自外扩 snap_mm 后合并。返回 (墙体, {id(门窗块): 洞口信息})。"""
    eps = cfg["snap_mm"]
    widx = STRtree([LineString(s) for s in walls])
    pieces = [MultiLineString([list(s) for s in walls]).buffer(eps, cap_style="square", join_style="mitre")]
    for pts in cols:
        poly = Polygon(pts)
        if poly.is_valid and poly.area > 0:
            pieces.append(poly.buffer(eps, join_style="mitre"))
    openings = {}
    for ins in blocks:
        fr = _frame(ins)
        if fr is None:
            continue
        rect, pos, neg, note = closure(fr, wall_faces(fr, widx, walls, cfg), cfg)
        openings[id(ins)] = (fr, pos, neg, note, rect)
        pieces.append(rect.buffer(eps, join_style="mitre"))
    return unary_union(pieces), openings


def _outer_free(mass):
    """墙体外包矩形内、与外框相连的空白（建筑外部）。"""
    env = box(*mass.bounds).buffer(1000, join_style="mitre")
    free = env.difference(mass)
    return unary_union([g for g in getattr(free, "geoms", [free]) if g.intersects(env.exterior)])


def _between_spaces(seg, mass, outer, off=150):
    """洞口线中点两侧 off 处都在围合的空白里（不在墙体内、不在建筑外部）。"""
    (a, b) = seg
    L_ = math.dist(a, b)
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    nx, ny = -(b[1] - a[1]) / L_, (b[0] - a[0]) / L_
    for sgn in (1, -1):
        q = Point(mx + nx * off * sgn, my + ny * off * sgn)
        if mass.contains(q) or outer.contains(q):
            return False
    return True


def _extend(a, b, d):
    L_ = math.dist(a, b)
    if L_ < 1:
        return [a, b]
    ux, uy = (b[0] - a[0]) / L_, (b[1] - a[1]) / L_
    return [(a[0] - ux * d, a[1] - uy * d), (b[0] + ux * d, b[1] + uy * d)]


def _plain_openings(segs, blocks, windows, cfg):
    """门窗图层上不在 T3 门窗块内的普通线条（第四轮）：窗（多条平行线）、推拉门（两条门扇线）并入墙体封住洞口；
    只有一条长线、墙厚范围内没有与之平行重叠的另一条长线，且线上没有门窗块的，是没有门扇的门洞 / 洞口线（天正在洞口一侧画的一条线），
    不作为房间分隔——项目开发者口径：没有门、只有墙垛或洞口隔开的属于同一房间。返回 (并入墙体的线段, 洞口线)。"""
    oc = cfg["opening"]
    long_ = [i for i, (a, b) in enumerate(segs) if math.dist(a, b) >= oc["hole_min_len_mm"]]
    holes = set()
    for i in long_:
        a, b = segs[i]
        L_ = math.dist(a, b)
        ux, uy = (b[0] - a[0]) / L_, (b[1] - a[1]) / L_
        partner = False
        for j in long_:
            if j == i:
                continue
            p, q = segs[j]
            lv = math.dist(p, q)
            if abs(ux * (q[1] - p[1]) - uy * (q[0] - p[0])) / lv > 0.035:
                continue
            d = abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux)
            if not (20 <= d <= oc["sill_window_mm"]):   # 墙厚内为窗 / 推拉门；1.2 m 内为普通线条画的飘窗玻璃线（窗台线）
                continue
            t = sorted(((p[0] - a[0]) * ux + (p[1] - a[1]) * uy, (q[0] - a[0]) * ux + (q[1] - a[1]) * uy))
            if min(t[1], L_) - max(t[0], 0) >= 0.5 * min(L_, lv):
                partner = True
                break
        if partner:
            continue
        line = LineString([a, b])
        if any(bl.p and line.distance(Point(bl.p)) < oc["band_mm"] for bl in blocks):
            continue                                   # 线上有门窗块：按门窗处理
        sill = False
        for bl in windows:                             # 外侧 1.2 m 内有与之平行、投影落在线上的窗块：是窗台线（飘窗、外墙窄条），照旧封口
            fr = _frame(bl)
            if fr is None or abs(ux * fr[1][1] - uy * fr[1][0]) > 0.035:
                continue
            c = fr[0]
            t = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
            if 0 <= t <= L_ and abs((c[0] - a[0]) * uy - (c[1] - a[1]) * ux) <= oc["sill_window_mm"]:
                sill = True
                break
        if not sill:
            holes.add(i)
    return [s for i, s in enumerate(segs) if i not in holes], [segs[i] for i in sorted(holes)]


def _opening_sides(face, hole_lines):
    """洞口线穿过的面：按洞口线切开，返回各部分（面积从大到小）；没有洞口线穿过或切不开时返回 None。"""
    from shapely.ops import split
    cut = [ln for ln in hole_lines if ln.intersects(face) and face.buffer(-30).intersects(ln)]
    if not cut:
        return None
    parts = [face]
    for ln in cut:
        nxt = []
        for g in parts:
            res = split(g, ln)
            nxt.extend(x for x in getattr(res, "geoms", [res]) if x.area > 1e5)
        parts = nxt
    if len(parts) < 2:
        return None
    return sorted(parts, key=lambda g: (-g.area, round(g.centroid.x), round(g.centroid.y)))


def _open_side(q, direction, name_out, mass, cfg):
    """门的一侧不在闭合房间内时：就近找不隔墙的房间名 → 推测该房间；门外 6 m 内没有墙 → 推测室外；否则未识别。"""
    oc = cfg["open_side"]
    best = None
    for nm in name_out:
        if not nm["reason"].endswith(("未围合区域（房间没围严或被剔除的面）", "建筑外轮廓以外（多为引线标注或图外文字）")):
            continue
        pnt = (nm["x"], nm["y"])
        dist = math.dist(q, pnt)
        if dist > oc["name_search_mm"] or (pnt[0] - q[0]) * direction[0] + (pnt[1] - q[1]) * direction[1] < -300:
            continue
        if dist > 1 and LineString([q, pnt]).intersection(mass).length > 1:
            continue
        if best is None or dist < best[0]:
            best = (dist, nm["name"])
    if best is not None:
        return {"room": None, "name": best[1], "status": GUESSED,
                "basis": f"该侧区域没有围合；区域内最近的房间名“{best[1]}”距取样点 {best[0] / 1000:.1f} m，中间不隔墙"}
    far = (q[0] + direction[0] * oc["ray_mm"], q[1] + direction[1] * oc["ray_mm"])
    hit = LineString([q, far]).intersection(mass)
    if hit.is_empty:
        return {"room": "室外", "name": "室外", "status": GUESSED,
                "basis": f"该侧不在任何闭合房间内，沿门的法线向外 {oc['ray_mm'] / 1000:g} m 内没有墙"}
    d = Point(q).distance(hit)
    return {"room": None, "status": UNKNOWN, "reason": f"该侧区域没有围合（门外 {d / 1000:.1f} m 处有墙，多为房间没围严）"}


def _door_adjacency(door_recs):
    adj = defaultdict(set)
    for rec in door_recs:
        ids = [sd.get("room") for sd in rec.get("sides", [])]
        if len(ids) == 2 and all(x and x not in NOT_ROOM for x in ids) and ids[0] != ids[1]:
            adj[ids[0]].add(ids[1])
            adj[ids[1]].add(ids[0])
    return adj


def _components(adj, starts, removed):
    seen, groups = set(), []
    for s0 in sorted(starts):
        if s0 in seen or s0 in removed:
            continue
        comp, stack = [], [s0]
        seen.add(s0)
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in sorted(adj[x]):
                if y not in seen and y not in removed:
                    seen.add(y)
                    stack.append(y)
        groups.append(comp)
    return groups


_SIZE = re.compile(r"(\d{3,4})\s*[xX×*＊]\s*(\d{3,4})")


def _size_match(text, rng):
    """家具尺寸标注（如 1600x2150、700*390）是否落在给定的长、短边范围内。"""
    m = _SIZE.search(text)
    if not m:
        return False
    a, b = sorted((int(m.group(1)), int(m.group(2))))
    return rng["short"][0] <= a <= rng["short"][1] and rng["long"][0] <= b <= rng["long"][1]


def _elevator_symbol(face, inner, bg, bgidx, rule):
    """电梯井的典型尺寸与轿厢符号（第二轮）：面积、长短边比合适，面内有两条方向相反的长斜线。命中时返回依据文字。"""
    area = face.area / 1e6
    if not (rule["min_area_m2"] <= area <= rule["max_area_m2"]) or bgidx is None:
        return None
    mrr = face.minimum_rotated_rectangle
    xs = list(mrr.exterior.coords)
    e1, e2 = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
    if min(e1, e2) <= 0 or max(e1, e2) / min(e1, e2) > rule["max_aspect"]:
        return None
    diag = math.hypot(e1, e2)
    pos = neg = 0
    for j in bgidx.query(inner, predicate="contains"):
        (a, b) = bg[int(j)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy)
        if ln < rule["min_diag_ratio"] * diag:
            continue
        ang = math.degrees(math.atan2(dy, dx)) % 180
        if 20 <= ang <= 70:
            pos += 1
        elif 110 <= ang <= 160:
            neg += 1
    if pos and neg:
        return f"面积 {area:.2f} m²、{min(e1, e2) / 1000:.2f} × {max(e1, e2) / 1000:.2f} m，面内有交叉对角线 {pos + neg} 条（电梯轿厢符号）"
    return None


def _infer_lobby_storage(rooms, faces, door_recs, door_faces, win_rooms, cfg):
    """第二轮：电梯前室、储物间；仍未识别的房间写明面积与门窗特征（不再据此推测卧室）。"""
    adj = _door_adjacency(door_recs)
    idx = {r["id"]: i for i, r in enumerate(rooms)}
    pub = cfg["_public"]
    near = cfg["lobby"]["adjacent_mm"]

    def is_shaft(r):
        return bool(r.get("name") and re.search("电梯井|^电梯$", r["name"]))

    for i, r in enumerate(rooms):
        if r["name_status"] != UNKNOWN:
            continue
        via_door = [rooms[idx[x]] for x in sorted(adj[r["id"]]) if x in idx]
        shafts = [q for q in via_door if is_shaft(q)]
        if shafts:
            links = [q for q in via_door if not is_shaft(q) and q.get("name") and pub.search(q["name"])]
            links += [rooms[j] for j in range(len(rooms)) if j != i and rooms[j] not in links and not is_shaft(rooms[j])
                      and rooms[j].get("name") and pub.search(rooms[j]["name"]) and faces[i].distance(faces[j]) <= near]
            if links:
                r["name"], r["name_status"] = "电梯前室", GUESSED
                r["basis"] = (f"没有房间名；有门通向电梯井（{'、'.join(q['id'][-4:] for q in shafts)}），"
                              f"并连着{'、'.join(sorted({q['name'] for q in links}))}")
                continue
        lh = cfg["living_hub"]
        privs = sorted({q["name"] for q in via_door if q.get("name") and re.search("卧|卫|厨", q["name"])})
        n_priv = sum(1 for q in via_door if q.get("name") and re.search("卧|卫|厨", q["name"]))
        if n_priv >= lh["min_links"]:
            big = r["area_m2"] >= lh["min_area_m2"]
            r["name"], r["name_status"] = ("客厅" if big else "过道"), GUESSED
            r["basis"] = (f"没有房间名；经门连着 {n_priv} 间{'、'.join(privs)}，是套内交通中心，"
                          f"面积 {r['area_m2']} m²{' ≥ ' if big else ' < '}{lh['min_area_m2']} m²")
            continue
        st = cfg["small_storage"]
        nd = len(door_faces.get(i, []))
        if st["min_area_m2"] <= r["area_m2"] <= st["max_area_m2"] and nd == 1 and not r.get("fixtures") and not r.get("_marks"):
            from drawing.rules.r_rooms import detect_fixtures
            toilet = detect_fixtures(r).get("便器")
            if toilet and r["area_m2"] >= cfg["fixture_shapes"]["min_bath_guess_m2"]:     # V0.2.2：面内有便器图形的无名小房间（D2 B 户型的"3#"卫生间）不是储物间
                r["name"], r["name_status"] = "卫生间", GUESSED
                r["basis"] = f"没有房间名；只有一樘门、面内有便器（{toilet[0]}）"
                continue
            r["name"], r["name_status"] = "储物间", GUESSED
            r["basis"] = f"没有房间名；面积 {r['area_m2']} m²、只有一樘门、面内没有洁具与楼梯 / 电梯符号（也可能是管井检修间）"
            continue
        if 6 <= r["area_m2"] <= 25 and nd == 1 and win_rooms.get(i):
            r["basis"] = (f"面内没有房间名；面积 {r['area_m2']} m²、一樘门、{win_rooms[i]} 樘窗，像居室，"
                          "但没有床等直接证据，不推测")
            r["rule_candidates"] = ["卧室", "起居室/客厅"]      # V0.4.1：只作 AI 判断时的可能类别，不据此定名


def _strip_target(f, rooms, faces, bw, skip=None):
    """浅长条 f 只隔一条线贴着哪个有名字的房间：返回 (房间下标, 相接长度, 进深, 长度)；不是浅长条或没有贴着的房间时返回 None。"""
    mrr = f.minimum_rotated_rectangle
    xs = list(mrr.exterior.coords)
    e1, e2 = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
    depth, length = min(e1, e2), max(e1, e2)
    if depth > bw["max_depth_mm"] or length < 2 * depth or f.area < bw["min_rect_ratio"] * mrr.area:
        return None                                               # 不是浅长条，或形状不规整（多为相连的墙体夹缝）
    best = None
    for j, q in enumerate(rooms):
        if j == skip or q["name_status"] == UNKNOWN and not q.get("name"):
            continue
        if f.distance(faces[j]) > bw["max_gap_mm"]:
            continue
        contact = f.buffer(bw["max_gap_mm"]).intersection(faces[j].buffer(bw["max_gap_mm"]))
        if contact.is_empty:
            continue
        cm = contact.minimum_rotated_rectangle
        cs = list(cm.exterior.coords)
        clen = max(math.dist(cs[0], cs[1]), math.dist(cs[1], cs[2]))
        if clen >= bw["min_contact_ratio"] * length and (best is None or clen > best[1]):
            best = (j, clen)
    return None if best is None else (best[0], best[1], depth, length)


def _long_edges(f):
    xs = list(f.minimum_rotated_rectangle.exterior.coords)[:4]
    es = [(xs[i], xs[(i + 1) % 4]) for i in range(4)]
    es.sort(key=lambda e: -math.dist(*e))
    return es[:2]


def _wall_cover(edge, ctx, tol):
    """沿某条边（tol 以内、方向差 < 2°）的墙图层线段覆盖该边长度的比例。"""
    idx = ctx["wall_idx"]
    if idx is None:
        return 0.0
    (a, b) = edge
    L_ = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / L_, (b[1] - a[1]) / L_
    spans = []
    for i in idx.query(LineString(edge).buffer(tol)):
        p, q = ctx["wall_lines"][int(i)]
        vx, vy = q[0] - p[0], q[1] - p[1]
        lv = math.hypot(vx, vy)
        if lv < 1 or abs(ux * vy - uy * vx) / lv > 0.035 or LineString((p, q)).distance(LineString(edge)) > tol:
            continue
        t = sorted(((p[0] - a[0]) * ux + (p[1] - a[1]) * uy, (q[0] - a[0]) * ux + (q[1] - a[1]) * uy))
        lo, hi = max(t[0], 0.0), min(t[1], L_)
        if hi > lo:
            spans.append((lo, hi))
    covered, end = 0.0, 0.0
    for lo, hi in sorted(spans):
        lo = max(lo, end)
        if hi > lo:
            covered += hi - lo
            end = hi
    return covered / L_


def _outer_side(f, room_face, ctx, bw):
    """窄条的两条长边中，离房间较远的一条到建筑外部（与外框相连的空白）的距离 ≤ max_outside_mm 时，返回该距离（外侧为建筑外轮廓）。"""
    if ctx["outside"] is None:
        return None
    es = sorted(_long_edges(f), key=lambda e: LineString(e).distance(room_face))
    d = LineString(es[1]).distance(ctx["outside"])
    return d if d <= bw["max_outside_mm"] and d < LineString(es[0]).distance(ctx["outside"]) else None


def _sill_note(f, ctx, bw):
    """窄条内或附近（evidence_mm 以内）的窗台高度、标高或"飘窗"标注。"""
    near = f.buffer(bw["evidence_mm"])
    return sorted({t for p, t, _ in ctx["sill_texts"] if near.contains(Point(p))})


def _ac_letter_marks(letters, cfg):
    """相距不超过 ac_letter_gap_mm 的单字母 A、C 组成一个空调符号，位置取两者中点。"""
    gap = cfg["outer_strip"]["ac_letter_gap_mm"]
    a_, c_ = [p for p, t in letters if t == "A"], [p for p, t in letters if t == "C"]
    return sorted(((((p[0] + q[0]) / 2, (p[1] + q[1]) / 2), "A C") for p in a_ for q in c_ if math.dist(p, q) <= gap), key=lambda x: x[0])


def _ac_note(f, ctx, bw):
    """窄条内或紧邻处的空调符号（V0.2.4，空调板兼飘窗，按飘窗不计入使用面积）。"""
    near = f.buffer(bw["ac_evidence_mm"])
    return sorted({t for p, t in ctx.get("ac_marks", []) if near.contains(Point(p))})


def _cabinets(segs, cfg):
    """家具 / 洁具图层上带对角线的矩形（柜体，V0.2.4）→ [[x0, y0, x1, y1]]。"""
    cc = cfg["cabinet"]
    tol = cc["edge_tol_mm"]
    hs, vs = defaultdict(list), defaultdict(list)                 # 与坐标轴平行的线，按坐标取整到 tol 分桶
    for a, b in segs:
        if abs(a[1] - b[1]) < 1:
            hs[round(a[1] / tol)].append((min(a[0], b[0]), max(a[0], b[0]), a[1]))
        elif abs(a[0] - b[0]) < 1:
            vs[round(a[0] / tol)].append((min(a[1], b[1]), max(a[1], b[1]), a[0]))

    def cover(table, coord, lo, hi):
        spans = sorted((max(x, lo), min(y, hi)) for k in (-1, 0, 1) for x, y, c in table.get(round(coord / tol) + k, [])
                       if abs(c - coord) <= tol and min(y, hi) > max(x, lo))
        got, end = 0.0, lo
        for x, y in spans:
            got += max(0.0, y - max(x, end))
            end = max(end, y)
        return got / (hi - lo)
    out = set()
    for a, b in segs:
        w, h = abs(a[0] - b[0]), abs(a[1] - b[1])
        if w < 1 or h < 1:
            continue
        sh, lg = min(w, h), max(w, h)
        if not (cc["min_short_mm"] <= sh <= cc["max_short_mm"] and cc["min_long_mm"] <= lg <= cc["max_long_mm"]):
            continue
        x0, x1, y0, y1 = min(a[0], b[0]), max(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1])
        edges = [cover(hs, y0, x0, x1), cover(hs, y1, x0, x1), cover(vs, x0, y0, y1), cover(vs, x1, y0, y1)]
        if sum(c >= cc["min_edge_cover"] for c in edges) >= cc["min_edges"]:
            out.add((round(x0), round(y0), round(x1), round(y1)))
    return [list(x) for x in sorted(out)]


def _attach_strips(vi, rooms, faces, door_faces, narrow, ctx, cfg):
    """外墙窄条（第三轮，10/26）：贴着房间、外侧为建筑外轮廓的浅长条，默认并入所属房间，面积计入房间；
    只有附近有窗台高度、标高或"飘窗"标注时才单列为飘窗、面积另记。候选有两类：
    ① 没有名字、没有门的闭合面（第二轮的"飘窗"）；② 原按墙体夹缝剔除的窄空隙——两条长边不都是墙图层上的成对墙线、
    一侧贴房间、另一侧是建筑外部时不再剔除；真正的双线墙夹缝照旧剔除。返回 (飘窗列表, 并入房间的窄条列表)。"""
    bw = cfg["outer_strip"]
    cands = []
    for i, r in enumerate(rooms):
        if r["name_status"] != UNKNOWN or door_faces.get(i) or r["area_m2"] > bw["max_area_m2"]:
            continue
        hit = _strip_target(faces[i], rooms, faces, bw, skip=i)
        if hit:
            cands.append((r["id"], faces[i], "闭合面", hit, None))
    named = [faces[j] for j, q in enumerate(rooms) if q.get("name")]
    for n, g in enumerate(narrow):
        gid = f"V{vi + 1:02d}-G{n + 1:03d}"
        f = g.buffer(cfg["snap_mm"], join_style="mitre")
        # 审计：贴着有名字的房间、又靠近建筑外部的窄空隙，未并入时记录原因（只进绘图数据，不进 JSON）
        audit = (ctx["outside"] is not None and g.distance(ctx["outside"]) <= bw["max_outside_mm"]
                 and any(f.distance(x) <= bw["max_gap_mm"] for x in named))
        xs = list(g.minimum_rotated_rectangle.exterior.coords)
        gd = min(math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2]))
        hit = cover = None
        if g.area / 1e6 > bw["max_area_m2"]:
            why = f"面积 {g.area / 1e6:.2f} m² > {bw['max_area_m2']} m²"
        elif gd < bw["min_gap_depth_mm"]:
            why = f"进深 {gd:.0f} mm < {bw['min_gap_depth_mm']} mm（窗洞内、墙厚以内的空隙）"
        elif not (hit := _strip_target(f, rooms, faces, bw)):
            why = "不是规整的浅长条，或没有只隔一条线贴着某个房间（多为相连成片的墙体夹缝）"
        elif min(cover := [_wall_cover(e, ctx, bw["wall_pair_tol_mm"]) for e in _long_edges(g)]) >= bw["wall_pair_cover"]:
            why = f"两条长边被墙图层线覆盖 {cover[0]:.0%} / {cover[1]:.0%}，是双线墙夹缝"
        else:
            cands.append((gid, f, "窄空隙", hit, cover))
            continue
        if audit:
            ctx.setdefault("rejected", []).append({"id": gid, "area_m2": round(g.area / 1e6, 2), "outline": _round_poly(g), "reason": why})
    bays, strips = [], []
    for sid, f, src, (j, clen, depth, length), cover in cands:
        q = rooms[j]
        out_d = _outer_side(f, faces[j], ctx, bw)
        if src == "窄空隙" and out_d is None:                     # 不在外墙边的窄空隙：仍按夹缝剔除
            ctx.setdefault("rejected", []).append({"id": sid, "area_m2": round(f.area / 1e6, 2), "outline": _round_poly(f),
                                                   "reason": "离房间较远的长边不靠近建筑外部"})
            continue
        notes = _sill_note(f, ctx, bw)
        ac = _ac_note(f, ctx, bw)
        desc = (f"没有名字、没有门、进深 {depth / 1000:.2f} m、长 {length / 1000:.2f} m 的浅长条，"
                f"只隔一条线贴着{q.get('name') or q['id']}（相接 {clen / 1000:.2f} m）"
                + (f"，外侧是建筑外轮廓（距建筑外部 {out_d:.0f} mm）" if out_d is not None else "，外侧不是建筑外轮廓"))
        if src == "窄空隙":
            desc = (f"原按墙体夹缝剔除；两条长边被墙图层线覆盖 {cover[0]:.0%} / {cover[1]:.0%}，不是成对墙线；" + desc)
        area = round(f.area / 1e6, 2)
        rec = {"id": sid, "room": q["id"], "source": src, "area_m2": area, "outline": _round_poly(f)}
        if notes or ac or out_d is None:
            rec["basis"] = desc + ("；有空调符号“" + "”“".join(ac) + "”，是空调板兼飘窗，单列，不计入房间面积" if ac
                                   else "；附近有标注“" + "”“".join(notes) + "”，单列为飘窗，面积另记" if notes else "；单列为飘窗，面积另记")
            q.setdefault("bay_windows", []).append({k: rec[k] for k in ("id", "area_m2", "outline", "basis")})
            q["area_with_bay_m2"] = round(q["area_m2"] + sum(x["area_m2"] for x in q["bay_windows"]), 2)
            bays.append(rec)
            continue
        rec["basis"] = desc + "；附近没有窗台高度或标高标注，按落地计入房间面积（产品口径：外墙窄条无标高差按落地计入房间面积，项目开发者确认 10/26）"
        merged = faces[j].union(f)
        area_m = merged.area                                      # 面积按精确并集；只隔一条线、没有相接时轮廓补 1 mm 连成一块
        if merged.geom_type != "Polygon":
            merged = faces[j].union(f.buffer(1, join_style="mitre")).buffer(-1, join_style="mitre")
        q.setdefault("area_before_strips_m2", q["area_m2"])
        q.setdefault("strips", []).append({k: rec[k] for k in ("id", "source", "area_m2", "basis")})
        faces[j] = merged
        q["area_m2"] = round(area_m / 1e6, 2)
        q["outline"] = _round_poly(merged)
        strips.append(rec)
    return bays, strips


def _infer_corridors(rooms, door_recs, cfg):
    """结构推测公共走道：没有名字、连着两户以上（去掉它后经门相连的房间分成 ≥ 2 组、每组 ≥ 3 间）的房间。"""
    adj = _door_adjacency(door_recs)
    public = {r["id"] for r in rooms if r.get("name") and cfg["_public"].search(r["name"])}
    k = cfg["corridor_min_rooms"]
    changed = True
    while changed:
        changed = False
        for r in rooms:
            if r["name_status"] != UNKNOWN or r["id"] in public or len(adj[r["id"]]) < 2:
                continue
            big = [g for g in _components(adj, adj[r["id"]], public | {r["id"]}) if len(g) >= k]
            if len(big) >= 2:
                r["name"], r["name_status"] = "公共走道", GUESSED
                r["basis"] = (f"没有房间名；去掉该房间后，与它经门相连的房间分成 {len(big)} 组（每组 ≥ {k} 间），"
                              "即它连着两户以上")
                public.add(r["id"])
                changed = True


OUTDOOR = re.compile(r"阳台|露台|花园|庭院|平台|室外|入口")


def _compare(rec, ex):
    """与现有 doors.py 的两侧房间逐扇对比：一致 / 不一致 / 平面模型未识别 / 现有方法未识别 / 双方都未识别。
    平面模型一侧的面内有多个房间名时，现有方法给出其中任一个即算该侧一致；平面模型一侧为室外时，现有方法给出阳台、露台、花园等户外空间也算一致。"""
    if ex is None:
        return {"existing": "（现有方法未输出此门）", "result": "现有方法无此门"}
    mine = []
    for sd in rec["sides"]:
        if sd.get("status") in (CONFIRMED, GUESSED) and sd.get("name"):
            mine.append(set(sd.get("names") or sd["name"].split("/")))
    theirs = [sd.get("room") for sd in ex.get("sides", []) if sd.get("room") and not sd.get("uncertain")]
    ex_text = " ↔ ".join((sd.get("room") or "（未读到）") + ("?" if sd.get("uncertain") else "") for sd in ex.get("sides", []))
    if len(mine) < 2 and len(theirs) < 2:
        res = "双方都未完整识别"
    elif len(mine) < 2:
        res = "平面模型未识别"
    elif len(theirs) < 2:
        res = "现有方法未识别"
    else:
        def ok(ms, t):
            return t in ms or ("室外" in ms and bool(OUTDOOR.search(t)))
        res = "一致" if (ok(mine[0], theirs[0]) and ok(mine[1], theirs[1])) or (ok(mine[0], theirs[1]) and ok(mine[1], theirs[0])) else "不一致"
    return {"existing": ex_text, "result": res}


def _is_public_for_group(r, pub_re):
    if r.get("user_category"):
        return r["user_category"] in PUBLIC_CATEGORIES
    return bool(r.get("name") and pub_re.search(r["name"])) or r["kind"] != "房间"


def _is_dwelling_for_group(r, dwell_re):
    if r.get("user_category"):
        return r["user_category"] in DWELLING_CATEGORIES
    return bool((r.get("name") or "") and dwell_re.search(r["name"]))


def _group(rooms, doors, faces, cfg):
    """按户、楼梯间、电梯井归组（尝试）：去掉公共房间后，经门连通的房间为一户；公共房间、楼梯间、电梯井连成核心筒（单元）。"""
    pub = cfg["_public"]
    by_id = {r["id"]: r for r in rooms}
    is_pub = {r["id"]: _is_public_for_group(r, pub) for r in rooms}
    adj = defaultdict(set)
    entries = defaultdict(list)
    for d in doors:
        ids = [sd.get("room") for sd in d.get("sides", [])]
        if len(ids) != 2 or None in ids:
            continue
        a, b = ids
        if a not in NOT_ROOM and b not in NOT_ROOM:
            adj[a].add(b)
            adj[b].add(a)
    seen, units = set(), []
    for r in rooms:
        if r["id"] in seen or is_pub[r["id"]]:
            continue
        comp, stack = [], [r["id"]]
        seen.add(r["id"])
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in sorted(adj[x]):
                if y not in seen and not is_pub.get(y, True):
                    seen.add(y)
                    stack.append(y)
        comp.sort()
        cset = set(comp)
        ent = []
        for d in doors:
            ids = [sd.get("room") for sd in d.get("sides", [])]
            if len(ids) == 2 and None not in ids and (ids[0] in cset) != (ids[1] in cset):
                other = ids[1] if ids[0] in cset else ids[0]
                if other == "阳台/平台":
                    continue
                ent.append({"door": d["id"], "to": other if other == "室外" else (next((q.get("name") for q in rooms if q["id"] == other), None) or other)})
        dwell = [x for x in comp if _is_dwelling_for_group(by_id[x], cfg["_dwelling"])]
        if len(comp) >= 2 and dwell:
            units.append({"id": f"U{len(units) + 1:02d}", "rooms": comp, "entry_doors": ent, "status": GUESSED,
                          "basis": f"经套内门连通的房间 {len(comp)} 个；户门 {len(ent)} 樘" if ent else f"经套内门连通的房间 {len(comp)} 个；没有找到通向公共部分或室外的户门"})
    # 核心筒：公共房间 + 楼梯间 + 电梯井，经门或相邻（墙厚以内）连通
    pubs = [i for i, r in enumerate(rooms) if is_pub[r["id"]]]
    cores, used = [], set()
    for i in pubs:
        if i in used:
            continue
        comp, stack = [], [i]
        used.add(i)
        while stack:
            x = stack.pop()
            comp.append(x)
            for j in pubs:
                if j in used:
                    continue
                if rooms[j]["id"] in adj[rooms[x]["id"]] or faces[x].distance(faces[j]) <= 450:
                    used.add(j)
                    stack.append(j)
        ids = sorted(rooms[k]["id"] for k in comp)
        kinds = Counter(rooms[k]["kind"] for k in comp)
        cores.append({"id": f"C{len(cores) + 1:02d}", "rooms": ids, "stairs": kinds.get("楼梯间", 0), "shafts": kinds.get("电梯井", 0),
                      "units": sorted(u["id"] for u in units if any(e["door"] for e in u["entry_doors"]
                                                                   if any(e["to"] in (rooms[k].get("name"), rooms[k]["id"]) for k in comp))),
                      "status": GUESSED, "basis": "公共房间、楼梯间、电梯井经门或相邻墙体连通"})
    return units, cores


def _stats(views):
    rooms = [r for v in views for r in v["rooms"]]
    doors = [d for v in views for d in v["doors"]]
    sides = [sd for d in doors for sd in d.get("sides", [])]
    n_names = sum(v.get("names_total", 0) for v in views)
    enclosed = sum(v.get("names_enclosed", 0) for v in views)
    proc = sum(1 for v in views if v.get("status") == "可处理")
    cmp_ = Counter(d["compare"]["result"] for d in doors if d.get("compare"))
    both = sum(1 for d in doors if len(d.get("sides", [])) == 2 and all(sd.get("room") for sd in d["sides"]))
    comparable = cmp_.get("一致", 0) + cmp_.get("不一致", 0)
    return {
        "floor_plans": len(views), "processable": proc,
        "processable_rate": round(proc / len(views), 4) if views else None,
        "rooms": len(rooms),
        "room_names": dict(Counter(r["name_status"] for r in rooms)),
        "room_name_texts": n_names, "room_names_enclosed": enclosed,
        "enclosure_rate": round(enclosed / n_names, 4) if n_names else None,
        "named_room_rate": round(sum(1 for r in rooms if r["name_status"] == CONFIRMED) / len(rooms), 4) if rooms else None,
        "area_checks": 0,
        "doors": len(doors), "door_status": dict(Counter(d["status"] for d in doors)),
        "door_sides": dict(Counter(sd.get("status") for sd in sides)),
        "doors_both_sides_in_room_or_outside": both,
        "doors_both_sides_rate": round(both / len(doors), 4) if doors else None,
        "compare": dict(sorted(cmp_.items())),
        "agreement_rate": round(cmp_.get("一致", 0) / comparable, 4) if comparable else None,
        "units": sum(len(v["units"]) for v in views), "cores": sum(len(v["cores"]) for v in views),
        "dropped_faces": dict(sum((Counter(v.get("dropped_faces", {})) for v in views), Counter())),
        "bay_windows": sum(len(v.get("bay_windows", [])) for v in views),
        "merged_strips": sum(len(v.get("merged_strips", [])) for v in views),
        "non_room_faces": sum(len(v.get("non_room_faces", [])) for v in views),
        "dropped_furniture_labels": sum(len(r.get("dropped_names", [])) for v in views for r in v["rooms"]),
    }
