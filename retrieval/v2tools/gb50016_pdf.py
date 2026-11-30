# -*- coding: utf-8 -*-
"""D13《建筑设计防火规范》GB 50016-2014（2018 年版）PDF 文字层读取（网络整理的 Word 导出版，非官方出版版本）。

版面特征（第一步探查结论）：
- 字体：正文宋体 / 黑体 12 号（黑体 = 强制性条文），表注 10.6 号；条文说明一律楷体；
  字体名在文字层中是 GBK 字节按 Latin-1 解码的乱码（'ËÎÌå' = 宋体，'ºÚÌå' = 黑体，'¿¬Ìå' = 楷体）。
- 水印与页眉页脚：页眉"《建筑设计防火规范》GB 50016-2014 最新消防规范全集，欢迎下载: d.1190119.com"（y < 60），
  页脚"公众号CN00119 / 中国消防资源网 www.1190119.com"与页码（y > 780）；按位置整带去除，并逐页核对水印文字不出现在正文带内。
- "图示"：宋体两个字，覆盖在指向 gf.1190119.com 的超链接上，去掉。
- 上下标：6 号 / 5.5 号小字。上标（顶端对齐行顶）的 2、3 还原为 ²、³，其余上标写成"^"加内容（与 OCR 约定一致）；下标照常输出。
- 阅读顺序：文字层中同一视觉行可能被拆成多个片段、上标单独成行，块的先后也可能与版面不一致；
  这里不用文字层自带的顺序，而是把全部片段按坐标聚成视觉行（纵向重叠），行内按横坐标排序，行按纵坐标排序。
- 2018 年局部修订：修订文字下方画有下划线（高度 < 1.5 的横线），用于标记"修订内容"，不影响文字。
本模块只读 PDF，不调用模型。
"""
import re
from dataclasses import dataclass, field

import pymupdf

from retrieval.v2tools import ocr

DOC_ID = "D13"
FONT = {"ËÎÌå": "宋", "ºÚÌå": "黑", "¿¬Ìå": "楷"}
HEADER_Y, FOOTER_Y = 60, 780
WATERMARKS = ("1190119", "CN00119", "公众号", "消防资源网", "最新消防规范全集")
SUP = str.maketrans({"2": "²", "3": "³"})
BODY_FIRST_PAGE = 16  # "1 总则"
BODY_LAST_PAGE = 295  # 引用标准名录；其后第 296–335 页为条文说明的附录（各类建筑构件的燃烧性能和耐火极限）


def open_pdf():
    return pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES[DOC_ID])


@dataclass
class Line:
    page: int
    y0: float
    y1: float
    x0: float
    text: str
    fonts: dict                 # 字体 → 字数（不含空白与"图示"）
    size: float                 # 主字号
    underline: float = 0.0      # 有下划线的字符比例
    removed: list = field(default_factory=list)  # 去掉的片段（"图示"等），供核对

    @property
    def font(self):
        return max(self.fonts, key=self.fonts.get) if self.fonts else ""

    @property
    def is_expl(self):
        """条文说明：楷体字数占多数。"""
        return self.font == "楷"

    @property
    def bold(self):
        return self.font == "黑"


@dataclass
class Image:
    page: int
    bbox: tuple


def _spans(page):
    links = [pymupdf.Rect(l["from"]) for l in page.get_links() if "1190119" in (l.get("uri") or "")]
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for l in b["lines"]:
            for s in l["spans"]:
                if not s["text"].strip():
                    # 空白片段也保留（词间空格），但不参与聚行
                    continue
                out.append({"text": s["text"], "font": FONT.get(s["font"], s["font"]), "size": s["size"],
                            "bbox": pymupdf.Rect(s["bbox"]), "origin": s["origin"],
                            "link": any(pymupdf.Rect(s["bbox"]).intersects(r) for r in links)})
    return out


def _underlines(page):
    out = []
    for dr in page.get_drawings():
        r = dr["rect"]
        # 黑色细横线 = 修订下划线；浅褐色（0.87, 0.85, 0.76）细横线是"图示"超链接的底色，不算
        if r.height < 1.5 and r.width > 5 and HEADER_Y < r.y0 < FOOTER_Y and sum(dr.get("fill") or (1, 1, 1)) < 0.3:
            out.append(r)
    return out


