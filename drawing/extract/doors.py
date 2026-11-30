# -*- coding: utf-8 -*-
"""门：T3 门块的宽度、开启形式、编号（含编号自检）与两侧房间名称。

- 宽度：门块 X 方向单位向量经世界变换后的长度（= 块的 X 缩放比例，含外层块缩放），毫米；
- 开启形式：由块内弧线判断——1 条弧 = 单扇平开；2 条等半径弧 = 双扇平开；2 条不等半径弧 = 子母门
  （单扇宽 = 弧半径 × 门宽）；无弧线 = 推拉门 / 门洞等，单扇宽读不出；
- 编号：门块属性（WINDOW_TEXT 图层，标记 A）；没有属性时取 1.2 m 内唯一的 WINDOW_TEXT 文字；
  编号含尺寸（M0921 等）时与门宽比对；自定义编号（MM1、LC2）跳过自检；
- 两侧房间：沿门的法线方向向两侧各取一个起点，在 9 m 内找房间名称文字，起点到文字的连线不得穿过墙线；
  取最近者，若 1.5 倍最近距离内还有另一类房间名，记为"不确定"。
"""
import math
import re

from drawing.extract.openings import measure_opening
from drawing.geom import PointIndex, SegIndex, object_id
from drawing.model import apply, vec_len

ROOM_WORDS = [
    ("卧室", r"卧|老人房|儿童房|客房|保姆|工人房|家政间"),
    ("起居室", r"客厅|起居|堂屋|会客"),
    ("餐厅", r"餐厅|西厨"),
    ("厨房", r"厨房|^厨$|中厨"),
    ("卫生间", r"卫生间|^卫$|主卫|次卫|公卫|客卫|淋浴|浴室|厕"),
    ("书房", r"书房|工作室|茶室|影音|健身|多功能"),
    ("阳台", r"阳台|露台|设备平台|空调"),
    ("储藏", r"储藏|储物|衣帽|洗衣|杂物"),
    ("公共", r"楼梯间|前室|电梯厅|候梯厅|公共|楼电梯|电梯"),
    ("门厅", r"门厅|入户|大堂|单元入口|出入口"),
    ("玄关", r"玄关|门斗"),
    ("走道", r"走道|走廊|过道"),
    ("楼梯", r"楼梯"),
]
ROOM_RE = re.compile("|".join(f"(?:{p})" for _, p in ROOM_WORDS))
NOT_ROOM = re.compile(r"详|见|做法|标高|面积|大样|图|说明|低于|高于|采用|设置|荷载|防水|\d{2,}")
CODE_RE = re.compile(r"^(?:[A-Z]{0,4})M[甲乙丙]?(\d{2})(\d{2})(?:[a-zA-Z\-—]\S*)?$")
DOOR_CODE_ANY = re.compile(r"^[A-Z]{0,4}M")


def room_category(name):
    for cat, pat in ROOM_WORDS:
        if re.search(pat, name):
            return cat
    return None


def room_labels(world, layout):
    out = []
    for t in world.texts:
        if not t.text or t.status not in ("ok", "merged"):
            continue
        s = re.sub(r"\s+", "", t.text)
        if not (1 <= len(s) <= 8) or not ROOM_RE.search(s) or NOT_ROOM.search(s):
            continue
        cat = room_category(s)
        if cat:
            out.append((t.p, s, cat, layout.view_of(t.p)))
    return out


def _leaves(world_doc_blocks, ins, width):
    """返回 (形式, [单扇宽 mm])。"""
    b = world_doc_blocks.get(ins.ent.block_ref)
    if b is None:
        return "未知", []
    arcs = [e.radius for e in b.ents if e.kind == "ARC" and e.radius]
    if len(arcs) == 1:
        return "单扇平开", [round(width * min(arcs[0], 1.0))]
    if len(arcs) == 2:
        a, c = sorted(arcs)
        if c > 0 and abs(a - c) / c < 0.08:
            return "双扇平开", [round(width * a), round(width * c)]
        return "子母门", [round(width * a), round(width * c)]
    if not arcs:
        return "无开启弧线（推拉门 / 门洞等）", []
    return f"多扇（{len(arcs)} 条弧线）", []


def _door_frame(ins):
    """门的局部方向（世界坐标）：门洞中心（块原点）与门方向单位向量。V0.4 虚线修改建议用，不参与判定。"""
    m = ins.m
    ln = math.hypot(m[0], m[2]) or 1.0
    return {"c": [round(m[4], 1), round(m[5], 1)], "u": [round(m[0] / ln, 6), round(m[2] / ln, 6)]}


