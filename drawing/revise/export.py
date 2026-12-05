# -*- coding: utf-8 -*-
"""审图批注图与修订清单的导出（V0.4，docs/图纸自查规则_V0.4.md 第二、三节）。

- build_model(result, analysis)：页面模型——每个图名一页，批注框、编号、两行文字、虚线建议，世界坐标；修订清单的每一行；
  批注框是直线矩形（前端打磨 11/08 修订，原为云线）：问题 / 建议 / 需核对一律实线，只靠颜色区分；虚线只用于虚线修改建议；
- to_dxf：批注 DXF（ezdxf），只含批注与建议图元，坐标与原图一致，基点 0,0 叠到原图上；不修改用户的 DWG；
- to_pdf：每个图名一页，原图淡色 + 批注 + 图例 + 图签；
- to_xlsx / list_pdf：修订清单。
页面内查看用 page_payload（换算到页面坐标的路径，底图由接口层按需生成）。
"""
import hashlib
import io
import json
import math
import re
from collections import OrderedDict
from pathlib import Path

from drawing.revise.annotate import annotated_items, guess_parts, guess_text
from drawing.rules.common import FAIL, SUGGEST, UNKNOWN

DISCLAIMER = "AI 可能会犯错，结果仅供参考。"
PARTIAL_NOTE = "通俗说明尚未全部生成，部分说明为模板文字。"      # V0.4.1：说明在后台生成中时下载的文件
SYSTEM_VERSION = "图纸自查 V0.4"
LAYERS = {FAIL: "AI审图批注_问题", SUGGEST: "AI审图批注_建议", UNKNOWN: "AI审图批注_需核对"}
SUGGEST_LAYER = "AI修订建议"
ACI = {FAIL: 1, SUGGEST: 30, UNKNOWN: 5, "建议线": 6}
RGB = {FAIL: (0.85, 0.0, 0.0), SUGGEST: (0.95, 0.5, 0.0), UNKNOWN: (0.0, 0.25, 0.8), "建议线": (0.7, 0.0, 0.7)}
CLOUD_MARGIN_MM, CLOUD_MIN_MM = 200.0, 800.0          # 批注框外扩与最小边长（沿用 V0.4 云线框的尺寸）
OTHER_PAGE = "其他图面"
ONE_MARK_RULES = ("R4", "R11", "R15")          # 这几条的第一个标注就是门；后面的标注是房间轮廓或方向，不进批注框
MERGE = json.loads(Path(__file__).with_name("revise_config.json").read_text(encoding="utf-8"))["merge_marks"]      # 前端打磨第三轮 Q4


# ---------------------------------------------------------------- 批注框
def _mark_points(mk):
    if "poly" in mk:
        return mk["poly"]
    if "route" in mk:
        return mk["route"]
    if "arrow" in mk:
        return mk["arrow"]
    if "rect" in mk:
        a, b, c, d = mk["rect"]
        return [[a, b], [c, d]]
    if "circle" in mk:
        x, y, r = mk["circle"]
        return [[x - r, y - r], [x + r, y + r]]
    return []


def cloud_box(rid, it):
    """检查项的批注框（世界坐标）；没有可标对象时 None。坐标取定位图同一份标注。"""
    figs = it.get("figures") or []
    if not figs:
        return None
    marks = figs[0].get("marks") or []
    if rid in ONE_MARK_RULES or it.get("door_id"):
        marks = marks[:1]
    pts = [p for mk in marks for p in _mark_points(mk)]
    if not pts:
        return None
    x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
    x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
    grow = lambda a, b: ((a + b) / 2 - max(b - a + 2 * CLOUD_MARGIN_MM, CLOUD_MIN_MM) / 2, (a + b) / 2 + max(b - a + 2 * CLOUD_MARGIN_MM, CLOUD_MIN_MM) / 2)   # noqa: E731
    x0, x1 = grow(x0, x1)
    y0, y1 = grow(y0, y1)
    return [round(x0), round(y0), round(x1), round(y1)]


def frame_vertices(box):
    """批注框 → 直线矩形的四个角点（顺时针，左下起）。前端打磨 11/08：原为云线（波浪线），改为直线矩形。"""
    x0, y0, x1, y1 = box
    return [[x0, y0], [x0, y1], [x1, y1], [x1, y0]]


# ---------------------------------------------------------------- 页面模型
def plan_extents(analysis):
    """平面视图的范围：[(图名, 外包矩形)]。门的定位信息里可能没有图名（图上没有识别出视图），按位置归到平面视图，同一张平面不拆成两页。"""
    out = []
    for v in ((analysis or {}).get("plan") or {}).get("views", []):
        ext = _view_extent(analysis, v.get("title"))
        if ext:
            out.append((v["title"], ext))
    return out


