# -*- coding: utf-8 -*-
"""表格与图片单独处理：识别清单 → 按视觉模型坐标裁剪截图 → 记录"附图"字段 → 知识库用的非表格文字与表头。

识别范围：
1. 所有"表格或公式版面：需结合原页"的记录；
2. 正文中出现"表 X.X.X""图 X.X.X"、且该表或图在本规范 PDF 中真实存在（figure_scan 清点到）的条文；
3. D03 第 46 页表格残片（审核表第 20 行，已在写回时改为"需结合原页"）。
截图：figure_scan 给出的 bbox_2d（0–1000 归一化）换算到页面坐标，再按页面像素修正上下边界（crop_snap：完整表名行、到表格底线及表注为止）；跨页表格（续表）每页一张、按顺序编号；
清点不到坐标时退回整页并标记"整页"。同一张表被多条条文引用时，截图只存一份（以表所属条文命名），引用条文共用路径。
输出：v2/规范库/<规范目录>/图表/<记录ID>_<序号>.png、图表/图表清单.json；规范库各校对库.txt 的"附图"字段。
运行：python -m retrieval.v2tools.figures
"""
import json
import re
from collections import OrderedDict

import pymupdf

from retrieval.v2tools import common, crop_snap, figure_scan, ocr, ocr_clean, store

LABEL_RE = re.compile(r"(续?)([表图])\s*([A-Z](?:\.[0-9]+)*|[0-9]+(?:\s*\.\s*[0-9]+)*)(?:\s*-\s*([0-9]+))?")
CAPTION_LINE_RE = re.compile(r"^\s*(续?)([表图])\s*([A-Z]|[0-9])")
ZOOM = 2.0


def norm_label(kind, num, sub=None):
    num = re.sub(r"\s+", "", num)
    return f"{kind}{num}" + (f"-{sub}" if sub else "")


def inventory(doc):
    """{标签: [(页, 条目)]}，续表并入原表。"""
    inv = OrderedDict()
    for page in figure_scan.pages_of(doc):
        for it in figure_scan.scan_page(doc, page):
            m = LABEL_RE.search((it.get("编号") or "").replace(" ", ""))
            if not m:
                key = f"无编号{it.get('类型', '')}@p{page}"
            else:
                key = norm_label(m.group(2), m.group(3), m.group(4))
            inv.setdefault(key, []).append((page, it))
    return inv


def labels_in(text):
    """正文中引用的本规范表号、图号（排除紧跟在其他标准编号后的引用）。"""
    out = []
    flat = re.sub(r"\s+", "", text)
    for m in LABEL_RE.finditer(flat):
        before = flat[max(0, m.start() - 20):m.start()]
        if re.search(r"(GB|JGJ|CJJ|CECS)[/T]*[0-9]{3,}[^。；，]*$|》$", before):
            continue
        if m.group(3)[0].isdigit() and "." not in m.group(3) and not m.group(4):
            continue  # "表1""图2"之类，多为说明性文字
        lab = norm_label(m.group(2), m.group(3), m.group(4))
        if lab not in out:
            out.append(lab)
    return out


def non_table_text(rec):
    """条文中的非表格文字（启发式）：去掉表题行起的表格内容、表注、"注："及其后各行、公式行。"""
    body = common.strip_clause_prefix(rec["原文文字"], rec["条文号"]).strip("\n")
    keep, in_table = [], False
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if CAPTION_LINE_RE.match(s):
            in_table = True
            continue
        if re.match(r"^注[:：0-9]", s):
            in_table = True
            continue
        if in_table:
            # 表格之后回到正文：新的款（数字开头、带句末标点的长句）
            if re.match(r"^[0-9]+\s*[一-鿿]", s) and len(s) >= 12 and re.search(r"[。；：]$", s):
                in_table = False
            else:
                continue
        # 公式行（含 =、≥、≤ 的算式，汉字很少）与"式中"说明行不计入非表格文字（10/19 第 3 步：≥/≤ 公式原先漏判）
        if s.startswith("式中") or (re.search(r"[=＝≥≤]", s) and len(re.findall(r"[一-鿿]", s)) <= 4):
            continue
        keep.append(s)
    return re.sub(r"\s*\n\s*", "", "\n".join(keep)).strip()