def _swing_arcs(blocks, ins):
    """门块内开启弧线的世界坐标：[{hinge: 弧心, pts: 折线}]。块的 X、Y 缩放可能不同，所以按点变换。V0.4 R15 画反向门扇用，不参与判定。"""
    b = blocks.get(ins.ent.block_ref)
    if b is None:
        return []
    out = []
    for e in b.ents:
        if e.kind != "ARC" or not e.radius or not e.points or not e.p:
            continue
        a0, a1 = e.points[0]
        if a1 < a0:
            a1 += 2 * math.pi
        n = max(4, int((a1 - a0) / (math.pi / 18)))
        pts = [apply(ins.m, (e.p[0] + e.radius * math.cos(a0 + (a1 - a0) * i / n), e.p[1] + e.radius * math.sin(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]
        hinge = apply(ins.m, e.p)
        if hinge and all(pts):
            out.append({"hinge": [round(hinge[0]), round(hinge[1])], "pts": [[round(p[0]), round(p[1])] for p in pts]})
    return out


def parse_code(code):
    """编号 → (形式, 编号中的宽度 mm)。形式：含尺寸 / 自定义 / 非门编号。"""
    if not code:
        return "缺编号", None
    c = code.strip().upper().replace(" ", "")
    m = CODE_RE.match(c)
    if m:
        return "含尺寸", int(m.group(1)) * 100
    if DOOR_CODE_ANY.match(c):
        return "自定义", None
    return "非门编号", None


SEARCH_R = 8000.0


def _chord(m):
    """门窗块开口的"封口线"（块 X 轴 -0.5 ~ 0.5）：找房间时视同墙线，避免透过其他门洞看到别的房间。"""
    a, b = apply(m, (-0.5, 0.0)), apply(m, (0.5, 0.0))
    return (a, b) if a and b else None


def extract_doors(world, layout, blocks):
    has_views = bool(layout.views)
    labels = [x for x in room_labels(world, layout) if x[3] is None or x[3].is_floor_plan]
    lab_idx = PointIndex(labels, cell=4000.0)
    segs = list(world.wall_segs)
    chord_id = {}
    for wi in list(world.doors) + list(world.windows):
        if wi.m is not None:
            ch = _chord(wi.m)
            if ch:
                chord_id[id(wi)] = len(segs)
                segs.append(ch)
    walls = SegIndex(segs, cell=2000.0)
    wall_only = SegIndex(list(world.wall_segs), cell=2000.0)      # 量墙洞用：不含门窗块封口线
    dropped = {}
    wtexts = [t for t in world.texts if "WINDOW_TEXT" in t.layer.upper() or "门窗-编号" in t.layer or "门窗编号" in t.layer]
    wt_idx = PointIndex([(t.p, t) for t in wtexts], cell=2000.0)
    doors = []
    seen_pos, dup = set(), 0
    for ins in world.doors:
        # 完全重叠的同名门块（复制时叠在一起的）只算一樘
        key = (ins.name, round(ins.p[0] / 10), round(ins.p[1] / 10)) if ins.p else None
        if key is not None and key in seen_pos:
            dup += 1
            continue
        if key is not None:
            seen_pos.add(key)
        vw0 = layout.view_of(ins.p) if ins.p else None
        if has_views and vw0 is not None and not vw0.is_floor_plan:
            dropped[vw0.kind or "其他"] = dropped.get(vw0.kind or "其他", 0) + 1   # 大样、立面、屋顶等中的门不参与统计
            continue
        rec = {"object_id": object_id("door", ins.p[0], ins.p[1], ins.name) if ins.p else object_id("door", id(ins)),
               "block": ins.name, "layer": ins.layer, "location": layout.where(ins.p) if ins.p else {}, **world.ref(ins.handle),
               "quad": ins.quad, "nested": len(ins.path), "notes": [] if vw0 is not None or not has_views else ["门不在任何视图范围内"]}
        if ins.m is None:
            rec.update(width_mm=None, kind="未知")
            rec["notes"].append("门块变换矩阵无效（缩放或插入点读不到）")
            doors.append(rec)
            continue
        width = vec_len(ins.m, (1.0, 0.0))
        rec["width_mm"] = round(width)
        kind, leaves = _leaves(blocks, ins, width)
        rec["kind"], rec["leaves_mm"] = kind, leaves
        rec["opening"] = measure_opening(ins, wall_only, width)      # 门块所在墙洞的宽度（V0.2.5）
        rec["frame"] = _door_frame(ins)                              # 门的局部方向与开启弧线（V0.4 虚线修改建议）
        rec["swing_arcs"] = _swing_arcs(blocks, ins)
        # ---- 编号 ----
        code, code_src, code_status = None, "", ""
        code_text = None             # 编号所在的文字图元（取句柄）
        atts = [a for a in ins.attribs if a.text is not None or a.status == "fail"]
        fails = [a for a in ins.attribs if a.status == "fail"]
        vals = [a.text.strip() for a in ins.attribs if a.text and a.text.strip()]
        if fails and not vals:
            code_status = "编号读取失败"
        elif vals:
            code, code_src = vals[0], "门块属性"
            code_text = next(a for a in ins.attribs if a.text and a.text.strip())
        else:
            near = [t for _, t in wt_idx.near(ins.p, 1200.0) if t.text and t.text.strip()]
            # 只把门编号（含 M 的编号）当候选；窗编号（C、TC 等）不是这樘门的编号
            near_all = sorted({t.text.strip() for t in near})
            near_codes = [c for c in near_all if DOOR_CODE_ANY.match(c.upper().replace(" ", ""))]
            if near_all and not near_codes:
                rec["notes"].append(f"附近只有窗编号（{'、'.join(near_all[:4])}），没有门编号")
            if len(near_codes) == 1:
                code, code_src = near_codes[0], "附近编号文字"
            elif len(near_codes) > 1:
                # 10/21：附近候选编号中有一个与门块宽度一致即视为自检通过；都不一致才按"不一致"处理
                rec["code_candidates"] = near_codes
                sized = [(c, parse_code(c)[1]) for c in near_codes if parse_code(c)[0] == "含尺寸"]
                match = [c for c, w in sized if abs(w - width) <= 20]
                if match:
                    code, code_src = match[0], f"附近编号文字（{len(near_codes)} 个候选中与门宽一致的）"
                elif sized:
                    code_status = f"附近编号与门块宽度都不一致（{'、'.join(near_codes)}）"
                else:
                    code, code_src = near_codes[0], "附近编号文字（均为自定义编号）"
        if code is not None and code_text is None:
            code_text = next((t for _, t in sorted(wt_idx.near(ins.p, 1200.0), key=lambda x: (math.dist(x[0], ins.p), x[1].handle or ""))
                              if t.text and t.text.strip() == code), None)
        if code_text is not None:
            ref = world.ref(code_text.handle)
            rec["code_handle"], rec["code_instances"] = ref["handle"], ref["instances"]
        form, code_w = parse_code(code)
        if code_status:
            form = code_status
        rec["code"], rec["code_source"], rec["code_form"] = code, code_src, form
        if form == "含尺寸":
            rec["code_width_mm"] = code_w
            rec["code_check"] = "一致" if abs(code_w - width) <= 20 else f"不一致（编号 {code_w}，门块 {round(width)}）"
        elif form == "自定义":
            rec["code_check"] = "自定义编号，跳过自检"
        elif form == "缺编号":
            rec["code_check"] = "缺编号"
        else:
            rec["code_check"] = form
        # ---- 两侧房间 ----
        c = apply(ins.m, (0.0, 0.0))
        nx, ny = ins.m[1], ins.m[3]                 # 块 Y 轴方向（门的法线）
        nl = math.hypot(nx, ny) or 1.0
        nx, ny = nx / nl, ny / nl
        off = min(max(vec_len(ins.m, (0.0, 0.5)), 60.0) + 150.0, 450.0)
        view = layout.view_of(c)
        sides = []
        for s in (1, -1):
            q = (c[0] + s * nx * off, c[1] + s * ny * off)
            cands = []
            for p, name, cat, lv in lab_idx.near(q, SEARCH_R):
                if lv is not view:
                    continue
                if (p[0] - c[0]) * s * nx + (p[1] - c[1]) * s * ny <= 0:
                    continue
                if walls.crosses(q, p, skip=chord_id.get(id(ins))):
                    continue
                cands.append((math.dist(q, p), name, cat, p))
            cands.sort()
            if not cands:
                sides.append({"room": None, "category": None, "candidates": [], "note": f"{SEARCH_R / 1000:g} m 内没有可见的房间名称"})
                continue
            d0 = cands[0][0]
            close = [x for x in cands if x[0] <= max(1.5 * d0, d0 + 800)]
            cats = {x[2] for x in close}
            side = {"room": cands[0][1], "category": cands[0][2], "distance_mm": round(d0), "candidates": sorted(cats)}
            if len(cats) > 1:
                side["note"] = "附近有多类房间名称：" + "、".join(sorted({x[1] for x in close}))
                side["uncertain"] = True
            sides.append(side)
        if len(sides) == 2 and sides[0].get("room") and sides[0].get("room") == sides[1].get("room"):
            for sd in sides:
                sd["uncertain"] = True
                sd["note"] = "两侧找到的是同一个房间名称"
        rec["sides"] = sides
        rooms = " ↔ ".join((sd.get("room") or "（未读到）") + ("?" if sd.get("uncertain") else "") for sd in sides)
        rec["location"] = layout.where(ins.p, rooms)
        doors.append(rec)
    stats = {"count": len(doors), "overlapped_duplicates": dup, "excluded_by_view": dropped, "with_code": sum(1 for d in doors if d.get("code")),
             "room_labels": len(labels), "wall_segments": len(world.wall_segs)}
    return {"doors": doors, "stats": stats}