def _page_title(rid, it, plans=()):
    loc = it.get("location") or {}
    if it.get("my_rule_id"):
        return "我的规则 / " + (loc.get("view") or OTHER_PAGE)
    if loc.get("view"):
        return loc["view"]
    box = cloud_box(rid, it)
    if box:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for title, e in plans:
            if e[0] <= cx <= e[2] and e[1] <= cy <= e[3]:
                return title
    figs = it.get("figures") or []
    if len(figs) > 1 and figs[1].get("title"):
        return figs[1]["title"].removeprefix("全图：")
    return OTHER_PAGE


def _page_id(title):
    return "p" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]


def _suggest_text(s):
    if not s:
        return ""
    if s.get("available") and s.get("schemes"):
        return "有：" + "；".join(f"方案 {x['no']} {x['summary']}" if len(s["schemes"]) > 1 else x["summary"] for x in s["schemes"])
    return "无：" + (s.get("reason") or "未给出图形建议")


def row_key(rid, object_id, nth=1):
    return f"{rid}|{object_id}|{nth}"


PLACEHOLDER_VIEW = "（全图，未识别视图图名）"
ROOM_SEP = re.compile(r"(\s*↔\s*|、|，|；)")


def place_of(view, loc, obj, multi_sheet):
    """问题清单第二行的精简位置（前端打磨第二轮 P7，只用于页面显示，不进导出文件）：
    图名未识别时不写占位图名；"图框N"只在一张图有多个图框时写；房间名后的"?"（推测）拆成 guess 标记，前端用浅色加"推测"显示。
    → {"view", "sheet", "floors", "rooms": [{"text", "guess"} | {"sep"}], "axis"}；各项都为空时 rooms 退回检查对象。"""
    from drawing.sheets import floor_text
    v = view if view and view not in (OTHER_PAGE, PLACEHOLDER_VIEW) else ""
    sheet = loc.get("sheet") or ""
    sheet = sheet if multi_sheet and sheet and sheet != v and not (loc.get("view") and sheet == loc.get("view")) else ""
    rooms = []
    for tok in ROOM_SEP.split(loc.get("rooms") or ""):
        if not tok:
            continue
        if ROOM_SEP.fullmatch(tok):
            rooms.append({"sep": tok.strip() or tok})
        else:
            t = tok.strip()
            g = t.endswith(("?", "？"))
            rooms.append({"text": t.rstrip("?？"), "guess": g})
    out = {"view": v, "sheet": sheet, "floors": floor_text(loc["floors"]) if loc.get("floors") else "", "rooms": rooms, "axis": loc.get("axis") or ""}
    if not any((v, sheet, out["floors"], rooms, out["axis"])):
        out["rooms"] = [{"text": obj, "guess": False}] if obj else []
    return out


def short_item(item, rooms):
    """问题清单首行的检查对象（P7）：检查项名称末尾括号里的房间（如"门 1100 mm（电梯井? ↔ 公共走道?）"）与第二行位置重复时去掉，
    只留"门 1100 mm"；括号内容与位置的房间不同时原样保留。只用于页面显示。"""
    m = re.match(r"^(.*\S)\s*（([^（）]*)）$", item or "")
    if m and rooms and re.sub(r"\s", "", m.group(2)) == re.sub(r"\s", "", rooms):
        return m.group(1)
    return item


def build_rows(result, analysis=None):
    """修订清单的每一行（规则文档第三节）。设计师反馈由接口层填入。"""
    plans = plan_extents(analysis)
    multi_sheet = len(((analysis or {}).get("layout") or {}).get("sheets") or []) > 1
    rows, seen = [], {}
    for rid, name, it in annotated_items(result):
        a = it["anno"]
        oid = it.get("object_id") or ""
        seen[(rid, oid)] = seen.get((rid, oid), 0) + 1
        nth = seen[(rid, oid)]
        cl = it.get("clause") or {}
        loc = it.get("location") or {}
        item = short_item(it.get("item") or "", loc.get("rooms") or "")
        line1 = guess_text(a["line1"])          # Q5：推测类别写作"电梯井（推测）"（旧结果中的"?"在这里改写）；页面按 *_parts 分段显示
        rows.append({**{k: it[k] for k in ("brief", "notes") if k in it}, "key": row_key(rid, oid, nth), "code": a["code"], "group": a["group"], "rule_id": rid, "rule_name": name, "object_id": oid, "nth": nth, "status": it["status"],
                     "view": _page_title(rid, it, plans), "floors": loc.get("floors") or [], "location": guess_text(loc.get("text") or ""), "object": guess_text(loc.get("rooms") or it.get("item") or ""),
                     "item": guess_text(item), "item_parts": guess_parts(item),
                     "line1": line1, "line1_parts": guess_parts(line1), "line2": a["line2"], "line2_source": a.get("line2_source"), "basis": (f"{cl.get('standard_code')} 第 {cl.get('clause_id')} 条" if cl.get("clause_id") else ""),
                     "clause_text": cl.get("text") or "", "suggestion": _suggest_text(it.get("suggestion")), "has_suggestion": bool((it.get("suggestion") or {}).get("available")),
                     "page_id": _page_id(_page_title(rid, it, plans)) if cloud_box(rid, it) else None,
                     "place": place_of(_page_title(rid, it, plans), loc, loc.get("rooms") or it.get("item") or "", multi_sheet)})
    return rows


