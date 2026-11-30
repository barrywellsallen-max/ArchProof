# -*- coding: utf-8 -*-
"""楼层与标高：平面图标高、楼层标高表、立面 / 剖面标高序列、层高文字；推算各层楼面标高与层高。

推算口径（只读图、不判定）：
- 楼层标高表（"楼层""标高"表头的列对）可靠度最高；
- 平面图（非大样）按图名层号取图中标高文字。平面图里还有阳台、卫生间、楼梯平台等标高，
  "出现最多"并不可靠（D1 二层平面 3.700 出现 2 次、真实楼面 4.000 只有 1 次），因此要求互证：
  · 首层平面图中有 ±0.000 → 首层楼面 0.000（图中有架空层 / 夹层平面时不用此条）；
  · 其他层：平面图中的标高值同时出现在立面 / 剖面标高序列里，且恰好只有一个 → 采用；
  · 图中没有立面 / 剖面时，只有同一值出现 ≥ 3 次且占 60% 以上才采用，并标"仅平面图"；
  · 一张平面图含多层（标准层）时，不同标高值个数须与层数相等、且都见于立面 / 剖面（有的话）才逐层对应；
  其余情况记"不确定"并写明原因；
- 不同来源的同一楼层标高不一致（差 > 5 mm）记为矛盾；
- 层高 = 相邻两层楼面标高之差；地下室、屋顶层不计。
"""
import math
import re
from collections import Counter, defaultdict

from drawing.sheets import cn_to_int

ELEV_RE = re.compile(r"^\s*(±|\+|-|−)?\s*(\d{1,3}\.\d{2,3})\s*(m|M)?\s*$")


def parse_elev(text):
    if not text:
        return None
    m = ELEV_RE.match(text.replace("%%p", "±").replace("%%P", "±"))
    if not m:
        return None
    v = float(m.group(2))
    if m.group(1) in ("-", "−"):
        v = -v
    return round(v, 3)


def _text_box(ts):
    """若干单行文字的范围估计（左下基线起算，供定位图标注，10/22）。"""
    from drawing.texts import text_width
    box = None
    for t in ts:
        h = t.height if t.height > 0 else 300.0
        b = (t.p[0], t.p[1] - 0.3 * h, t.p[0] + text_width(t.text or "", h), t.p[1] + h)
        box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    if box is None:
        return None
    pad = 0.3 * max((t.height for t in ts), default=300.0)
    return [round(box[0] - pad), round(box[1] - pad), round(box[2] + pad), round(box[3] + pad)]


def _floor_anchors(floors, tables, layout, by_view, where):
    """各楼层在图上的标注位置（10/22）：优先楼层标高表中对应行；否则该层平面图的图名与该层楼面标高文字。"""
    out = {}
    # 只出现在平面图名中、没有确定楼面标高的楼层（如层高只来自"层高：3.0M"文字）：标出该层平面图名
    for vw in layout.views:
        if vw.is_floor_plan:
            for f in vw.floors or []:
                floors = {f: {"elev": None}, **floors} if f not in floors else floors
    for f, rec in floors.items():
        row = next((r for tb in tables for r in tb["rows"] if r["floor"] == f and r.get("box")), None)
        if row is not None:
            out[str(f)] = {"box": row["box"], "location": row["location"], "basis": "楼层标高表"}
            continue
        for vw in layout.views:
            if not vw.is_floor_plan or f not in (vw.floors or []):
                continue
            from drawing.texts import text_width
            h = vw.height if vw.height > 0 else 500.0
            box = [vw.p[0] - 0.3 * h, vw.p[1] - 0.5 * h, vw.p[0] + text_width(vw.title, h) + 0.3 * h, vw.p[1] + 1.3 * h]
            boxes = [[round(v) for v in box]]
            el = [t for v, t in by_view.get(id(vw), []) if rec["elev"] is not None and abs(v - rec["elev"]) < 0.0005]
            if el:
                boxes.append(_text_box(el[:1]))
            out[str(f)] = {"box": boxes[0], "boxes": boxes, "location": where(vw.p), "basis": "平面图图名与楼面标高"}
            break
    # 屋面标高（楼层标高表中的"屋面"行）：顶层层高的被减数，R1 顶层的定位图一并圈出（10/22）
    roof = next((r for tb in tables for r in tb["rows"] if r["floor"] is None and "屋" in r["label"] and r.get("box")), None)
    if roof is not None:
        out["roof"] = {"box": roof["box"], "location": roof["location"], "basis": "楼层标高表（屋面）"}
    return out


