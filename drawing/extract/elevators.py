# -*- coding: utf-8 -*-
"""电梯：每张楼层平面图中的电梯（位置、数量）、按"单元"分组。

- 电梯线索：短文字"电梯 / 消防电梯 / 普通电梯 / 客梯 / 货梯 / 无障碍电梯 / 电梯井"等（不含"机房 / 厅 / 详"），
  以及 EVTR / 电梯图层线段的邻近聚类（每簇一部）。同一部电梯的文字与图形（3 m 内）合并计一部；
  图形与文字数量对不上的视图记"不确定"。
- 单元（产品决定 5③，10/21）：有"X 单元"文字时按单元数核对；没有时把相互靠近（8 m 内）的电梯归为一组，每组按一个单元计。
  另以同一视图中的公共楼梯（非检修）作核对：某个楼梯 15 m 内没有任何电梯组，视为"有一个单元未见电梯"。
"""
import math
import re
from collections import defaultdict

from drawing.extract.stairs import _clusters
from drawing.geom import object_id

EV_TEXT = re.compile(r"^(消防|普通|住宅|无障碍|担架|客|货|观光)?(电梯|梯)(井)?\s*[A-Z\d]{0,3}$")
EV_EXCLUDE = re.compile(r"机房|厅|详|前室|井道图|大样|剖面")
UNIT_RE = re.compile(r"([一二三四五六七八九十\d]{1,2})\s*单元")
GROUP_DIST = 8000.0
STAIR_DIST = 15000.0


def _link_groups(points, dist):
    groups = []
    for p in points:
        hit = [g for g in groups if any(math.dist(p["p"], q["p"]) <= dist for q in g)]
        merged = [p]
        for g in hit:
            merged += g
            groups.remove(g)
        groups.append(merged)
    return groups


def extract_elevators(world, layout, stairs):
    views = {id(v): v for v in layout.views}
    texts = defaultdict(list)
    for t in world.texts:
        if not t.text or t.status not in ("ok", "merged"):
            continue
        s = re.sub(r"\s+", "", t.text)
        if s == "梯" or not EV_TEXT.match(s) or EV_EXCLUDE.search(s):
            continue
        vw = layout.view_of(t.p)
        texts[id(vw) if vw else None].append({"p": t.p, "text": s})
    shapes = defaultdict(list)
    for g in _clusters(world.evtr_segs, tol=800.0):
        if len(g) < 3:
            continue
        pts = [p for s in g for p in s]
        c = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        vw = layout.view_of(c)
        shapes[id(vw) if vw else None].append({"p": c, "text": "电梯图形"})
    rows = []
    for vid in set(texts) | set(shapes):
        vw = views.get(vid)
        ts, ss = texts.get(vid, []), shapes.get(vid, [])
        rec = {"view": vw.title if vw else "（未归属视图）", "view_kind": vw.kind if vw else "", "floors": vw.floors if vw else [],
               "text_count": len(ts), "texts": sorted({x["text"] for x in ts}), "evtr_clusters": len(ss),
               "location": layout.where(vw.p) if vw else {}, "groups": [], "note": ""}
        # 合并：每个图形簇算一部；文字在 3 m 内有图形的不再单算
        elevs = [dict(x, src="图形") for x in ss]
        for x in ts:
            if not any(math.dist(x["p"], e["p"]) <= 3000 for e in ss):
                elevs.append(dict(x, src="文字"))
        if ts and ss and len(ss) != len(ts):
            rec["note"] = f"文字 {len(ts)} 处与电梯图形 {len(ss)} 组数量不同"
            rec["uncertain"] = True
        rec["count"] = len(elevs)
        for g in _link_groups(elevs, GROUP_DIST):
            c = (sum(e["p"][0] for e in g) / len(g), sum(e["p"][1] for e in g) / len(g))
            rec["groups"].append({"object_id": object_id("elev", rec["view"], c[0], c[1]), "count": len(g),
                                  "center": [round(c[0]), round(c[1])], "location": layout.where(c),
                                  "box": [round(min(e["p"][0] for e in g) - 1500), round(min(e["p"][1] for e in g) - 1500),
                                          round(max(e["p"][0] for e in g) + 1500), round(max(e["p"][1] for e in g) + 1500)],
                                  "items": sorted(e["text"] for e in g)})
        rows.append(rec)
    # 公共楼梯（非检修）与电梯组的对应
    # 只用识别出踏步线的楼梯（零碎的扶手、折断线等线段组不算楼梯间）
    stairs = [s for s in stairs if s.get("runs")]
    for rec in rows:
        st = [s for s in stairs if s["view"] == rec["view"] and not s["service"]]
        rec["stairs_in_view"] = len(st)
        lonely = [s for s in st if not any(math.dist(s["center"], g["center"]) <= STAIR_DIST for g in rec["groups"])]
        rec["stairs_without_elevator"] = [s["location"] for s in lonely]
    units = sorted({m.group(0) for t in world.texts if t.text and t.status in ("ok", "merged")
                    for m in UNIT_RE.finditer(t.text) if len(t.text) <= 12})
    # 楼层平面中无电梯线索的视图也列出（便于判断"未设电梯"）
    seen = {r["view"] for r in rows}
    for v in layout.views:
        if v.is_floor_plan and v.title not in seen:
            st = [s for s in stairs if s["view"] == v.title and not s["service"]]
            rows.append({"view": v.title, "view_kind": v.kind, "floors": v.floors, "text_count": 0, "texts": [], "evtr_clusters": 0,
                         "location": layout.where(v.p), "groups": [], "count": 0, "note": "", "stairs_in_view": len(st),
                         "stairs_without_elevator": [s["location"] for s in st]})
    elsewhere = sorted({r["view"] for r in rows if r.get("count") and r.get("view_kind") != "楼层平面"})
    return {"by_view": rows, "units": units, "elevator_elsewhere": "、".join(elsewhere), "unit_note": "" if units else "图中没有\"X 单元\"文字，按相互靠近的电梯分组计单元"}
