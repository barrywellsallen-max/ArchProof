# -*- coding: utf-8 -*-
"""把模型空间（含块嵌套）展开一次，按用途整理成世界坐标下的列表，供各提取模块使用。"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from drawing.geom import bbox, bbox_union
from drawing.model import Doc, TEXT_KINDS, apply, insert_matrix, mul, walk

DOOR_BLOCK = re.compile(r"^\$(DorLib2D|TCHSYS\$DOOR2D|TCHSYS\$LDOR)", re.I)
WIN_BLOCK = re.compile(r"^\$(WinLib2D|TCHSYS\$WIN2D|TCHSYS\$LWIN)", re.I)
WALL_LAYER = re.compile(r"(^|[^A-Z])(WALL|COLU)|墙|柱", re.I)
STAIR_LAYER = re.compile(r"STAIR|STRS|楼梯|HANDRAIL|扶手", re.I)
EVTR_LAYER = re.compile(r"EVTR|电梯", re.I)
AXIS_LAYER = re.compile(r"AXIS|轴网|轴线", re.I)
AXIS_TEXT_LAYER = re.compile(r"TEXT|文字|轴标|DIM|尺寸", re.I)
FRAME_HINT = re.compile(r"图框|TK|TITLE|TUKUANG|FRAME|图签", re.I)


@dataclass
class WText:
    text: str | None
    p: tuple
    layer: str
    kind: str
    height: float
    rotation: float
    path: tuple
    status: str            # ok / merged / empty / fail
    tag: str = ""
    handle: str | None = None


@dataclass
class WInsert:
    name: str
    layer: str
    p: tuple
    m: tuple               # 块参照自身的世界变换矩阵
    path: tuple
    ent: object
    attribs: list = field(default_factory=list)   # WText
    box: tuple | None = None
    quad: list | None = None   # 块定义局部包围盒四角经变换后的定向四边形（门的标注框，10/22）
    handle: str | None = None


@dataclass
class WDim:
    text: str | None       # 改写文字（None = 解码失败；"" = 未改写）
    shown: float | None    # 图面显示的数值（改写为纯数字时取改写值，否则取尺寸块中的文字）；读不到为 None
    status: str
    measurement: float | None
    p: tuple | None        # 文字中点
    a: tuple | None        # 尺寸界线点 1
    b: tuple | None        # 尺寸界线点 2
    layer: str
    path: tuple
    handle: str | None = None


@dataclass
class World:
    texts: list = field(default_factory=list)
    inserts: list = field(default_factory=list)
    doors: list = field(default_factory=list)
    windows: list = field(default_factory=list)
    dims: list = field(default_factory=list)
    wall_segs: list = field(default_factory=list)
    stair_segs: list = field(default_factory=list)
    stair_arcs: list = field(default_factory=list)  # STAIR 图层上弧线 (圆心, 半径)（扇形 / 螺旋踏步的线索）
    evtr_segs: list = field(default_factory=list)
    axis_segs: list = field(default_factory=list)   # 轴线（AXIS / 轴网图层的直线）
    rects: list = field(default_factory=list)       # (box, layer, path) 闭合矩形
    frame_inserts: list = field(default_factory=list)
    extent: tuple | None = None
    walk_stats: dict = field(default_factory=dict)
    handle_counts: Counter = field(default_factory=Counter)   # 句柄 → 在图中出现的实例数（块内图元随块参照展开，大于 1 时改一处影响全部实例）

    def ref(self, handle):
        """→ {"handle", "instances"}，读图明细与检查项共用的写法（V0.2.5）。"""
        return {"handle": handle, "instances": self.handle_counts.get(handle, 1) if handle else None}


def _segs(e, m):
    if e.kind == "LINE" and e.p and e.p2:
        return [(apply(m, e.p), apply(m, e.p2))]
    if e.kind in ("LWPOLYLINE",) or e.kind.startswith("POLYLINE"):
        pts = [apply(m, p) for p in e.points]
        out = list(zip(pts, pts[1:]))
        if e.closed and len(pts) > 2:
            out.append((pts[-1], pts[0]))
        return out
    return []


def _arc_extent(c, r, a0, a1):
    """圆弧的端点与经过的象限点。"""
    if a1 < a0:
        a1 += 2 * math.pi
    angs = [a0, a1] + [k * math.pi / 2 for k in range(int(math.floor(a0 / (math.pi / 2))), int(math.ceil(a1 / (math.pi / 2))) + 1)
                       if a0 <= k * math.pi / 2 <= a1]
    return [(c[0] + r * math.cos(a), c[1] + r * math.sin(a)) for a in angs]


class BlockBoxes:
    """块定义的局部包围盒（递归，带缓存）。"""

    def __init__(self, doc: Doc, tight=False):
        self.doc = doc
        self.cache = {}
        self.tight = tight     # True：圆弧按实际弧段取范围（门的标注框用，10/22）；False：按整圆（识别沿用）

    def get(self, ref, depth=0):
        if ref in self.cache:
            return self.cache[ref]
        self.cache[ref] = None
        b = self.doc.blocks.get(ref)
        box = None
        if b is not None and depth < 8:
            for e in b.ents:
                pts = []
                if e.kind == "INSERT":
                    sub = self.doc.blocks.get(e.block_ref)
                    sb = self.get(e.block_ref, depth + 1) if sub is not None else None
                    im = insert_matrix(e, sub.base) if sub is not None else None
                    if sb is not None and im is not None:
                        pts = [apply(im, (x, y)) for x in (sb[0], sb[2]) for y in (sb[1], sb[3])]
                elif e.kind in ("LINE",):
                    pts = [e.p, e.p2]
                elif e.kind == "LWPOLYLINE" or e.kind.startswith("POLYLINE"):
                    pts = e.points
                elif self.tight and e.kind == "ARC" and e.p and e.radius and e.points:
                    pts = _arc_extent(e.p, e.radius, *e.points[0])
                elif e.kind in ("ARC", "CIRCLE") and e.p and e.radius:
                    pts = [(e.p[0] - e.radius, e.p[1] - e.radius), (e.p[0] + e.radius, e.p[1] + e.radius)]
                box = bbox_union(box, bbox(pts))
        self.cache[ref] = box
        return box


def build_world(doc: Doc) -> World:
    w = World()
    stats = {"depth_cut": 0, "bad_matrix": 0, "missing_block": 0}
    boxes = BlockBoxes(doc)
    tight = BlockBoxes(doc, tight=True)
    ext = None
    for it in walk(doc, lambda e, p: True, stats=stats):
        e, m = it.ent, it.m
        k = e.kind
        if e.handle:
            w.handle_counts[e.handle] += 1
        if k in TEXT_KINDS:
            if k == "ATTDEF":
                continue
            p = apply(m, e.p)
            if p is None:
                continue
            wt = WText(text=e.text, p=p, layer=e.layer, kind=k, height=_h(abs((e.height or 0) * _scale(m))),
                       rotation=e.rotation, path=it.path, status=e.text_status, tag=e.tag, handle=e.handle)
            if e.space == "attrib":
                continue          # 属性随块参照收集
            w.texts.append(wt)
        elif k in ("INSERT", "MINSERT"):
            sub = doc.blocks.get(e.block_ref)
            im = insert_matrix(e, sub.base if sub else (0.0, 0.0))
            mm = mul(m, im) if im is not None else None
            atts = []
            for a in e.attribs:
                ap = apply(m, a.p)
                if ap is not None:
                    atts.append(WText(text=a.text, p=ap, layer=a.layer, kind="ATTRIB", height=_h(abs((a.height or 0) * _scale(m))),
                                      rotation=a.rotation, path=it.path + (e.name,), status=a.text_status, tag=a.tag, handle=a.handle))
            wi = WInsert(name=e.name, layer=e.layer, p=apply(m, e.p), m=mm, path=it.path, ent=e, attribs=atts, handle=e.handle)
            lb = boxes.get(e.block_ref) if sub is not None else None
            if lb is not None and mm is not None:
                wi.box = bbox([apply(mm, (x, y)) for x in (lb[0], lb[2]) for y in (lb[1], lb[3])])
                tb = tight.get(e.block_ref) or lb
                q = [apply(mm, c) for c in ((tb[0], tb[1]), (tb[2], tb[1]), (tb[2], tb[3]), (tb[0], tb[3]))]
                wi.quad = [[round(c[0]), round(c[1])] for c in q] if all(q) else None
            w.inserts.append(wi)
            if DOOR_BLOCK.match(e.name or ""):
                w.doors.append(wi)
            elif WIN_BLOCK.match(e.name or ""):
                w.windows.append(wi)
            if FRAME_HINT.search(e.layer) or FRAME_HINT.search(e.name or ""):
                w.frame_inserts.append(wi)
        elif k.startswith("DIMENSION"):
            a, b, _ = e.dim_pts if len(e.dim_pts) == 3 else (None, None, None)
            meas = e.measurement * _scale(m) if e.measurement and e.measurement > 0 else None   # R2007+ 常为 -1（读不到）
            w.dims.append(WDim(text=e.text, shown=_dim_shown(doc, e), status=e.text_status, measurement=meas,
                               p=apply(m, e.p), a=apply(m, a), b=apply(m, b), layer=e.layer, path=it.path, handle=e.handle))
        else:
            if k in ("ARC", "CIRCLE") and STAIR_LAYER.search(e.layer) and e.p:
                c = apply(m, e.p)
                if c is not None:
                    w.stair_arcs.append((c, abs((e.radius or 0) * _scale(m))))
            segs = _segs(e, m)
            if segs:
                for s in segs:
                    ext = bbox_union(ext, bbox(s))
                lay = e.layer
                if WALL_LAYER.search(lay):
                    w.wall_segs.extend(segs)
                if STAIR_LAYER.search(lay):
                    w.stair_segs.extend(segs)
                if EVTR_LAYER.search(lay):
                    w.evtr_segs.extend(segs)
                if k == "LINE" and AXIS_LAYER.search(lay) and not AXIS_TEXT_LAYER.search(lay):
                    w.axis_segs.extend(segs)
                if e.kind == "LWPOLYLINE" and e.closed and len(e.points) in (4, 5):
                    bx = bbox([apply(m, p) for p in e.points])
                    w.rects.append((bx, lay, it.path))
    w.extent = ext
    w.walk_stats = stats
    return w


_NUM_ONLY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def _dim_shown(doc, e):
    """尺寸在图面上显示的数值：改写文字是纯数字 → 取之；未改写 → 取尺寸块（*D）中唯一的数字文字。"""
    if e.text_status not in ("ok", "empty", "merged"):
        return None
    if e.text and e.text.strip():
        m = _NUM_ONLY.match(e.text)
        return float(m.group(1)) if m else None
    b = doc.blocks.get(e.block_ref)
    if b is None:
        return None
    vals = []
    for x in b.ents:
        if x.kind in ("MTEXT", "TEXT") and x.text_status in ("ok", "merged") and x.text:
            m = _NUM_ONLY.match(x.text.strip())
            if m:
                vals.append(float(m.group(1)))
    return vals[0] if len(vals) == 1 else None


def _scale(m):
    """矩阵的平均缩放（用于文字高度、尺寸测量值的换算）。"""
    a, b, c, d, _, _ = m
    v = math.sqrt(abs(a * d - b * c))
    return v if math.isfinite(v) and v > 0 else 1.0


def _h(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) else 0.0
