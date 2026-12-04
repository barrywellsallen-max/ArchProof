# -*- coding: utf-8 -*-
"""图上定位（规则文档第八部分"定位以图上标注为主"，产品 10/22 要求）：由读图展开的几何生成 SVG 定位图。

- collect_geometry(doc)：子进程读图时把模型空间（含块嵌套、尺寸块）展开成世界坐标下的绘图图元，
  写入任务目录的 geometry.json.gz（随图纸保留到期删除；重新检查时几何不变，直接沿用）；
- locate(...) / attach_figures(result, analysis)：为每个"问题""建议""需核对"的检查项（及合并项的每个成员）
  记录定位参数——所在图纸、局部图截取范围、标注范围（对象实际坐标），不生成图片；
- render_detail / render_sheet：首次请求某张图时才绘制 SVG（接口层负责缓存）。

坐标：CAD 的 y 轴向上、SVG 向下，统一在输出时换算；块的嵌套、镜像（负缩放 / 拉伸方向）、旋转都由仿射矩阵处理，
圆弧在相似变换下保持圆弧（镜像时方向取反），非等比缩放时折线化；文字按旋转、字高、对齐方式换算到世界坐标的基线位置。
安全：输出只含 svg / g / path / text / circle / rect 元素与几何、样式属性；文字一律转义；不含脚本、事件属性、外部引用。
"""
import gzip
import hashlib
import json
import math
import re
from xml.sax.saxutils import escape

from drawing.model import TEXT_KINDS, IDENTITY, apply, insert_matrix, mul

