# -*- coding: utf-8 -*-
"""疏散叠加图：原图淡色打底，标出公共空间、户门（圆点）、安全出口（菱形）、疏散路径（折线 + 距离），未识别项用品红色。"""
from xml.sax.saxutils import escape

from drawing import figures as F

INFERRED_FILL = "#ff9f1c"
CATEGORY_FILL = {"公共走道": "#7fc6ff", "电梯厅": "#b5e3ff", "门厅": "#b5e3ff", "前室": "#ffd27f", "合用前室": "#ffd27f", "消防电梯前室": "#ffb45f",
                 "楼梯间": "#b6e6a8", "电梯井": "#d9d9d9", "未命名公共区域": "#ffb3df"}
ALERT = "#d6007f"


def view_box(view, geom, margin=2500):
    pts = [p for s in view["spaces"] for p in s["outline"]] + [[d["x"], d["y"]] for d in view["unit_doors"] if d.get("x") is not None]
    if not pts and view.get("rooms_box"):      # 套内楼梯的低层住宅没有公共空间（D1、D3）：显示整张平面
        b = view["rooms_box"]
        pts = [[b[0], b[1]], [b[2], b[3]]]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


def render(view, geom, px=1600):
    box = view_box(view, geom)
    if box is None:
        return None
    body, _ = F._svg(geom, box, px, [], 0.0, 1.0)
    x0, y0, x1, y1 = box
    s = px / max(x1 - x0, y1 - y0)
    X = lambda v: round((v - x0) * s, 1)  # noqa: E731
    Y = lambda v: round((y1 - v) * s, 1)  # noqa: E731
    W, H = (x1 - x0) * s, (y1 - y0) * s
    r0 = min(7.0, max(4.0, 300 * s))
    o = [f'<defs><pattern id="inferred" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="10" height="10" fill="{INFERRED_FILL}" fill-opacity="0.18"/>'
         f'<rect width="4" height="10" fill="{INFERRED_FILL}" fill-opacity="0.65"/></pattern></defs>',
         f'<rect width="{W:.1f}" height="{H:.1f}" fill="#ffffff" opacity="0.72"/>']
    for sp in view["spaces"]:
        d = "M" + " ".join(f"{X(p[0])} {Y(p[1])}" for p in sp["outline"]) + "Z"
        if sp.get("inferred"):             # 补出的空间：橙色斜线，可信度为推测
            o.append(f'<path d="{d}" fill="url(#inferred)" stroke="{INFERRED_FILL}" stroke-width="1.2" stroke-dasharray="5 3"><title>{escape((sp["name"] or "") + " " + sp["category"] + "（推测）：" + sp.get("basis", ""))}</title></path>')
            continue
        o.append(f'<path d="{d}" fill="{CATEGORY_FILL.get(sp["category"], "#dddddd")}" fill-opacity="0.45" stroke="#555555" stroke-width="0.8"><title>{escape((sp["name"] or "") + " " + sp["category"])}</title></path>')
    for p in view["paths"]:
        if p["status"] != "已求出":
            continue
        d = "M" + " ".join(f"{X(q[0])} {Y(q[1])}" for q in p["points"])
        o.append(f'<path d="{d}" fill="none" stroke="#0040d0" stroke-width="2"/>')
        lab = p["points"][0]             # 距离标在户门旁，路径汇到同一出口时不会叠在一起
        o.append(f'<text x="{X(lab[0]) + r0 + 2}" y="{Y(lab[1]) - r0}" font-size="13" font-weight="bold" fill="#0040d0" font-family="sans-serif">{p["length_m"]:.1f} m</text>')
    bad = {p["door"] for p in view["paths"] if p["status"] != "已求出"}
    for d in view["unit_doors"]:
        if d.get("x") is None:
            continue
        col = ALERT if d["door"] in bad else "#0040d0"
        o.append(f'<circle cx="{X(d["x"])}" cy="{Y(d["y"])}" r="{r0:.1f}" fill="{col}"><title>{escape(d["unit"])}</title></circle>')
    for e in view["exits"]:
        if e.get("inner") or e.get("ground_stair"):
            continue
        cx, cy, r = X(e["x"]), Y(e["y"]), r0 * 1.6
        o.append(f'<path d="M{cx} {cy - r}L{cx + r} {cy}L{cx} {cy + r}L{cx - r} {cy}Z" fill="#e60000" stroke="#ffffff" stroke-width="1"><title>{escape(e["kind"])}</title></path>')
    legend = "蓝点 户门  红菱形 安全出口  蓝线 路径  橙色斜线 补出的空间（推测）" + ("  本层按首层：出口只取直通室外的门" if view.get("ground") else "")
    o.append(f'<text x="6" y="{H - 8:.1f}" font-size="12" fill="#333333" font-family="sans-serif">{escape(legend)}</text>')
    y = 16
    for u in view["unrecognized"][:12]:
        o.append(f'<text x="6" y="{y}" font-size="11" fill="{ALERT}" font-family="sans-serif">未识别（{escape(u["type"])}）：{escape(str(u["reason"])[:70])}</text>')
        y += 14
    return body + "".join(o) + "</svg>"
