# -*- coding: utf-8 -*-
"""楼梯：踏步标注（两种写法）、踏步宽 / 踢面高的区分、STAIR 图层几何（踏步线、梯段宽），按楼梯分组。

踏步标注：尺寸改写文字 "260X8=2080"（宽在前）或 "7X220=1540"（级数在前），分隔符 X、x、×、*；
  级数 = 两个因数中 ≤ 40 的整数，另一个为单级尺寸；乘积与总长相差 > 3 mm 记"不自洽"。
踏步宽 / 踢面高的区分（规则文档 R5）：
  - 水平方向的尺寸：平面、剖面中都是踏步宽（踏面）；
  - 竖直方向的尺寸：平面图（含楼梯大样中的各层平面）中为踏步宽，剖面图中为踢面高；
    所在视图是其他详图或无法确定类型时，记"区分不了"；
  - 斜向尺寸记"区分不了"。
  另外把数值范围作为核对：判为踏步宽却 < 200 mm、判为踢面高却 > 220 mm 时记"数值与方向矛盾"。

视图范围（10/21 验收第 2 项）：楼梯几何只取楼层平面图与楼梯大样；其他大样、立面等中的 STAIR 线段不用。
比例（第 3 项）：几何量值 ÷ 视图比例 k（drawing/scale.py）；k 读不到时几何量值记"比例未确定"。
检修楼梯（产品决定 5②）：位于屋顶平面、机房层，或楼梯附近有"机房 / 检修 / 上人孔 / 出屋面"文字的，
  标为"检修楼梯，未纳入检查"，不参与 R5、R6 汇总。
踏步线：STAIR 图层中方向相同、长度相近（±3%）、间距相等（相邻差 ≤ 3 mm × k）的平行线 ≥ 3 根；
  线长为梯段宽的图面值（量至墙线，未扣墙体装饰面与扶手）；若有其他楼梯线段从踏步线中部穿过（跨两跑或中间有扶手），
  线长不能当作梯段宽，记"梯段宽不确定"。
"""
import math
import re
from collections import defaultdict

from drawing.geom import object_id, seg_intersect

STEP_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)\s*=\s*(\d+(?:\.\d+)?)")
PAIR_RE = re.compile(r"^[（(]?\s*(\d{3}(?:\.\d+)?)\s*[xX×\*]\s*(\d{2,3}(?:\.\d+)?)\s*[）)]?$")
SERVICE_RE = re.compile(r"机房|检修|上人孔|出屋面|屋面检修|爬梯|钢梯")
STAIR_VIEW_KINDS = ("楼层平面", "楼梯大样", "屋顶平面")


def parse_step_text(text):
    """→ dict 或 None。"""
    if not text:
        return None
    m = STEP_RE.search(text.replace(" ", ""))
    if not m:
        return None
    a, b, total = float(m.group(1)), float(m.group(2)), float(m.group(3))

    def is_count(v):
        return v == int(v) and 1 <= v <= 40
    if is_count(a) and not is_count(b):
        n, size, order = int(a), b, "级数在前"
    elif is_count(b) and not is_count(a):
        n, size, order = int(b), a, "宽在前"
    elif is_count(a) and is_count(b):
        # 两个都可能是级数（如 18X2=36 之类的非楼梯标注）：取较大的为单级尺寸
        if max(a, b) < 100:
            return None
        n, size = (int(a), b) if a < b else (int(b), a)
        order = "级数在前" if a < b else "宽在前"
    else:
        return None
    if size < 80 or size > 450:
        return None
    ok = abs(n * size - total) <= 3 + 0.002 * total
    return {"size_mm": size, "count": n, "total_mm": total, "order": order, "consistent": ok, "raw": m.group(0)}


def _direction(a, b):
    if a is None or b is None:
        return "未知"
    dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
    if dx >= 3 * dy:
        return "水平"
    if dy >= 3 * dx:
        return "竖直"
    return "斜向"