def _view_extent(analysis, title):
    """平面视图的范围：房间轮廓与墙线的外包矩形。"""
    for v in (analysis.get("plan") or {}).get("views", []):
        if v.get("title") != title:
            continue
        xs, ys = [], []
        for r in v.get("rooms", []):
            xs += [p[0] for p in r.get("outline") or []]
            ys += [p[1] for p in r.get("outline") or []]
        for s in v.get("wall_segs") or []:
            xs += [s[0], s[2]]
            ys += [s[1], s[3]]
        if xs:
            return [min(xs), min(ys), max(xs), max(ys)]
    return None


def _gap(a, b):
    """两个矩形之间的距离（重叠为 0）。"""
    dx = max(0.0, a[0] - b[2], b[0] - a[2])
    dy = max(0.0, a[1] - b[3], b[1] - a[3])
    return math.hypot(dx, dy)


def _union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def merge_marks(marks, gap_mm=None, max_span_mm=None, min_count=None):
    """前端打磨第三轮 Q4：同一编号组（group）、同一档位中相距很近的多处 → 一个框 + 一个标签"编号 共 N 处"。
    批注框之间的最短距离 ≤ gap_mm 的连成一簇（合成后的框边长不超过 max_span_mm）；不足 min_count 处的保持原样。
    合成的批注：code 为组编号，box 为各处的外包矩形，members 列出每一处（编号、框、第一行），label 为图上标签文字。
    只改图上怎么画，不改编号、问题清单、修订清单与判定。"""
    gap_mm = MERGE["gap_mm"] if gap_mm is None else gap_mm
    max_span_mm = MERGE["max_span_mm"] if max_span_mm is None else max_span_mm
    min_count = max(2, MERGE["min_count"] if min_count is None else min_count)
    clusters = [{"key": (m["group"], m["status"]), "box": list(m["box"]), "items": [m]} for m in marks]
    changed = True
    while changed:                      # 反复合并，直到没有可合并的两簇（链状相邻的多处也能连成一簇）
        changed = False
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                a, b = clusters[i], clusters[j]
                if a["key"] != b["key"] or _gap(a["box"], b["box"]) > gap_mm:
                    continue
                u = _union(a["box"], b["box"])
                if max(u[2] - u[0], u[3] - u[1]) > max_span_mm:
                    continue
                a["box"], a["items"] = u, a["items"] + b["items"]
                del clusters[j]
                changed = True
                break
            if changed:
                break
    out = []
    for c in clusters:
        its = c["items"]
        if len(its) < min_count:
            out.extend(its)
            continue
        its = sorted(its, key=lambda m: m["order"])
        first = its[0]
        box = [round(v) for v in c["box"]]
        group = first["code"] if first["group"].startswith("M-") else first["group"]
        group_code = f"{group}-group" if group.startswith("M-") else group
        out.append({**first, "code": group_code, "box": box, "frame": frame_vertices(box), "label": f"{group} 共 {len(its)} 处", "count": len(its),
                    "with_text": any(m["with_text"] for m in its), "entities": [e for m in its for e in m["entities"]],
                    "members": [{**{k: m[k] for k in ("brief", "notes") if k in m}, "code": m["code"], "box": m["box"], "line1": m["line1"]} for m in its]})
    out.sort(key=lambda m: m["order"])
    return out


HANDLED_FEEDBACK_VALUES = ("resolved", "disagree", "noted")


def is_handled_feedback(fb):
    """检查项反馈是否属于已处理（已核对 √ / 不认同 × / 单独备注）。"""
    return bool(fb) and fb.get("value") in HANDLED_FEEDBACK_VALUES


