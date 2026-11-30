# -*- coding: utf-8 -*-
"""按页面像素修正视觉模型给出的表格区域（10/19 收尾：表名被切、底部带进下一条正文）。

做法（不再调用视觉模型）：
1. 页面渲染为灰度图，深色像素（< 110）为墨迹；水印约 190–210 灰度，不计入；
2. 行投影得到"文字行带"（连续有墨迹的行）与"横线"（单行墨迹宽度超过页面宽 35% 的行，即表格横线）；
3. 上边界：模型框顶附近的第一条横线为表格顶线，取其上方最近的一个文字行带为表名行（"表 X.X.X 表名"/"续表"），
   上边界 = 表名行顶 − 少量留白；
4. 下边界：模型框底附近的最后一条横线为表格底线；有表注时（由缓存的整页 OCR 判断：表格之后、下一条条文之前有"注"），
   向下包含表注各行：表注行字号相同、行距紧凑，遇到字号更大或间距更大的行（下一条条文、章节标题）即停；
   下边界 = 最后一个包含行带的底 + 少量留白（不越过下一行文字）；
   表名较长时按字数估计占几行，向上多取；左右边界扩到覆盖表名与表注；
5. 找不到横线（无框线表格、公式等）时，把模型框的上下边界吸附到文字行带边缘，不额外外扩。
"""
import re

import numpy as np
import pymupdf

INK = 110            # 灰度阈值
LINE_FRAC = 0.35     # 横线：墨迹宽度占页宽比例
MARGIN = 0.008       # 上下留白（页高比例）
SIDE = 0.015         # 左右留白（页宽比例）


def page_gray(pg, width=1200):
    z = width / pg.rect.width
    pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)


def bands_and_rules(a):
    ink = a < INK
    w = a.shape[1]
    row = ink.sum(axis=1)
    # 横线：最长连续墨迹段超过页宽 35%
    rules = []
    for y in np.where(row > w * LINE_FRAC)[0]:
        r = ink[y].astype(np.int8)
        d = np.diff(np.concatenate([[0], r, [0]]))
        starts, ends = np.where(d == 1)[0], np.where(d == -1)[0]
        if len(starts) and (ends - starts).max() > w * LINE_FRAC:
            rules.append(int(y))
    # 文字行带：连续有墨迹（> 页宽 0.5%）的行，相邻间隔 ≤ 2 像素合并
    on = row > w * 0.005
    bands, start = [], None
    for y, v in enumerate(on):
        if v and start is None:
            start = y
        elif not v and start is not None:
            bands.append([start, y - 1])
            start = None
    if start is not None:
        bands.append([start, len(on) - 1])
    merged = []
    for b in bands:
        if merged and b[0] - merged[-1][1] <= 2:
            merged[-1][1] = b[1]
        else:
            merged.append(b)
    return [tuple(b) for b in merged], rules


def group_rules(rules):
    """相邻几行像素的横线（粗线）合并成一条，取中间位置。"""
    out = []
    for y in rules:
        if out and y - out[-1][-1] <= 3:
            out[-1].append(y)
        else:
            out.append([y])
    return [(g[0], g[-1]) for g in out]


def band_cols(ink, b):
    cols = np.where(ink[b[0]:b[1] + 1].any(axis=0))[0]
    return (int(cols.min()), int(cols.max())) if len(cols) else None