LOCATE_PROMPT = """在这页规范中找到条文 {cid}{tail}所在的区域，包括其中的公式、式中符号说明、表格和注。
只输出 JSON：{{"bbox_2d":[x1,y1,x2,y2]}}；本页没有该条文的内容时输出 {{"bbox_2d":null}}。"""


def locate_clause(doc, page, cid, first=True):
    tail = "（从以该条文号开头的一行起）" if first else "（本页是该条文的续页，从页面顶部起到下一条文之前）"
    text = ocr.ocr_page(doc, page, figure_scan.MODEL, prompt=LOCATE_PROMPT.format(cid=cid, tail=tail))
    m = re.search(r"\[\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\]", text)
    return [float(x) for x in m.groups()] if m else None


SNAP_LOG = []  # (截图文件名, 修正方式)，写入 figures_report.json


FORMULA_RE = re.compile(r"式中|下式|[A-Za-zα-ωβψξ_][A-Za-z0-9α-ωβψξ_₀-₉]*\s*[=≤≥]")


def classify(r, inv):
    """10/20 识别规则：返回 ("表格", 表号列表) / ("公式", []) / ("表格", ["@页"]) / (None, [])。
    - 正文引用了本规范真实存在的表号（清点到）→ 表格；
    - 原标"需结合原页"但没有表号：含公式 → 公式（截条文区域）；
      按页成记录的附录、其他正文且该页清点到唯一一张表 → 表格；
      其余（如只写"按本规范附录A执行"）→ 不是表格。
    旧规则把所有"需结合原页"记录都当作含表格，是误判的来源。"""
    labs = [x for x in labels_in(r["原文文字"]) if x in inv]
    if labs:
        return "表格", labs
    if r["表格或公式版面"] == "普通文字":
        return None, []
    if FORMULA_RE.search(r["原文文字"]):
        return "公式", []
    if r["资料类型"] in ("附录或文后资料", "其他正文"):
        pages = [int(x) for x in re.findall(r"\d+", r["PDF文件页码"])]
        if any(len([it for lst in inv.values() for pg, it in lst if pg == page]) == 1 for page in pages):
            return "表格", ["@页"]
    return None, []


def crop(doc, page, bbox, path, label=None, caption_len=0, to_page_end=False):
    """按模型坐标裁剪，再用页面像素修正上下边界（crop_snap）：
    label 为表号时按"表名行 + 表格横线 + 表注"修正；label 为 None（条文区域、无编号表格）时只吸附到文字行边缘。"""
    pdf = pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES[doc])
    pg = pdf[page - 1]
    r = pg.rect
    clip = None
    if bbox:
        x1, y1, x2, y2 = [float(v) / 1000 for v in bbox]
        if (x2 - x1) >= 0.05 and (y2 - y1) >= 0.02:
            if label:
                nc = crop_snap.note_chars(ocr_clean.clean(ocr.ocr_page(doc, page, "qwen-vl-ocr")), label)
                clip, how = crop_snap.snap(pg, bbox, nc, caption_chars=caption_len)
            else:
                clip, how = crop_snap.snap(pg, bbox, 0, tables=False, to_page_end=to_page_end)
            clip = clip & r
            SNAP_LOG.append((path.name, how))
            if clip.is_empty:
                clip = None
    zoom = ZOOM * (595 / r.width)  # 不同 PDF 页面尺寸差异很大，统一到 A4 宽的 2 倍
    path.parent.mkdir(parents=True, exist_ok=True)
    pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip).save(path)
    return clip is not None