def build_model(result, analysis, feedback=None):
    """→ {"pages": [{page_id, title, floors, box, marks: [...]}], "rows": [...], "unplaced": 没有图上位置的条数}。
    同一编号组中相距很近的多处合成一个批注（merge_marks，前端打磨第三轮 Q4）。
    传入 feedback 时，批注页跳过已处理的条目（合成框只算未处理的，全处理完的不画），修订清单 rows 仍保留全部条目。"""
    pages, unplaced = OrderedDict(), 0
    first_of_group = set()
    plans = plan_extents(analysis)
    handled_keys = {k for k, v in (feedback or {}).items() if is_handled_feedback(v)}
    seen = {}
    for rid, _, it in annotated_items(result):
        oid = it.get("object_id") or ""
        seen[(rid, oid)] = seen.get((rid, oid), 0) + 1
        key = row_key(rid, oid, seen[(rid, oid)])
        if handled_keys and key in handled_keys:
            continue
        box = cloud_box(rid, it)
        if box is None:
            unplaced += 1
            continue
        title = _page_title(rid, it, plans)
        pg = pages.setdefault(title, {"page_id": _page_id(title), "title": title, "floors": [], "box": None, "marks": [], "sheet_box": None})
        pg["floors"] = sorted(set(pg["floors"]) | set((it.get("location") or {}).get("floors") or []))
        figs = it.get("figures") or []
        if len(figs) > 1 and figs[1].get("bbox"):
            pg["sheet_box"] = figs[1]["bbox"]
        a = it["anno"]
        text = a["group"] not in first_of_group
        first_of_group.add(a["group"])
        ents = [{**e, "scheme": sc["no"]} for sc in ((it.get("suggestion") or {}).get("schemes") or []) for e in sc.get("entities") or []]
        pg["marks"].append({**{k: it[k] for k in ("brief", "notes") if k in it}, "code": a["code"], "group": a["group"], "status": it["status"], "rule_id": rid, "box": box, "frame": frame_vertices(box), "line1": guess_text(a["line1"]), "line2": a["line2"],
                            "with_text": text, "entities": ents, "label": a["code"], "order": len(pg["marks"])})
    for pg in pages.values():
        pg["marks"] = merge_marks(pg["marks"])
        boxes = [m["box"] for m in pg["marks"]] + [[*e["pts"][0], *e["pts"][-1]] for m in pg["marks"] for e in m["entities"]]
        ext = _view_extent(analysis, pg["title"]) or pg.pop("sheet_box", None)
        pg.pop("sheet_box", None)
        if ext:
            boxes.append(list(ext))
        x0, y0 = min(min(b[0], b[2]) for b in boxes), min(min(b[1], b[3]) for b in boxes)
        x1, y1 = max(max(b[0], b[2]) for b in boxes), max(max(b[1], b[3]) for b in boxes)
        pad = max(x1 - x0, y1 - y0, 1000) * 0.03
        pg["box"] = [round(x0 - pad), round(y0 - pad), round(x1 + pad), round(y1 + pad)]
    model = {"pages": list(pages.values()), "rows": build_rows(result, analysis), "unplaced": unplaced}
    if result.get("my_rules"):
        model["my_rules"] = result["my_rules"]
    return model


# ---------------------------------------------------------------- 页面内查看
PAGE_PX = 1400


def _rect_path(pts, X, Y):
    """批注框角点 → SVG 路径：直线段闭合（前端打磨 11/08，原为云线圆弧）。"""
    return "M" + "L".join(f"{X(p[0]):.1f} {Y(p[1]):.1f}" for p in pts) + "Z"


def page_payload(pg):
    """世界坐标 → 页面坐标（与底图同一尺寸，前端直接叠加）。"""
    x0, y0, x1, y1 = pg["box"]
    s = PAGE_PX / max(x1 - x0, y1 - y0, 1.0)
    X = lambda x: (x - x0) * s          # noqa: E731
    Y = lambda y: (y1 - y) * s          # noqa: E731
    marks = []
    for m in pg["marks"]:
        b = m["box"]
        ents = []
        for e in m["entities"]:
            d = "M" + "L".join(f"{X(p[0]):.1f} {Y(p[1]):.1f}" for p in e["pts"])
            ents.append({"d": d, "scheme": e["scheme"], **({"text": e["text"], "x": round(X(e["at"][0]), 1), "y": round(Y(e["at"][1]), 1)} if e["kind"] == "dim" else {})})
        one = {**{k: m[k] for k in ("brief", "notes") if k in m}, "code": m["code"], "status": m["status"], "rule_id": m["rule_id"], "d": _rect_path(m["frame"], X, Y), "x": round(X(b[2]), 1), "y": round(Y(b[3]), 1),
               "cx": round(X((b[0] + b[2]) / 2), 1), "cy": round(Y((b[1] + b[3]) / 2), 1), "line1": m["line1"], "line1_parts": guess_parts(m["line1"]), "line2": m["line2"], "entities": ents,
               "label": m.get("label") or m["code"]}
        if m.get("members"):            # Q4：合成的批注列出每一处（页面坐标），浮窗里可逐处定位
            one["count"] = m["count"]
            one["members"] = [{**{k: x[k] for k in ("brief", "notes") if k in x}, "code": x["code"], "line1": x["line1"], "line1_parts": guess_parts(x["line1"]), "d": _rect_path(frame_vertices(x["box"]), X, Y),
                               "x": round(X(x["box"][2]), 1), "y": round(Y(x["box"][3]), 1), "cx": round(X((x["box"][0] + x["box"][2]) / 2), 1), "cy": round(Y((x["box"][1] + x["box"][3]) / 2), 1)}
                              for x in m["members"]]
        marks.append(one)
    # 阶段 3 任务 ③：box（该页的世界坐标 [x0, y0, x1, y1]，与 /layout 同一坐标系）与 scale（世界 mm → 页面像素），整套图画布据此把页面坐标换到世界坐标
    return {"page_id": pg["page_id"], "title": pg["title"], "floors": pg["floors"], "width": round((x1 - x0) * s, 1), "height": round((y1 - y0) * s, 1),
            "box": [x0, y0, x1, y1], "scale": s, "marks": marks}