def page_content(pno):
    """返回 (行列表, 图片列表, 正文带内出现的水印文字)。pno 从 1 开始。"""
    doc = open_pdf()
    page = doc[pno - 1]
    spans = _spans(page)
    leaks = [s["text"] for s in spans if HEADER_Y < s["bbox"].y0 < FOOTER_Y and any(w in s["text"] for w in WATERMARKS)]
    spans = [s for s in spans if HEADER_Y < s["bbox"].y0 < FOOTER_Y]
    big = [s for s in spans if s["size"] >= 9]
    small = [s for s in spans if s["size"] < 9]
    # 1) 大字片段聚成视觉行：纵向中线落在已有行的范围内即并入
    rows = []
    for s in sorted(big, key=lambda s: (s["bbox"].y0, s["bbox"].x0)):
        cy = (s["bbox"].y0 + s["bbox"].y1) / 2
        for r in rows:
            if r["y0"] - 1 <= cy <= r["y1"] + 1 and abs(r["size"] - s["size"]) < 2:
                r["spans"].append(s)
                r["y0"], r["y1"] = min(r["y0"], s["bbox"].y0), max(r["y1"], s["bbox"].y1)
                break
        else:
            rows.append({"y0": s["bbox"].y0, "y1": s["bbox"].y1, "size": s["size"], "spans": [s],
                         "origin": s["origin"][1]})
    # 2) 小字（上下标）并入纵向最近的行
    for s in small:
        cy = (s["bbox"].y0 + s["bbox"].y1) / 2
        cand = [r for r in rows if r["y0"] - 4 <= cy <= r["y1"] + 4]
        if not cand:
            rows.append({"y0": s["bbox"].y0, "y1": s["bbox"].y1, "size": s["size"], "spans": [s],
                         "origin": s["origin"][1]})
            continue
        r = min(cand, key=lambda r: abs((r["y0"] + r["y1"]) / 2 - cy))
        s["script"] = "sup" if s["origin"][1] < r["origin"] - 1.5 else "sub"
        r["spans"].append(s)
    ul = _underlines(page)
    lines = []
    for r in sorted(rows, key=lambda r: r["y0"]):
        sp = sorted(r["spans"], key=lambda s: s["bbox"].x0)
        text, fonts, removed, ul_chars, n_chars = "", {}, [], 0, 0
        prev_x1 = None
        for s in sp:
            t = s["text"]
            if s["link"] and t.strip() == "图示":
                removed.append("图示")
                continue
            if s.get("script") == "sup":
                t = t.strip()
                m = re.match(r"^([0-9]+)(.*)$", t)
                if m and m.group(1) in ("2", "3"):
                    t = m.group(1).translate(SUP) + m.group(2)
                elif m:
                    t = "^" + m.group(1) + m.group(2)
                elif re.match(r"^-[0-9]+", t):
                    t = "^" + t
            elif s.get("script") == "sub":
                t = t.strip()
            # 片段之间：文字层里本身带空格的保留；相邻片段间距大于半个字宽时补一个空格
            if prev_x1 is not None and text and not text.endswith(" ") and not t.startswith(" ") \
                    and s["bbox"].x0 - prev_x1 > s["size"] * 0.6 and s["size"] >= 9:
                text += " "
            text += t
            prev_x1 = s["bbox"].x1
            k = len(re.sub(r"\s", "", t))
            if k:
                fonts[s["font"]] = fonts.get(s["font"], 0) + k
                n_chars += k
                if s["size"] >= 9 and any(u.x0 <= s["bbox"].x1 and u.x1 >= s["bbox"].x0
                                          and s["bbox"].y1 - 4 <= u.y0 <= s["bbox"].y1 + 4 for u in ul):
                    ul_chars += k
        if not text.strip():
            if removed:
                lines.append(Line(pno, r["y0"], r["y1"], sp[0]["bbox"].x0, "", fonts, r["size"], 0.0, removed))
            continue
        lines.append(Line(pno, r["y0"], r["y1"], sp[0]["bbox"].x0, text.rstrip(), fonts,
                          round(r["size"], 1), ul_chars / n_chars if n_chars else 0.0, removed))
    images = [Image(pno, tuple(b["bbox"])) for b in page.get_text("dict")["blocks"]
              if b["type"] == 1 and HEADER_Y < b["bbox"][1] < FOOTER_Y]
    return lines, images, leaks


def all_content(first=BODY_FIRST_PAGE, last=BODY_LAST_PAGE):
    """按页顺序返回 [(kind, obj)]：kind 为 'line' 或 'image'，同页内按纵坐标排序。"""
    out, leaks = [], []
    for pno in range(first, last + 1):
        lines, images, lk = page_content(pno)
        leaks += [(pno, x) for x in lk]
        items = [("line", l, l.y0) for l in lines] + [("image", im, im.bbox[1]) for im in images]
        out += [(k, o) for k, o, _ in sorted(items, key=lambda x: x[2])]
    return out, leaks
