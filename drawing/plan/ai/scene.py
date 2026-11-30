# -*- coding: utf-8 -*-
"""给 AI 的输入：从平面模型与读图数据整理每个房间的文字特征（A），并渲染房间局部图（B）。

只读调用平面模型（drawing.plan.model.build_plan）与读图层，不改变它们的输出。
盲测（blind=True）时去掉房间名文字：A 的特征中不含任何房间名词表命中的文字，B 的局部图中不画这些文字；其他标注保留。
"""
import json
import math
import re
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box

from drawing.model import apply, vec_len
from drawing.plan import layers as L
from drawing.plan.ai.categories import config
from drawing.plan.census import norm_kind, segs_of, walk_eff
from drawing.plan.model import build_plan, rules, text_center
from drawing.reader import read_dwg
from drawing.world import build_world

# 门窗编号与门窗块内的文字（M0921、C1515、FM甲1022、900门、LC2418 等）：局部图中不画
DW_LABEL = re.compile(r"^(?:[A-Z]{0,3}(?:M|C|MC|LC|TC|PC|GC|BYC)[甲乙丙]?[-_]?\d{3,5}[a-zA-Z']?|\d{3,4}[门窗](?:\d+)?|[A-Z]?[甲乙丙]?FM\S*)$")
DIRS = ["东", "东北", "北", "西北", "西", "西南", "南", "东南"]