def _table_levels(world, where):
    """楼层标高表：表头"楼层"右侧不远处有"标高"的列对，向下逐行取 (层号, 标高)。"""
    texts = [t for t in world.texts if t.text and t.status in ("ok", "merged")]
    heads = [t for t in texts if t.text.strip() == "楼层"]
    out = []
    for h in heads:
        mate = [t for t in texts if t.text.strip() in ("标高", "标高(m)", "标高（m）", "楼面标高")
                and 0 < t.p[0] - h.p[0] < 8 * max(h.height, 300) and abs(t.p[1] - h.p[1]) < 0.6 * max(h.height, 300)]
        if not mate:
            continue
        e = min(mate, key=lambda t: t.p[0] - h.p[0])
        step = max(h.height, 200) * 1.2
        col_f = [t for t in texts if abs(t.p[0] - h.p[0]) < 3 * max(h.height, 200) and 0 < h.p[1] - t.p[1] < 60 * step]
        col_e = [t for t in texts if abs(t.p[0] - e.p[0]) < 3 * max(h.height, 200) and 0 < h.p[1] - t.p[1] < 60 * step]
        rows = []
        for f in sorted(col_f, key=lambda t: -t.p[1]):
            lab = f.text.strip()
            n = cn_to_int(re.sub(r"[层F]$", "", lab)) if re.fullmatch(r"[一二三四五六七八九十两\d]{1,3}[层F]?", lab) else None
            same = [t for t in col_e if abs(t.p[1] - f.p[1]) < 0.6 * max(f.height, 200)]
            v = parse_elev(same[0].text) if len(same) == 1 else None
            if n is not None or lab in ("屋面", "屋顶", "机房", "机房层", "屋面层"):
                rows.append({"label": lab, "floor": n, "elev": v, "location": where(f.p),
                             "box": _text_box([f] + same[:1]),
                             "note": "" if v is not None else "该行标高读不到或有多个值"})
        if rows:
            out.append({"location": where(h.p), "rows": rows})
    # 同一张表可能被多个视图引用（D2 每张平面都有一份），按内容去重
    uniq, seen = [], set()
    for tb in out:
        key = tuple((r["label"], r["elev"]) for r in tb["rows"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(tb)
    return uniq


def extract_levels(world, layout, facts):
    where = layout.where
    elev_texts = []
    for t in world.texts:
        if t.status not in ("ok", "merged") or not t.text:
            continue
        v = parse_elev(t.text)
        if v is None:
            continue
        v_ = layout.view_of(t.p)
        elev_texts.append((v, t, v_))

    by_view = defaultdict(list)
    for v, t, vw in elev_texts:
        by_view[id(vw) if vw else None].append((v, t))
    views = {id(v): v for v in layout.views}

    plan_levels, series = [], []
    for vid, items in by_view.items():
        vw = views.get(vid)
        if vw is not None and vw.type in ("立面", "剖面"):
            series.append({"view": vw.title, "values": sorted({v for v, _ in items}), "location": where(vw.p)})
    series_vals = {v for s_ in series for v in s_["values"]}
    has_podium = any(re.search(r"架空|夹层", v.title) for v in layout.views)   # 有架空层时首层楼面不一定是 ±0.000
    for vid, items in by_view.items():
        vw = views.get(vid)
        vals = [v for v, _ in items]
        if vw is None or not vw.is_floor_plan:
            continue
        cnt = Counter(vals)
        rec = {"view": vw.title, "floors": vw.floors, "values": sorted(cnt.items()), "location": where(vw.p),
               "floor_elev": {}, "basis": "", "note": ""}
        if not vw.floors:
            rec["note"] = vw.floor_note or "图名中没有层号"
        elif len(vw.floors) == 1:
            f = vw.floors[0]
            inter = sorted(set(cnt) & series_vals)
            if f == 1 and 0.0 in cnt and not has_podium:
                rec["floor_elev"], rec["basis"] = {f: 0.0}, "首层平面图中的 ±0.000"
            elif series_vals:
                if len(inter) == 1:
                    rec["floor_elev"], rec["basis"] = {f: inter[0]}, "平面图标高且见于立面/剖面"
                else:
                    rec["note"] = (f"平面图标高中有 {len(inter)} 个见于立面/剖面（{', '.join(f'{x:.3f}' for x in inter)}），无法确定楼面标高"
                                   if inter else "平面图标高均未见于立面/剖面标高序列，无法确定楼面标高")
            else:
                top, n = cnt.most_common(1)[0]
                if n >= 3 and n / len(vals) >= 0.6:
                    rec["floor_elev"], rec["basis"] = {f: top}, "仅平面图（同一值多次出现）"
                else:
                    rec["note"] = "图中标高值分散且没有立面/剖面可互证，无法确定楼面标高"
        else:
            distinct = sorted(cnt)
            if len(distinct) != len(vw.floors):
                rec["note"] = f"图名含 {len(vw.floors)} 层，图中有 {len(distinct)} 个不同标高值，无法逐层对应"
            elif series_vals and not set(distinct) <= series_vals:
                rec["note"] = "多层平面的标高值未全部见于立面/剖面，无法逐层对应"
            else:
                rec["floor_elev"], rec["basis"] = dict(zip(sorted(vw.floors), distinct)), "多层平面标高逐层对应"
        plan_levels.append(rec)

    tables = _table_levels(world, where)

    # ---- 合并各来源的楼层标高 ----
    cand = defaultdict(list)       # 层号 → [(标高, 来源)]
    for tb in tables:
        for r in tb["rows"]:
            if r["floor"] is not None and r["elev"] is not None:
                cand[r["floor"]].append((r["elev"], "楼层标高表"))
    for pl in plan_levels:
        for f, e in pl["floor_elev"].items():
            cand[f].append((e, f"平面图：{pl['view']}"))
    floors, conflicts = {}, []
    for f in sorted(cand):
        vals = cand[f]
        lo, hi = min(v for v, _ in vals), max(v for v, _ in vals)
        if hi - lo > 0.005:
            conflicts.append({"floor": f, "values": vals})
        else:
            floors[f] = {"elev": vals[0][0], "sources": sorted({s for _, s in vals})}

    above = sorted(f for f in floors if f >= 1)
    heights = []
    for a, b in zip(above, above[1:]):
        if b == a + 1:
            heights.append({"floor": a, "height_m": round(floors[b]["elev"] - floors[a]["elev"], 3), "from": "标高差"})
    gaps = [f for f in range(1, (above[-1] if above else 0) + 1) if f not in floors]

    view_floor = {v.title: v.floors for v in layout.views if v.is_floor_plan}
    sh_text = []
    for st in facts.get("storey_heights", []):
        st = dict(st)
        fl = view_floor.get(st["location"].get("view", ""), [])
        label = re.sub(r"[\s:：,，;；、。()（）]", "", st["floor"].get("label", ""))
        # 只有"层高：…""本层层高…"这类没写楼层的，才按所在单层平面图归层；写了别的前缀（如"地下室""机房"）的不归
        if st["floor"].get("from") is None and len(fl) == 1 and (label.endswith(("本层", "本")) or not re.search(r"[一-鿿]", label)):
            st["floor"] = {"from": fl[0], "to": fl[0], "label": f"所在平面图（{st['location']['view']}）"}
        sh_text.append(st)
    roof = [r["elev"] for tb in tables for r in tb["rows"] if r["floor"] is None and r["elev"] is not None and "屋" in r["label"]]

    # ---- 地上层数（图上）：楼层平面图名中的最高层号、楼层标高表中的最高层号 ----
    plan_top = max((f for v in layout.views if v.is_floor_plan for f in v.floors if f >= 1), default=None)
    table_top = max((r["floor"] for tb in tables for r in tb["rows"] if r["floor"] and r["floor"] >= 1), default=None)
    top = {"plan": plan_top, "table": table_top, "text": sorted({x["value"] for x in facts.get("floors", [])})}
    # ---- 室内外高差：说明文字优先；否则取"室外地坪 / 室外地面"等文字 4 m 内的负标高（-2.000 ~ 0）----
    # 不取"图中最低的负标高"：S1 中最低的是地下室标高（-2.950），会被误当作室外地坪
    diff_text = sorted({x["value_m"] for x in facts.get("level_diff", []) if x["value_m"] is not None})
    marks = [t.p for t in world.texts if t.text and t.status in ("ok", "merged") and "室外" in t.text and len(t.text) <= 12]
    near = sorted({v for v, t, vw in elev_texts if -2.0 <= v < 0 and any(math.dist(t.p, q) <= 4000 for q in marks)})
    outdoor = {"text": diff_text, "outdoor_marked": near,
               "outdoor_elev": near[0] if len(near) == 1 else None,
               "note": "" if len(near) <= 1 else f"室外地坪附近有多个负标高：{near}"}
    # 标高有冲突的楼层也给出位置（标出楼层表行或该层平面图名，供用户核对）
    anchors = _floor_anchors({**{c["floor"]: {"elev": None} for c in conflicts}, **floors}, tables, layout, by_view, where)
    return {"floor_anchors": anchors, "elev_text_count": len(elev_texts), "roof_elev_table": sorted(set(roof)), "top_floor": top, "outdoor": outdoor, "plan_levels": plan_levels, "tables": tables, "series": series,
            "floors": {str(k): v for k, v in floors.items()}, "conflicts": conflicts, "storey_heights_by_elev": heights,
            "missing_floors": gaps,
            "storey_heights_text": sh_text, "floors_text": facts.get("floors", []),
            "height_text": facts.get("height", []), "level_diff_text": facts.get("level_diff", [])}