def crop_continuation(doc, page, path):
    """续页截图（不调用视觉模型）；定位失败时保留整页，返回是否成功。"""
    pg = pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES[doc])[page - 1]
    clip, how = crop_snap.continuation_clip(pg, ocr_clean.clean(ocr.ocr_page(doc, page, "qwen-vl-ocr")))
    SNAP_LOG.append((path.name, how))
    zoom = ZOOM * (595 / pg.rect.width)
    path.parent.mkdir(parents=True, exist_ok=True)
    pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip).save(path)
    return clip is not None


def dedup(xs):
    out = []
    for x in xs or []:
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    return out


def main():
    catalog, records = store.load_library()
    report = {"清单": [], "统计": {}}
    by_doc = OrderedDict()
    for rid, r in records.items():
        by_doc.setdefault(rid[:3], []).append(rid)
    n_shot = n_full = n_fail = 0
    for std in catalog:
        doc = std["记录ID前缀"]
        inv = inventory(doc)
        fig_dir = store.std_dir(std["规范编号"]) / "图表"
        if fig_dir.exists():
            for p in fig_dir.glob("*.png"):
                p.unlink()
        shots = {}      # 标签 → [截图相对路径]
        seq = {}        # 记录 → 已用截图序号（同一条文有多张表时连续编号）

        def next_name(rid_):
            seq[rid_] = seq.get(rid_, 0) + 1
            return f"{rid_}_{seq[rid_]}.png"
        owner = {}      # 标签 → 所属记录
        entries = OrderedDict()
        rids = by_doc.get(doc, [])
        # 先定表的所属条文：正文含表题行的、或条文号是表号前缀的
        for rid in rids:
            r = records[rid]
            if r["资料类型"] == "章节标题":
                continue
            for lab in labels_in(r["原文文字"]):
                if lab not in inv or lab in owner:
                    continue
                num = lab[1:].split("-")[0]
                caption_inside = any(CAPTION_LINE_RE.match(x.strip()) and lab[1:] in re.sub(r"\s+", "", x)
                                     for x in r["原文文字"].splitlines())
                if caption_inside or num == r["条文号"]:
                    owner[lab] = rid
        for rid in rids:
            r = records[rid]
            if r["资料类型"] == "章节标题":
                continue
            kind, labs = classify(r, inv)
            if kind is None:
                r["附图"] = "无"
                continue
            labs = [x for x in labs if x != "@页"]
            layout = r["表格或公式版面"] != "普通文字"
            items = []
            for lab in labs:
                owner.setdefault(lab, rid)
                if lab not in shots:
                    shots[lab] = []
                    for k, (page, it) in enumerate(inv[lab], 1):
                        name = next_name(owner[lab])
                        ok = crop(doc, page, it.get("bbox_2d"), fig_dir / name, label=lab,
                                  caption_len=(len(it.get("编号") or "") if (it.get("编号") or "").startswith("续")  # 续表只有"续表X"
                                               else len(lab) + 1 + len(re.sub(r"\s+", "", it.get("名称") or ""))))
                        shots[lab].append({"路径": f"图表/{name}", "页": page, "整页": not ok})
                        n_shot += 1
                        n_full += 0 if ok else 1
                        n_fail += 0 if ok else 1
                main_it = inv[lab][0][1]
                items.append({"编号": lab, "名称": (main_it.get("名称") or "").strip(),
                              "类型": main_it.get("类型", ""), "所属条文": records[owner[lab]]["条文号"],
                              "列表头": dedup(sum((it.get("列表头") or [] for _, it in inv[lab]), [])),
                              "行表头": dedup(sum((it.get("行表头") or [] for _, it in inv[lab]), [])),
                              "截图": shots[lab]})
            if layout and not items:
                # 需结合原页、但正文中没有本规范的表号图号（公式、附录整页表格等）：
                # 优先用该页清点到的无编号表格/图，否则整页截图
                pages = [int(x) for x in re.findall(r"\d+", r["PDF文件页码"])]
                shots_here = []
                for page in pages:
                    cand = [it for key, lst in inv.items() for p, it in lst if p == page]
                    if len(cand) == 1 and kind != "公式":
                        name = next_name(rid)
                        ok = crop(doc, page, cand[0].get("bbox_2d"), fig_dir / name)
                    else:
                        # 没有唯一的表格/图：请视觉模型定位本条文（含公式与式中说明）在该页的区域
                        name = next_name(rid)
                        box = locate_clause(doc, page, r["条文号"], first=page == pages[0])
                        if box is None and page != pages[0]:
                            # 续页上模型没能定位（10/20）：用缓存的整页 OCR 与像素文字行，截到下一条条文或标题之前
                            ok = crop_continuation(doc, page, fig_dir / name)
                        else:
                            ok = crop(doc, page, box, fig_dir / name, to_page_end=page != pages[-1])
                    shots_here.append({"路径": f"图表/{name}", "页": page, "整页": not ok})
                    n_shot += 1
                    n_full += 0 if ok else 1
                    if not ok:
                        n_fail += 1
                names = [it for key, lst in inv.items() for p, it in lst if p in pages] if kind != "公式" else []
                items.append({"编号": (names[0].get("编号") if len(names) == 1 else "") or "",
                              "名称": (names[0].get("名称") if len(names) == 1 else "") or "",
                              "类型": "公式" if kind == "公式" else ("表格" if names else "版面"), "所属条文": r["条文号"],
                              "列表头": dedup(names[0].get("列表头")) if len(names) == 1 else [],
                              "行表头": dedup(names[0].get("行表头")) if len(names) == 1 else [],
                              "截图": shots_here})
            if r["资料类型"] == "附录或文后资料":
                # 按页成记录的附录（如 D04 表A 共 11 页）：每条记录只挂本页的截图
                own = {int(x) for x in re.findall(r"\d+", r["PDF文件页码"])}
                for it in items:
                    it["截图"] = [s for s in it["截图"] if s["页"] in own] or it["截图"]
            paths = []
            for it in items:
                for s in it["截图"]:
                    if s["路径"] not in paths:
                        paths.append(s["路径"])
            r["附图"] = "；".join(paths) if paths else "无"
            entries[rid] = {"记录ID": rid, "条文号": r["条文号"], "资料类型": r["资料类型"], "页码": r["PDF文件页码"],
                            "需结合原页": layout, "版面": ("含图片" if items and all(i["类型"] == "图片" for i in items)
                                     else "含公式" if items and all(i["类型"] == "公式" for i in items) else "含表格"),
                            "非表格文字": non_table_text(r), "图表": items}
            for it in items:
                report["清单"].append({"规范": std["规范名称"], "规范编号": std["规范编号"], "记录ID": rid,
                                     "条文号": r["条文号"], "编号": it["编号"], "名称": it["名称"],
                                     "页码": "、".join(str(s["页"]) for s in it["截图"]),
                                     "整页": any(s["整页"] for s in it["截图"])})
        fig_dir.mkdir(parents=True, exist_ok=True)
        (fig_dir / "图表清单.json").write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")
        store.write_std(std["规范编号"], OrderedDict((k, records[k]) for k in rids))
        report["统计"][doc] = {"涉及记录": len(entries), "未在正文引用的清点条目": [k for k in inv if k not in owner and not k.startswith("无编号")]}
    report["裁剪修正"] = dict(SNAP_LOG)
    report["截图总数"] = n_shot
    report["整页截图数"] = n_full
    report["定位失败数"] = n_fail
    (ocr.V2_DIR / "figures_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("涉及记录", sum(v["涉及记录"] for v in report["统计"].values()), "截图", n_shot, "整页", n_full, "定位失败", n_fail)


def load_figures(code, lib=None, dirname=None):
    """dirname：规范清单的"目录"字段（D13 的目录与规范编号去空格不同）；不给时按规范编号推出。"""
    p = ((lib or store.LIB) / dirname if dirname else store.std_dir(code, lib)) / "图表" / "图表清单.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


if __name__ == "__main__":
    main()