# ---------------------------------------------------------------- DXF
def to_dxf(model, text_height=250.0, partial=False):
    """批注 DXF（文本，UTF-8）：只含批注与建议图元，四个图层，世界坐标。partial：说明未全部生成，在第一处批注上方注明（V0.4.1）。"""
    import ezdxf
    doc = ezdxf.new("R2010", setup=True)
    doc.styles.new("AI审图", dxfattribs={"font": "simhei.ttf"})
    for st, name in LAYERS.items():
        doc.layers.add(name, color=ACI[st], linetype="Continuous")         # 前端打磨 11/08：三档一律实线，只靠颜色区分
    doc.layers.add(SUGGEST_LAYER, color=ACI["建议线"], linetype="DASHED")     # 虚线只用于虚线修改建议
    if any(m["rule_id"].startswith("my-") for pg in model["pages"] for m in pg["marks"]):
        doc.layers.add("我的规则", color=5, linetype="Continuous")
    doc.header["$LTSCALE"] = 50.0
    msp = doc.modelspace()
    for pg in model["pages"]:
        for m in pg["marks"]:
            layer = "我的规则" if m["rule_id"].startswith("my-") else LAYERS[m["status"]]
            msp.add_lwpolyline(m["frame"], format="xy", close=True, dxfattribs={"layer": layer, "linetype": "BYLAYER"})
            x, y = m["box"][2], m["box"][3]
            msp.add_text(m.get("label") or m["code"], height=text_height * 1.4, dxfattribs={"layer": layer, "insert": (x + 60, y + 60), "style": "AI审图"})
            if m["with_text"]:
                msp.add_mtext(f"{m['line1']}\\P{m['line2']}" + (f"\\P（共 {m['count']} 处，各处见修订清单）" if m.get("count") else ""), dxfattribs={"layer": layer, "insert": (x + 60, y), "char_height": text_height, "width": text_height * 34, "attachment_point": 1, "style": "AI审图"})
            for e in m["entities"]:
                if e["kind"] == "dim":
                    msp.add_line(e["pts"][0], e["pts"][1], dxfattribs={"layer": SUGGEST_LAYER})
                    msp.add_text(e["text"], height=text_height, dxfattribs={"layer": SUGGEST_LAYER, "insert": (e["at"][0], e["at"][1] + 40), "style": "AI审图"})
                elif e["kind"] == "polyline":
                    msp.add_lwpolyline(e["pts"], dxfattribs={"layer": SUGGEST_LAYER})
                else:
                    msp.add_line(e["pts"][0], e["pts"][1], dxfattribs={"layer": SUGGEST_LAYER})
    first = next((m for pg in model["pages"] for m in pg["marks"]), None)
    if model.get("my_rules"):
        if "我的规则" not in doc.layers:
            doc.layers.add("我的规则", color=5)
        x, y = (first["box"][0], first["box"][3] + text_height * 8) if first else (0, 0)
        msp.add_mtext("我的规则\\P" + "\\P".join(_my_summary(model["my_rules"])), dxfattribs={"layer": "我的规则", "insert": (x, y), "char_height": text_height, "width": text_height * 40, "style": "AI审图"})
    if partial and first is not None:
        msp.add_text(PARTIAL_NOTE, height=text_height, dxfattribs={"layer": LAYERS[UNKNOWN], "insert": (first["box"][0], first["box"][3] + text_height * 4), "style": "AI审图"})
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- PDF
PAGE_W, PAGE_H = 1190.0, 842.0         # A3 横向（pt）
PAD, FOOT = 18.0, 72.0
_FONT = None


def _font():
    global _FONT
    if _FONT is None:
        import pymupdf
        _FONT = pymupdf.Font("cjk")
    return _FONT


def wrap_text(text, size, width):
    """按宽度折行（中文逐字）。"""
    font = _font()
    out, cur = [], ""
    for ch in str(text or ""):
        if ch == "\n":
            out.append(cur)
            cur = ""
            continue
        if cur and font.text_length(cur + ch, fontsize=size) > width:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    return out + ([cur] if cur else [])


def _put_text(page, x, y, text, size, color=(0, 0, 0), rot=0.0):
    import pymupdf
    tw = pymupdf.TextWriter(page.rect)
    try:
        tw.append((x, y), text, font=_font(), fontsize=size)
    except Exception:  # noqa: BLE001  个别字符写不进去时不影响整页
        return
    tw.write_text(page, color=color, morph=(pymupdf.Point(x, y), pymupdf.Matrix(rot)) if rot else None)


