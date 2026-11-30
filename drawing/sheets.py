# -*- coding: utf-8 -*-
"""按图框切分图纸，识别图框内的图名（视图），并把任一坐标归到"图纸 / 视图"。

- 图框：图层或块名含"图框 / TK / TITLE"等的块参照，或这类图层上的闭合矩形，尺寸 ≥ 8 m × 5.6 m（1:100 的 A4 以上）；
  被更大图框包住的（内框、标题栏）去掉。
- 视图图名：含"平面图 / 立面图 / 剖面图 / 详图 / 大样 / 说明 / 门窗表"等、长度 ≤ 30 的文字，
  不在图框标题栏、目录表中。图框标题栏里的图名作为该张图纸的图名。
- 归属：点所在的图框（取最小的）；视图取同一图框内、位于该点下方（容差 1.5 m）且距离最近的图名。
"""
import math
import re
from dataclasses import dataclass, field

from drawing.geom import area, box_inside, contains
from drawing.world import FRAME_HINT, World

VIEW_RE = re.compile(r"(平面图|平面|立面图|剖面图|详图|大样图?|设计说明|施工说明|说明|目录|门窗表|门窗详图|楼层标高表|总平面)")
# 图名须以视图类别结尾（后面只允许编号、括号说明），且不含句读标点
TITLE_END_RE = re.compile(r"(平面图|平面|立面图|剖面图|详图|大样图?|设计说明|施工说明|目录|门窗表|标高表|门窗明细表)"
                          r"\s*([一二三四五六七八九十\d]*|[（(][^）)]{0,8}[）)])\s*$")
PUNCT_RE = re.compile(r"[，。；：:,;“”]")   # 顿号可出现在图名中（"门庭、柱式详图"）
SCALE_RE = re.compile(r"\s*1\s*[:：]\s*\d+\s*$")
SCALE_IN_RE = re.compile(r"1\s*[:：]\s*(\d{1,4})\s*$")
SCALE_ONLY_RE = re.compile(r"^\s*1\s*[:：]\s*(\d{1,4})\s*$")
SHEET_NO_RE = re.compile(r"^\s*(建施|JS|JZ|JS-|A|J)[-－—]?\s*\d{1,3}\s*$", re.I)
MIN_FRAME_W, MIN_FRAME_H = 8000.0, 5600.0

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "零": 0}


def cn_to_int(s):
    """中文或阿拉伯数字层号 → 整数；无法解析返回 None。"""
    s = s.strip()
    if re.fullmatch(r"\d+", s):
        return int(s)
    if not s or any(c not in CN_NUM for c in s):
        return None
    if s == "十":
        return 10
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN_NUM[a] if a else 1) * 10 + (CN_NUM[b] if b else 0)
    v = 0
    for c in s:
        v = v * 10 + CN_NUM[c]
    return v


def view_type(title):
    t = title
    if "平面" in t:
        return "平面"
    if "立面" in t:
        return "立面"
    if "剖面" in t:
        return "剖面"
    if re.search(r"详图|大样", t):
        return "详图"
    if re.search(r"说明", t):
        return "说明"
    if "目录" in t:
        return "目录"
    if "表" in t:
        return "表"
    return "其他"


FLOOR_RE = re.compile(r"(地下)?(负)?([一二三四五六七八九十两\d]{1,4})\s*(?:[~～\-—至、,，]\s*([一二三四五六七八九十两\d]{1,4}))?\s*[层F]")


def parse_floors(title):
    """平面图名 → (楼层列表, 说明)。如"二层平面图"→[2]；"2~15层平面图"→[2..15]；"屋顶平面图"→[]。"""
    t = title.replace(" ", "")
    if re.search(r"屋顶|屋面|机房", t):
        return [], "屋顶或机房层"
    if re.search(r"标准层", t) and not FLOOR_RE.search(t):
        return [], "标准层（未写层号）"
    if re.search(r"首层|底层", t):
        return [1], ""
    fl = []
    for m in FLOOR_RE.finditer(t):   # "三～十五层、十七～三十层" 有多段
        a = cn_to_int(m.group(3))
        b = cn_to_int(m.group(4)) if m.group(4) else None
        if a is None or (m.group(4) and b is None):
            return [], "层号无法解析"
        seg = list(range(a, b + 1)) if b is not None and b >= a else [a]
        if m.group(1) or m.group(2):
            seg = [-x for x in seg]
        fl.extend(seg)
    if not fl:
        return [], "图名中没有层号"
    return sorted(set(fl)), ""


