# -*- coding: utf-8 -*-
"""平面功能格局图（前端打磨第二轮 11/08，P5）：结果页"功能格局"视图的底图。

与项目开发者核对平面模型时用的图同一种形式（drawing/plan/svg.py 的 render）：每个房间按类别着色、标房间名与面积，
确定 / 推测 / AI 推测 / 需核对 / 未识别用不同线型与底色区分，门画连接两侧房间的短线；
图例项与原图一致（svg.legend_items），随接口 plan_views[].legend 给出，由前端画在图区左上角（缩放、滚动时不移走、不遮挡房间）。

数据来源只有任务目录里已有的两份文件，不重新读图、不改变任何判定：
- 读图明细 analysis.json 的 plan.views（平面模型精简结果：房间轮廓、名称状态、门两侧取样点、并入的外墙窄条）；
- geometry.json.gz（原图线条，作淡色底图）。
图幅与审图批注页一致（同一图名时取批注页的范围与尺寸），前端两张图共用同一套缩放与图名切换。

前端打磨第三轮 Q3（11/08）：底色加深（svg.render strong=True）；房间名与面积不画进图里，随接口 plan_views[].labels 给出（页面坐标），
由前端按屏幕字号叠加（缩小显示时仍可读）；图例移到图外（工具栏）。缓存文件名换代（plan3-），旧缓存不再使用。
"""
import hashlib
import math

from shapely.geometry import Polygon

from drawing.plan.model import CONFIRMED, GUESSED, NOT_ROOM, UNKNOWN
from drawing.plan.svg import LABEL_COLOR, ROOM_TAG, UNKNOWN_LABEL_COLOR, legend_items, render

PAGE_PX = 1400                      # 与 drawing/revise/export.py 的批注页同一宽度基准
PAD_RATIO = 0.03                    # 没有批注页的平面：视图范围外扩 3%（与批注页的做法一致）
MAX_BYTES = 1_500_000               # 与定位图同一上限；超出时逐步去掉底图中的短线
SURE = {CONFIRMED, "推测（可信度高）"}
PLACEHOLDER_TITLE = "（全图，未识别视图图名）"


def plan_id(view):
    return f"v{int(view['index'])}"


def view_extent(view):
    xs, ys = [], []
    for r in view.get("rooms", []):
        xs += [p[0] for p in r.get("outline") or []]
        ys += [p[1] for p in r.get("outline") or []]
    for s in view.get("wall_segs") or []:
        xs += [s[0], s[2]]
        ys += [s[1], s[3]]
    return [min(xs), min(ys), max(xs), max(ys)] if xs else None


def _padded(ext):
    x0, y0, x1, y1 = ext
    pad = max(x1 - x0, y1 - y0, 1000) * PAD_RATIO
    return [round(x0 - pad), round(y0 - pad), round(x1 + pad), round(y1 + pad)]


def frame_of(view, pages):
    """→ (图幅 [x0, y0, x1, y1], 对应的批注页或 None)。同一图名有批注页时用批注页的范围（两张图位置一致）。"""
    pg = next((p for p in pages if p.get("title") == view.get("title") and p.get("box")), None)
    if pg is not None:
        return list(pg["box"]), pg
    ext = view_extent(view)
    return (_padded(ext) if ext else None), None


def size_of(box):
    x0, y0, x1, y1 = box
    s = PAGE_PX / max(x1 - x0, y1 - y0, 1.0)
    return round((x1 - x0) * s, 1), round((y1 - y0) * s, 1)


def room_labels(view, box):
    """房间名与面积（页面坐标，与功能格局图同一换算）：[{x, y, name, tag, area, color}]。位置取房间的代表点（与 svg.render 相同）。"""
    w, _ = size_of(box)
    k = w / max(box[2] - box[0], 1.0)
    out = []
    for r in view.get("rooms", []):
        if len(r.get("outline") or []) < 3:
            continue
        poly = Polygon(r["outline"]).buffer(0)
        if poly.is_empty:
            continue
        rp = poly.representative_point()
        if not (box[0] <= rp.x <= box[2] and box[1] <= rp.y <= box[3]):
            continue
        st = r.get("name_status") or UNKNOWN
        out.append({"x": round((rp.x - box[0]) * k, 1), "y": round((box[3] - rp.y) * k, 1), "name": r.get("name") or "未识别", "tag": ROOM_TAG.get(st, ""),
                    "area": f"{r['area_m2']} m²" if r.get("area_m2") is not None else "", "color": LABEL_COLOR.get(st, UNKNOWN_LABEL_COLOR)})
    return out


