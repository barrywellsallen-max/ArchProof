# -*- coding: utf-8 -*-
"""平面模型接入图纸检查（V0.2 第一次交付，10/29）：在读图子进程中运行平面模型，结果精简后写进读图明细 analysis["plan"]，
供 R4（门的类别）、R8（房间使用面积）、R11（卫生间门的位置）、图纸概况、定位图与重新检查使用。

- 复用已读取的图元、版面与门（build_plan 的 rr / world / layout / doors 参数），不重复转换 DWG；
- 整段有时间上限 DRAWING_PLAN_TIMEOUT_S（默认 60 秒）；超时或出错时结果作废（status = 超时 / 出错，views 为空），
  依赖它的规则判"需核对"或退回原方法并写明原因；R1–R3、R5–R7 不受影响；
- AI 辅助识别默认开启（V0.4 产品决定，DRAWING_PLAN_AI=0 关闭；上传页还可以按任务关闭）：关闭时只用规则结果，不向外部发送任何图纸内容；
  开启时按第四轮的合成规则（规则 + 视觉模型 B，drawing/plan/ai/assist.py），带缓存与超时，超时或出错退回只用规则并在结果中注明；
- 房间类别可信度（V0.2 第三节第 3 条）：高 = 名称确定，或规则推测且 AI 同意；中 = 只有 AI 判断，或 AI 关闭时的规则推测；
  低 = 规则与 AI 不一致，或未识别。
- 只有 AI 判断的房间（V0.4.1）：带 rule_candidates（平面模型的规则候选类别，可为空），规则按可能类别集合分别判定（drawing/rules/r_rooms.py candidates）；
  疏散模型认定的公共交通空间不送 AI（drawing/plan/ai/assist.py public_rooms）。
"""
from collections import defaultdict
import math
import os
import re
import time
import traceback

from shapely.geometry import LineString, Point, Polygon

from drawing.geom import object_id
from drawing.plan.ai.categories import category_of
from drawing.plan import model as plan_mod
from drawing.plan.model import CONFIRMED, GUESSED, NOT_ROOM, PUBLIC_CATEGORIES, UNKNOWN, PlanTimeout, build_plan

HIGH, MID, LOW = "高", "中", "低"
DEFAULT_TIMEOUT_S = 60.0


