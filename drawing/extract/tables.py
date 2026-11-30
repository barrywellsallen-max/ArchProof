# -*- coding: utf-8 -*-
"""图纸一致性用的表格与标注（V0.2 第二次交付，10/30）：门窗表、面积表（套型 / 户型技术经济指标）、房间面积文字、平面图上的门窗编号。

只读取文字的位置与内容，按"表头一行 + 数据行按纵坐标分行、按表头横坐标分列"识别表格，不依赖表格线：
天正"门窗表""门窗明细表"与开发集 D2 的"标准层住宅技术经济指标"都是 PUB_TAB / PUB_TEXT 上的单行文字，每格一段。
读不出表格结构（找到表头但没有数据行、列对不上）时如实记为"读不出"，不猜。
"""
import re
from collections import defaultdict
from math import dist

from drawing.geom import object_id

SIZE_RE = re.compile(r"(\d{3,4})\s*[xX×*]\s*(\d{3,4})")
AREA_TEXT_RE = re.compile(r"^(?:[^\d]{0,8}?)(\d{1,4}(?:\.\d{1,2})?)\s*(?:㎡|m²|m2|M2|平方米)$")
NUM_RE = re.compile(r"^\d{1,4}(?:\.\d{1,2})?$")
DW_CODE_RE = re.compile(r"^[A-Z]{0,4}(?:M|C|MC|TLM|TLC|FM|FC|BYC|LC|GC|PC|JM|YM|DK)[A-Z甲乙丙]?[-\d]{0,6}[A-Za-z\d\-]*$")
WINDOW_CODE_RE = re.compile(r"^[A-Z]{0,4}(?:C|BYC|LC|GC|PC|TC)[A-Z甲乙丙]?\d")


def _clean(s):
    return re.sub(r"\s+", "", s or "")


def _texts(world):
    out = []
    for t in world.texts:
        if t.p and t.text and t.status in ("ok", "merged"):
            out.append((t.p, _clean(t.text), t.layer or "", abs(t.height or 0) or 300.0))
    return out


def _text_refs(world):
    """(位置, 文字) → {handle, instances}（V0.2.5：表格单元格、面积文字、户型标注取句柄）。同位置同文字的重复图元取第一条。"""
    out = {}
    for t in world.texts:
        if t.p and t.text and t.status in ("ok", "merged"):
            out.setdefault((t.p, _clean(t.text)), world.ref(t.handle))
    return out


NO_REF = {"handle": None, "instances": None}


def _rows(cands, y0, h, step_max):
    """表头下方的数据行：按纵坐标分行（行内高差 < 0.45 字高），遇到大于 step_max 的空档停止。"""
    rows = defaultdict(list)
    for p, s, lay, hh in sorted(cands, key=lambda x: -x[0][1]):
        if p[1] >= y0 - 0.5 * h:
            continue
        key = next((k for k in rows if abs(k - p[1]) < 0.45 * h), None)
        rows[key if key is not None else p[1]].append((p, s))
    ys = sorted(rows, reverse=True)
    out, last = [], y0
    for y in ys:
        if last - y > step_max:
            break
        out.append((y, sorted(rows[y], key=lambda x: x[0][0])))
        last = y
    return out


def _col(row, x, tol):
    """一行中离列中心 x 最近（且在 tol 以内）的格子文字。"""
    best = min(((abs(p[0] - x), s) for p, s in row), default=(None, None))
    return best[1] if best[0] is not None and best[0] <= tol else None


# ---------------------------------------------------------------- 门窗表
def _cell_ref(row, value, refs):
    """一行中文字等于 value 的格子的句柄；没有为 NO_REF。"""
    return next(((refs or {}).get((p, s), NO_REF) for p, s in row if s == value), NO_REF)