GEOM_FILE = "geometry.json.gz"
GEOM_VERSION = 2
MAX_DEPTH = 12
FONT = "'Microsoft YaHei','SimSun','PingFang SC','Noto Sans CJK SC',sans-serif"
LIGHT_LAYER = re.compile(r"AXIS|轴网|轴线|DIM|尺寸|HATCH|填充|PUB_HATCH", re.I)
MAX_SVG_BYTES = 1_500_000
DETAIL_PX, SHEET_PX = 900, 1400
MIRROR_X = (-1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

# 局部图截取边长（实际尺寸 mm，乘视图比例 k 换算到图面）：门约 6 m、梯段约 8 m（10/22 产品要求）
CROP_MM = {"door": 6000, "stair": 8000, "stepdim": 8000, "note": 3000, "floor": 8000, "elev": 8000, "point": 6000, "room": 8000, "egress": 8000}


# ======================= 几何收集 =======================
def _sim(m):
    """矩阵是否为相似变换（等比缩放 + 旋转 + 可能的镜像）。返回 (是否相似, 缩放, 行列式符号)。"""
    a, b, c, d, _, _ = m
    sx, sy = math.hypot(a, c), math.hypot(b, d)
    det = a * d - b * c
    ok = sx > 0 and abs(sx - sy) <= 1e-6 * max(sx, sy) and abs(a * b + c * d) <= 1e-6 * sx * sy
    return ok, sx, (1 if det >= 0 else -1)


def _ang(m, r):
    """局部方向角 r 经矩阵变换后的世界方向角（弧度）。"""
    a, b, c, d, _, _ = m
    return math.atan2(c * math.cos(r) + d * math.sin(r), a * math.cos(r) + b * math.sin(r))


def _scale(m):
    a, b, c, d, _, _ = m
    v = math.sqrt(abs(a * d - b * c))
    return v if math.isfinite(v) and v > 0 else 1.0


def _arc_pts(c, r, a0, a1, n=None):
    if a1 < a0:
        a1 += 2 * math.pi
    n = n or max(4, int((a1 - a0) / math.radians(10)) + 1)
    return [(c[0] + r * math.cos(a0 + (a1 - a0) * i / n), c[1] + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]


def _bulge_pts(p, q, b):
    """多段线凸度段 p→q 折线化（局部坐标）。b > 0 逆时针。"""
    if not b or abs(b) < 1e-9:
        return [q]
    ang = 4 * math.atan(b)
    dx, dy = q[0] - p[0], q[1] - p[1]
    chord = math.hypot(dx, dy)
    if chord == 0:
        return [q]
    r = chord / (2 * math.sin(abs(ang) / 2))
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    h = math.sqrt(max(r * r - (chord / 2) ** 2, 0.0))
    s = 1 if (b > 0) == (abs(ang) < math.pi) else -1
    cx, cy = mx - s * dy / chord * h, my + s * dx / chord * h
    a0 = math.atan2(p[1] - cy, p[0] - cx)
    n = max(3, int(abs(ang) / math.radians(10)) + 1)
    return [(cx + r * math.cos(a0 + ang * i / n), cy + r * math.sin(a0 + ang * i / n)) for i in range(1, n + 1)]


def _text_width(text, h):
    return sum(0.95 * h if ord(ch) > 0x2E80 else 0.6 * h for ch in text)


def _wrap(line, h, width):
    if width <= 0 or _text_width(line, h) <= width * 1.05:
        return [line]
    out, cur = [], ""
    for ch in line:
        if cur and _text_width(cur + ch, h) > width:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    return out + ([cur] if cur else [])


class _Collector:
    def __init__(self, doc):
        self.doc = doc
        self.lines, self.arcs, self.circles, self.texts = [], [], [], []
        self.stats = {"skipped": {}, "flattened": 0}

    def _q(self, v):
        return round(v)

    def poly(self, pts, light):
        pts = [p for p in pts if p is not None]
        if len(pts) >= 2:
            self.lines.append([1 if light else 0] + [self._q(v) for p in pts for v in p])

    def run(self):
        self.rec(self.doc.model, IDENTITY, 0)
        return {"version": GEOM_VERSION, "lines": self.lines, "arcs": self.arcs, "circles": self.circles,
                "texts": self.texts, "stats": self.stats}

    def rec(self, ents, m, depth):
        for e in ents:
            try:
                self.ent(e, m, depth)
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                self.stats["skipped"][e.kind] = self.stats["skipped"].get(e.kind, 0) + 1

    def ent(self, e, m, depth):
        k = e.kind
        light = bool(LIGHT_LAYER.search(e.layer or ""))
        if k in ("INSERT", "MINSERT"):
            for a in e.attribs:
                if not a.invisible:
                    self.text(a, m)
            if depth >= MAX_DEPTH:
                return
            b = self.doc.blocks.get(e.block_ref)
            im = insert_matrix(e, b.base) if b is not None else None
            if b is not None and im is not None:
                self.rec(b.ents, mul(m, im), depth + 1)
            return
        if k.startswith("DIMENSION"):
            b = self.doc.blocks.get(e.block_ref)     # 尺寸块（*D）：坐标与尺寸所在空间相同
            if b is not None and depth < MAX_DEPTH:
                before = len(self.lines)
                self.rec(b.ents, m, depth + 1)
                for ln in self.lines[before:]:
                    ln[0] = 1
            return
        mm = mul(m, MIRROR_X) if e.mirror else m      # 拉伸方向 z < 0：OCS 的 x 取反
        if k in TEXT_KINDS:
            if k != "ATTDEF":
                self.text(e, m)
        elif k == "LINE":
            self.poly([apply(mm, e.p), apply(mm, e.p2)], light)
        elif k == "LWPOLYLINE" or k.startswith("POLYLINE"):
            pts = list(e.points)
            if len(pts) < 2:
                return
            bl = list(e.bulges) + [0.0] * (len(pts) - len(e.bulges))
            seq = pts + ([pts[0]] if e.closed else [])
            out = [seq[0]]
            for i in range(len(seq) - 1):
                out.extend(_bulge_pts(seq[i], seq[i + 1], bl[i] if i < len(bl) else 0.0))
            self.poly([apply(mm, p) for p in out], light)
        elif k == "ARC" and e.p and e.radius and e.points:
            a0, a1 = e.points[0]
            ok, s, sign = _sim(mm)
            c = apply(mm, e.p)
            if ok and c is not None:
                ps = apply(mm, (e.p[0] + e.radius * math.cos(a0), e.p[1] + e.radius * math.sin(a0)))
                pe = apply(mm, (e.p[0] + e.radius * math.cos(a1), e.p[1] + e.radius * math.sin(a1)))
                w0, w1 = math.atan2(ps[1] - c[1], ps[0] - c[0]), math.atan2(pe[1] - c[1], pe[0] - c[0])
                if sign < 0:          # 镜像：逆时针方向取反
                    w0, w1 = w1, w0
                self.arcs.append([1 if light else 0, self._q(c[0]), self._q(c[1]), round(e.radius * s, 1),
                                  round(math.degrees(w0), 2), round(math.degrees(w1), 2)])
            else:
                self.stats["flattened"] += 1
                self.poly([apply(mm, p) for p in _arc_pts(e.p, e.radius, a0, a1)], light)
        elif k == "CIRCLE" and e.p and e.radius:
            ok, s, _ = _sim(mm)
            c = apply(mm, e.p)
            if ok and c is not None:
                self.circles.append([1 if light else 0, self._q(c[0]), self._q(c[1]), round(e.radius * s, 1)])
            else:
                self.stats["flattened"] += 1
                self.poly([apply(mm, p) for p in _arc_pts(e.p, e.radius, 0, 2 * math.pi, 36)], light)
        elif k == "ELLIPSE" and e.p and e.p2 and isinstance(e.radius, (int, float)) and e.points:
            a0, a1 = e.points[0]
            if a1 <= a0:
                a1 += 2 * math.pi
            mx, my = e.p2
            nx, ny = -my * e.radius, mx * e.radius
            n = max(8, int((a1 - a0) / math.radians(8)) + 1)
            pts = [(e.p[0] + math.cos(a0 + (a1 - a0) * i / n) * mx + math.sin(a0 + (a1 - a0) * i / n) * nx,
                    e.p[1] + math.cos(a0 + (a1 - a0) * i / n) * my + math.sin(a0 + (a1 - a0) * i / n) * ny) for i in range(n + 1)]
            self.poly([apply(mm, p) for p in pts], light)
        elif k not in ("VERTEX_2D", "VERTEX_3D", "SEQEND", "HATCH", "POINT", "WIPEOUT"):
            self.stats["skipped"][k] = self.stats["skipped"].get(k, 0) + 1

    def text(self, e, m):
        if not e.text or e.text_status not in ("ok", "merged") or e.p is None:
            return
        mm = mul(m, MIRROR_X) if e.mirror else m
        sc = _scale(mm)
        h = abs((e.height or 0) * sc)
        if not (h > 0 and math.isfinite(h)):
            return
        if e.kind == "MTEXT":
            rot = _ang(mm, e.xdir_rot)
            col, row = (max(1, min(9, e.attach or 1)) - 1) % 3, (max(1, min(9, e.attach or 1)) - 1) // 3
            raw_lines = [ln for ln in e.text.split("\n")]
            # MTEXT 的宽度因子写在格式码里（如 \W0.7;），去格式码前取出（10/22：否则浏览器按 1.0 宽度绘制、与旁边文字重叠）
            mw = re.search(r"\\W(\d+(?:\.\d+)?)x?;", e.text_raw or "")
            wf = float(mw.group(1)) if mw and 0.05 < float(mw.group(1)) < 10 else 1.0
            lines = []
            for ln in raw_lines:
                lines.extend(_wrap(ln, (e.height or 1) * wf, e.rect_w or 0))
            step = 5 / 3 * h
            block_h = (len(lines) - 1) * step + h
            top = (0.0, block_h / 2, block_h)[row]        # 附着点到文字块顶边的距离（向上为正）
            origin = apply(mm, e.p)
            for i, ln in enumerate(lines):
                if not ln.strip():
                    continue
                dy = top - h - i * step
                self._add_text(origin, rot, 0.0, dy, h, col, ln, wf)
            return
        rot = _ang(mm, e.rotation or 0.0)
        p = e.p_align if (e.p_align is not None and (e.halign in (1, 2, 4) or e.valign)) else e.p
        origin = apply(mm, p)
        anchor = {1: 1, 2: 2, 4: 1}.get(e.halign, 0)
        dy = {0: 0.0, 1: 0.2 * h, 2: -0.5 * h, 3: -h}.get(e.valign, 0.0)
        if e.halign == 4:
            dy = -0.5 * h
        self._add_text(origin, rot, 0.0, dy, h, anchor, e.text.replace("\n", " "), e.width_factor or 1.0)

    def _add_text(self, origin, rot, dx, dy, h, anchor, s, wf):
        if origin is None:
            return
        s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s).strip()
        if not s:
            return
        x = origin[0] + dx * math.cos(rot) - dy * math.sin(rot)
        y = origin[1] + dx * math.sin(rot) + dy * math.cos(rot)
        self.texts.append([self._q(x), self._q(y), round(h, 1), round(math.degrees(rot), 2), anchor, s[:300], round(wf, 3)])


def collect_geometry(doc):
    return _Collector(doc).run()


def save_geometry(geom, path):
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=5) as f:
        json.dump(geom, f, ensure_ascii=False, separators=(",", ":"))