def _draw_base(page, geom, box, T, s, min_px=0.6, min_text_pt=2.5):
    """原图淡色底：折线、圆弧、圆按 CAD 坐标画，太小的不画。"""
    grey = (0.72, 0.72, 0.72)
    shape = page.new_shape()
    texts = []
    n = 0
    for kind, r, b in geom.query(tuple(box)):
        if kind != "T" and max(b[2] - b[0], b[3] - b[1]) * s < min_px:
            continue
        if kind == "L":
            pts = [T(r[i], r[i + 1]) for i in range(1, len(r) - 1, 2)]
            if len(pts) >= 2:
                shape.draw_polyline(pts)
                n += 1
        elif kind == "A":
            _, cx, cy, rad, a0, a1 = r
            if a1 <= a0:
                a1 += 360
            steps = max(3, int((a1 - a0) / 15))
            shape.draw_polyline([T(cx + rad * math.cos(math.radians(a0 + (a1 - a0) * i / steps)), cy + rad * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)])
            n += 1
        elif kind == "C":
            _, cx, cy, rad = r
            shape.draw_circle(T(cx, cy), rad * s)
            n += 1
        elif r[2] * s >= min_text_pt:
            texts.append(r)
    if n:
        shape.finish(color=grey, width=0.25, closePath=False)
        shape.commit()
    for t in texts:
        x, y = T(t[0], t[1])
        _put_text(page, x, y, str(t[5])[:60], t[2] * s, grey, t[3])


def _frame_pdf(shape, pts, T):
    """批注框：直线矩形（前端打磨 11/08，原为云线）。"""
    tp = [T(*p) for p in pts]
    shape.draw_polyline(tp + tp[:1])


def _place_label(placed, x, y, w, h, area):
    """标签位置：优先批注框右上，与已放置的文字不重叠；都放不下时取第一个候选。→ (x, y)（左上角）。"""
    cands = [(x, y), (x, y - h), (x - w, y), (x - w, y - h), (x, y + h), (x - w, y + h), (x + w / 2, y - 2 * h), (x - w / 2, y + 2 * h)]
    for cx, cy in cands:
        r = (cx, cy, cx + w, cy + h)
        if r[0] < area[0] or r[1] < area[1] or r[2] > area[2] or r[3] > area[3]:
            continue
        if not any(r[0] < p[2] and r[2] > p[0] and r[1] < p[3] and r[3] > p[1] for p in placed):
            placed.append(r)
            return cx, cy
    cx, cy = min(max(x, area[0]), area[2] - w), min(max(y, area[1]), area[3] - h)
    placed.append((cx, cy, cx + w, cy + h))
    return cx, cy


def _title_block(page, title, floors, meta):
    """图例 + 图签 + 免责声明（规则文档第二节第 4、5 条）。"""
    y0 = PAGE_H - FOOT
    page.draw_line((PAD, y0), (PAGE_W - PAD, y0), color=(0.3, 0.3, 0.3), width=0.6)
    x = PAD
    for st, label, dashes in ((FAIL, "问题", None), (SUGGEST, "建议", None), (UNKNOWN, "需核对", None), ("建议线", "虚线修改建议", "[4 3] 0")):
        page.draw_line((x, y0 + 16), (x + 26, y0 + 16), color=RGB[st], width=1.2, dashes=dashes)
        _put_text(page, x + 30, y0 + 20, label, 10, RGB[st])
        x += 44 + _font().text_length(label, fontsize=10)
    _put_text(page, PAD, y0 + 40, "矩形框圈出位置（三档都是实线，按颜色区分），编号与修订清单一致；同一原因合并的多处编号相同、另加序号，相距很近的合成一个框（“共 N 处”）。", 9, (0.3, 0.3, 0.3))
    tx = PAGE_W * 0.5
    _put_text(page, tx, y0 + 18, f"图纸：{meta.get('file_name') or ''}", 10)
    fl = "、".join(str(f) for f in floors[:12])
    _put_text(page, tx, y0 + 34, f"图名：{title}" + (f"（楼层 {fl}）" if fl else ""), 10)
    _put_text(page, tx, y0 + 50, f"检查时间：{meta.get('checked_at') or ''}　系统版本：{SYSTEM_VERSION}", 10)
    _put_text(page, PAD, PAGE_H - 10, DISCLAIMER + ("　" + PARTIAL_NOTE if meta.get("partial") else ""), 11, RGB[FAIL])