def door_window_tables(texts, layout, refs=None):
    """门窗表：表头含"设计编号"（或"编号"且同行有"洞口尺寸"）。→ [{title, view, x, y, rows: [{code, type, width_mm, height_mm, qty}], status, note}]"""
    tables = []
    for p, s, lay, h in texts:
        if s not in ("设计编号", "编号", "门窗编号"):
            continue
        # 表头可能有两行（"洞口尺寸"下分"宽度 / 高度"，"数量"下分各层与"合计"）：取设计编号上下 2.5 倍字高以内的文字
        head = [(q, t) for q, t, l2, h2 in texts if l2 == lay and abs(q[1] - p[1]) < 2.5 * h and -6000 < q[0] - p[0] < 30000
                and re.search(r"[一-鿿]", t)]            # 表头格子都是中文；编号、尺寸、数字是数据行
        names = {t: q for q, t in head}
        size_col = next((q for t, q in names.items() if "洞口尺寸" in t or t in ("尺寸", "规格")), None)
        w_col = next((q for t, q in names.items() if t in ("宽度", "宽", "洞口宽", "宽(mm)")), None)
        h_col = next((q for t, q in names.items() if t in ("高度", "高", "洞口高", "高(mm)")), None)
        if s == "编号" and size_col is None and w_col is None:
            continue
        y_head = min([q[1] for q, t in head if abs(q[1] - p[1]) < 2.5 * h] + [p[1]])
        qty_col = next((q for t, q in names.items() if t in ("合计", "总数", "数量合计")), None) or \
            next((q for t, q in names.items() if t in ("数量", "樘数", "数量(樘)", "数量（樘）")), None)
        type_col = next((q for t, q in names.items() if t in ("类型", "类别", "名称")), None)
        title = next((t for q, t, l2, h2 in texts if re.search(r"门窗(表|统计|明细)", t) and len(t) <= 12
                      and abs(q[0] - p[0]) < 15000 and 0 < q[1] - p[1] < 8 * h), None)
        # 数据格可能被改到别的图层（D1-E2 把"4""1000X2100"重新打在 PUB_TEXT 上，10/30）：其他图层只取表头列范围内的编号、尺寸、数字，不取图框文字
        x_lo, x_hi = min(q[0] for q, _ in head) - 1200, max(q[0] for q, _ in head) + 1200
        cands = [(q, t, l2, h2) for q, t, l2, h2 in texts if -8000 < q[0] - p[0] < 30000 and q[1] < p[1]
                 and (l2 == lay or (x_lo <= q[0] <= x_hi and (NUM_RE.match(t) or SIZE_RE.fullmatch(t) or DW_CODE_RE.match(t.upper()))))]
        rows = _rows(cands, y_head, h, step_max=6 * h)
        types = [(y, _col(r, type_col[0], 1500)) for y, r in rows] if type_col else []
        out = []
        for y, r in rows:
            code = _col(r, p[0], max(1200, 3 * h))
            if not code or not DW_CODE_RE.match(code.upper()):
                continue
            size = None
            cells = {"code": _cell_ref(r, code, refs)}          # 单元格句柄（V0.2.5）
            if w_col is not None and h_col is not None:
                wv, hv = _col(r, w_col[0], 800), _col(r, h_col[0], 800)
                size = (int(float(wv)), int(float(hv))) if wv and hv and NUM_RE.match(wv) and NUM_RE.match(hv) else None
                cells["width"], cells["height"] = _cell_ref(r, wv, refs), _cell_ref(r, hv, refs)
            elif size_col is not None:
                st = _col(r, size_col[0] + 400, 2000)
                m = SIZE_RE.search(st or "")
                size = (int(m.group(1)), int(m.group(2))) if m else None
                cells["size"] = _cell_ref(r, st, refs)
            qty = None
            if qty_col is not None:
                qt = _col(r, qty_col[0], 1500)
                qty = int(float(qt)) if qt and NUM_RE.match(qt) else None
                cells["qty"] = _cell_ref(r, qt, refs)
            tp = next((t for yy, t in sorted(types, key=lambda x: abs(x[0] - y)) if t and not DW_CODE_RE.match(t.upper())), "")
            out.append({"code": code.upper(), "type": tp, "width_mm": size[0] if size else None, "height_mm": size[1] if size else None,
                        "qty": qty, "y": round(y), **cells["code"], "cells": cells})
        if not out and title is None:
            continue              # 没有数据行、附近也没有"门窗表"标题：多为图签中的"设计编号"栏，不是门窗表
        title = title or "门窗表"
        v = layout.view_of(p) if layout else None
        status = "读出" if out else "读不出"
        note = "" if out else "找到门窗表表头，但表头下方读不出编号行"
        if out and qty_col is None:
            note = "表头中没有\"数量\"列，只核对编号与尺寸"
        key = (round(p[0] / 1000), round(p[1] / 1000))
        if any(t["_key"] == key for t in tables):
            continue
        tables.append({"_key": key, "title": title, "view": v.title if v is not None else "", "x": round(p[0]), "y": round(p[1]),
                       "layer": lay, "rows": out, "status": status, "note": note, "has_qty": qty_col is not None,
                       "has_size": size_col is not None or (w_col is not None and h_col is not None)})
    for t in tables:
        t.pop("_key")
    return tables


