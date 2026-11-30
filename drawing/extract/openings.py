# -*- coding: utf-8 -*-
"""门块所在墙洞的宽度（V0.2.5）：门洞两侧墙线端点之间、沿门方向的距离。

天正 T3 的墙是普通线条，门块放大或缩小后墙线不会跟着变，所以门块宽度不一定等于实际洞口（CAD 改图实验 X1b）。
量法（参数见 door_opening.json）：门块 X 轴为门的方向，局部原点为门洞中心；门的左右两侧各找一条洞口边界，
- 优先取"封口线"：与门垂直、跨过门中线的墙 / 柱线段，取离门中心最近的一条；
- 没有封口线时取平行墙线的端点：门中线两侧的墙面各有一个端点，且相差不超过 both_faces_tol_mm；
- 门方向 ±(门块半宽 + search_beyond_mm) 以内找不到边界、离门中线最近的墙线（首尾相接后）穿过门中心、或量得的宽度小于门块的 min_ratio，就是量不出。
量不出时 width_mm 为 None，status 写明原因，R4 维持按门块宽度判定。
"""
import json
import math
from pathlib import Path

CFG = json.loads((Path(__file__).with_name("door_opening.json")).read_text(encoding="utf-8"))


def _scan(ins, wall_index, width, cfg):
    """门附近的墙线 → (封口线的 t 列表, {墙面所在侧: [(t0, t1, 距门中线)]})。t 为沿门方向的坐标（门中心为 0），s 为法向坐标。"""
    m = ins.m
    c0 = (m[4], m[5])
    ul = math.hypot(m[0], m[2]) or 1.0
    ux, uy = m[0] / ul, m[2] / ul
    sin_max = math.sin(math.radians(cfg["parallel_deg"]))
    lim = width / 2 + cfg["search_beyond_mm"]
    jambs, faces = [], {1: [], -1: []}
    for a, b in wall_index.near_segs(c0, lim + cfg["band_mm"]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy)
        if ln < cfg["min_wall_len_mm"]:
            continue
        ta, tb = (a[0] - c0[0]) * ux + (a[1] - c0[1]) * uy, (b[0] - c0[0]) * ux + (b[1] - c0[1]) * uy
        sa, sb = -(a[0] - c0[0]) * uy + (a[1] - c0[1]) * ux, -(b[0] - c0[0]) * uy + (b[1] - c0[1]) * ux
        if abs(dx * uy - dy * ux) / ln <= sin_max:                  # 与门平行：墙面
            s = (sa + sb) / 2
            if 1 <= abs(s) <= cfg["band_mm"]:
                faces[1 if s > 0 else -1].append((min(ta, tb), max(ta, tb), abs(s)))
        elif abs(dx * ux + dy * uy) / ln <= sin_max:                # 与门垂直：跨过门中线的是封口线
            if min(sa, sb) < -1 and max(sa, sb) > 1 and abs(ta) <= lim:
                jambs.append((ta + tb) / 2)
    return jambs, faces


def _near_face(segs):
    if not segs:
        return []
    near = min(x[2] for x in segs)
    return [x for x in segs if x[2] <= near + 30]


def _covers_center(segs, margin, gap=2.0):
    """墙面线段首尾相接后是否盖住门中心（墙线常被切成多段，单段不跨门中心也可能连成穿过门洞的整线）。"""
    spans = sorted((t0, t1) for t0, t1, _ in segs)
    cur = None
    for t0, t1 in spans:
        if cur is not None and t0 <= cur[1] + gap:
            cur[1] = max(cur[1], t1)
        else:
            cur = [t0, t1]
        if cur[0] < -margin and cur[1] > margin:
            return True
    return False


def _face_end(segs, side, lim, margin):
    """一个墙面在门中心一侧（side = -1 左 / +1 右）的端点：朝向门中心最近的端点，没有为 None。"""
    if side < 0:
        ends = [t1 for t0, t1, _ in segs if -lim <= t1 <= margin]
        return max(ends) if ends else None
    ends = [t0 for t0, t1, _ in segs if -margin <= t0 <= lim]
    return min(ends) if ends else None


def measure_opening(ins, wall_index, width, cfg=CFG):
    """→ {"width_mm": 量得的墙洞宽度或 None, "status": "量得出" / 量不出的原因}。"""
    if ins.m is None or not width:
        return {"width_mm": None, "status": "门块位置读不到"}
    lim = width / 2 + cfg["search_beyond_mm"]
    margin = cfg["cross_margin_mm"]
    jambs, faces = _scan(ins, wall_index, width, cfg)
    near = {k: _near_face(v) for k, v in faces.items()}
    if any(_covers_center(segs, margin) for segs in near.values()):
        return {"width_mm": None, "status": "墙线穿过门洞"}
    bounds = []
    for side in (-1, 1):
        cand = [t for t in jambs if t * side > margin]
        if cand:
            bounds.append(min(cand, key=abs))
            continue
        ends = [_face_end(near[k], side, lim, margin) for k in (1, -1)]
        if None in ends:
            return {"width_mm": None, "status": f"门{'左' if side < 0 else '右'}侧找不到洞口边界"}
        if abs(ends[0] - ends[1]) > cfg["both_faces_tol_mm"]:
            return {"width_mm": None, "status": f"门{'左' if side < 0 else '右'}侧没有封口线，墙的两面端点不一致（相差 {round(abs(ends[0] - ends[1]))} mm）"}
        bounds.append((ends[0] + ends[1]) / 2)
    got = bounds[1] - bounds[0]
    if got < cfg["min_ratio"] * width:
        return {"width_mm": None, "status": f"量得的墙洞过窄（{round(got)} mm），不可信"}
    return {"width_mm": round(got), "status": "量得出", "bounds": [round(bounds[0]), round(bounds[1])]}     # bounds：沿门方向的洞口两端（门中心为 0，V0.4 虚线建议用）


def opening_mismatch(door, cfg=CFG):
    """门 → 门块宽与墙洞宽不一致时的较小值，否则 None（墙洞量不出时也为 None，维持现状）。"""
    op = door.get("opening") or {}
    w, y = door.get("width_mm"), op.get("width_mm")
    if w is None or y is None or abs(w - y) <= cfg["tolerance_mm"]:
        return None
    return min(w, y)
