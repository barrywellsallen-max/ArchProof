# -*- coding: utf-8 -*-
"""逐页清点表格与插图：qwen3-vl-plus 返回编号、名称、区域坐标（0–1000 归一化）与表头（不含数值单元格）。

结果随 OCR 缓存存放（retrieval_migration/v2/ocr_cache/qwen3-vl-plus/<文档>/pNNN_<提示词哈希>.txt），重跑不重复调用。
运行：python -m retrieval.v2tools.figure_scan [D01,D02,...|all] [并发数]
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import pymupdf

from retrieval.v2tools import ocr

MODEL = "qwen3-vl-plus"
PROMPT = """找出图片中所有表格和插图（不含页眉页脚、水印）。对每个表格或插图返回一个 JSON 对象：
{"类型":"表格"或"图片", "编号":"如 表3.1.1-1、续表3.1.1-1、图6.2.1、表A，没有编号写空字符串", "名称":"表名或图名，没有写空字符串", "bbox_2d":[x1,y1,x2,y2], "列表头":[...], "行表头":[...]}
bbox_2d 必须完整包含表题（或图题）、表格（或图）本身以及紧随其后的表注、图注；列表头为表格顶部各列的标题（多层表头用“上层/下层”连接），行表头为第一列（及分类列）各行的标题，去掉重复；不要输出任何数值单元格；图片的列表头、行表头为空数组。
页面上没有表格和插图时输出 []。只输出 JSON 数组。"""

# 只需清点正文页：D11 第 1–3 页为前言目次，D12 第 20 页起为条文说明
SKIP = {"D11": range(1, 4), "D12": range(21, 51)}


def parse(text):
    t = re.sub(r"^```\w*\s*|\s*```\s*$", "", text.strip())
    try:
        items = json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", t, flags=re.S)
        items = json.loads(m.group()) if m else []
    out = []
    for x in items if isinstance(items, list) else []:
        if isinstance(x, dict) and isinstance(x.get("bbox_2d"), list) and len(x["bbox_2d"]) == 4:
            out.append(x)
    return out


def scan_page(doc, page):
    return parse(ocr.ocr_page(doc, page, MODEL, prompt=PROMPT))


def pages_of(doc):
    n = len(pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES[doc]))
    return [p for p in range(1, n + 1) if p not in SKIP.get(doc, ())]


def main():
    docs = list(ocr.PDF_FILES) if len(sys.argv) < 2 or sys.argv[1] == "all" else sys.argv[1].split(",")
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    jobs = [(d, p) for d in docs for p in pages_of(d)]
    done = fail = 0
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(scan_page, d, p): (d, p) for d, p in jobs}
        for f in as_completed(futs):
            try:
                f.result()
                done += 1
            except Exception as e:
                fail += 1
                print("失败", futs[f], str(e)[:200], flush=True)
    print(f"清点完成 {done}/{len(jobs)}，失败 {fail}", flush=True)


if __name__ == "__main__":
    main()