@dataclass
class View:
    title: str
    p: tuple
    type: str
    floors: list = field(default_factory=list)
    floor_note: str = ""
    sheet: int | None = None
    detail: bool = False
    kind: str = ""            # 楼层平面 / 屋顶平面 / 楼梯大样 / 其他大样 / 立面 / 剖面 / 说明 / 表 / 目录 / 其他
    scale: int | None = None  # 图名比例的分母（1:50 → 50），读不到为 None
    scale_src: str = ""
    height: float = 0.0       # 图名字高

    @property
    def is_floor_plan(self):
        return self.kind == "楼层平面"


@dataclass
class Sheet:
    idx: int
    box: tuple
    name: str = ""
    number: str = ""
    source: str = ""       # 图框块名或"闭合矩形"
    views: list = field(default_factory=list)


@dataclass
class Layout:
    sheets: list = field(default_factory=list)
    views: list = field(default_factory=list)
    note: str = ""
    axes: dict = field(default_factory=dict)     # id(view) → {"num": [(轴号, x)], "let": [(轴号, y)]}

    def sheet_of(self, p):
        best = None
        for s in self.sheets:
            if contains(s.box, p):
                if best is None or area(s.box) < area(best.box):
                    best = s
        return best

    def view_of(self, p, max_dist=80000.0):
        s = self.sheet_of(p)
        cands = [v for v in self.views if (v.sheet == (s.idx if s else None))] if self.sheets else self.views
        cands = [v for v in cands if v.type != "表"]   # 楼层标高表、门窗表的标题常放在平面图旁，不作为图元归属的依据
        best, bd = None, None
        for v in cands:
            if v.p[1] > p[1] + 1500:   # 图名一般在图下方
                continue
            d = math.hypot(v.p[0] - p[0], (v.p[1] - p[1]) * 0.7)
            if d <= max_dist and (bd is None or d < bd):
                best, bd = v, d
        return best

    def axis_of(self, p, v):
        """坐标 → 轴号区间文字（如"3–5/B–C 轴"）；该视图轴网读不到或点在轴网外时返回 ""。"""
        g = self.axes.get(id(v)) if v is not None else None
        if not g or p is None:
            return ""

        def span(vals, x):
            if len(vals) < 2:
                return ""
            for (la, xa), (lb, xb) in zip(vals, vals[1:]):
                lo, hi = sorted((xa, xb))
                if abs(x - xa) <= 150:
                    return la
                if abs(x - xb) <= 150:
                    return lb
                if lo < x < hi:
                    return f"{la}–{lb}"
            return ""
        a = span(g.get("num", []), p[0])
        b = span(g.get("let", []), p[1])
        if a and b:
            return f"{a}/{b} 轴"
        return f"{a or b} 轴" if (a or b) else ""

    def where(self, p, rooms=None):
        """坐标 → 位置描述（供结果页定位）：图纸、视图、楼层、房间、轴号区间，以及一段可直接显示的定位文字。"""
        s = self.sheet_of(p) if p else None
        v = self.view_of(p) if p else None
        floors = list(v.floors) if v is not None and v.floors else []
        axis = self.axis_of(p, v) if p else ""
        sheet = (s.name or f"图框{s.idx + 1}") if s else ""
        parts = [x for x in (s.number if s else "", sheet if sheet and (v is None or sheet != v.title) else "", v.title if v else "") if x]
        if floors:
            parts.append(floor_text(floors))
        if rooms:
            parts.append(rooms)
        if axis:
            parts.append(axis)
        return {"sheet": sheet, "sheet_no": s.number if s else "", "view": v.title if v else "", "floors": floors,
                "rooms": rooms or "", "axis": axis, "x": round(p[0]) if p else None, "y": round(p[1]) if p else None,
                "text": " / ".join(parts) or (f"坐标 ({round(p[0])}, {round(p[1])})" if p else "")}