def _dir(c, p):
    ang = math.degrees(math.atan2(p[1] - c[1], p[0] - c[0])) % 360
    return DIRS[int(((ang + 22.5) % 360) // 45)]


class Scene:
    """一份图纸的平面模型与读图数据（按图元类别分好，带空间索引）。"""

    def __init__(self, path, code, rr=None, model=None, drawings=None):
        """rr / model / drawings：图纸检查流程中已有的读图与平面模型结果（V0.4），给出时不重复读图。"""
        self.path, self.code = (Path(path) if path else None), code
        self.model, self.drawings = (model, drawings) if model is not None else build_plan(path, code)
        rr = rr or read_dwg(path)
        doc = rr.doc
        cfg = rules()
        kinds, dw, rt = defaultdict(Counter), Counter(), Counter()
        items = []
        for e, m, lay, depth, in_dw in walk_eff(doc, with_dw=True):
            if e.kind in ("BLOCK", "ENDBLK", "SEQEND") or e.kind.startswith("VERTEX"):
                continue
            kinds[lay][norm_kind(e.kind)] += 1
            if e.kind in ("INSERT", "MINSERT") and L.is_door_window_block(e.name):
                dw[lay] += 1
            if e.kind in ("TEXT", "MTEXT") and e.text and L.is_room_name(e.text):
                rt[lay] += 1
            items.append((e, m, lay, in_dw))
        small = {lay: L.classify(lay, kinds[lay], dw[lay], rt[lay])[1] for lay in kinds}
        self.segs, self.texts, self.blocks, self.dims = [], [], [], []
        for e, m, lay, in_dw in items:
            sm = small[lay]
            k = e.kind
            if k in ("TEXT", "MTEXT"):
                if not e.text or e.text_status not in ("ok", "merged") or not e.p:
                    continue
                s = re.sub(r"\s+", "", e.text)
                c = text_center(e, m) or apply(m, e.p)
                if c and s:
                    is_name = L.is_room_name(s) and not cfg["_name_ex"].search(s)
                    self.texts.append((c, s, lay, sm, is_name, abs(e.height or 0), in_dw or bool(DW_LABEL.match(s))))
                continue
            if k.startswith("DIMENSION") and e.p:
                c = apply(m, e.p)
                val = re.sub(r"\s+", "", e.text or "") or (f"{e.measurement:.0f}" if e.measurement else "")
                if c and val and val != "<>":
                    self.dims.append((c, val))
                elif c and e.measurement:
                    self.dims.append((c, f"{e.measurement:.0f}"))
                continue
            if k in ("INSERT", "MINSERT"):
                if e.name and not L.is_door_window_block(e.name) and e.p:
                    c = apply(m, e.p)
                    if c:
                        self.blocks.append((c, L.split_xref(e.name)[1], lay, sm))   # 去掉绑定参照前缀（如"B1户型卧室平面图$0$"）
                continue
            if k == "ARC" and e.radius and e.points and abs(e.radius) < 5000:
                a0, a1 = e.points[0]
                if a1 < a0:
                    a1 += 2 * math.pi
                n = max(4, int((a1 - a0) / (math.pi / 12)))
                pts = [apply(m, (e.p[0] + e.radius * math.cos(a0 + (a1 - a0) * i / n), e.p[1] + e.radius * math.sin(a0 + (a1 - a0) * i / n)))
                       for i in range(n + 1)]
                self.segs.extend(((a, b), lay, sm, in_dw) for a, b in zip(pts, pts[1:]) if a and b)
                continue
            self.segs.extend((s_, lay, sm, in_dw) for s_ in segs_of(e, m))
        self.seg_idx = STRtree([LineString(s[0]) for s in self.segs]) if self.segs else None
        self.text_idx = STRtree([Point(t[0]) for t in self.texts]) if self.texts else None
        self.block_idx = STRtree([Point(b[0]) for b in self.blocks]) if self.blocks else None
        self.dim_idx = STRtree([Point(d[0]) for d in self.dims]) if self.dims else None
        world = build_world(doc)
        self.windows = []
        for w in world.windows:
            if w.p and w.m is not None:
                self.windows.append((tuple(w.p), round(vec_len(w.m, (1.0, 0.0)))))
        self.win_idx = STRtree([Point(w[0]) for w in self.windows]) if self.windows else None
        # 房间与门
        self.rooms, self.views = {}, {}
        for v in self.model.get("views", []):
            for r in v["rooms"]:
                rid = f"{code}-{r['id']}"
                self.rooms[rid] = r
                self.views[rid] = v
        self.polys = {rid: Polygon(r["outline"]) for rid, r in self.rooms.items()}

    # ------------------------------------------------------------ A：文字特征
    def features(self, rid, blind=True):
        r, v, poly = self.rooms[rid], self.views[rid], self.polys[rid]
        inner = poly.buffer(-25)
        c = poly.centroid
        mrr = poly.minimum_rotated_rectangle
        xs = list(mrr.exterior.coords)
        e1, e2 = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
        doors = {d["id"]: d for d in v["doors"]}
        out_doors, adj = [], {}
        for did in r.get("doors", []):
            d = doors.get(did)
            if not d:
                continue
            other = [sd.get("room") for sd in d.get("sides", []) if sd.get("room") != r["id"]]
            to = other[0] if other else None
            to_txt = {"室外": "室外", "柜体": "柜体 / 检修口"}.get(to) or (f"{self.code}-{to}" if to else "未围合区域（未识别）")
            out_doors.append({"宽_mm": d["width_mm"], "方位": _dir((c.x, c.y), (d["x"], d["y"])), "通向": to_txt})
            if to and to not in ("室外", "柜体"):
                adj[f"{self.code}-{to}"] = "门"
        wins = []
        if self.win_idx is not None:
            for j in self.win_idx.query(poly.buffer(400)):
                p, w = self.windows[int(j)]
                if poly.distance(Point(p)) <= 400:
                    wins.append({"宽_mm": w, "方位": _dir((c.x, c.y), p)})
        wins.sort(key=lambda x: (x["方位"], x["宽_mm"]))
        for oid, op in self.polys.items():
            if oid != rid and self.views[oid] is v and oid not in adj and poly.distance(op) <= 450:
                adj[oid] = "墙"
        neighbors = [{"编号": k, "面积_m2": self.rooms[k]["area_m2"], "相隔": adj[k]} for k in sorted(adj)]
        blocks = Counter(self.blocks[int(j)][1] for j in self.block_idx.query(inner, predicate="contains")) if self.block_idx is not None else Counter()
        texts = []
        if self.text_idx is not None:
            for j in sorted(int(x) for x in self.text_idx.query(inner, predicate="contains")):
                p, s, lay, sm, is_name, h, dw = self.texts[j]
                if blind and is_name:
                    continue
                texts.append(s)
        dims = sorted(self.dims[int(j)][1] for j in self.dim_idx.query(inner, predicate="contains")) if self.dim_idx is not None else []
        lines = Counter()
        if self.seg_idx is not None:
            for j in self.seg_idx.query(inner, predicate="contains"):
                (a, b), lay, sm, in_dw = self.segs[int(j)]
                if sm not in ("墙", "门窗", "柱") and not in_dw:
                    lines[L.split_xref(lay)[1]] += 1
        feat = {
            "房间编号": rid,
            "面积_m2": r["area_m2"],
            "外接矩形_m": [round(max(e1, e2) / 1000, 2), round(min(e1, e2) / 1000, 2)],
            "规整度": round(poly.area / mrr.area, 2) if mrr.area else None,
            "门": out_doors,
            "窗": wins,
            "相邻房间": neighbors,
            "面内图块": [f"{n}×{k}" if k > 1 else n for n, k in sorted(blocks.items())],
            "面内文字": sorted(set(texts)),
            "面内尺寸标注": dims[:20],
            "面内线条图层": {k: n for k, n in sorted(lines.items(), key=lambda x: (-x[1], x[0]))[:12]},
        }
        return feat

    def evidence(self, rid, region=None):
        """依据核对用：该房间（或给定范围 region，如局部图图幅）读图数据中的块名、文字（含房间名）、尺寸标注、各类图层图元数量。"""
        poly = self.polys[rid] if region is None else region
        inner = poly.buffer(-25)
        blocks = [self.blocks[int(j)] for j in self.block_idx.query(inner, predicate="contains")] if self.block_idx is not None else []
        texts = [self.texts[int(j)] for j in self.text_idx.query(inner, predicate="contains")] if self.text_idx is not None else []
        dims = [self.dims[int(j)][1] for j in self.dim_idx.query(inner, predicate="contains")] if self.dim_idx is not None else []
        cls, seg_layers = Counter(), set()
        if self.seg_idx is not None:
            for j in self.seg_idx.query(inner, predicate="contains"):
                _, lay, sm, in_dw = self.segs[int(j)]
                cls[sm] += 1
                seg_layers.add(L.split_xref(lay)[1])
        for _, _, _, sm in blocks:
            cls[sm] += 1
        return {"blocks": [b[1] for b in blocks], "block_layers": [b[2] for b in blocks], "texts": [t[1] for t in texts],
                "dims": dims, "classes": dict(cls),
                "layers": sorted({L.split_xref(t[2])[1] for t in texts} | {L.split_xref(b[2])[1] for b in blocks} | seg_layers)}

    # ------------------------------------------------------------ B：局部图
    def render_svg(self, rid, path, blind=True, highlight_color="#e00000"):
        rc = config()["render"]
        poly = self.polys[rid]
        W = rc["canvas_px"]
        k = 1.0 / rc["mm_per_px"]
        bx = poly.bounds
        need = max(bx[2] - bx[0], bx[3] - bx[1]) + 2 * rc["margin_mm"]
        if need * k > W:
            k = W / need
        c = poly.centroid
        half = W / k / 2
        x0, y0, x1, y1 = c.x - half, c.y - half, c.x + half, c.y + half

        def X(x):
            return round((x - x0) * k, 1)

        def Y(y):
            return round((y1 - y) * k, 1)

        style = {"墙": ("#000000", 1.8), "柱": ("#000000", 1.8), "门窗": ("#1f5fbf", 1.1), "家具": ("#1a8a3a", 0.9),
                 "洁具": ("#1a8a3a", 0.9), "楼梯": ("#7b2cbf", 0.9), "电梯": ("#7b2cbf", 0.9)}
        B = box(x0, y0, x1, y1)
        paths = defaultdict(list)
        if self.seg_idx is not None:
            for j in sorted(int(x) for x in self.seg_idx.query(B)):
                (a, b), lay, sm, in_dw = self.segs[j]
                key = "门窗" if in_dw else sm
                col, w = style.get(key, ("#9a9a9a", 0.6))
                paths[(col, w)].append(f"M{X(a[0])} {Y(a[1])}L{X(b[0])} {Y(b[1])}")
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {W}" width="{W}" height="{W}" font-family="WenQuanYi Zen Hei, sans-serif">',
               f'<rect width="{W}" height="{W}" fill="#ffffff"/>']
        for (col, w), ds in sorted(paths.items(), key=lambda x: x[0][1]):
            out.append(f'<path d="{"".join(ds)}" stroke="{col}" stroke-width="{w}" fill="none"/>')
        d = "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in poly.exterior.coords) + "Z"
        out.append(f'<path d="{d}" fill="{highlight_color}" fill-opacity="0.06" stroke="{highlight_color}" stroke-width="4"/>')
        if self.text_idx is not None:
            for j in sorted(int(x) for x in self.text_idx.query(B)):
                p, s, lay, sm, is_name, h, dw = self.texts[j]
                if (blind and is_name) or dw:
                    continue                                    # 第四轮：门窗编号一类的密集小字不画，以免干扰视觉模型读字
                fs = max(9, min(18, round((h or 250) * k * 1.0)))
                out.append(f'<text x="{X(p[0])}" y="{Y(p[1])}" font-size="{fs}" fill="#444444" text-anchor="middle" '
                           f'dominant-baseline="middle">{escape(s[:24])}</text>')
        bar = 1000 * k                                  # 1 m 比例尺
        out.append(f'<path d="M20 {W - 24}h{bar:.1f}" stroke="#000" stroke-width="3"/><text x="20" y="{W - 32}" font-size="14">1 m</text>')
        out.append(f'<text x="{W - 12}" y="{W - 12}" font-size="12" fill="#666" text-anchor="end">比例 1 像素 = {1 / k:.0f} mm</text>')
        out.append("</svg>")
        Path(path).write_text("\n".join(out), encoding="utf-8")
        return {"mm_per_px": round(1 / k, 2), "crop": [round(x0), round(y0), round(x1), round(y1)]}


def svg_to_png(pairs):
    """[(svg 路径, png 路径)] → 用 PyMuPDF 渲染为 PNG（V0.4 替代 Chromium：部署镜像已有这个依赖，体积不增加；中文用内置字体）。"""
    import pymupdf
    for a, b in pairs:
        with pymupdf.open("svg", Path(a).read_bytes()) as doc:
            doc[0].get_pixmap(alpha=False).save(str(b))