def views_payload(analysis, pages, url_of):
    """读图明细中的各张平面 → [{plan_id, title, floors, status, reason, page_id, width, height, url}]。
    url_of(plan_id, box) 给出取图地址；没有建出平面模型的平面 url 为 None，前端显示原因。"""
    out = []
    for v in ((analysis or {}).get("plan") or {}).get("views", []):
        box, pg = frame_of(v, pages)
        ok = v.get("status") == "可处理" and box is not None and bool(v.get("rooms"))
        w, h = size_of(box) if box else (None, None)
        title = v.get("title") or ""
        out.append({"plan_id": plan_id(v), "title": title, "title_known": title != PLACEHOLDER_TITLE, "floors": v.get("floors") or [],
                    "status": v.get("status") or "", "reason": v.get("reason") or "", "page_id": pg["page_id"] if pg else None,
                    "width": w, "height": h, "url": url_of(plan_id(v), box) if ok else None,
                    "legend": [{"color": c, "text": t} for c, t in legend_items({"rooms": [(None, r) for r in v.get("rooms", [])]})] if ok else [],
                    "labels": room_labels(v, box) if ok else []})
    return out


def box_key(box):
    return hashlib.sha1(",".join(str(round(x)) for x in box).encode()).hexdigest()[:8]


def door_status(d, by_room):
    """门的识别状态（与平面模型 model.py 的门结论同一口径）：任一侧未识别 → 未识别；任一侧为推测 → 推测；否则确定。
    精简结果里房间的名称状态已含 AI 合成（推测（可信度高）视同确定，AI 推测 / 需核对视同推测）。"""
    sides = d.get("sides") or []
    if len(sides) < 2:
        return UNKNOWN
    st = []
    for sd in sides:
        rid = sd.get("room")
        if not rid:
            st.append(UNKNOWN)
        elif rid in NOT_ROOM:
            st.append(CONFIRMED if sd.get("confidence") == "高" else GUESSED)
        else:
            ns = (by_room.get(rid) or {}).get("name_status")
            st.append(UNKNOWN if ns in (None, UNKNOWN) else CONFIRMED if ns in SURE else GUESSED)
    return UNKNOWN if UNKNOWN in st else GUESSED if GUESSED in st else CONFIRMED


def _bg(geom, box, k, min_px):
    """原图线条（直线、多段线、圆弧）→ 底图线段；短于 min_px 像素的不画。"""
    segs = []
    lim = (min_px / k) ** 2
    for kind, r, _ in geom.query(box):
        if kind == "L":
            pts = r[1:]
            pp = [(pts[i], pts[i + 1]) for i in range(0, len(pts) - 1, 2)]
        elif kind == "A":
            _, cx, cy, rad, a0, a1 = r
            if a1 <= a0:
                a1 += 360
            n = max(4, int((a1 - a0) / 15) + 1)
            pp = [(cx + rad * math.cos(math.radians(a0 + (a1 - a0) * i / n)), cy + rad * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]
        else:
            continue
        for a, b in zip(pp, pp[1:]):
            if (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 >= lim:
                segs.append((a, b))
    return segs


def drawing_of(view, geom, box, min_px=0.5):
    """精简结果 + 原图线条 → svg.render 所需的绘图数据（单个视图）。"""
    rooms = []
    for r in view.get("rooms", []):
        if len(r.get("outline") or []) < 3:
            continue
        poly = Polygon(r["outline"]).buffer(0)
        if poly.is_empty:
            continue
        rooms.append((poly, {"id": r.get("id") or "", "name": r.get("name"), "name_status": r.get("name_status") or UNKNOWN, "area_m2": r.get("area_m2")}))
    by_room = {r["id"]: r for r in view.get("rooms", [])}
    doors = []
    for d in view.get("doors", []):
        pts = d.get("side_pts") or []
        if len(pts) == 2:
            doors.append(({"id": d.get("id"), "status": door_status(d, by_room)}, [tuple(pts[0]), tuple(pts[1])]))
    strips = [Polygon(o) for r in view.get("rooms", []) for o in (r.get("strip_outlines") or []) if len(o) >= 3]
    w, _ = size_of(box)
    k = w / max(box[2] - box[0], 1.0)
    return {"title": view.get("title") or "", "bounds": tuple(box), "bg": _bg(geom, box, k, min_px) if geom is not None else [],
            "rooms": rooms, "doors": doors, "strips": strips}


def render_view(view, geom, box, path):
    """绘制一张平面的功能格局图到 path；超出大小上限时逐步去掉底图短线。返回 SVG 文本。"""
    w, _ = size_of(box)
    for min_px in (0.5, 1.5, 3.0, 6.0, 1e9):
        dr = drawing_of(view, geom, box, min_px)
        render(dr, view, path, width_px=w, margin=0, legend=False, strong=True, labels=False)
        with open(path, encoding="utf-8") as f:
            svg = f.read()
        if len(svg.encode("utf-8")) <= MAX_BYTES:
            return svg
    return svg