def load_geometry(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return Geometry(json.load(f))


# ======================= 空间索引 =======================
class Geometry:
    """绘图图元 + 网格索引（按需查询截取范围内的图元）。"""
    CELL = 5000.0

    def __init__(self, g):
        self.g = g
        self.items = []      # (类型, 记录, 包围盒)
        for ln in g.get("lines", []):
            xs, ys = ln[1::2], ln[2::2]
            self.items.append(("L", ln, (min(xs), min(ys), max(xs), max(ys))))
        for a in g.get("arcs", []):
            r = a[3]
            self.items.append(("A", a, (a[1] - r, a[2] - r, a[1] + r, a[2] + r)))
        for c in g.get("circles", []):
            r = c[3]
            self.items.append(("C", c, (c[1] - r, c[2] - r, c[1] + r, c[2] + r)))
        for t in g.get("texts", []):
            w = _text_width(t[5], t[2]) * (t[6] if len(t) > 6 else 1.0)
            r = math.hypot(w, t[2])
            self.items.append(("T", t, (t[0] - r, t[1] - r, t[0] + r, t[1] + r)))
        self.grid, self.big = {}, []
        for i, (_, _, b) in enumerate(self.items):
            cx0, cy0, cx1, cy1 = (int(math.floor(b[0] / self.CELL)), int(math.floor(b[1] / self.CELL)),
                                  int(math.floor(b[2] / self.CELL)), int(math.floor(b[3] / self.CELL)))
            if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 64:
                self.big.append(i)
                continue
            for cx in range(cx0, cx1 + 1):
                for cy in range(cy0, cy1 + 1):
                    self.grid.setdefault((cx, cy), []).append(i)

    def extent(self):
        if not self.items:
            return None
        return (min(b[0] for _, _, b in self.items), min(b[1] for _, _, b in self.items),
                max(b[2] for _, _, b in self.items), max(b[3] for _, _, b in self.items))

    def query(self, box):
        x0, y0, x1, y1 = box
        cells = (int(math.floor(x0 / self.CELL)), int(math.floor(y0 / self.CELL)),
                 int(math.floor(x1 / self.CELL)), int(math.floor(y1 / self.CELL)))
        n = (cells[2] - cells[0] + 1) * (cells[3] - cells[1] + 1)
        if n > len(self.grid) or n > 200000:
            cand = range(len(self.items))
        else:
            seen = set(self.big)
            for cx in range(cells[0], cells[2] + 1):
                for cy in range(cells[1], cells[3] + 1):
                    seen.update(self.grid.get((cx, cy), ()))
            cand = sorted(seen)
        for i in cand:
            b = self.items[i][2]
            if b[2] >= x0 and b[0] <= x1 and b[3] >= y0 and b[1] <= y1:
                yield self.items[i]


# ======================= SVG 绘制 =======================
class FigureError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _f(v):
    s = f"{v:.1f}"
    return s[:-2] if s.endswith(".0") else s


def cad_text_width(txt, h, wf=1.0):
    """文字在 CAD 中的宽度估计：中文字（gbcbig 等）约 1 个字高，其他字符（gbenor / txt）约 0.7 个字高，再乘宽度因子。"""
    return sum(h if ord(ch) > 0x2E80 else 0.7 * h for ch in txt) * (wf or 1.0)


def _merge_texts(raw):
    """同一基线上相邻的文字段拼成一句 → [(x, y, 字高, 角度, 对齐, 文字, CAD 宽度)]。
    条件：左对齐、角度相同、字高相差 40% 以内、基线相同（±0.25 字高）、后一段起点在前一段估计末端之后 1.5 字高以内
    （估计宽度可能偏大，起点落在前一段估计范围的后部也算）；间隙大于 0.4 字高时补一个空格。表格各列、尺寸文字之间间距大，不会被拼在一起。"""
    out, left = [], []
    for r in raw:
        tx, ty, th, rot, anchor, txt = r[:6]
        wf = r[6] if len(r) > 6 else 1.0
        rec = [tx, ty, th, rot, anchor, txt, cad_text_width(txt, th, wf)]
        (left if anchor == 0 else out).append(rec)
    groups = {}
    for rec in left:
        t = math.radians(rec[3])
        u = rec[0] * math.cos(t) + rec[1] * math.sin(t)
        v = -rec[0] * math.sin(t) + rec[1] * math.cos(t)
        groups.setdefault(round(rec[3] % 360, 0), []).append((v, u, rec))
    for items in groups.values():
        items.sort(key=lambda x: (x[0], x[1]))
        runs = []
        for v, u, rec in items:
            h = rec[2]
            for run in runs[-8:]:
                rv, rh = run["v"], run["h"]
                # 天正中英文混排时中文段字高常比数字段大（约 1.4 倍）：字高相差 40% 以内、基线相同的都算同一行
                if abs(v - rv) > 0.25 * min(h, rh) or abs(h - rh) > 0.4 * max(h, rh):
                    continue
                gap = u - run["end"]
                # 估计宽度可能比 CAD 实际宽（字体不同）：后一段起点落在前一段估计范围的后部也算相邻（实际宽度以后一段起点为准）
                if -0.7 * run["last_w"] <= gap <= 1.5 * h and u > run["last_u"]:
                    run["parts"].append((run["last_u"], u - run["last_u"], run["last_w"]))   # (起点, 实际宽, 估计宽)
                    first = run["recs"][0]
                    first[5] += (" " if gap > 0.4 * min(h, rh) else "") + rec[5]
                    first[2] = max(first[2], h)          # 整句按较大的字高绘制（宽度由 textLength 限定）
                    run.update(end=u + rec[6], last_u=u, last_w=rec[6], h=max(rh, h))
                    run["recs"].append(rec)
                    break
            else:
                runs.append({"v": v, "u0": u, "end": u + rec[6], "h": h, "recs": [rec], "parts": [], "last_u": u, "last_w": rec[6]})
        for run in runs:
            first = run["recs"][0]
            if run["parts"]:
                # 已知各段的实际宽度：最后一段按前面各段"实际 / 估计"的比例折算
                real, est = sum(p[1] for p in run["parts"]), sum(p[2] for p in run["parts"])
                ratio = min(1.5, max(0.5, real / est)) if est else 1.0
                first[6] = (run["last_u"] - run["u0"]) + run["last_w"] * ratio
            out.append(first)
    return [tuple(r) for r in out]


def _svg(geom, box, px, marks=(), min_px=0.0, min_text_px=1.0, title=""):
    """box：世界坐标截取范围；marks：[{"poly": [[x, y], ...]} | {"rect": [x0, y0, x1, y1]} | {"circle": [x, y, r]}]。返回 SVG 文本。"""
    x0, y0, x1, y1 = box
    w, h = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
    s = px / max(w, h)
    W, H = w * s, h * s

    def X(x):
        return (x - x0) * s

    def Y(y):
        return (y1 - y) * s
    paths = {0: [], 1: []}
    texts, traw = [], []
    for kind, r, b in geom.query(box):
        if max(b[2] - b[0], b[3] - b[1]) * s < min_px and kind != "T":
            continue
        if kind == "L":
            pts = r[1:]
            d = "M" + " ".join(f"{_f(X(pts[i]))} {_f(Y(pts[i + 1]))}" for i in range(0, len(pts), 2))
            paths[r[0]].append(d)
        elif kind == "A":
            _, cx, cy, rad, a0, a1 = r
            if a1 <= a0:
                a1 += 360
            sweep = a1 - a0
            p0 = (cx + rad * math.cos(math.radians(a0)), cy + rad * math.sin(math.radians(a0)))
            p1 = (cx + rad * math.cos(math.radians(a1)), cy + rad * math.sin(math.radians(a1)))
            R = rad * s
            # CAD 逆时针 → SVG（y 向下）为顺时针，sweep-flag = 0
            paths[r[0]].append(f"M{_f(X(p0[0]))} {_f(Y(p0[1]))}A{_f(R)} {_f(R)} 0 {1 if sweep > 180 else 0} 0 {_f(X(p1[0]))} {_f(Y(p1[1]))}")
        elif kind == "C":
            _, cx, cy, rad = r
            R = rad * s
            paths[r[0]].append(f"M{_f(X(cx - rad))} {_f(Y(cy))}a{_f(R)} {_f(R)} 0 1 0 {_f(2 * R)} 0a{_f(R)} {_f(R)} 0 1 0 {_f(-2 * R)} 0")
        else:
            if r[2] * s >= min_text_px:
                traw.append(r)
    # 文字（10/22）：同一基线上相邻的几段 TEXT 拼成一句（天正把中英文混排的一行拆成多段，按 CAD 坐标排布，浏览器字体比 CAD 字体宽会重叠），
    # 并用 textLength + lengthAdjust 把每段文字限定在它在 CAD 中的宽度内（CAD 字高约等于中文字身高；宽度含文字自身的宽度因子）
    for tx, ty, th, rot, anchor, txt, w in _merge_texts(traw):
        fs = th * s
        a = ("start", "middle", "end")[anchor] if anchor in (0, 1, 2) else "start"
        texts.append(f'<text transform="translate({_f(X(tx))} {_f(Y(ty))}) rotate({_f(-rot)})" font-size="{_f(fs)}"'
                     + (f' text-anchor="{a}"' if a != "start" else "")
                     + (f' textLength="{_f(w * s)}" lengthAdjust="spacingAndGlyphs"' if w * s >= 1 else "") + f">{escape(txt)}</text>")
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{_f(W)}" height="{_f(H)}" viewBox="0 0 {_f(W)} {_f(H)}">']
    if title:
        out.append(f"<title>{escape(title)}</title>")
    out.append(f'<rect width="{_f(W)}" height="{_f(H)}" fill="#ffffff"/>')
    if paths[1]:
        out.append(f'<path fill="none" stroke="#9a9a9a" stroke-width="0.6" d="{"".join(paths[1])}"/>')
    if paths[0]:
        out.append(f'<path fill="none" stroke="#262626" stroke-width="0.8" d="{"".join(paths[0])}"/>')
    if texts:
        out.append(f'<g fill="#303030" font-family="{FONT}">' + "".join(texts) + "</g>")
    body = "".join(out)
    marks_svg = _marks_svg(marks, X, Y, s)
    return body, marks_svg


def _marks_svg(marks, X, Y, s, width=3.0):
    out = []
    for mk in marks or ():
        if "poly" in mk and len(mk["poly"]) >= 2:
            d = "M" + " ".join(f"{_f(X(p[0]))} {_f(Y(p[1]))}" for p in mk["poly"]) + "Z"
            out.append(f'<path fill="none" stroke="#e60000" stroke-width="{width}" d="{d}"/>')
        elif "rect" in mk:
            a, b, c, d = mk["rect"]
            out.append(f'<rect x="{_f(X(a))}" y="{_f(Y(d))}" width="{_f((c - a) * s)}" height="{_f((d - b) * s)}" fill="none" '
                       f'stroke="#e60000" stroke-width="{width}"/>')
        elif "circle" in mk:
            x, y, r = mk["circle"]
            out.append(f'<circle cx="{_f(X(x))}" cy="{_f(Y(y))}" r="{_f(max(r * s, 12))}" fill="none" stroke="#e60000" stroke-width="{width}"/>')
        elif "route" in mk and len(mk["route"]) >= 2:    # 疏散路线、走道最窄处（V0.3）：不闭合的折线，蓝色
            d = "M" + " ".join(f"{_f(X(p[0]))} {_f(Y(p[1]))}" for p in mk["route"])
            out.append(f'<path fill="none" stroke="#0040d0" stroke-width="{width}" d="{d}"/>')
        elif "arrow" in mk:                              # 门应开启的方向（V0.3）
            (ax, ay), (bx, by) = mk["arrow"]
            x0, y0, x1, y1 = X(ax), Y(ay), X(bx), Y(by)
            ln = math.hypot(x1 - x0, y1 - y0) or 1.0
            ux, uy = (x1 - x0) / ln, (y1 - y0) / ln
            head = f"{_f(x1 - 10 * ux + 5 * uy)} {_f(y1 - 10 * uy - 5 * ux)}L{_f(x1)} {_f(y1)}L{_f(x1 - 10 * ux - 5 * uy)} {_f(y1 - 10 * uy + 5 * ux)}"
            out.append(f'<path fill="none" stroke="#0040d0" stroke-width="{width}" d="M{_f(x0)} {_f(y0)}L{_f(x1)} {_f(y1)}M{head}"/>')
        if mk.get("label") and mk.get("at"):             # 标注文字（距离、净宽）；一律转义
            out.append(f'<text x="{_f(X(mk["at"][0]) + 6)}" y="{_f(Y(mk["at"][1]) - 6)}" font-size="14" font-weight="bold" fill="#0040d0" font-family="{FONT}">{escape(str(mk["label"]))}</text>')
    return "".join(out)


def render(geom, box, px, marks, title, min_px, min_text_px, max_bytes=MAX_SVG_BYTES):
    """绘制并控制大小：超出上限时逐步去掉细小图元与小字，仍超出则报错。"""
    for mp, mt in ((min_px, min_text_px), (max(min_px, 1.0), max(min_text_px, 3.0)), (3.0, 6.0), (6.0, 10.0)):
        body, mk = _svg(geom, box, px, marks, mp, mt, title)
        svg = body + mk + "</svg>"
        if len(svg.encode("utf-8")) <= max_bytes:
            return svg
    raise FigureError("figure_too_large", f"该区域图元过多，定位图超过 {max_bytes // 1000} KB 上限，未能生成")


def render_detail(geom, spec):
    return render(geom, tuple(spec["bbox"]), DETAIL_PX, spec.get("marks") or [], spec.get("title", ""), 0.0, 1.0)


def render_sheet_base(geom, box, title=""):
    """全图底图（不含红框）：返回 (底图主体, 换算函数参数)。同一张图纸只生成一次并缓存。"""
    for mp, mt in ((0.5, 2.5), (1.0, 4.0), (2.0, 6.0), (4.0, 9.0)):
        body, _ = _svg(geom, box, SHEET_PX, (), mp, mt, title)
        if len(body.encode("utf-8")) <= MAX_SVG_BYTES - 2000:
            return body
    raise FigureError("figure_too_large", f"图纸图元过多，全图缩略图超过 {MAX_SVG_BYTES // 1000} KB 上限，未能生成")


def overlay_sheet(base, box, marks):
    """在缓存的全图底图上叠加本检查项的红框。"""
    x0, y0, x1, y1 = box
    s = SHEET_PX / max(x1 - x0, y1 - y0, 1.0)
    return base + _marks_svg(marks, lambda x: (x - x0) * s, lambda y: (y1 - y) * s, s, 3.0) + "</svg>"


# ======================= 整套图画布分块（阶段 3 任务 ②） =======================
# 坐标约定与 /layout 一致：世界坐标 mm，CAD Y 轴向上；SVG 里 Y 向下翻转。分块网格以画布范围的左上角为原点，
# 第 z 级每块是边长 S / 2^z 的正方形（S = 画布长边），x 自左向右、y 自上向下计数；块的 SVG 为 512 px 见方。
TILE_PX = 512
CANVAS_PAD = 0.02                   # 画布范围外扩 2%
CANVAS_BASE_ZOOM = 5                # 缩放级 z = 0..5
CANVAS_LONG_ZOOM = 6                # 长边超过 500 m 时多一级
CANVAS_LONG_MM = 500_000.0


def canvas_box(analysis, geom_extent=None):
    """整套图画布的世界坐标范围 [x0, y0, x1, y1]：图框（layout.sheets[*].box）、没有图框的视图与平面视图（房间轮廓、墙线）外包矩形的并集外扩 2%；
    只有都没有时才用整图外包（不直接用整图外包：图外的离散图元会把范围撑大）。取不到范围时返回 None。"""
    boxes = []
    lay = analysis.get("layout") or {}
    for s in lay.get("sheets") or []:
        if s.get("box"):
            boxes.append(tuple(s["box"]))
    for v in lay.get("views_without_sheet") or []:
        if v.get("box"):
            boxes.append(tuple(v["box"]))
    for v in (analysis.get("plan") or {}).get("views") or []:
        xs, ys = [], []
        for r in v.get("rooms") or []:
            for p in r.get("outline") or []:
                xs.append(p[0])
                ys.append(p[1])
        for sg in v.get("wall_segs") or []:
            xs += [sg[0], sg[2]]
            ys += [sg[1], sg[3]]
        if xs and ys:
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    if not boxes:
        ext = analysis.get("extent") or geom_extent
        if not ext:
            return None
        boxes = [tuple(ext)]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    pad = max(x1 - x0, y1 - y0, 1000.0) * CANVAS_PAD
    return [round(x0 - pad), round(y0 - pad), round(x1 + pad), round(y1 + pad)]


def canvas_max_zoom(box):
    return CANVAS_LONG_ZOOM if max(box[2] - box[0], box[3] - box[1]) > CANVAS_LONG_MM else CANVAS_BASE_ZOOM


def tile_filters(z):
    """三档细节过滤（任务 ⓪ 结论第 5 问推荐）：(min_px, min_text_px)。"""
    if z <= 3:
        return 0.6, 2.5
    if z == 4:
        return 0.4, 1.5
    return 0.0, 0.5


def tile_grid(box, z):
    """第 z 级的 (每块世界边长 mm, 列数, 行数)。"""
    w, h = max(box[2] - box[0], 1.0), max(box[3] - box[1], 1.0)
    tw = max(w, h) / (1 << z)
    return tw, max(1, math.ceil(w / tw - 1e-9)), max(1, math.ceil(h / tw - 1e-9))


def tile_box(box, z, x, y):
    """第 z 级第 (x, y) 块的世界坐标范围；越界（含 z 超出画布的缩放级数）返回 None。"""
    if z < 0 or z > canvas_max_zoom(box) or x < 0 or y < 0:
        return None
    tw, nx, ny = tile_grid(box, z)
    if x >= nx or y >= ny:
        return None
    x0 = box[0] + x * tw
    y1 = box[3] - y * tw
    return (x0, y1 - tw, x0 + tw, y1)


def render_tile(geom, box, z, x, y):
    """渲染一块底图矢量 SVG（512 px）；这一块没有可显示的图元时返回 None；越界抛 FigureError("tile_out_of_range")。"""
    tb = tile_box(box, z, x, y)
    if tb is None:
        raise FigureError("tile_out_of_range", "没有这一块底图")
    if not any(True for _ in geom.query(tb)):
        return None
    mp, mt = tile_filters(z)
    for p, t in ((mp, mt), (max(mp, 1.0), max(mt, 3.0)), (3.0, 6.0), (6.0, 10.0)):        # 超过体积上限时逐步去掉细小图元（同 render）
        body, _ = _svg(geom, tb, TILE_PX, (), p, t)
        if "<path" not in body and "<text" not in body:
            return None
        svg = body + "</svg>"
        if len(svg.encode("utf-8")) <= MAX_SVG_BYTES:
            return svg
    raise FigureError("figure_too_large", f"该块图元过多，底图超过 {MAX_SVG_BYTES // 1000} KB 上限，未能生成")


# ======================= 定位参数 =======================
def _bbox(pts):
    pts = [p for p in pts if p]
    if not pts:
        return None
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _mark_box(marks):
    box = None
    for mk in marks:
        if "poly" in mk:
            box = _union(box, _bbox(mk["poly"]))
        elif "rect" in mk:
            box = _union(box, tuple(mk["rect"]))
        elif "circle" in mk:
            x, y, r = mk["circle"]
            box = _union(box, (x - r, y - r, x + r, y + r))
        elif "route" in mk:
            box = _union(box, _bbox(mk["route"]))
        elif "arrow" in mk:
            box = _union(box, _bbox(mk["arrow"]))
    return box


def fig_id(object_id, kind):
    return ("d" if kind == "detail" else "s") + hashlib.sha1(str(object_id).encode("utf-8")).hexdigest()[:12]


class Locator:
    """由读图结果建立 object_id → 标注范围的索引，并给出局部图截取范围与所在图纸。"""

    def __init__(self, analysis):
        a = analysis
        self.a = a
        self.views, self.sheets = {}, []
        lay = a.get("layout") or {}
        for s in lay.get("sheets", []):
            self.sheets.append(s)
            for v in s.get("views", []):
                self.views.setdefault(v["title"], v)
        for v in lay.get("views_without_sheet", []):
            self.views.setdefault(v["title"], v)
        self.objs = {}
        for d in (a.get("doors") or {}).get("doors", []):
            if d.get("quad"):
                self.objs[d["object_id"]] = ("door", [{"poly": d["quad"]}], d.get("location") or {})
        st = a.get("stairs") or {}
        for s in st.get("stairs", []):
            marks = [{"rect": r["box"]} for r in s.get("runs", []) if r.get("box")]
            if not marks and s.get("box"):
                marks = [{"rect": s["box"]}]
            if marks:
                self.objs[s["object_id"]] = ("stair", marks, s.get("location") or {})
        for d in st.get("step_dims", []):
            if d.get("box"):
                self.objs[d["object_id"]] = ("stepdim", [{"rect": d["box"]}], d.get("location") or {})
        for r in a.get("rails") or []:
            if r.get("box"):
                self.objs[r["object_id"]] = ("note", [{"rect": r["box"]}], r.get("location") or {})
        # 平面模型（10/29）：R8 房间轮廓高亮；R11 卫生间门 + 两侧房间轮廓
        plan_rooms = {}
        for v in (a.get("plan") or {}).get("views", []):
            for r in v.get("rooms", []):
                if r.get("outline"):
                    plan_rooms[r["id"]] = r
                    self.objs[r["object_id"]] = ("room", [{"poly": r["outline"]}], {"view": v["title"]})
            for d in v.get("doors", []):
                door = self.objs.get(d["id"])
                marks = (list(door[1]) if door else [{"circle": [d["x"], d["y"], 600]}])
                marks += [{"poly": plan_rooms[sd["room"]]["outline"]} for sd in d.get("sides", []) if sd.get("room") in plan_rooms]
                self.objs["r11-" + d["id"]] = ("door", marks, {"view": v["title"]})
        for v in (a.get("plan") or {}).get("views", []):          # R10 套型：户内全部房间（10/30）
            for u in v.get("units", []):
                marks = [{"poly": plan_rooms[x]["outline"]} for x in u.get("rooms", []) if x in plan_rooms]
                if marks and u.get("object_id"):
                    self.objs[u["object_id"]] = ("room", marks, {"view": v["title"]})
        self._egress_objs(a)
        self.notes = {}
        anc_all = (a.get("levels") or {}).get("floor_anchors") or {}

        def boxes(anc):
            return [{"rect": b} for b in (anc.get("boxes") or [anc.get("box")]) if b]
        for f, anc in anc_all.items():
            if not f.lstrip("-").isdigit():
                continue
            marks = boxes(anc)
            # R1 层高 = 上一层楼面标高 − 本层楼面标高：同时圈出参与相减的两个标高（10/22）；顶层的上一层为屋面
            up = anc_all.get(str(int(f) + 1)) or anc_all.get("roof")
            if up and marks:
                up_marks = boxes(up)
                here, there = _mark_box(marks), _mark_box(up_marks)
                c0 = ((here[0] + here[2]) / 2, (here[1] + here[3]) / 2)
                c1 = ((there[0] + there[2]) / 2, (there[1] + there[3]) / 2) if there else None
                if c1 and self.sheet_of(c0) is self.sheet_of(c1):
                    marks += up_marks
                elif c1:
                    self.notes[f"floor-{f}"] = "上一层标高在另一张图纸中，未在本图圈出"
            self.objs[f"floor-{f}"] = ("floor", marks, anc.get("location") or {})
        ev = a.get("elevators") or {}
        self.ev_rows = {r.get("view"): r for r in ev.get("by_view", [])}

    def _egress_objs(self, a):
        """R13–R16（V0.3）：R13 最远户门的路线与距离、R14 前室、R15 门与应开启的方向、R16 走道最窄处或外门。"""
        from drawing.rules.r_egress import corridor_mins, refuge_exempt
        for v in (a.get("egress") or {}).get("views", []):
            if "skipped" in v:
                continue
            loc = {"view": v["title"]}
            outline = {s["id"]: s["outline"] for s in v["spaces"]}
            for u in v["units"]:
                hs = set(u["households"])
                done = [p for p in v["paths"] if p["unit"] in hs and p["status"] == "已求出"]
                far = max(done, key=lambda p: (p["length_m"], p["door"]), default=None)
                marks = [{"poly": outline[x]} for x in u["stairs"] if x in outline]
                if far:
                    marks.append({"route": far["points"], "label": f"{far['length_m']:.2f} m", "at": far["points"][0]})
                if marks:
                    self.objs[f"r13-{v['index']}-{u['id']}"] = ("egress", marks, loc)
            for x in v["antechambers"]:
                self.objs[f"r14-{x.get('object_id') or x['id']}"] = ("room", [{"poly": x["outline"]}], loc)
            for s in v["door_swings"]:
                door = self.objs.get(s["door"])
                marks = list(door[1]) if door else [{"circle": [s["x"], s["y"], 600]}]
                if s.get("want_pt") and not (s["direction"] == "与疏散方向相反" and not s.get("ground_lobby") and refuge_exempt(v, s)):
                    dx, dy = s["want_pt"][0] - s["x"], s["want_pt"][1] - s["y"]
                    ln = math.hypot(dx, dy) or 1.0
                    tip = [s["x"] + dx / ln * 900, s["y"] + dy / ln * 900]
                    marks.append({"arrow": [[s["x"], s["y"]], tip], "label": f"应开向{s.get('want_name') or ''}", "at": tip})
                self.objs[f"r15-{s['door']}"] = ("door", marks, loc)
            for c in corridor_mins(v):
                self.objs[f"r16-{c['space']}"] = ("egress", [{"poly": outline[c["space"]]}, {"route": c["seg"], "label": f"{c['width_m']:.2f} m", "at": c["seg"][0]}], loc)
            for x in v.get("outdoor_doors", []):
                door = self.objs.get(x["door"])
                self.objs[f"r16-{x['door']}"] = ("door", list(door[1]) if door else [{"circle": [x["x"], x["y"], 600]}], loc)

    def k_of(self, loc):
        v = self.views.get((loc or {}).get("view") or "")
        k = (v or {}).get("k")
        return k if isinstance(k, (int, float)) and k > 0 else 1.0

    def sheet_of(self, p):
        best = None
        for s in self.sheets:
            b = s["box"]
            if b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3]:
                if best is None or (b[2] - b[0]) * (b[3] - b[1]) < (best["box"][2] - best["box"][0]) * (best["box"][3] - best["box"][1]):
                    best = s
        return best

    def resolve(self, item):
        """返回 (类型, 标注, 位置) 或 None。"""
        oid = item.get("object_id") or ""
        if oid in self.objs:
            return self.objs[oid]
        loc = item.get("location") or {}
        if oid == "building-elevator":
            row = self.ev_rows.get(loc.get("view"))
            marks = []
            if row:
                for g in row.get("groups", []):
                    if g.get("box"):
                        marks.append({"rect": g["box"]})
                for s in row.get("stairs_without_elevator", []) or []:
                    if s.get("x") is not None:
                        marks.append({"circle": [s["x"], s["y"], 1500]})
            if marks:
                return ("elev", marks, loc)
        if loc.get("x") is not None and loc.get("y") is not None:
            return ("point", [{"circle": [loc["x"], loc["y"], 800]}], loc)
        return None

    def spec(self, item):
        """检查项的定位参数：{"detail": {...}, "sheet": {...}} 或 {"error": 文字}。"""
        got = self.resolve(item)
        if got is None:
            return {"error": "该项没有可在图上标出的对象"}
        kind, marks, loc = got
        mb = _mark_box(marks)
        if mb is None:
            return {"error": "该项没有可在图上标出的对象"}
        k = self.k_of(loc if loc.get("view") else item.get("location"))
        base = CROP_MM.get(kind, 6000) * k
        cx, cy = (mb[0] + mb[2]) / 2, (mb[1] + mb[3]) / 2
        half_w = max(base, (mb[2] - mb[0]) * 1.3) / 2
        half_h = max(base, (mb[3] - mb[1]) * 1.3) / 2
        crop = [round(cx - half_w), round(cy - half_h), round(cx + half_w), round(cy + half_h)]
        sh = self.sheet_of((cx, cy))
        oid = item.get("object_id") or ""
        title = (loc.get("text") or (item.get("location") or {}).get("text") or "")
        if self.notes.get(oid):
            title = "；".join(x for x in (title, self.notes[oid]) if x)
        out = {"detail": {"figure_id": fig_id(oid, "detail"), "kind": "detail", "title": f"局部图：{item.get('item', '')}"
                          + (f"（{title}）" if title else ""), "bbox": crop, "marks": marks}}
        if sh is not None:
            name = " ".join(x for x in (sh.get("number"), sh.get("name")) if x) or f"图框 {sh['idx'] + 1}"
            out["sheet"] = {"figure_id": fig_id(oid, "sheet"), "kind": "sheet", "title": f"全图：{name}",
                            "bbox": list(sh["box"]), "sheet": sh["idx"], "marks": [{"rect": crop}]}
        else:
            out["sheet"] = {"figure_id": fig_id(oid, "sheet"), "kind": "sheet", "title": "全图（图中没有可识别的图框）",
                            "bbox": None, "sheet": None, "marks": [{"rect": crop}]}
        row = item.get("table_row")
        if row and row.get("y") is not None and not (loc.get("x") == row["x"] and loc.get("y") == row["y"]):   # 门窗表核对（V0.2.2）：同时给出门窗表中的这一行
            x, y = row["x"], row["y"]
            mark = {"rect": [x - 3000, y - 300, x + 6000, y + 300]}
            out["table"] = {"figure_id": fig_id(oid, "table"), "kind": "table", "title": f"局部图：{row.get('title') or '门窗表'} {item.get('code', '')} 行",
                            "bbox": [x - 5000, y - 2500, x + 8000, y + 2500], "marks": [mark]}
        return out


