# -*- coding: utf-8 -*-
"""个人规范库测试夹具：自行生成的测试 PDF（虚构的规范内容，不使用任何真实规范文件）与模型替身。

make_pdf()       文字版：封面（名称、编号、实施日期）、前言、正文两章（含一张表、一个公式）、条文说明
make_scanned()   扫描版：把文字版逐页渲染成图片再合成 PDF（没有文字层，必须走 OCR）
FakeModels       OCR 替身返回该页的原始文字（模拟识别正确）；可指定某页返回乱码、某页抛错（模拟中断）；
                 清点替身对含表格的页返回一张表的坐标与表头
fake_embed       嵌入替身：按文字哈希生成固定的 1024 维向量
"""
import hashlib

import numpy as np
import pymupdf

NAME = "测试建筑设计规范"
CODE = "GB 59999-2020"
DATE = "2020年10月1日实施"


def pages_text(code=CODE, name=NAME, skip_clause=None):
    """每页的文字行。skip_clause：去掉某条文（制造"条文号不连续"）。"""
    body1 = ["1 总则",
             "1.0.1 为统一测试建筑的设计要求，保证安全与卫生，制定本规范。",
             "1.0.2 本规范适用于新建测试建筑的设计。",
             "1.0.3 测试建筑的设计除应符合本规范外，尚应符合国家现行有关标准的规定。",
             "2 基本规定",
             "2.1 一般规定",
             "2.1.1 测试建筑的层高不应低于3.00m。",
             "2.1.2 测试用房的最小使用面积应符合表2.1.2的规定。",
             "表2.1.2 测试用房最小使用面积",
             "房间 | 面积（m²）",
             "卧室 | 9.0",
             "厨房 | 5.0",
             "2.1.3 栏杆高度不应小于1.10m。"]
    body2 = ["2.2 计算规定",
             "2.2.1 通风开口面积应按下式计算：",
             "A = S × 0.05",
             "式中：A——通风开口面积；S——地板面积。",
             "2.2.2 测试建筑的楼梯梯段净宽不应小于1.10m。",
             "2.2.3 测试建筑的外窗应设置防护措施。"]
    if skip_clause:
        body1 = [x for x in body1 if not x.startswith(skip_clause)]
        body2 = [x for x in body2 if not x.startswith(skip_clause)]
    return [
        ["中华人民共和国国家标准", name, code, "2020年3月1日发布", DATE],
        ["前言", "本规范由测试编制组编制。", "目次", "1 总则", "2 基本规定"],
        body1,
        body2,
        ["中华人民共和国国家标准", name, code, "条文说明"],
        ["1.0.1 本条说明制定本规范的目的，说明文字不进入检索。", "2.1.1 层高的说明。"],
    ]


TABLE_PAGE = 3          # 表 2.1.2 所在页（从 1 开始）


def _write_page(doc, lines):
    page = doc.new_page(width=595, height=842)
    y = 80
    for t in lines:
        page.insert_text((60, y), t, fontname="china-s", fontsize=12)
        y += 26
        if t.startswith("房间"):
            page.draw_line((55, y - 42), (400, y - 42))
    return page


def make_pdf(path, pages=None, blank_pages=0):
    doc = pymupdf.open()
    for lines in pages or pages_text():
        _write_page(doc, lines)
    for _ in range(blank_pages):
        doc.new_page(width=595, height=842)
    doc.save(path)
    return path


def make_scanned(path, pages=None):
    """每页渲染为 PNG 再插入新 PDF：没有文字层。"""
    src = pymupdf.open()
    for lines in pages or pages_text():
        _write_page(src, lines)
    out = pymupdf.open()
    for pg in src:
        png = pg.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5)).tobytes("png")
        p = out.new_page(width=pg.rect.width, height=pg.rect.height)
        p.insert_image(p.rect, stream=png)
    out.save(path)
    return path


def make_big(path, n_pages):
    doc = pymupdf.open()
    for _ in range(n_pages):
        doc.new_page()
    doc.save(path)
    return path


class Interrupted(Exception):
    pass


class FakeModels:
    """OCR 替身：返回 pages 中该页的文字（模拟识别正确）。garbled：{页: 文字} 替换该页结果；
    fail_at：调用到该页时抛 Interrupted（模拟服务中断）。calls 记录调用的页。"""

    def __init__(self, pages=None, garbled=None, fail_at=None, plus=None):
        self.pages = pages or pages_text()
        self.garbled = garbled or {}
        self.fail_at = fail_at
        self.plus = plus or {}             # 补识别（qwen3-vl-plus）替身的输出：{页: 文字}；没有时返回该页正确文字
        self.calls = {"ocr": [], "scan": [], "locate": [], "plus": []}

    def ocr(self, png, page_no):
        if self.fail_at == page_no:
            raise Interrupted(f"模拟中断：第 {page_no} 页")
        self.calls["ocr"].append(page_no)
        text = self.garbled.get(page_no) or "\n".join(self.pages[page_no - 1])
        return text, {"input_tokens": 1000, "output_tokens": 200}

    def ocr_plus(self, png, page_no):
        self.calls["plus"].append(page_no)
        text = self.plus.get(page_no)
        return (text if text is not None else "\n".join(self.pages[page_no - 1])), {"input_tokens": 2700, "output_tokens": 300}

    def scan_figures(self, png, page_no):
        self.calls["scan"].append(page_no)
        if page_no == TABLE_PAGE:
            return ('[{"类型":"表格","编号":"表2.1.2","名称":"测试用房最小使用面积","bbox_2d":[80,230,700,330],'
                    '"列表头":["房间","面积（m²）"],"行表头":["卧室","厨房"]}]'), {"input_tokens": 1200, "output_tokens": 80}
        return "[]", {"input_tokens": 1200, "output_tokens": 5}

    def locate(self, png, page_no, prompt):
        """定位条文区域：公式条文 2.2.1（第 4 页）返回其区域，其余返回 null。"""
        self.calls["locate"].append(page_no)
        if page_no == TABLE_PAGE + 1 and "2.2.1" in prompt:
            return '{"bbox_2d":[90,80,700,170]}', {"input_tokens": 2600, "output_tokens": 30}
        return '{"bbox_2d":null}', {"input_tokens": 2600, "output_tokens": 10}


class ForbiddenModels:
    """模块级防护：测试中任何没有被替身覆盖的模型调用都直接报错，不会走到真实接口（10/28 发现：
    测试结束后仍在排队的后台任务在替身撤销后用了真实模型）。"""

    def _no(self, *a, **k):
        raise AssertionError("单元测试不得调用真实模型接口")
    ocr = ocr_plus = scan_figures = locate = _no


def forbidden_embed(texts, deadline=None):
    raise AssertionError("单元测试不得调用真实嵌入接口")


def drain(manager, timeout=30):
    """等后台任务全部结束（测试撤销替身之前调用）。"""
    import time
    t0 = time.time()
    while manager.running or not manager.q.empty():
        if time.time() - t0 > timeout:
            raise AssertionError("后台任务没有在时限内结束")
        time.sleep(0.02)
    time.sleep(0.05)


def fake_embed(texts, deadline=None):
    out = []
    for t in texts:
        seed = int(hashlib.sha256(t.encode("utf-8")).hexdigest()[:8], 16)
        v = np.random.default_rng(seed).standard_normal(1024).astype(np.float32)
        out.append((v / np.linalg.norm(v)).tolist())
    return out