# ---------------------------------------------------------------- 面积表（套型 / 户型技术经济指标）
AREA_HEAD = {"type": ("户型编号", "户型", "套型编号", "编号"), "use": ("套内使用面积",), "build": ("套型建筑面积",), "count": ("户数",)}


def area_tables(texts, refs=None):
    """面积表：表头行同时有"套内使用面积"（或"套型建筑面积"）与户型 / 套型编号列。→ [{x, y, rows: [{type, use_m2, build_m2, count}], status, note}]"""
    tables = []
    for p, s, lay, h in texts:
        if s not in AREA_HEAD["use"] + AREA_HEAD["build"]:
            continue
        head = [(q, t) for q, t, l2, h2 in texts if l2 == lay and abs(q[1] - p[1]) < 0.6 * h and abs(q[0] - p[0]) < 20000]
        cols = {k: next((q for q, t in head if t in names), None) for k, names in AREA_HEAD.items()}
        if cols["type"] is None or (cols["use"] is None and cols["build"] is None):
            continue
        key = (round(cols["type"][0] / 1000), round(p[1] / 1000))
        if any(t["_key"] == key for t in tables):
            continue
        cands = [(q, t, l2, h2) for q, t, l2, h2 in texts if l2 == lay and abs(q[0] - p[0]) < 20000 and q[1] < p[1]]
        rows = []
        for y, r in _rows(cands, p[1] - h, h, step_max=5 * h):
            tp = _col(r, cols["type"][0] + 300, 1200)
            if not tp or not re.match(r"^[A-Z]{1,2}\d{0,2}[a-z]?$", tp):
                continue

            def num(c):
                v = _col(r, c[0] + 300, 1200) if c is not None else None
                return float(v) if v and NUM_RE.match(v) else None
            rows.append({"type": tp, "use_m2": num(cols["use"]), "build_m2": num(cols["build"]), "count": num(cols["count"]), **_cell_ref(r, tp, refs)})
        tables.append({"_key": key, "x": round(p[0]), "y": round(p[1]), "layer": lay, "rows": rows,
                       "status": "读出" if rows else "读不出",
                       "note": "" if rows else "找到面积表表头，但读不出户型行"})
    for t in tables:
        t.pop("_key")
    return tables


# ---------------------------------------------------------------- 房间面积文字、平面图上的门窗编号
def area_texts(texts, layout, refs=None):
    out = []
    for p, s, lay, h in texts:
        m = AREA_TEXT_RE.match(s)
        if not m or "建筑面积" in s or "总" in s:
            continue
        v = layout.view_of(p) if layout else None
        if v is not None and not v.is_floor_plan:
            continue
        out.append({"text": s, "value_m2": float(m.group(1)), "x": round(p[0]), "y": round(p[1]), "layer": lay, **(refs or {}).get((p, s), NO_REF)})
    return out


