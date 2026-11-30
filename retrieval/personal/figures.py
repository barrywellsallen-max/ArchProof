# -*- coding: utf-8 -*-
"""含表格 / 公式的条文：按校对库 v2 的做法截图，正文只保留非表格文字（retrieval/v2tools/figures.py 的个人库版）。

与 v2 相同：figure_scan 的提示词与模型逐页清点表格与插图（编号、名称、区域坐标、表头）；按坐标裁剪后用 crop_snap
按页面像素修正上下边界；同一张表被多条条文引用时截图只存一份；记录"附图"字段；图表清单.json 写非表格文字与行列表头，
供 build_kb 生成分块（数值不进向量文本）。
正文里没有本规范表号、该页也没有唯一的表格时（公式等），与 v2 相同请视觉模型定位条文区域（figures.LOCATE_PROMPT）再裁剪；
定位不到时整页截图（v2 在续页上还会用整页 OCR 估算位置，这里不做）。
与 v2 的差异：只清点"表格或公式版面 = 需结合原页"的记录所在页（v2 清点整本），以减少模型调用。
10/28 产品决定：定位条文区域每次约 2,600 输入 + 30 输出 token（约 0.003 元），全本增加的费用远低于 0.5 元，采用。
"""
import json
import re
from collections import OrderedDict

import pymupdf

from retrieval.v2tools import crop_snap, figure_scan
from retrieval.v2tools import figures as V2

from .extract import render_png

ZOOM = V2.ZOOM


def scan(doc, page_no, models, cache_dir, usage):
    path = cache_dir / f"p{page_no:03d}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    text, u = models.scan_figures(render_png(doc[page_no - 1]), page_no)
    usage.add(figure_scan.MODEL, "figure_scan", page_no, u)
    items = figure_scan.parse(text)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return items


def locate(doc, page_no, cid, first, models, cache_dir, usage):
    """视觉模型定位条文在该页的区域，返回 0–1000 坐标或 None（与 v2 figures.locate_clause 相同的提示词）。"""
    path = cache_dir / f"loc_p{page_no:03d}_{re.sub(r'[^0-9A-Za-z.]', '_', cid)}_{int(first)}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    tail = "（从以该条文号开头的一行起）" if first else "（本页是该条文的续页，从页面顶部起到下一条文之前）"
    text, u = models.locate(render_png(doc[page_no - 1]), page_no, V2.LOCATE_PROMPT.format(cid=cid, tail=tail))
    usage.add(figure_scan.MODEL, "locate", page_no, u)
    m = re.search(r"\[\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\]", text or "")
    box = [float(x) for x in m.groups()] if m else None
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(box), encoding="utf-8")
    return box


def crop(pg, bbox, path, label=None, caption_len=0, page_text="", to_page_end=False):
    """与 v2 figures.crop 相同：按模型坐标裁剪，表格按"表名行 + 横线 + 表注"修正边界；坐标不可用时整页。返回是否裁剪成功。"""
    r = pg.rect
    clip = None
    if bbox:
        x1, y1, x2, y2 = [float(v) / 1000 for v in bbox]
        if (x2 - x1) >= 0.05 and (y2 - y1) >= 0.02:
            if label:
                clip, _ = crop_snap.snap(pg, bbox, crop_snap.note_chars(page_text, label), caption_chars=caption_len)
            else:
                clip, _ = crop_snap.snap(pg, bbox, 0, tables=False, to_page_end=to_page_end)
            clip = clip & r
            if clip.is_empty:
                clip = None
    zoom = ZOOM * (595 / r.width)
    path.parent.mkdir(parents=True, exist_ok=True)
    pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip).save(path)
    return clip is not None