def classify(direction, vtype, detail, size):
    if direction == "水平":
        role, why = "踏步宽", "水平尺寸"
    elif direction == "竖直" and vtype == "平面":
        role, why = "踏步宽", "平面图中的竖直尺寸" + ("（楼梯大样中的平面）" if detail else "")
    elif direction == "竖直" and vtype == "剖面":
        role, why = "踢面高", "剖面图中的竖直尺寸"
    else:
        return "区分不了", f"{direction}尺寸，所在视图类型为{vtype or '未知'}"
    if role == "踏步宽" and size < 200:
        return "区分不了", f"按方向应为踏步宽，但数值 {size:g} mm 更像踢面高（数值与方向矛盾）"
    if role == "踢面高" and size > 220:
        return "区分不了", f"按方向应为踢面高，但数值 {size:g} mm 更像踏步宽（数值与方向矛盾）"
    return role, why


def _step_pairs(world, layout):
    """"250X166.67" 这类不带等号的踏步尺寸文字（宽 × 高）：只列出，供人工核对。"""
    out = []
    for t in world.texts:
        if not t.text or t.status not in ("ok", "merged"):
            continue
        m = PAIR_RE.match(t.text.strip())
        if not m:
            continue
        a, b = float(m.group(1)), float(m.group(2))
        if 200 <= a <= 400 and 100 <= b <= 220:
            out.append({"text": t.text.strip(), "tread_mm": a, "riser_mm": b, "location": layout.where(t.p)})
    return out


