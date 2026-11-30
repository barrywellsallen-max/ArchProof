# -*- coding: utf-8 -*-
"""平面模型叠加图（SVG）：原图线条淡色作底；房间按颜色填充并标名称与面积；门画连接两侧房间的短线；
未识别的房间与门用醒目的红色标出，推测结果用橙色虚线并标“推测”。"""
import re
from html import escape

from shapely.geometry import box

COLORS = ["#8ecae6", "#a8dadc", "#b5e48c", "#ffd6a5", "#cdb4db", "#bde0fe", "#caffbf", "#fdffb6", "#ffc6ff", "#d8e2dc"]
STATUS_DOOR = {"确定": "#2a9d8f", "推测": "#f4a261", "未识别": "#e63946"}


def legend_items(drawing):
    """图例：[(颜色, 文字)]。"""
    lg = [("#3a6ea5", "房间（确定）"), ("#f4a261", "房间 / 门（推测）"), ("#e63946", "未识别"), ("#2a9d8f", "门（确定）")]
    if "names_outside" in drawing:              # 结果页的功能格局图（drawing/plan/layout.py）没有这项数据，不列
        lg.append(("#9d0208", "× 未归属的房间名"))
    if any(r["name_status"] in ("AI 推测", "需核对") for _, r in drawing["rooms"]):
        lg += [("#7b2cbf", "房间（AI 推测）"), ("#e09f3e", "房间（需核对）")]
    return lg


# 前端打磨第三轮 Q3（11/08）：结果页功能格局图的底色加深（strong=True）；房间名与面积不画进图里（labels=False），由前端按屏幕字号叠加
ROOM_TAG = {"推测": "（推测）", "推测（可信度高）": "（推测，三方一致）", "AI 推测": "（AI 推测）", "需核对": "（需核对）"}
LABEL_COLOR = {"确定": "#1d3557", "推测": "#9c4a00", "推测（可信度高）": "#9c4a00", "AI 推测": "#5a189a", "需核对": "#8a5a00"}
UNKNOWN_LABEL_COLOR = "#c1121f"
STRONG_COLORS = ["#5fa8d3", "#6cc3c0", "#8fcf5f", "#f6b26b", "#b48ec9", "#86b9f0", "#7fd890", "#e8d55a", "#e58fe0", "#a9bcb0"]