def to_pdf(model, geom, meta):
    """每个图名一页：原图淡色 + 批注 + 图例 + 图签。"""
    import pymupdf
    doc = pymupdf.open()
    for pg in model["pages"]:
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        area = (PAD, PAD, PAGE_W - PAD, PAGE_H - FOOT - 6)
        x0, y0, x1, y1 = pg["box"]
        s = min((area[2] - area[0]) / max(x1 - x0, 1), (area[3] - area[1]) / max(y1 - y0, 1))
        ox = area[0] + ((area[2] - area[0]) - (x1 - x0) * s) / 2
        oy = area[1] + ((area[3] - area[1]) - (y1 - y0) * s) / 2

        def T(x, y):
            return (ox + (x - x0) * s, oy + (y1 - y) * s)
        if geom is not None:
            _draw_base(page, geom, pg["box"], T, s)
        placed = []
        for m in pg["marks"]:
            col = RGB[m["status"]]
            shape = page.new_shape()
            _frame_pdf(shape, m["frame"], T)
            shape.finish(color=col, width=0.9, closePath=True, dashes=None)
            shape.commit()
            for e in m["entities"]:
                sh = page.new_shape()
                sh.draw_polyline([T(*p) for p in e["pts"]])
                sh.finish(color=RGB["建议线"], width=0.7, closePath=False, dashes="[3 2] 0")
                sh.commit()
                if e["kind"] == "dim":
                    ax, ay = T(*e["at"])
                    _put_text(page, ax + 2, ay - 2, e["text"], 6, RGB["建议线"])
        for m in pg["marks"]:
            col = RGB[m["status"]]
            ax, ay = T(m["box"][2], m["box"][3])
            extra = f"（共 {m['count']} 处，各处见修订清单）" if m.get("count") else ""
            lines = wrap_text(m["line1"], 5.5, 190) + wrap_text(m["line2"], 5.5, 190) + wrap_text(extra, 5.5, 190) if m["with_text"] else []
            label = m.get("label") or m["code"]
            w = max([_font().text_length(label, fontsize=7)] + [_font().text_length(x, fontsize=5.5) for x in lines]) + 4
            h = 9 + 6.5 * len(lines)
            lx, ly = _place_label(placed, ax + 1, ay - h, w, h, area)
            page.draw_rect((lx, ly, lx + w, ly + h), color=None, fill=(1, 1, 1), fill_opacity=0.85)
            _put_text(page, lx + 1, ly + 7, label, 7, col)
            for i, ln in enumerate(lines):
                _put_text(page, lx + 1, ly + 13.5 + i * 6.5, ln, 5.5, col if i < len(wrap_text(m["line1"], 5.5, 190)) else (0.15, 0.15, 0.15))
        _title_block(page, pg["title"], pg["floors"], meta)
    if not model["pages"]:
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        _put_text(page, PAD, 60, "这份图纸没有可在图上标出的批注。", 14)
        _title_block(page, "", [], meta)
    if model.get("my_rules"):
        _my_summary_pdf(doc, model["my_rules"])
    doc.subset_fonts()
    return doc.tobytes(garbage=3, deflate=True)


# ---------------------------------------------------------------- 修订清单
LIST_COLUMNS = [("code", "编号", 10), ("place", "图名 / 楼层 / 位置", 30), ("status", "档位", 8), ("line1", "问题描述", 38), ("basis", "依据", 22), ("line2", "说明与修改建议", 44),
                ("suggestion", "虚线建议", 30), ("feedback", "设计师反馈", 12), ("note", "备注", 18)]
FEEDBACK_LABEL = {"resolved": "已核对 √", "unresolved": "未解决", "disagree": "不认同 ×", "noted": "已备注"}


def _floors_text(fl):
    from drawing.sheets import floor_text
    return floor_text(fl) if fl else ""


def list_rows(rows, feedback=None):
    """修订清单的导出行：反馈（{key: {value, note}}）并入。"""
    feedback = feedback or {}
    out = []
    for r in rows:
        fb = feedback.get(r["key"]) or {}
        place = "\n".join(x for x in (r["view"], _floors_text(r["floors"]), r["object"]) if x)
        basis = r["basis"] + (f"\n{r['clause_text']}" if r.get("clause_text") and r["clause_text"] != "条文原文暂不可用" else "")
        out.append({"code": r["code"], "place": place, "status": r["status"], "line1": r["line1"], "basis": basis, "line2": r["line2"], "suggestion": r["suggestion"],
                    "feedback": FEEDBACK_LABEL.get(fb.get("value"), ""), "note": fb.get("note") or ""})
    return out