def _clusters(segs, tol=1200.0):
    """按端点邻近把线段聚成组（网格 + 并查集）。"""
    parent = list(range(len(segs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    grid = defaultdict(list)
    for i, (a, b) in enumerate(segs):
        for p in (a, b, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)):
            grid[(int(p[0] // tol), int(p[1] // tol))].append(i)
    for (gx, gy), ids in list(grid.items()):
        neigh = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                neigh.extend(grid.get((gx + dx, gy + dy), ()))
        for j in neigh:
            ri, rj = find(ids[0]), find(j)
            if ri != rj:
                parent[ri] = rj
        for j in ids[1:]:
            ri, rj = find(ids[0]), find(j)
            if ri != rj:
                parent[ri] = rj
    groups = defaultdict(list)
    for i in range(len(segs)):
        groups[find(i)].append(segs[i])
    return list(groups.values())


def _seg_dist(c, a, b):
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy or 1.0
    t = max(0.0, min(1.0, ((c[0] - ax) * dx + (c[1] - ay) * dy) / L2))
    return math.hypot(ax + t * dx - c[0], ay + t * dy - c[1])


def _arc_hits_run(arc, tread_lines, pad=300.0):
    """弧线（按整圆近似）是否落在该梯段上：与某根踏步线相交，或圆周穿过踏步线范围（外扩 pad）。
    圆周完全在梯段范围之外（梯段外的弧形台阶）或把梯段整个包在里面的大圆不算。"""
    c, r = arc
    for a, b in tread_lines:
        if _seg_dist(c, a, b) < r < max(math.dist(c, a), math.dist(c, b)):
            return True
    x0 = min(min(a[0], b[0]) for a, b in tread_lines) - pad
    y0 = min(min(a[1], b[1]) for a, b in tread_lines) - pad
    x1 = max(max(a[0], b[0]) for a, b in tread_lines) + pad
    y1 = max(max(a[1], b[1]) for a, b in tread_lines) + pad
    near = math.hypot(max(x0 - c[0], 0, c[0] - x1), max(y0 - c[1], 0, c[1] - y1))
    far = max(math.dist(c, q) for q in ((x0, y0), (x0, y1), (x1, y0), (x1, y1)))
    return near <= r <= far


def _side_walls(tread_lines, ang, offs, walls, kk):
    """梯段两侧是否为墙（10/22，R6）：踏步线两端各有一条与行进方向平行的墙线（±300 mm 内），覆盖梯段长度的 70% 以上。
    只用于确认"两侧都是墙"（按 1.10 m 判，结论只会更严）；读不出时返回 False，不推断为临空。"""
    t = math.radians(ang)
    ux, uy = math.cos(t), math.sin(t)          # 踏步线方向（梯段宽度方向）
    nx, ny = -uy, ux                           # 行进方向
    s_lo = sorted(min(a[0] * ux + a[1] * uy, b[0] * ux + b[1] * uy) for a, b in tread_lines)[len(tread_lines) // 2]
    s_hi = sorted(max(a[0] * ux + a[1] * uy, b[0] * ux + b[1] * uy) for a, b in tread_lines)[len(tread_lines) // 2]
    o0, o1 = offs[0], offs[-1]
    span = max(o1 - o0, 1.0)
    tol = 300 * kk
    out = []
    for side in (s_lo, s_hi):
        cover = []
        for a, b in walls:
            L = math.dist(a, b)
            if L < 1e-6:
                continue
            if abs((b[0] - a[0]) / L * nx + (b[1] - a[1]) / L * ny) < 0.996:     # 与行进方向平行（≈ 5° 以内）
                continue
            if abs((a[0] * ux + a[1] * uy) - side) > tol:
                continue
            p0, p1 = sorted((a[0] * nx + a[1] * ny, b[0] * nx + b[1] * ny))
            lo, hi = max(p0, o0), min(p1, o1)
            if hi > lo:
                cover.append((lo, hi))
        cover.sort()
        tot, cur = 0.0, None
        for lo, hi in cover:
            if cur is None or lo > cur[1]:
                if cur:
                    tot += cur[1] - cur[0]
                cur = [lo, hi]
            else:
                cur[1] = max(cur[1], hi)
        if cur:
            tot += cur[1] - cur[0]
        out.append(tot / span >= 0.7)
    return out


def _tread_runs(segs, k, arcs=(), walls=()):
    """在一组 STAIR 线段中找踏步线（图面单位；k 为视图比例，用于放宽搜索范围）。walls：附近的墙线（判断梯段两侧是否为墙）。"""
    kk = k or 1.0
    runs = []
    buckets = defaultdict(list)
    for a, b in segs:
        L = math.dist(a, b)
        if L < 400 * kk or L > 4000 * kk:
            continue
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
        buckets[(round(ang / 2) * 2 % 180, round(L / (20 * kk)))].append((a, b, L, ang))
    for (ang, _), lines in buckets.items():
        if len(lines) < 3:
            continue
        t = math.radians(ang)
        nx, ny = -math.sin(t), math.cos(t)
        offs = sorted(((a[0] + b[0]) / 2 * nx + (a[1] + b[1]) / 2 * ny, L, a, b) for a, b, L, _ in lines)
        lo, hi, tol = 150 * kk, 400 * kk, 3 * kk
        best, cur = [], [offs[0]]
        for o in offs[1:]:
            gap = o[0] - cur[-1][0]
            if gap < 1:
                continue          # 重合线
            ok = lo <= gap <= hi and (len(cur) == 1 or abs(gap - (cur[1][0] - cur[0][0])) <= tol)
            if ok:
                cur.append(o)
                continue
            if len(cur) > len(best):
                best = cur
            cur = [cur[-1], o] if lo <= gap <= hi else [o]
        if len(cur) > len(best):
            best = cur
        if len(best) < 3:
            continue
        gaps = [best[i + 1][0] - best[i][0] for i in range(len(best) - 1)]
        tread_lines = [(x[2], x[3]) for x in best]
        # 是否有其他楼梯线段从踏步线中部穿过（两端各留 15% 不算）
        crossed = False
        mid = best[len(best) // 2]
        a, b, L = mid[2], mid[3], mid[1]
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        a2 = (a[0] + ux * 0.15 * L, a[1] + uy * 0.15 * L)
        b2 = (b[0] - ux * 0.15 * L, b[1] - uy * 0.15 * L)
        for s in segs:
            if s in tread_lines or math.dist(*s) < 0.5 * L:
                continue
            if seg_intersect(a2, b2, s[0], s[1]):
                crossed = True
                break
        # 扇形 / 螺旋：只看与本梯段踏步线相交的大弧（10/21：梯段外的弧形台阶、门的开启弧线不计）
        fan = [a for a in arcs if a[1] >= 500 * kk and _arc_hits_run(a, tread_lines, 300 * kk)]
        sides = _side_walls(tread_lines, ang, [x[0] for x in best], walls, kk) if walls else [False, False]
        runs.append({"lines": len(best), "spacing_draw": sum(gaps) / len(gaps), "length_draw": sum(x[1] for x in best) / len(best),
                     "max_gap_dev_draw": max(abs(g - gaps[0]) for g in gaps), "crossed": crossed,
                     "p": best[len(best) // 2][2], "angle": ang, "fan_arcs": len(fan), "walls_both_sides": all(sides),
                     "box": (min(min(a[0], b[0]) for a, b in tread_lines), min(min(a[1], b[1]) for a, b in tread_lines),
                             max(max(a[0], b[0]) for a, b in tread_lines), max(max(a[1], b[1]) for a, b in tread_lines))})
    return runs


def _service_reason(vw, center, svc_texts):
    if vw is not None and (vw.kind == "屋顶平面" or re.search(r"屋顶|屋面|机房", vw.title)):
        return f"位于{vw.title}"
    if center is None:
        return ""
    for p, s in svc_texts:
        if math.dist(p, center) < 4000 and SERVICE_RE.search(s):
            return f"附近有\"{s[:12]}\""
    return ""


def _dim_box(d):
    """尺寸标注的范围（两条尺寸界线点与文字中点），供定位图标注（10/22）。"""
    pts = [q for q in (d.a, d.b, d.p) if q]
    if not pts:
        return None
    x0, y0, x1, y1 = min(q[0] for q in pts), min(q[1] for q in pts), max(q[0] for q in pts), max(q[1] for q in pts)
    pad = max(150.0, 0.05 * max(x1 - x0, y1 - y0))
    return [round(x0 - pad), round(y0 - pad), round(x1 + pad), round(y1 + pad)]


def extract_stairs(world, layout, scales):
    """scales：drawing.scale.view_scales 的结果。"""
    svc_texts = [(t.p, t.text) for t in world.texts if t.text and t.status in ("ok", "merged") and SERVICE_RE.search(t.text)
                 and len(t.text) <= 20]
    stairs, dropped = [], []
    for g in _clusters(world.stair_segs):
        if len(g) < 6:
            continue
        pts = [p for s in g for p in s]
        c = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        box = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        vw = layout.view_of(c)
        kind = vw.kind if vw else ""
        if vw is not None and kind not in STAIR_VIEW_KINDS:
            dropped.append({"view": vw.title, "kind": kind, "segments": len(g)})
            continue
        sc = scales.get(id(vw) if vw else None, {})
        k = sc.get("k")
        near_arcs = [a for a in world.stair_arcs if box[0] - 3000 <= a[0][0] <= box[2] + 3000 and box[1] - 3000 <= a[0][1] <= box[3] + 3000]
        pad = 1500 * (k or 1)
        near_walls = [w for w in world.wall_segs if min(w[0][0], w[1][0]) <= box[2] + pad and max(w[0][0], w[1][0]) >= box[0] - pad
                      and min(w[0][1], w[1][1]) <= box[3] + pad and max(w[0][1], w[1][1]) >= box[1] - pad]
        runs = []
        for r in _tread_runs(g, k, near_arcs, near_walls):
            rec = {"lines": r["lines"], "crossed": r["crossed"], "location": layout.where(r["p"]), "fan_arcs": r["fan_arcs"],
                   "walls_both_sides": r["walls_both_sides"],
                   "box": [round(v) for v in r["box"]],
                   "spacing_draw_mm": round(r["spacing_draw"], 1), "length_draw_mm": round(r["length_draw"])}
            if k:
                rec.update(tread_mm=round(r["spacing_draw"] / k, 1), width_mm=round(r["length_draw"] / k),
                           equal=r["max_gap_dev_draw"] / k <= 3)
                if not (150 <= rec["tread_mm"] <= 450 and 500 <= rec["width_mm"] <= 3000):
                    rec["note"] = f"按比例 k={k:g} 换算后的踏步宽 {rec['tread_mm']:g}、梯段宽 {rec['width_mm']} 超出常理范围"
                    rec["implausible"] = True
            else:
                rec["note"] = "视图比例未确定：" + (sc.get("note") or "无比例信息")
            runs.append(rec)
        # 有踏步线时只看与踏步线相交的弧；没有踏步线（只有标注）时无法核对，保守地看楼梯范围内的大弧
        big_arcs = [a for a in near_arcs if box[0] - 500 <= a[0][0] <= box[2] + 500 and box[1] - 500 <= a[0][1] <= box[3] + 500
                    and a[1] / (k or 1) >= 500]
        fan = any(r["fan_arcs"] for r in runs) if runs else bool(big_arcs)
        stairs.append({"object_id": object_id("stair", c[0], c[1]), "view": vw.title if vw else "", "view_kind": kind, "view_type": vw.type if vw else "",
                       "location": layout.where(c), "center": c, "box": [round(v) for v in box], "segments": len(g), "runs": runs,
                       "scale_k": k, "scale_source": sc.get("source", ""), "scale_note": sc.get("note", ""),
                       "fan_or_spiral": fan, "service": _service_reason(vw, c, svc_texts), "dims": []})

    dims = []
    for d in world.dims:
        if d.status == "fail":
            continue
        st = parse_step_text(d.text)
        if not st:
            continue
        p = d.p or d.a
        vw = layout.view_of(p) if p else None
        kind = vw.kind if vw else ""
        direction = _direction(d.a, d.b)
        role, why = classify(direction, vw.type if vw else None, bool(vw and vw.detail), st["size_mm"])
        k = scales.get(id(vw) if vw else None, {}).get("k")
        if d.measurement is None:
            meas = "测量值读不到"
        elif k is None:
            meas = "比例未确定，无法核对测量值"
        else:
            meas = "一致" if abs(d.measurement / k - st["total_mm"]) <= max(5.0, 0.01 * st["total_mm"]) else \
                f"不一致（测量值按比例换算为 {d.measurement / k:.0f}）"
        rec = {**st, **world.ref(d.handle), "object_id": object_id("stepdim", p[0] if p else 0, p[1] if p else 0, st["raw"]), "role": role, "role_reason": why, "direction": direction, "view": vw.title if vw else "",
               "view_kind": kind, "location": layout.where(p) if p else {}, "measurement_check": meas,
               "box": _dim_box(d),
               "usable_view": vw is None or kind in STAIR_VIEW_KINDS or (kind == "剖面" and role == "踢面高"),
               "service": _service_reason(vw, p, svc_texts)}
        # 归到同一视图内最近的楼梯（6 m × 比例以内）
        best, bd = None, None
        for i, s in enumerate(stairs):
            if s["view"] != rec["view"] or p is None:
                continue
            dd = math.dist(s["center"], p)
            if dd < 6000 * (s["scale_k"] or 1) and (bd is None or dd < bd):
                best, bd = i, dd
        rec["stair"] = best
        if best is not None:
            stairs[best]["dims"].append(len(dims))
            if stairs[best]["service"] and not rec["service"]:
                rec["service"] = stairs[best]["service"]
        dims.append(rec)
    for s in stairs:
        s["center"] = [round(s["center"][0]), round(s["center"][1])]
    return {"step_dims": dims, "step_pairs": _step_pairs(world, layout), "stairs": stairs, "dropped_groups": dropped,
            "stair_segments": len(world.stair_segs)}