def snap(pg, bbox, note_chars=0, tables=True, caption_chars=0, to_page_end=False):
    """返回 (clip: pymupdf.Rect, 说明)。bbox 为 0–1000 归一化坐标。
    caption_chars：表号 + 表名的字数，用于估计表名占几行；note_chars：表注字数（0 表示没有表注）。"""
    a = page_gray(pg)
    ink = a < INK
    H, W = a.shape
    x1, y1, x2, y2 = [float(v) / 1000 for v in bbox]
    ty1, ty2 = int(y1 * H), int(y2 * H)
    left, right = int(x1 * W), int(x2 * W)
    bands, rules = bands_and_rules(a)
    rules = group_rules(rules)
    # 顶线取模型框顶附近（不早于框顶上方 1.2% 页高）的第一条横线，避免取到同页上一张表的底线
    near = [r for r in rules if ty1 - 0.012 * H <= r[0] <= ty2 + 0.04 * H]
    note = ""
    floor = 0  # 上边界不得越过的位置：表名行上方那一行文字的底
    if tables and len(near) >= 2:
        top_rule, bot_rule = near[0], near[-1]
        # 表名行：顶线上方最近的文字行带（与顶线间距不超过页高 6%）；长表名按字数估计行数，向上多取几行
        above = [b for b in bands if b[1] < top_rule[0] - 1 and top_rule[0] - b[1] < 0.06 * H]
        if above:
            cap = [above[-1]]
            h = max(1, cap[0][1] - cap[0][0] + 1)
            per_line = max(8, int((right - left) / (h * 1.1)))
            n_cap = max(1, -(-caption_chars // per_line)) if caption_chars else 1
            pool = [b for b in bands if b[1] < cap[0][0]]
            while len(cap) < n_cap and pool and cap[0][0] - pool[-1][1] < 1.5 * h:
                cap.insert(0, pool.pop())
            top = cap[0][0]
            prev = [b for b in bands if b[1] < top]
            floor = prev[-1][1] + 1 if prev else 0
            for b in cap:
                c = band_cols(ink, b)
                if c:
                    left, right = min(left, c[0]), max(right, c[1])
        else:
            top = top_rule[0]
        bottom = bot_rule[1]
        if note_chars:
            below = [b for b in bands if b[0] > bot_rule[1] + 1]
            if below and below[0][0] - bot_rule[1] < 3 * (below[0][1] - below[0][0] + 1):  # 表注紧接表格
                # 表注各行字号相同、行距紧凑；下一条条文或章节标题字号更大、或与上一行间距更大，据此停止
                h = max(1, below[0][1] - below[0][0] + 1)
                take = []
                for b in below[:15]:
                    bh = b[1] - b[0] + 1
                    if take and (bh > 1.2 * h or b[0] - take[-1][1] > 1.5 * h):
                        break
                    take.append(b)
                    c = band_cols(ink, b)
                    if c:
                        left, right = min(left, c[0]), max(right, c[1])
                bottom = take[-1][1]
                note = f"含表注 {len(take)} 行"
        how = "按横线与表名行修正" + (f"，{note}" if note else "")
    else:
        # 无横线：上下边界吸附到文字行带
        inside = [b for b in bands if b[1] >= ty1 and b[0] <= ty2]
        top = min(b[0] for b in inside) if inside else ty1
        bottom = max(b[1] for b in inside) if inside else ty2
        how = "无表格横线，吸附到文字行"
        if to_page_end:  # 条文延续到下一页：本页从条文起点截到最后一行正文（不含页码）
            body = [b for b in bands if b[1] - b[0] >= 6 and b[0] >= top]
            if body and body[-1][0] > 0.9 * H:
                c = band_cols(ink, body[-1])
                if c and c[1] - c[0] < 0.15 * W:
                    body = body[:-1]
            if body:
                bottom = max(bottom, body[-1][1])
                how += "，条文跨页，截到本页末行"
    r = pg.rect
    top_px = max(floor, top - MARGIN * H)
    nxt = [b for b in bands if b[0] > bottom]
    bottom_px = min(nxt[0][0] - 1 if nxt else H, bottom + MARGIN * H)
    clip = pymupdf.Rect(r.x0 + r.width * max(0.0, left / W - SIDE), r.y0 + r.height * top_px / H,
                        r.x0 + r.width * min(1.0, right / W + SIDE), r.y0 + r.height * bottom_px / H)
    return clip, how


def note_chars(ocr_text, label, next_clause_re=r"^[0-9]+\.[0-9]+\.[0-9]+"):
    """从整页 OCR 文字判断该表之后、下一条条文之前是否有表注，返回表注字数（不含空白）。"""
    lines = [x.strip() for x in ocr_text.splitlines() if x.strip()]
    key = re.sub(r"\s+", "", label)
    start = None
    for i, x in enumerate(lines):
        if key[1:] in re.sub(r"\s+", "", x) and re.match(r"^续?表", re.sub(r"\s+", "", x)):
            start = i
            break
    if start is None:
        return 0
    n, in_note = 0, False
    for x in lines[start + 1:]:
        flat = re.sub(r"\s+", "", x)
        if (re.match(next_clause_re, flat) or re.match(r"^续?表[0-9A-Z]", flat)
                or re.fullmatch(r"[0-9]+(\.[0-9]+)?[一-鿿、]{2,15}", flat)):  # 下一条条文、下一张表或章节标题
            break
        if re.match(r"^注[:：0-9]", flat):
            in_note = True
        if in_note:
            n += len(re.sub(r"\|", "", flat))
    return n


NEXT_START_RE = re.compile(r"^(?:[0-9]+\.[0-9]+\.[0-9]+|[0-9]+(?:\.[0-9]+)?\s*[\u4e00-\u9fff、]{2,15}$|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+\s*[\u4e00-\u9fff、]{2,15}$)")


def continuation_clip(pg, ocr_text):
    """续页：截取页面顶部到下一条条文号（或章节、小节标题）之前的区域，不调用视觉模型。

    做法：缓存的整页 OCR 只有段落顺序、没有坐标。先按段落算出本条在该页所占的字数比例，
    再按像素文字行（每行字数按墨迹宽度估算，并整体缩放到 OCR 总字数）自上而下累计；
    累计达本条字数的 60% 后，遇到"下一行顶格起排（新条文）或居中（标题）"即截断。
    （续页上本条的剩余部分多为缩进排的"式中"说明，新条文则顶格起排。）
    返回 (clip, 说明) 或 (None, 原因)。"""
    paras = [re.sub(r"\s+", "", x) for x in ocr_text.splitlines() if x.strip()]
    paras = [x for x in paras if not re.fullmatch(r"[·\-—]*[0-9]{1,3}[·\-—]*", x)]
    cut = next((i for i, x in enumerate(paras) if NEXT_START_RE.match(x)), None)
    if not cut:
        return None, "OCR 中找不到下一条条文或标题"
    own = sum(len(x) for x in paras[:cut])
    total = sum(len(x) for x in paras)
    a = page_gray(pg)
    ink = a < INK
    H, W = a.shape
    bands, _ = bands_and_rules(a)
    bands = [b for b in bands if b[1] - b[0] >= 6]                      # 去掉横线、噪点
    if bands and bands[-1][0] > 0.9 * H and (band_cols(ink, bands[-1]) or (0, W))[1] - (band_cols(ink, bands[-1]) or (0, 0))[0] < 0.15 * W:
        bands = bands[:-1]                                              # 去掉页码
    if len(bands) < 3:
        return None, "页面文字行太少"
    cols = [band_cols(ink, b) or (0, 0) for b in bands]
    h = float(np.median([b[1] - b[0] + 1 for b in bands]))
    est = [(c[1] - c[0]) / h for c in cols]
    scale = total / sum(est)
    margin = min(c[0] for c in cols)
    right = max(c[1] for c in cols)

    def is_start(j):  # 第 j 行是新条文（顶格起排）或标题（居中）
        if j >= len(bands):
            return True
        left, r = cols[j]
        centered = left > margin + 3 * h and abs((left - margin) - (right - r)) < 2 * h  # 左右留白大致相等
        return left <= margin + 0.2 * h or centered
    # 自上而下逐行累计字数；累计已达本条字数的 60% 后，遇到下一行是新条文或标题即在此截断
    cum = 0.0
    for i in range(len(bands) - 1):
        cum += est[i] * scale
        if cum >= own * 0.6 and is_start(i + 1):
            r = pg.rect
            y2 = (bands[i][1] + bands[i + 1][0]) / 2
            clip = pymupdf.Rect(r.x0 + r.width * max(0.0, margin / W - SIDE), r.y0 + r.height * max(0.0, bands[0][0] / H - MARGIN),
                                r.x0 + r.width * min(1.0, right / W + SIDE), r.y0 + r.height * y2 / H)
            return clip, f"续页截到第 {i + 1} 行（下一行为新条文或标题；估计本条约 {own} 字，累计 {cum:.0f} 字）"
    return None, "估计位置附近找不到新条文起始行"