def plan_codes(world, layout, doors):
    """楼层平面中的门窗块与编号：门取读图层的门（drawing/extract/doors.py）；窗按块属性或 1.2 m 内唯一的门窗编号文字。
    → ([{kind: 门|窗, code, width_mm, view, floors, x, y, object_id, handle, instances, code_handle, code_instances}],
    {blocks: 楼层平面门窗块樘数（按代表楼层数计）, coded: 其中读到编号的}, 楼层平面全部的窗（含没有编号的，V0.2.5）)"""
    from drawing.geom import PointIndex
    from drawing.model import vec_len
    out = []
    totals = {"blocks": 0, "coded": 0}

    def count(floors, coded):
        k = max(1, len(floors or []))
        totals["blocks"] += k
        totals["coded"] += k if coded else 0
    for d in doors.get("doors", []):
        loc = d.get("location") or {}
        if not layout or not layout.views or loc.get("view"):
            count(loc.get("floors"), d.get("code"))
        if d.get("code"):
            out.append({"kind": "门", "code": d["code"].upper().replace(" ", ""), "width_mm": d.get("width_mm"), "view": loc.get("view", ""),
                        "floors": loc.get("floors") or [], "x": loc.get("x"), "y": loc.get("y"), "object_id": d["object_id"],
                        "handle": d.get("handle"), "instances": d.get("instances"), "code_handle": d.get("code_handle"), "code_instances": d.get("code_instances")})
    wtexts = [t for t in world.texts if t.p and t.text and ("WINDOW_TEXT" in t.layer.upper() or "门窗-编号" in t.layer or "门窗编号" in t.layer)]
    idx = PointIndex([(t.p, t) for t in wtexts], cell=2000.0)
    seen = set()
    windows = []
    for w in world.windows:
        if not w.p or w.m is None:
            continue
        key = (w.name, round(w.p[0] / 10), round(w.p[1] / 10))
        if key in seen:
            continue
        seen.add(key)
        v = layout.view_of(w.p) if layout else None
        if layout and layout.views and (v is None or not v.is_floor_plan):
            continue
        attr = next((a for a in w.attribs if a.text and a.text.strip()), None)
        code = attr.text.strip() if attr else None
        code_text = attr
        if code is None:
            near = sorted({_clean(t.text) for _, t in idx.near(w.p, 1200.0)})
            near = [c for c in near if WINDOW_CODE_RE.match(c.upper())]
            code = near[0] if len(near) == 1 else None
            if code:
                code_text = min((t for _, t in idx.near(w.p, 1200.0) if _clean(t.text) == code), key=lambda t: (dist(t.p, w.p), t.handle or ""))
        loc = layout.where(w.p) if layout else {}
        count(loc.get("floors"), code)
        ref, cref = world.ref(w.handle), world.ref(code_text.handle) if code_text is not None else NO_REF
        rec = {"object_id": object_id("window", w.p[0], w.p[1], w.name), "width_mm": round(vec_len(w.m, (1.0, 0.0))), "view": loc.get("view", ""),
               "floors": loc.get("floors") or [], "x": round(w.p[0]), "y": round(w.p[1]), **ref,
               "code_handle": cref["handle"], "code_instances": cref["instances"]}
        windows.append({**rec, "code": code.upper().replace(" ", "") if code else None})
        if not code:
            continue
        out.append({"kind": "窗", "code": code.upper().replace(" ", ""), **rec})
    return out, totals, windows


TYPE_LABEL_RE = re.compile(r"^([A-Z]{1,2}\d{0,2}[a-z]?)(?:户型|套型|型)?$")


def type_labels(texts, layout, refs=None):
    """楼层平面中的户型标注（如"A1""A1户型"），供面积表与户对账。"""
    out = []
    for p, s, lay, h in texts:
        m = TYPE_LABEL_RE.match(s)
        if not m or DW_CODE_RE.match(s.upper()):
            continue
        v = layout.view_of(p) if layout else None
        if v is not None and not v.is_floor_plan:
            continue
        out.append({"type": m.group(1), "x": round(p[0]), "y": round(p[1]), "layer": lay, **(refs or {}).get((p, s), NO_REF)})
    return out


def extract_tables(world, layout, doors):
    texts = _texts(world)
    refs = _text_refs(world)
    codes, totals, windows = plan_codes(world, layout, doors)
    return {"door_window": door_window_tables(texts, layout, refs), "area": area_tables(texts, refs), "area_texts": area_texts(texts, layout, refs),
            "plan_codes": codes, "plan_totals": totals, "windows": windows, "type_labels": type_labels(texts, layout, refs)}