def timeout_s():
    try:
        return float(os.environ.get("DRAWING_PLAN_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
    except ValueError:
        return DEFAULT_TIMEOUT_S


def ai_enabled():
    return (os.environ.get("DRAWING_PLAN_AI") or "1").strip() in ("1", "true", "True", "是")


def confidence(status, basis=""):
    """房间名称结果（平面模型 name_status，或经 AI 合成后的状态）→ (可信度, 说明)。"""
    if status == CONFIRMED:
        return HIGH, "名称确定（面内房间名）"
    if status == "推测（可信度高）":
        return HIGH, "规则推测且 AI 同意"
    if status == "AI 推测":
        return MID, "只有 AI 判断"
    if status == GUESSED:
        return MID, "规则推测（未经 AI 确认）" + (f"：{basis}" if basis else "")
    if status == "需核对":
        return LOW, "规则推测与 AI 不一致"
    return LOW, "未识别"


def room_object_id(view_index, r):
    """房间的稳定编号：视图序号 + 轮廓外包矩形（取整到 10 mm）。同一份图纸重复读取、重新检查时不变。"""
    xs = [p[0] for p in r["outline"]]
    ys = [p[1] for p in r["outline"]]
    return object_id("room", view_index, round(min(xs), -1), round(min(ys), -1), round(max(xs), -1), round(max(ys), -1))


def _room(vi, r, ai=None):
    st, basis = r.get("name_status"), r.get("basis", "")
    cat = category_of(r.get("name"))
    if ai:                                  # AI 合成后的状态与类别
        st, basis = ai["status"], f"{basis}；{ai['note']}" if ai.get("note") else basis
        cat = ai.get("category") or cat
    conf, why = confidence(st, basis if st == GUESSED else "")
    out = {"id": r["id"], "object_id": room_object_id(vi, r), "name": r.get("name"), "names": r.get("names_in_face") or [],
           "name_points": r.get("name_points") or [], "name_status": st, "basis": basis, "category": cat,
           "categories": sorted({c for c in (category_of(n) for n in (r.get("names_in_face") or [])) if c}),
           "confidence": conf, "confidence_basis": why, "area_m2": r["area_m2"], "outline": r["outline"],
           "doors": r.get("doors") or [], "windows": r.get("windows", 0), "blocks": r.get("blocks") or [], "shapes": r.get("shapes") or [],
           "shape_rects": r.get("shape_rects") or [], "midline_outline": r.get("midline_outline"), "labels": r.get("labels") or [], "kind": r.get("kind"), "unit": None}
    if r.get("strips"):
        out["strips_m2"] = round(r["area_m2"] - r.get("area_before_strips_m2", r["area_m2"]), 2)
    if r.get("bay_windows"):
        out["bay_windows_m2"] = round(sum(x.get("area_m2", 0) for x in r["bay_windows"]), 2)
    if r.get("merged_spaces"):
        out["merged_spaces"] = r["merged_spaces"]
    if r.get("dropped_names"):
        out["dropped_names"] = r["dropped_names"]
    if st == "AI 推测":                     # V0.4.1：只有 AI 判断时，规则判定按"AI 类别 + 规则候选类别"分别判断
        out["rule_candidates"] = list(r.get("rule_candidates") or [])
    return out


def _unit_cfg():
    import json
    from pathlib import Path
    return json.loads((Path(__file__).resolve().parents[1] / "rules" / "area_config.json").read_text(encoding="utf-8"))["unit_reliability"]


def _opens_to_public(d, rooms, cfg):
    """门外（未识别的一侧）沿门的法线向外，是否先碰到公共走道、楼梯间一类的房间。"""
    sides, pts = d.get("sides", []), d.get("_pts") or d.get("side_pts") or []
    if len(sides) != 2 or len(pts) != 2:
        return False
    i = 0 if not sides[0].get("room") else 1
    q, o = pts[i], pts[1 - i]
    ln = math.dist(q, o)
    if ln < 1:
        return False
    ray = LineString([q, (q[0] + (q[0] - o[0]) / ln * cfg["public_probe_mm"], q[1] + (q[1] - o[1]) / ln * cfg["public_probe_mm"])])
    hits = [(ray.intersection(p).distance(Point(q)), r) for r, p in ((r, Polygon(r["outline"]).buffer(0)) for r in rooms) if ray.intersects(p)]
    if not hits:
        return False
    best_r = min(hits, key=lambda h: h[0])[1]
    if best_r.get("user_category"):
        return best_r["user_category"] in PUBLIC_CATEGORIES
    return bool(re.search(cfg["public_pattern"], best_r.get("name") or ""))


def _door_ignorable(d, inside, cfg, rooms=()):
    """V0.2.1 决定 7：门的一侧未识别时，柜门 / 检修门（推测），或套内一侧是管井、设备、储藏类小空间的，不影响户归组是否可靠；
    V0.2.2：未识别的一侧未围合、最近的房间名是阳台 / 露台的也不影响（allow_balcony_guess）；门外先碰到公共走道、楼梯间的不算。"""
    if d.get("deleted_room_side") and not d.get("user_sides_confirmed"):
        return None
    if (d.get("kind") or "").startswith("柜门"):
        return "柜门 / 检修门"
    cat = inside.get("user_category") or category_of(inside.get("name"))
    if cat in cfg["small_categories"] and inside.get("area_m2", 99) <= cfg["small_max_area_m2"]:
        return f"套内一侧为{inside.get('name')}（{inside.get('area_m2')} m²）"
    if cfg.get("allow_balcony_guess"):
        other = next((sd for sd in d.get("sides", []) if not sd.get("room")), {})
        gn = other.get("guess_name") or other.get("name")        # 平面模型原始结果为 name，精简后为 guess_name
        if gn and category_of(gn) in ("阳台", "庭院/室外") and not _opens_to_public(d, rooms, cfg):
            return f"阳台门：门外未围合，区域内最近的房间名为“{gn}”"
    return None


def _units(v, rooms):
    """户归组 + 是否可靠（V0.2 R10 口径：找到户门，套内房间可信度都为高或中，套内门的两侧都识别出；
    V0.2.1 放宽：一侧未识别的门若为柜门 / 检修门，或套内一侧是管井、设备、储藏类小空间，不影响是否可靠）。"""
    by = {r["id"]: r for r in rooms}
    cfg = _unit_cfg()
    out = []
    for u in v.get("units", []):
        why, ignored = [], []
        if not u.get("entry_doors"):
            why.append("没有找到户门")
        low = [by[x]["name"] or x for x in u["rooms"] if x in by and by[x]["confidence"] == LOW]
        if low:
            why.append("套内有类别不确定的房间：" + "、".join(low[:4]))
        rs = set(u["rooms"])
        bad = []
        for d in v.get("doors", []):
            sides = d.get("sides", [])
            if not (any(sd.get("room") in rs for sd in sides) and any(not sd.get("room") for sd in sides)):
                continue
            inside = by.get(next(sd["room"] for sd in sides if sd.get("room") in rs), {})
            ig = _door_ignorable(d, inside, cfg, rooms)
            (ignored if ig else bad).append(ig or d["id"])
        if bad:
            why.append(f"套内有 {len(bad)} 樘门的一侧未识别")
        basis = "找到户门，套内房间与门都已识别" if not why else "；".join(why)
        if ignored and not why:
            basis += "（不计一侧未识别的门：" + "、".join(ignored[:3]) + "）"
        out.append({"id": u["id"], "rooms": u["rooms"], "entry_doors": u.get("entry_doors", []), "reliable": not why,
                    "reliable_basis": basis})
    return out


def _door(d, by_room):
    sides = []
    for sd in d.get("sides", []):
        rid = sd.get("room")
        if rid in NOT_ROOM:
            conf = HIGH if sd.get("status") == CONFIRMED else MID
            sides.append({"room": rid, "name": sd.get("name"), "category": rid, "confidence": conf, "basis": sd.get("basis", "")})
        elif rid and rid in by_room:
            r = by_room[rid]
            sides.append({"room": rid, "name": r["name"], "names": r["names"], "category": r["category"],
                          "categories": r["categories"], "confidence": r["confidence"]})
        else:
            sides.append({"room": None, "name": None, "category": None, "confidence": LOW,
                          "basis": sd.get("reason") or sd.get("basis") or "未识别",
                          **({"guess_name": sd["name"]} if sd.get("name") else {})})       # 门外未围合区域按就近房间名的推测
    return {"id": d["id"], "x": d["x"], "y": d["y"], "width_mm": d.get("width_mm"), "code": d.get("code"),
            "kind": d.get("kind"), "sides": sides, "side_pts": d.get("side_pts") or []}


def compact(model, ai_results=None):
    """平面模型字典 → 写进读图明细的精简结果。ai_results：{房间 id: {status, category, note}}（AI 开启时）。"""
    views = []
    for v in model.get("views", []):
        vi = v["index"]
        rooms = [_room(vi, r, (ai_results or {}).get(r["id"])) for r in v.get("rooms", [])]
        strips = {}
        for x in v.get("merged_strips", []):            # 并入房间的外墙窄条轮廓（R9 量短边时不计，10/30）
            strips.setdefault(x.get("room"), []).append(x["outline"])
        for r in rooms:
            if strips.get(r["id"]):
                r["strip_outlines"] = strips[r["id"]]
        by_room = {r["id"]: r for r in rooms}
        units = _units(v, rooms)
        by_id = {r["id"]: r for r in rooms}
        for u in units:                                   # 户的稳定编号：视图序号 + 套内房间编号
            u["object_id"] = object_id("unit", vi, "|".join(sorted(by_id[x]["object_id"] for x in u["rooms"] if x in by_id)))
        for u in units:
            for x in u["rooms"]:
                if x in by_room:
                    by_room[x]["unit"] = u["id"]
        views.append({"index": vi, "title": v["title"], "floors": v.get("floors") or [], "status": v.get("status"),
                      "reason": v.get("reason", ""), "window_blocks": v.get("window_blocks", 0), "rooms": rooms, "cabinets": v.get("cabinets", []),
                      "doors": [_door(d, by_room) for d in v.get("doors", [])], "units": units,
                      "area_outlines": v.get("area_outlines", []),
                      "wall_segs": v.get("wall_segs", []), "cols": v.get("cols", []), "window_quads": v.get("window_quads", []),
                      "cores": [{"id": c["id"], "rooms": c["rooms"], "units": c.get("units", [])} for c in v.get("cores", [])]})
    return views


NAME_TEXT_NEAR_MM = 3000.0


def attach_room_refs(views, world):
    """房间名文字的句柄与实例数（V0.2.5）：按"文字相同、离名称中心最近"对应到图元。room.handle 为主名称，name_points[] 各带自己的。"""
    by_text = {}
    for t in world.texts:
        if t.p and t.text:
            by_text.setdefault(re.sub(r"\s+", "", t.text), []).append(t)
    for v in views:
        for r in v["rooms"]:
            for np_ in r["name_points"]:
                c = (np_["x"], np_["y"])
                cand = [t for t in by_text.get(np_["name"], []) if math.dist(t.p, c) <= NAME_TEXT_NEAR_MM]
                best = min(cand, key=lambda t: (math.dist(t.p, c), t.handle or ""), default=None)
                np_.update(world.ref(best.handle) if best is not None else {"handle": None, "instances": None})
            main = next((n for n in r["name_points"] if n["name"] == r["name"]), None)
            r["handle"], r["instances"] = (main["handle"], main["instances"]) if main else (None, None)


EGRESS_CAT_MAP = {
    "楼梯间": "楼梯间",
    "电梯井": "电梯井",
    "电梯前室": "前室",
    "公共走道": "公共走道",
}


def _has_overrides(overrides):
    if not overrides:
        return False
    for vo in (overrides.get("views") or {}).values():
        if vo.get("rooms") or vo.get("doors"):
            return True
        pg = vo.get("polygons") or {}
        if any(pg.get(k) for k in ("adjust", "split", "merge", "add", "delete")):
            return True
    return False


def _has_polygon_overrides(overrides):
    if not overrides:
        return False
    for vo in (overrides.get("views") or {}).values():
        pg = vo.get("polygons") or {}
        if any(pg.get(k) for k in ("adjust", "split", "merge", "add", "delete")):
            return True
    return False


def _view_override(overrides, view):
    if not overrides:
        return {}
    vs = overrides.get("views") or {}
    return vs.get(str(view["index"])) or vs.get(view["index"]) or vs.get(view.get("title")) or {}


def _room_geom(r):
    """房间的几何：一块多边形；跨墙合并的房间为两块的并集（MultiPolygon）。"""
    if r.get("outlines"):
        from shapely.ops import unary_union
        return unary_union([Polygon(o).buffer(0) for o in r["outlines"] if len(o) >= 3])
    return Polygon(r["outline"]).buffer(0)


def _point_inside_poly(poly, near_pt):
    """找一个在 poly 内部且尽量靠近 near_pt 的点，供门侧覆盖后保证取样点落在房间内（疏散图与 R11 使用）。"""
    p = Point(near_pt)
    if poly.contains(p):
        return [round(near_pt[0]), round(near_pt[1])]
    inner = poly.buffer(-50)
    target = inner if (not inner.is_empty and inner.area > 0) else poly
    rp = target.representative_point()
    line = LineString([near_pt, (rp.x, rp.y)])
    inter = line.intersection(target)
    if not inter.is_empty:
        pt = inter.interpolate(0.5, normalized=True) if inter.geom_type in ("LineString", "MultiLineString") else inter.centroid
        if poly.contains(pt):
            return [round(pt.x), round(pt.y)]
    return [round(rp.x), round(rp.y)]


def _side_from_room(r):
    return {
        "room": r["id"],
        "name": r.get("name"),
        "names": r.get("names") or ([r["name"]] if r.get("name") else []),
        "category": r.get("category"),
        "categories": r.get("categories") or ([r["category"]] if r.get("category") else []),
        "confidence": r.get("confidence", LOW),
    }


def _apply_room_cat_override(r, spec):
    """写入单个房间的确认 / 类别修改 / 名称修改（在 _group 之前生效）。"""
    from drawing.egress.model import categorize as egress_categorize

    orig_cat = r.get("category")
    orig_name = None if (r.get("boundary_edit") or {}).get("kind") == "add" else r.get("name")
    cat = spec.get("category") or orig_cat
    if spec.get("name"):
        r["name"] = spec["name"]
    if cat:
        r["category"] = cat
        r["categories"] = [cat]
        r["user_category"] = cat
    r["confidence"] = HIGH
    r["name_status"] = CONFIRMED
    r["confidence_basis"] = "依据你确认的功能分区"
    r["user_confirmed"] = True
    if spec.get("carried_from") is not None:
        r["user_carried_from"] = spec["carried_from"]
    r.pop("rule_candidates", None)
    r["kind"] = "楼梯间" if cat == "楼梯间" else ("电梯井" if cat == "电梯井" else "房间")
    if spec.get("category") and spec["category"] != orig_cat:
        r["egress_category"] = EGRESS_CAT_MAP.get(cat)
        r["egress_override"] = True
    elif cat in EGRESS_CAT_MAP:
        cur_ec = egress_categorize(orig_name) if orig_name else None
        r["egress_category"] = cur_ec or EGRESS_CAT_MAP[cat]
        r["egress_override"] = True
    else:
        r["egress_category"] = None
        r["egress_override"] = True


def _apply_door_override(d, spec, rooms_by_id, room_polys, rooms_by_oid=None):
    """覆盖门的两侧（同步对齐 side_pts）与开向（opens_to）。"""
    rooms_by_oid = rooms_by_oid or {}

    def _resolve_ref(ref):
        if ref in NOT_ROOM or ref is None:
            return ref
        if ref in rooms_by_id:
            return ref
        if ref in rooms_by_oid:
            return rooms_by_oid[ref]["id"]
        return ref

    if "sides" in spec and spec["sides"] is not None:
        want_sides = [_resolve_ref(s) for s in spec["sides"]]
        if len(want_sides) == 2:
            pts = list(d.get("side_pts") or [[d["x"] - 200, d["y"]], [d["x"] + 200, d["y"]]])
            if len(pts) == 2:
                s0, s1 = want_sides

                def _score_match(pt, rid):
                    if rid in room_polys and not room_polys[rid].is_empty:
                        p = Point(pt)
                        return 0.0 if room_polys[rid].contains(p) else room_polys[rid].distance(p) + 1.0
                    return 1e9

                if s0 in room_polys or s1 in room_polys:
                    d_direct = _score_match(pts[0], s0) + _score_match(pts[1], s1)
                    d_swap = _score_match(pts[1], s0) + _score_match(pts[0], s1)
                    if d_swap + 1e-6 < d_direct:
                        pts = [pts[1], pts[0]]
                aligned_pts = []
                for pt, rid in zip(pts, want_sides):
                    if rid in room_polys and not room_polys[rid].is_empty:
                        aligned_pts.append(_point_inside_poly(room_polys[rid], pt))
                    else:
                        aligned_pts.append(pt)
                d["side_pts"] = aligned_pts
            new_sides = []
            for rid in want_sides:
                if rid == "室外":
                    new_sides.append({"room": "室外", "name": "室外", "category": "室外", "confidence": HIGH, "basis": "依据你确认的门的两侧"})
                elif rid == "阳台/平台":
                    new_sides.append({"room": "阳台/平台", "name": "阳台/平台", "category": "阳台/平台", "confidence": HIGH, "basis": "依据你确认的门的两侧"})
                elif rid == "柜体":
                    new_sides.append({"room": "柜体", "name": "柜体 / 检修口", "category": "柜体", "confidence": HIGH, "basis": "依据你确认的门的两侧"})
                elif rid in rooms_by_id:
                    sd = _side_from_room(rooms_by_id[rid])
                    sd["confidence"] = HIGH
                    sd["basis"] = "依据你确认的门的两侧"
                    new_sides.append(sd)
                else:
                    new_sides.append({"room": None, "name": None, "category": None, "confidence": LOW, "basis": "用户未指定该侧"})
            d["sides"] = new_sides
            d["user_sides_confirmed"] = True
    if spec.get("opens_to"):
        d["user_opens_to"] = _resolve_ref(spec["opens_to"])
    if spec.get("carried_from") is not None:
        d["user_carried_from"] = spec["carried_from"]


def _sync_room_doors_list(view):
    df = defaultdict(list)
    for d in view.get("doors", []):
        for sd in d.get("sides", []):
            rid = sd.get("room")
            if rid and rid not in NOT_ROOM:
                df[rid].append(d["id"])
    for r in view.get("rooms", []):
        r["doors"] = sorted(set(df.get(r["id"], [])))


def _sync_door_sides_from_rooms(view):
    by_id = {r["id"]: r for r in view.get("rooms", [])}
    for d in view.get("doors", []):
        for sd in d.get("sides", []):
            rid = sd.get("room")
            if rid and rid in by_id:
                r = by_id[rid]
                sd["name"] = r.get("name")
                sd["names"] = r.get("names") or ([r["name"]] if r.get("name") else [])
                sd["category"] = r.get("category")
                sd["categories"] = r.get("categories") or ([r["category"]] if r.get("category") else [])
                sd["confidence"] = r.get("confidence", LOW)


def apply_plan_overrides(plan_out, drawings, overrides, source_a_ctx_by_view=None, cfg=None):
    """在平面模型成面之后、归组（_group）与疏散建模之前注入用户覆盖（房间类别、门两侧与开向；预留多边形结构）。"""
    if not _has_overrides(overrides):
        return plan_out
    cfg = cfg or plan_mod.rules()
    for i, v in enumerate(plan_out.get("views", [])):
        vo = _view_override(overrides, v)
        if not vo or v.get("status") != "可处理":
            continue
        # 房间多边形覆盖（任务 ⑤b）：调整边界 / 切分 / 合并，在门两侧、户归组之前注入；不合规的修改收集到 plan_out["boundary_errors"]
        pg_ov = vo.get("polygons") or {}
        if any(pg_ov.get(k) for k in ("adjust", "split", "merge", "add", "delete")):
            from drawing.plan import boundary
            dr = drawings[i] if i < len(drawings) else None
            errs, _ = boundary.apply_edits(v, pg_ov, boundary.make_ctx(dr, cfg))
            if errs:
                plan_out.setdefault("boundary_errors", []).extend({**e, "view": v["index"]} for e in errs)
                continue
            for r in v.get("rooms", []):                      # 切分出的新房间 / 合并后的房间：用户选的类别按"已确认"处理（之后 rooms 里同一房间的覆盖项可再改）
                be = r.get("boundary_edit") or {}
                if be.get("category"):
                    _apply_room_cat_override(r, {"category": be["category"], "name": r.get("name")})
        rooms_by_id = {r["id"]: r for r in v.get("rooms", [])}
        rooms_by_oid = {r["object_id"]: r for r in v.get("rooms", []) if r.get("object_id")}
        room_polys = {
            r["id"]: (_room_geom(r) if len(r.get("outline") or []) >= 3 else Polygon())
            for r in v.get("rooms", [])
        }
        for ref, rspec in (vo.get("rooms") or {}).items():
            target = rooms_by_id.get(ref) or rooms_by_oid.get(ref)
            if target is not None:
                _apply_room_cat_override(target, rspec)
        doors_by_id = {d["id"]: d for d in v.get("doors", [])}
        for did, dspec in (vo.get("doors") or {}).items():
            if did in doors_by_id:
                _apply_door_override(doors_by_id[did], dspec, rooms_by_id, room_polys, rooms_by_oid=rooms_by_oid)
        _sync_room_doors_list(v)
        _sync_door_sides_from_rooms(v)
        faces_list = [room_polys[r["id"]] for r in v.get("rooms", [])]
        v["units"], v["cores"] = plan_mod._group(v["rooms"], v["doors"], faces_list, cfg)
        v["units"] = _units(v, v["rooms"])
        for r in v.get("rooms", []):
            r["unit"] = None
        for u in v["units"]:
            u["object_id"] = object_id("unit", v["index"], "|".join(sorted(rooms_by_id[x]["object_id"] for x in u["rooms"] if x in rooms_by_id)))
            for x in u["rooms"]:
                if x in rooms_by_id:
                    rooms_by_id[x]["unit"] = u["id"]
    return plan_out


def run_plan(path, rr, world, layout, doors, deadline=None, keep=None, ai=None, overrides=None):
    """图纸检查子进程内运行平面模型。返回写进 analysis["plan"] 的字典（不抛异常）。keep：给出时存放绘图数据 keep["drawings"]（疏散模型用，不写进读图明细）。
    ai：这个任务是否允许 AI 辅助识别（上传页开关）；None 只看环境变量。服务器关闭时一律不用。
    overrides：用户确认覆盖项（仅在有覆盖时生效；None 时行为逐字节不变）。"""
    t0 = time.time()
    limit = timeout_s()
    dl = t0 + limit if deadline is None else min(deadline, t0 + limit)
    use_ai = ai_enabled() and ai is not False
    out = {"status": "完成", "reason": "", "timeout_s": limit,
           "ai": {"enabled": use_ai, "status": "关闭" if not use_ai else ""}, "views": []}
    try:
        model, drawings = build_plan(path, "", rr=rr, world=world, layout=layout, doors=doors, deadline=dl)
        if keep is not None:
            keep["drawings"] = drawings
        if model.get("status"):                       # 读取不全 / 没有楼层平面图
            out.update(status="未建模", reason=model["status"])
        ai_results = None
        if use_ai and not model.get("status"):
            from drawing.plan.ai.assist import classify
            ai_results, out["ai"] = classify(path, model, rr=rr, drawings=drawings)
        out["views"] = compact(model, ai_results)
        attach_room_refs(out["views"], world)
        if _has_overrides(overrides) and not model.get("status"):
            apply_plan_overrides(out, drawings, overrides)
    except PlanTimeout:
        out.update(status="超时", reason=f"平面模型超过 {limit:g} 秒上限，结果作废", views=[])
    except Exception as ex:  # noqa: BLE001  平面模型的任何错误都不影响读图与其他规则
        out.update(status="出错", reason=f"{type(ex).__name__}: {str(ex)[:200]}", trace=traceback.format_exc()[-1500:], views=[])
    out["seconds"] = round(time.time() - t0, 2)
    return out


def usable(plan):
    """平面模型结果可用（完成且至少有一张可处理的平面）。"""
    return bool(plan) and plan.get("status") == "完成" and any(v.get("status") == "可处理" for v in plan.get("views", []))


def unavailable_reason(plan):
    if not plan:
        return "读图明细中没有平面模型结果（改版前的任务或未运行）"
    if plan.get("status") != "完成":
        return f"平面模型{plan.get('status')}：{plan.get('reason') or ''}".rstrip("：")
    if not any(v.get("status") == "可处理" for v in plan.get("views", [])):
        return "没有可处理的楼层平面（墙线不足或房间没有围合）"
    return ""
