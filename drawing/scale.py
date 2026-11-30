# -*- coding: utf-8 -*-
"""视图绘图比例：图上几何 = 实际尺寸 × k（主图按 1:1 毫米绘制时 k = 1；1:50 大样放大绘制时 k = 2）。

两个来源（10/21 产品决定，规则文档第六部分第 7 条）：
- 尺寸：视图内尺寸标注的"实测值 ÷ 图面显示值"。至少 2 个尺寸、80% 以上落在中位数 ±2% 内才采用；
- 图名比例：主图比例分母 ÷ 本视图比例分母（主图比例 = 尺寸比例为 1 的视图中最常见的图名比例；没有时取楼层平面图中最常见的）。
两者都有时必须一致（相差 ≤ 3%），否则"比例矛盾"——但 ≥ 3 个尺寸推出的比例一致时以尺寸为准，图名比例不符只注明（10/21）；只有一个时采用，但调用方须对换算结果做常理范围检查；都没有时为 None（需核对）。
"""
from collections import Counter, defaultdict
from statistics import median

K_MIN, K_MAX = 0.1, 20.0


def _k_from_dims(ratios):
    if len(ratios) < 2:
        return None, (f"视图内可用尺寸 {len(ratios)} 个，不足以确定比例" if ratios else "视图内没有可用尺寸")
    med = median(ratios)
    if med <= 0:
        return None, "尺寸比例异常"
    share = sum(1 for r in ratios if abs(r - med) <= 0.02 * med) / len(ratios)
    if share < 0.8:
        return None, f"视图内尺寸的实测值与标注值之比不一致（一致的只占 {share:.0%}）"
    return round(med, 4), ""


def _n_consistent(ratios, k):
    return sum(1 for r in ratios if abs(r - k) <= 0.02 * k)


def view_scales(world, layout):
    """返回 {id(view) 或 None: {"k", "k_dim", "k_title", "source", "note", "main_scale"}}。"""
    ratios = defaultdict(list)
    for d in world.dims:
        if d.measurement and d.shown and d.shown > 0 and (d.p or d.a):
            vw = layout.view_of(d.p or d.a)
            ratios[id(vw) if vw else None].append(d.measurement / d.shown)
    kd = {}
    for key, rs in ratios.items():
        kd[key] = _k_from_dims(rs)
    one = Counter(v.scale for v in layout.views if v.scale and kd.get(id(v), (None,))[0] is not None
                  and abs(kd[id(v)][0] - 1.0) <= 0.02)
    if not one:
        one = Counter(v.scale for v in layout.views if v.scale and v.is_floor_plan)
    main = one.most_common(1)[0][0] if one else None
    out = {}
    for v in list(layout.views) + [None]:
        key = id(v) if v is not None else None
        k_dim, why = kd.get(key, (None, "视图内没有可用尺寸"))
        k_title = round(main / v.scale, 4) if (v is not None and v.scale and main) else None
        rec = {"k_dim": k_dim, "k_title": k_title, "main_scale": main, "note": ""}
        n_dim = _n_consistent(ratios.get(key, []), k_dim) if k_dim else 0
        rec["n_dims"] = n_dim
        if k_dim is not None and k_title is not None:
            if abs(k_dim - k_title) <= 0.03 * k_title:
                rec.update(k=k_dim, source="尺寸与图名比例一致")
            elif n_dim >= 3:
                # 10/21 产品答复：≥ 3 个尺寸推出的比例一致时以尺寸为准，图名比例不符只注明
                rec.update(k=k_dim, source=f"尺寸（{n_dim} 个一致）",
                           note=f"图名比例推得 {k_title:g}，与尺寸比例 {k_dim:g} 不符，以尺寸为准")
            else:
                rec.update(k=None, source="", note=f"比例矛盾：尺寸得 {k_dim:g}（仅 {n_dim} 个尺寸），图名比例得 {k_title:g}")
        elif k_dim is not None:
            rec.update(k=k_dim, source="尺寸")
        elif k_title is not None:
            rec.update(k=k_title, source="图名比例", note=why)
        else:
            rec.update(k=None, source="", note=why + ("；图名比例读不到" if v is None or not v.scale else "；主图比例读不到"))
        if rec["k"] is not None and not (K_MIN <= rec["k"] <= K_MAX):
            rec.update(k=None, note=f"比例 {rec['k']:g} 超出常理范围")
        out[key] = rec
    _floor_plans_by_doors(world, layout, out)
    return out


def _view_doors(world, layout):
    """各视图中的门：[(门块宽度 mm, 门块属性中的编号)]。"""
    from drawing.extract.doors import parse_code
    from drawing.model import vec_len
    by = defaultdict(list)
    for ins in world.doors:
        if ins.m is None or ins.p is None:
            continue
        vw = layout.view_of(ins.p)
        if vw is None:
            continue
        codes = [a.text.strip() for a in ins.attribs if a.text and a.text.strip() and a.status in ("ok", "merged")]
        form, cw = parse_code(codes[0]) if codes else ("缺编号", None)
        by[id(vw)].append((round(vec_len(ins.m, (1.0, 0.0))), cw if form == "含尺寸" else None))
    return by


def _floor_plans_by_doors(world, layout, out):
    """楼层平面（不含大样）既没有比例文字、也没有可用尺寸时，按门推定 1:1（10/21 产品答复），满足任一条件：
    ① 同一视图中，门块宽度与含尺寸门编号一致（±20 mm）的门不少于 3 樘——门块宽度按图面量取，与编号一致即说明本视图按 1:1 绘制；
    ② 同一份图纸中其他楼层平面已由尺寸确定比例为 1，且本视图的门块宽度分布与之相同（本视图门宽种类都在参照视图中出现，且至少 3 樘门）。
    两条都不满足的仍为"需核对"。"""
    doors = _view_doors(world, layout)
    ref = [v for v in layout.views if v.is_floor_plan and (out.get(id(v)) or {}).get("k") is not None
           and abs(out[id(v)]["k"] - 1.0) <= 0.02 and (out[id(v)].get("source") or "").startswith("尺寸")]
    ref_widths = {w for v in ref for w, _ in doors.get(id(v), [])}
    for v in layout.views:
        rec = out.get(id(v))
        if not v.is_floor_plan or rec is None or rec.get("k") is not None or v.scale or rec.get("k_dim") is not None:
            continue
        ds = doors.get(id(v), [])
        n_match = sum(1 for w, cw in ds if cw is not None and abs(w - cw) <= 20)
        if n_match >= 3:
            rec.update(k=1.0, source=f"门块宽度与门编号一致（{n_match} 樘），按 1:1",
                       note="楼层平面没有比例文字和可用尺寸，按门块宽度与含尺寸门编号一致推定为 1:1")
            continue
        widths = {w for w, _ in ds}
        if ref and len(ds) >= 3 and widths <= ref_widths:
            rec.update(k=1.0, source=f"门宽分布与已定比例的楼层平面（{'、'.join(r.title for r in ref[:2])}）相同，按 1:1",
                       note="楼层平面没有比例文字和可用尺寸，参照同一图纸中由尺寸确定比例为 1 的楼层平面推定为 1:1")