def render(drawing, view, path, crop=None, highlight=None, width_px=1600, margin=1500, show_mass=False, hide_area=False, legend=True, strong=False, labels=True):
    """drawing：build_plan 返回的绘图数据（单个视图）；view：同一视图的 JSON 结果；crop：(x0, y0, x1, y1) 只画该范围。
    hide_area=True：房间标签不写面积（面积抽查表用，避免确认前看到系统面积，10/29）。
    legend=False：不画图例（结果页功能格局图的图例由前端画在工具栏，图例项见 legend_items）。
    strong=True：底色加深（结果页功能格局图，缩小显示时仍能分清类别）；labels=False：不画房间名与面积（由前端按屏幕字号叠加，见 layout.room_labels）。"""
    if drawing.get("bounds") is None:
        return False
    x0, y0, x1, y1 = crop or drawing["bounds"]
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    w, h = max(x1 - x0, 1), max(y1 - y0, 1)
    k = width_px / w
    H = round(h * k)

    def X(x):
        return round((x - x0) * k, 1)

    def Y(y):
        return round((y1 - y) * k, 1)

    def inside(a, b):
        return not (max(a[0], b[0]) < x0 or min(a[0], b[0]) > x1 or max(a[1], b[1]) < y0 or min(a[1], b[1]) > y1)

    fs = max(10, round(min(width_px, H) / 60)) if crop is None else 14
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width_px} {H}" width="{width_px}" height="{H}" '
           f'font-family="sans-serif">', f'<rect width="{width_px}" height="{H}" fill="#ffffff"/>']
    # 底图
    path_d = [f"M{X(a[0])} {Y(a[1])}L{X(b[0])} {Y(b[1])}" for a, b in drawing["bg"] if inside(a, b)]
    if path_d:
        out.append(f'<path d="{"".join(path_d)}" stroke="#c8c8c8" stroke-width="0.6" fill="none"/>')
    if show_mass and drawing.get("mass") is not None:       # 调试用：合并后的墙体
        d = ""
        for g in getattr(drawing["mass"], "geoms", [drawing["mass"]]):
            for ring in [g.exterior] + list(g.interiors):
                d += "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in ring.coords) + "Z"
        out.append(f'<path d="{d}" fill-rule="evenodd" fill="#457b9d" fill-opacity="0.35" stroke="none"/>')
    # 房间
    room_labels = []
    palette = STRONG_COLORS if strong else COLORS
    op = (lambda a, b: b) if strong else (lambda a, b: a)        # 底色不透明度：常规 / 加深
    for i, (poly, r) in enumerate(drawing["rooms"]):
        bx = poly.bounds
        if bx[2] < x0 or bx[0] > x1 or bx[3] < y0 or bx[1] > y1:
            continue
        st = r["name_status"]
        geoms = getattr(poly, "geoms", [poly])
        d = ""
        for g in geoms:
            for ring in [g.exterior] + list(g.interiors):
                pts = list(ring.coords)
                d += "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in pts) + "Z"
        if st == "确定":
            style = f'fill="{palette[i % len(palette)]}" fill-opacity="{op(0.55, 0.8)}" stroke="#3a6ea5" stroke-width="1.2"'
        elif st == "推测" or st == "推测（可信度高）":
            style = f'fill="{op("#ffe8cc", "#ffc58a")}" fill-opacity="{op(0.7, 0.85)}" stroke="#f4a261" stroke-width="1.6" stroke-dasharray="6 3"'
        elif st == "AI 推测":                     # 第三轮 AI 辅助识别实验：AI 推测用单独颜色
            style = f'fill="{op("#e0c3fc", "#c99bf5")}" fill-opacity="{op(0.7, 0.85)}" stroke="#7b2cbf" stroke-width="1.8" stroke-dasharray="6 3"'
        elif st == "需核对":
            style = f'fill="{op("#fff3b0", "#ffe066")}" fill-opacity="{op(0.8, 0.9)}" stroke="#e09f3e" stroke-width="2.4"'
        else:
            style = f'fill="{op("#ffccd5", "#ff9fb0")}" fill-opacity="{op(0.75, 0.85)}" stroke="#e63946" stroke-width="2.4"'
        if highlight and r["id"] in highlight:     # 高亮房间：红色粗边框（原写法重复 stroke-width 属性，独立打开 SVG 时报错，10/29 改）
            style = re.sub(r'stroke="[^"]*" stroke-width="[^"]*"', 'stroke="#d00000" stroke-width="4"', style)
        out.append(f'<path d="{d}" fill-rule="evenodd" {style}/>')
        shown = poly.intersection(box(x0, y0, x1, y1)) if crop else poly     # 局部图：标签放在房间与图幅的重叠部分
        rp = (shown if not shown.is_empty else poly).representative_point()
        name = r.get("name") or "未识别"
        tag = ROOM_TAG.get(st, "")
        room_labels.append((X(rp.x), Y(rp.y), f"{name}{tag}", r["id"][-4:] if hide_area else f"{r['area_m2']}㎡ {r['id'][-4:]}", st))
    # 飘窗：与所属房间同色、虚线框，标“飘窗”
    color_of = {r["id"]: palette[i % len(palette)] for i, (_, r) in enumerate(drawing["rooms"])}
    for poly, rid in drawing.get("bays", []):
        bx = poly.bounds
        if bx[2] < x0 or bx[0] > x1 or bx[3] < y0 or bx[1] > y1:
            continue
        d = "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in poly.exterior.coords) + "Z"
        out.append(f'<path d="{d}" fill="{color_of.get(rid, "#cccccc")}" fill-opacity="0.35" stroke="#3a6ea5" stroke-width="1" stroke-dasharray="3 2"/>')
        rp = poly.representative_point()
        out.append(f'<text x="{X(rp.x)}" y="{Y(rp.y) + fs * 0.3:.1f}" font-size="{fs * 0.7:.0f}" fill="#1d3557" text-anchor="middle">飘窗</text>')
    # 并入房间的外墙窄条（第三轮）：房间填充已含窄条，这里只画虚线边界并标“窄条”
    for poly in drawing.get("strips", []):
        bx = poly.bounds
        if bx[2] < x0 or bx[0] > x1 or bx[3] < y0 or bx[1] > y1:
            continue
        d = "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in poly.exterior.coords) + "Z"
        out.append(f'<path d="{d}" fill="none" stroke="#1d3557" stroke-width="0.8" stroke-dasharray="2 2"/>')
        rp = poly.representative_point()
        out.append(f'<text x="{X(rp.x)}" y="{Y(rp.y) + fs * 0.25:.1f}" font-size="{fs * 0.55:.0f}" fill="#1d3557" text-anchor="middle">窄条</text>')
    # 非房间小块：灰色
    for poly in drawing.get("non_rooms", []):
        bx = poly.bounds
        if bx[2] < x0 or bx[0] > x1 or bx[3] < y0 or bx[1] > y1:
            continue
        d = "M" + "L".join(f"{X(x)} {Y(y)}" for x, y in poly.exterior.coords) + "Z"
        out.append(f'<path d="{d}" fill="#bdbdbd" fill-opacity="0.5" stroke="#888" stroke-width="0.8"/>')
    # 门
    for rec, pts in drawing["doors"]:
        if not pts:
            continue
        a, b = pts
        if not inside(a, b):
            continue
        col = STATUS_DOOR.get(rec["status"], "#e63946")
        hl = bool(highlight and rec["id"] in highlight)
        op = "" if not highlight or hl else ' opacity="0.35"'
        if hl:                                   # 局部图中要核对的门：深红粗线 + 圆圈
            col = "#7b2cbf"
            mx, my = (X(a[0]) + X(b[0])) / 2, (Y(a[1]) + Y(b[1])) / 2
            out.append(f'<circle cx="{mx:.1f}" cy="{my:.1f}" r="26" fill="none" stroke="{col}" stroke-width="3"/>')
        sw = 5 if hl else 2.4
        out.append(f'<line x1="{X(a[0])}" y1="{Y(a[1])}" x2="{X(b[0])}" y2="{Y(b[1])}" stroke="{col}" stroke-width="{sw}"{op}/>')
        for p in (a, b):
            out.append(f'<circle cx="{X(p[0])}" cy="{Y(p[1])}" r="{3 if crop is None else 5}" fill="{col}"{op}/>')
    # 未归属的房间名
    for nm in drawing.get("names_outside", []):
        if x0 <= nm["x"] <= x1 and y0 <= nm["y"] <= y1:
            out.append(f'<text x="{X(nm["x"])}" y="{Y(nm["y"])}" font-size="{fs * 0.8:.0f}" fill="#9d0208" text-anchor="middle">'
                       f'×{escape(nm["name"])}</text>')
    for x, y, t1, t2, st in (room_labels if labels else []):
        col = LABEL_COLOR.get(st, UNKNOWN_LABEL_COLOR)
        out.append(f'<text x="{x}" y="{y}" font-size="{fs}" fill="{col}" text-anchor="middle" font-weight="bold">{escape(t1)}</text>')
        out.append(f'<text x="{x}" y="{y + fs * 1.1:.1f}" font-size="{fs * 0.75:.0f}" fill="{col}" text-anchor="middle">{escape(t2)}</text>')
    if crop is not None:                         # 局部图：只标图名，不画图例
        out.append(f'<rect x="4" y="4" width="{min(width_px - 8, 14 * len(drawing["title"]) + 16)}" height="24" fill="#ffffff" fill-opacity="0.85"/>'
                   f'<text x="12" y="21" font-size="14" fill="#333">{escape(drawing["title"])}</text>')
        out.append("</svg>")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        return True
    if not legend:                              # 结果页的功能格局图：图例由前端画在图区左上角（drawing/plan/layout.py）
        out.append("</svg>")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        return True
    # 图例
    lg = legend_items(drawing)
    ly = 10
    out.append(f'<rect x="8" y="6" width="220" height="{len(lg) * 20 + 30}" fill="#ffffff" fill-opacity="0.9" stroke="#999"/>')
    out.append(f'<text x="16" y="{ly + 14}" font-size="13" font-weight="bold">{escape(drawing["title"])[:24]}</text>')
    for i, (c, t) in enumerate(lg):
        yy = ly + 34 + i * 20
        out.append(f'<rect x="16" y="{yy - 10}" width="14" height="10" fill="{c}"/><text x="36" y="{yy}" font-size="12">{escape(t)}</text>')
    out.append("</svg>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    return True