FIG_STATUSES = ("问题", "建议", "需核对")


def _apply(target, spec):
    if "error" in spec:
        target["figures"] = []
        target["figure_error"] = spec["error"]
    else:
        target["figures"] = [spec["detail"], spec["sheet"]] + ([spec["table"]] if spec.get("table") else [])
        target.pop("figure_error", None)


def attach_figures(result, analysis):
    """为检查项与问题清单（含合并项成员）记录定位参数（figures），不生成图片。url 由接口层补上。"""
    loc = Locator(analysis)
    cache = {}

    def spec_for(it):
        key = (it.get("object_id"), json.dumps(it.get("location") or {}, sort_keys=True, ensure_ascii=False))
        if key not in cache:
            cache[key] = loc.spec(it)
        return cache[key]
    for r in result.get("rules", []):
        for it in r.get("items", []):
            if it.get("status") in FIG_STATUSES:
                _apply(it, spec_for(it))
    for sec in ((result.get("consistency") or {}).get("sections") or []):     # 图纸一致性（10/30）
        for it in sec.get("items", []):
            if it.get("status") in FIG_STATUSES:
                _apply(it, spec_for(it))
    for iss in result.get("issues", []):
        for m in iss.get("members") or []:
            _apply(m, spec_for({**m, "status": iss["status"]}))
        if (iss.get("count") or 1) == 1:
            _apply(iss, spec_for(iss))
        else:
            iss["figures"] = []
            iss["figure_error"] = "合并项的定位图见 members[] 中各对象"
    return result


def all_figures(result):
    """result 中出现的每一份定位图参数（同一张图在检查项、问题清单与合并项成员中各有一份，逐份列出）。"""
    for r in result.get("rules", []) + list((result.get("consistency") or {}).get("sections") or []) + list((result.get("my_rules") or {}).get("rules") or []):
        for it in r.get("items", []):
            yield from it.get("figures") or []
    for iss in result.get("issues", []):
        yield from iss.get("figures") or []
        for m in iss.get("members") or []:
            yield from m.get("figures") or []


def figure_index(result):
    """result 中全部定位图参数：figure_id → 参数。"""
    out = {}

    def add(x):
        for f in x.get("figures") or []:
            out.setdefault(f["figure_id"], f)
    for r in result.get("rules", []) + list((result.get("consistency") or {}).get("sections") or []):
        for it in r.get("items", []):
            add(it)
    for iss in result.get("issues", []):
        add(iss)
        for m in iss.get("members") or []:
            add(m)
    return out