def floor_text(floors):
    fl = sorted(floors)
    if len(fl) == 1:
        return f"{fl[0]} 层" if fl[0] > 0 else f"地下 {-fl[0]} 层"
    runs, start = [], fl[0]          # 连续楼层压缩为区间："3–15、17–30 层"
    for a, b in zip(fl, fl[1:] + [None]):
        if b != a + 1:
            runs.append(f"{start}–{a}" if a != start else f"{start}")
            start = b
    return "、".join(runs) + " 层"


NUM_AXIS = re.compile(r"^(?:\d{1,2}-)?(\d{1,2})$")          # "6"，或带楼号前缀的 "9-6"
LET_AXIS = re.compile(r"^(?:\d{1,2}-)?([A-HJ-NP-Z])$")


def build_axes(w, lay):
    """各视图的轴网。轴线（AXIS / 轴网图层的长直线）按中点归属视图，用两端 2 m 内的轴号命名；
    竖向轴线配数字轴号取 x，横向轴线配字母轴号取 y；须随轴号单调才采用，否则该视图不给轴号区间。"""
    labels = []
    for t in w.texts:
        if t.text and t.status in ("ok", "merged") and re.search(r"AXIS|轴", t.layer, re.I):
            labels.append((t.text.strip(), t.p))
    for wi in w.inserts:
        if re.search(r"AXIS|轴", wi.name + wi.layer, re.I):
            for a in wi.attribs:
                if a.text and a.status in ("ok", "merged"):
                    labels.append((a.text.strip(), a.p))
    labels = [(lab, p) for lab, p in labels if NUM_AXIS.match(lab) or LET_AXIS.match(lab)]
    from drawing.geom import PointIndex
    idx = PointIndex([(p, lab) for lab, p in labels], cell=3000.0)
    by = {}
    for a, b in w.axis_segs:
        L = math.dist(a, b)
        if L < 3000:
            continue
        vert = abs(b[0] - a[0]) <= 0.02 * L
        horiz = abs(b[1] - a[1]) <= 0.02 * L
        if not (vert or horiz):
            continue
        near = [(math.dist(q, e), lab) for e in (a, b) for q, lab in idx.near(e, 2000.0)]
        near = [x for x in near if (NUM_AXIS.match(x[1]) if vert else LET_AXIS.match(x[1]))]
        if not near:
            continue
        lab = min(near)[1]
        v = lay.view_of(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
        if v is None:
            continue
        kind = "num" if vert else "let"
        by.setdefault(id(v), {}).setdefault(kind, {}).setdefault(lab, []).append(a[0] if vert else a[1])
    out = {}
    for vid, g in by.items():
        rec = {}
        for kind, d in g.items():
            key = (lambda lab: int(NUM_AXIS.match(lab).group(1))) if kind == "num" else (lambda lab: LET_AXIS.match(lab).group(1))
            vals = sorted(((lab, sum(xs) / len(xs)) for lab, xs in d.items()), key=lambda kv: key(kv[0]))
            xs = [x for _, x in vals]
            inc = all(b > a for a, b in zip(xs, xs[1:]))
            dec = all(b < a for a, b in zip(xs, xs[1:]))
            if len(vals) >= 3 and (inc or dec) and len({key(l) for l, _ in vals}) == len(vals):
                rec[kind] = vals
        if rec:
            out[vid] = rec
    return out


def _clean_title(t):
    t = SCALE_RE.sub("", t.replace("\n", " ")).strip()
    return re.sub(r"\s{2,}", " ", t)


def build_layout(w: World) -> Layout:
    lay = Layout()
    cands = []
    for wi in w.frame_inserts:
        if wi.box and (wi.box[2] - wi.box[0]) >= MIN_FRAME_W and (wi.box[3] - wi.box[1]) >= MIN_FRAME_H:
            cands.append((wi.box, wi.name, wi))
    for box, layer, _path in w.rects:
        if FRAME_HINT.search(layer) and (box[2] - box[0]) >= MIN_FRAME_W and (box[3] - box[1]) >= MIN_FRAME_H:
            cands.append((box, "闭合矩形", None))
    cands.sort(key=lambda c: -area(c[0]))
    kept = []
    for c in cands:
        if any(box_inside(c[0], k[0], tol=10.0) for k in kept):
            continue
        kept.append(c)
    for i, (box, src, wi) in enumerate(sorted(kept, key=lambda c: (-round(c[0][1] / 1000), c[0][0]))):
        lay.sheets.append(Sheet(idx=i, box=box, source=src))
    if not lay.sheets:
        lay.note = "未识别到图框，整张图作为一张图纸处理"

    frame_paths = {wi.name for _, _, wi in kept if wi is not None}
    for t in w.texts:
        if not t.text or t.status not in ("ok", "merged"):
            continue
        raw = t.text.strip()
        if len(raw) > 30 or not VIEW_RE.search(raw) or "目录" in t.layer:
            continue
        title = _clean_title(raw)
        if not title or re.match(r"^(\d+\s*[、.．]|[、.（(])", title) or PUNCT_RE.search(title) or not TITLE_END_RE.search(title):
            continue   # 编号开头、带句读或不以视图类别结尾的，多为说明条文碎片，不是图名
        in_block = bool(set(t.path) & frame_paths) or FRAME_HINT.search(t.layer)
        s = lay.sheet_of(t.p)
        if in_block and s is not None:
            if not s.name or (VIEW_RE.search(title) and len(title) > len(s.name)):
                s.name = title
            continue
        if title in ("说明", "平面"):
            continue
        fl, note = parse_floors(title) if view_type(title) == "平面" else ([], "")
        v = View(title=title, p=t.p, type=view_type(title), floors=fl, floor_note=note, sheet=s.idx if s else None,
                 height=t.height)
        m = SCALE_IN_RE.search(raw)
        if m:
            v.scale, v.scale_src = int(m.group(1)), "图名文字"
        lay.views.append(v)
        if s is not None:
            s.views.append(v)
    # 图名旁单独的比例文字（"1:50"）：图名右侧 12 字高内、基线相近，或正下方 2 字高内
    scales = [t for t in w.texts if t.text and t.status in ("ok", "merged") and SCALE_ONLY_RE.match(t.text)]
    for v in lay.views:
        if v.scale is not None:
            continue
        h = max(v.height, 200.0)
        cands = [t for t in scales if (0 < t.p[0] - v.p[0] < 15 * h and abs(t.p[1] - v.p[1]) < 1.5 * h)
                 or (abs(t.p[0] - v.p[0]) < 6 * h and 0 < v.p[1] - t.p[1] < 2.5 * h)]
        vals = {int(SCALE_ONLY_RE.match(t.text).group(1)) for t in cands}
        if len(vals) == 1:
            v.scale, v.scale_src = vals.pop(), "图名旁比例文字"
    # 视图分类（须在图纸名都读到之后）：楼梯大样中的"一层平面图"等不是楼层平面（10/21 验收第 2 项）
    for v in lay.views:
        s = lay.sheets[v.sheet] if v.sheet is not None and v.sheet < len(lay.sheets) else None
        sname = (s.name if s else "") or ""
        stair_sheet = bool(re.search(r"楼梯", sname) and re.search(r"大样|详图", sname))
        if re.search(r"楼梯", v.title) or stair_sheet:
            v.kind, v.detail = "楼梯大样", True
        elif re.search(r"大样|详图|放大|节点", v.title) or re.search(r"大样|详图|节点", sname):
            v.kind, v.detail = "其他大样", True
        elif v.type == "平面":
            v.kind = "屋顶平面" if re.search(r"屋顶|屋面|机房", v.title) else ("楼层平面" if not re.search(r"总平面|基础|结构|给排水|电气|暖通|位置", v.title) else "其他")
        else:
            v.kind = v.type
    lay.axes = build_axes(w, lay)
    for t in w.texts:
        if t.text and SHEET_NO_RE.match(t.text):
            s = lay.sheet_of(t.p)
            if s is not None and not s.number:
                s.number = t.text.strip()
    return lay