def make(pdf_path, records, page_lines, models, work, usage):
    """为需要的记录截图：写 work/figures/图表/*.png，返回 (图表清单 {记录ID: 条目}, 截图数, 整页数)。
    同时把记录的"附图"字段改为截图路径（相对规范目录，如"图表/P1.C.4.2.1_1.png"）。"""
    doc = pymupdf.open(pdf_path)
    fig_dir = work / "figures" / "图表"
    if fig_dir.exists():
        for p in fig_dir.glob("*.png"):
            p.unlink()
    need = [rid for rid, r in records.items() if r["表格或公式版面"] != "普通文字" and r["资料类型"] != "章节标题"]
    pages = sorted({int(x) for rid in need for x in re.findall(r"\d+", records[rid]["PDF文件页码"])})
    inv = OrderedDict()                      # 标签 → [(页, 条目)]
    by_page = {}
    for page in pages:
        items = scan(doc, page, models, work / "figscan", usage)
        by_page[page] = items
        for it in items:
            m = V2.LABEL_RE.search((it.get("编号") or "").replace(" ", ""))
            key = V2.norm_label(m.group(2), m.group(3), m.group(4)) if m else f"无编号{it.get('类型', '')}@p{page}"
            inv.setdefault(key, []).append((page, it))
    seq, shots, entries = {}, {}, OrderedDict()
    n_shot = n_full = 0

    def next_name(rid_):
        seq[rid_] = seq.get(rid_, 0) + 1
        return f"{rid_}_{seq[rid_]}.png"
    for rid, r in records.items():
        if r["资料类型"] == "章节标题":
            continue
        labs = [x for x in V2.labels_in(r["原文文字"]) if x in inv]
        layout = r["表格或公式版面"] != "普通文字"
        if not labs and not layout:
            continue
        items = []
        for lab in labs:
            if lab not in shots:
                shots[lab] = []
                for page, it in inv[lab]:
                    name = next_name(rid)
                    cap = (len(it.get("编号") or "") if (it.get("编号") or "").startswith("续")
                           else len(lab) + 1 + len(re.sub(r"\s+", "", it.get("名称") or "")))
                    ok = crop(doc[page - 1], it.get("bbox_2d"), fig_dir / name, label=lab, caption_len=cap,
                              page_text="\n".join(page_lines.get(page, [])))
                    shots[lab].append({"路径": f"图表/{name}", "页": page, "整页": not ok})
                    n_shot += 1
                    n_full += 0 if ok else 1
            main_it = inv[lab][0][1]
            items.append({"编号": lab, "名称": (main_it.get("名称") or "").strip(), "类型": main_it.get("类型", ""),
                          "所属条文": r["条文号"],
                          "列表头": V2.dedup(sum((it.get("列表头") or [] for _, it in inv[lab]), [])),
                          "行表头": V2.dedup(sum((it.get("行表头") or [] for _, it in inv[lab]), [])),
                          "截图": shots[lab]})
        if layout and not items:
            formula = bool(V2.FORMULA_RE.search(r["原文文字"]))
            shots_here = []
            rec_pages = [int(x) for x in re.findall(r"\d+", r["PDF文件页码"])]
            for page in rec_pages:
                cand = by_page.get(page, [])
                name = next_name(rid)
                if len(cand) == 1 and not formula:
                    ok = crop(doc[page - 1], cand[0].get("bbox_2d"), fig_dir / name)
                else:
                    box = locate(doc, page, r["条文号"], page == rec_pages[0], models, work / "figscan", usage)
                    ok = crop(doc[page - 1], box, fig_dir / name, to_page_end=page != rec_pages[-1])   # 定位不到时整页
                shots_here.append({"路径": f"图表/{name}", "页": page, "整页": not ok})
                n_shot += 1
                n_full += 0 if ok else 1
            one = [c for p in shots_here for c in by_page.get(p["页"], [])]
            items.append({"编号": (one[0].get("编号") if len(one) == 1 else "") or "",
                          "名称": (one[0].get("名称") if len(one) == 1 else "") or "",
                          "类型": "公式" if formula else ("表格" if one else "版面"), "所属条文": r["条文号"],
                          "列表头": V2.dedup(one[0].get("列表头")) if len(one) == 1 and not formula else [],
                          "行表头": V2.dedup(one[0].get("行表头")) if len(one) == 1 and not formula else [],
                          "截图": shots_here})
        paths = list(dict.fromkeys(s["路径"] for it in items for s in it["截图"]))
        r["附图"] = "；".join(paths) if paths else "无"
        entries[rid] = {"记录ID": rid, "条文号": r["条文号"], "资料类型": r["资料类型"], "页码": r["PDF文件页码"],
                        "需结合原页": layout,
                        "版面": ("含图片" if items and all(i["类型"] == "图片" for i in items)
                               else "含公式" if items and all(i["类型"] == "公式" for i in items) else "含表格"),
                        "非表格文字": V2.non_table_text(r), "图表": items}
    return entries, n_shot, n_full