def to_xlsx(rows, meta, feedback=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    if meta.get("my_rules"):
        official = [r for r in rows if not r["rule_id"].startswith("my-")]
        custom = [r for r in rows if r["rule_id"].startswith("my-")]
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(to_xlsx(official, {k: v for k, v in meta.items() if k != "my_rules"}, feedback)))
        own = wb.create_sheet("我的规则")
        own.append(["我的规则"])
        for line in _my_summary(meta["my_rules"]):
            own.append([line])
        own.append([c[1] for c in LIST_COLUMNS])
        for r in list_rows(custom, feedback):
            own.append([r[c[0]] for c in LIST_COLUMNS])
        for i, c in enumerate(LIST_COLUMNS, 1):
            own.column_dimensions[get_column_letter(i)].width = c[2]
        for row in own:
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    wb = Workbook()
    ws = wb.active
    ws.title = "修订清单"
    ws.append([f"修订清单：{meta.get('file_name') or ''}　检查时间：{meta.get('checked_at') or ''}　系统版本：{SYSTEM_VERSION}"])
    ws.append([DISCLAIMER + ("　" + PARTIAL_NOTE if meta.get("partial") else "")])
    ws["A2"].font = Font(color="CC0000", bold=True)
    head = 3
    ws.append([c[1] for c in LIST_COLUMNS])
    for i, c in enumerate(LIST_COLUMNS, 1):
        cell = ws.cell(row=head, column=i)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="EEEEEE")
        ws.column_dimensions[get_column_letter(i)].width = c[2]
    fills = {FAIL: "F8D7DA", SUGGEST: "FFE5CC", UNKNOWN: "D6E4FF"}
    for r in list_rows(rows, feedback):
        ws.append([r[c[0]] for c in LIST_COLUMNS])
        for cell in ws[ws.max_row]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(row=ws.max_row, column=3).fill = PatternFill("solid", fgColor=fills.get(r["status"], "FFFFFF"))
    ws.auto_filter.ref = f"A{head}:{get_column_letter(len(LIST_COLUMNS))}{max(ws.max_row, head)}"
    ws.freeze_panes = ws.cell(row=head + 1, column=1)
    if meta.get("deleted_rooms"):
        gone = wb.create_sheet("你删除的房间")
        gone.append(["平面图名", "名称", "原识别类别", "原识别面积（m²）", "原因"])
        for rec in meta["deleted_rooms"]:
            gone.append(_deleted_row(rec))
        for col in "ABCDE":
            gone.column_dimensions[col].width = 25
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def list_pdf(rows, meta, feedback=None):
    """修订清单 PDF（A3 横向表格，自动分页）。"""
    import pymupdf
    doc = pymupdf.open()
    size, lh = 8.0, 10.5
    total = sum(c[2] for c in LIST_COLUMNS)
    avail = PAGE_W - 2 * PAD
    widths = [c[2] / total * avail for c in LIST_COLUMNS]
    page, y = None, 0.0
    no = 0

    def new_page():
        nonlocal page, y, no
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        no += 1
        _put_text(page, PAD, 26, f"修订清单：{meta.get('file_name') or ''}　检查时间：{meta.get('checked_at') or ''}　系统版本：{SYSTEM_VERSION}", 10)
        _put_text(page, PAD, PAGE_H - 12, DISCLAIMER + ("　" + PARTIAL_NOTE if meta.get("partial") else ""), 11, RGB[FAIL])
        _put_text(page, PAGE_W - PAD - 50, PAGE_H - 12, f"第 {no} 页", 9, (0.4, 0.4, 0.4))
        y = 34.0
        x = PAD
        page.draw_rect((PAD, y, PAGE_W - PAD, y + 16), color=None, fill=(0.93, 0.93, 0.93))
        for c, w in zip(LIST_COLUMNS, widths):
            _put_text(page, x + 2, y + 11, c[1], size)
            x += w
        y += 16
    new_page()
    for r in list_rows(rows, feedback):
        cells = [[ln for part in str(r[c[0]] or "").split("\n") for ln in (wrap_text(part, size, w - 4) or [""])] for c, w in zip(LIST_COLUMNS, widths)]
        h = max(len(c) for c in cells) * lh + 4
        if h > PAGE_H - 34 - 16 - 30:      # 一行比一页还高（条文原文很长）：截断
            keep = int((PAGE_H - 34 - 16 - 34) / lh)
            cells = [c[:keep] for c in cells]
            h = keep * lh + 4
        if y + h > PAGE_H - 24:
            new_page()
        x = PAD
        for i, (cell, w) in enumerate(zip(cells, widths)):
            col = RGB.get(r["status"], (0, 0, 0)) if i == 2 else (0, 0, 0)
            for j, ln in enumerate(cell):
                _put_text(page, x + 2, y + 9 + j * lh, ln, size, col)
            x += w
        y += h
        page.draw_line((PAD, y), (PAGE_W - PAD, y), color=(0.8, 0.8, 0.8), width=0.3)
    if meta.get("my_rules"):
        _my_summary_pdf(doc, meta["my_rules"])
    if meta.get("deleted_rooms"):
        page, y = doc.new_page(width=PAGE_W, height=PAGE_H), 30
        _put_text(page, PAD, y, "你删除的房间", 14)
        y += 24
        for rec in meta["deleted_rooms"]:
            for line in wrap_text("　".join(str(x or "") for x in _deleted_row(rec)), 10, PAGE_W - 2 * PAD):
                if y > PAGE_H - 30:
                    page, y = doc.new_page(width=PAGE_W, height=PAGE_H), 30
                _put_text(page, PAD, y, line, 10)
                y += 16
    doc.subset_fonts()
    return doc.tobytes(garbage=3, deflate=True)


def _my_summary(section):
    return [r["name"] + "（" + r["status"] + "；" + r["source_label"] + "）：" + "、".join(f"{s} {n}" for s, n in r["counts"].items()) for r in section["rules"]]


def _deleted_row(rec):
    return [rec.get("view_title") or rec["view_id"], rec["label"], rec.get("category"), rec["area_m2"],
            "你删除的" if rec["reason"] == "deleted" else "被你新增的房间覆盖"]


def _my_summary_pdf(doc, section):
    page, y = doc.new_page(width=PAGE_W, height=PAGE_H), 30
    _put_text(page, PAD, y, "我的规则", 14)
    y += 24
    for line in _my_summary(section):
        for text in wrap_text(line, 10, PAGE_W - 2 * PAD):
            if y > PAGE_H - PAD:
                page, y = doc.new_page(width=PAGE_W, height=PAGE_H), 30
                _put_text(page, PAD, y, "我的规则（续）", 14)
                y += 24
            _put_text(page, PAD, y, text, 10)
            y += 15
