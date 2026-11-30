# -*- coding: utf-8 -*-
"""个人规范库扫描件识别修复（11/06）单元测试：OCR 结果校验与补识别、缓存复查、补识别上限、条文号与附录编号写法统一、
个人库切分（章号跳跃、附录表格行、附录章名折行）、目次解析与核对（含无目次、页码偏移）、跨章 / 跨节断档、单页重新识别接口。

全部使用替身（tests/unit/personal_fixtures/builder.py），不调用任何模型接口；测试 PDF 由夹具现场生成（虚构内容）。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_personal_ocr.db"))
os.environ.setdefault("PERSONAL_LIB_DIR", str(Path(_tmp) / "user_library"))

import pymupdf  # noqa: E402

from retrieval.personal import clauses as C  # noqa: E402
from retrieval.personal import extract as E  # noqa: E402
from retrieval.personal import pipeline  # noqa: E402
from retrieval.personal import toc as T  # noqa: E402
from tests.unit.personal_fixtures import builder as B  # noqa: E402

COORDS = "\n".join(f"{400 + i},{100 + 28 * i},23,793,90" for i in range(12))
TABLE_ONLY = "```html\n<table><tr><td>房间</td><td>面积（m²）</td></tr><tr><td>卧室</td><td>9.0</td></tr></table>\n```"


class Scripted(B.FakeModels):
    """按页给定 qwen-vl-ocr 的逐次输出（列表，依次取用，用完后返回正确文字）。"""

    def __init__(self, pages=None, ocr_seq=None, plus=None):
        super().__init__(pages, plus=plus)
        self.seq = {k: list(v) for k, v in (ocr_seq or {}).items()}

    def ocr(self, png, page_no):
        self.calls["ocr"].append(page_no)
        if self.seq.get(page_no):
            return self.seq[page_no].pop(0), {"output_tokens": 1}
        return "\n".join(self.pages[page_no - 1]), {"output_tokens": 200}


def scanned():
    p = Path(tempfile.mkdtemp(dir=_tmp)) / "扫描.pdf"
    pages = B.pages_text()
    B.make_scanned(p, pages)
    return p, pages


def run_extract(pdf, models, work, budget=None):
    doc = pymupdf.open(pdf)
    usage = E.Usage(work / "usage.jsonl")
    budget = budget or E.FixBudget(work / "ocr_fix.json")
    return [E.extract_page(doc, i + 1, models, work / "pages", usage, budget) for i in range(len(doc))], usage


class TestOcrCheck(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(E.check_ocr("", [], 0.1)[0], "empty")
        self.assertEqual(E.check_ocr("", [], 0.005)[0], "ok")                 # 近乎空白的页不要求有字
        self.assertEqual(E.check_ocr(COORDS, E.ocr_text_lines(COORDS), 0.1)[0], "coords")
        self.assertEqual(E.check_ocr("一二三四五", ["一二三四五"], 0.1)[0], "few")  # 5 字 < 0.1 × 1500
        self.assertEqual(E.check_ocr(TABLE_ONLY, E.ocr_text_lines(TABLE_ONLY), 0.002)[0], "table_only")
        self.assertEqual(E.check_ocr("4.2.1 正文" * 40, ["4.2.1 正文" * 40], 0.05)[0], "ok")


class TestOcrFix(unittest.TestCase):
    def test_empty_retry_then_plus_fixed_and_cached(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        fm = Scripted(pages, ocr_seq={3: ["", ""]})                          # 首次与重试都返回空 → 补识别模型
        res, usage = run_extract(pdf, fm, work)
        self.assertEqual(fm.calls["ocr"].count(3), 2)
        self.assertEqual(fm.calls["plus"], [3])
        self.assertEqual(res[2]["check"]["status"], "fixed")
        self.assertEqual(res[2]["check"]["model"], E.fix_model())
        self.assertTrue(any(t.startswith("2.1.1") for t in res[2]["lines"]))
        cached = json.loads((work / "pages" / "p003.json").read_text(encoding="utf-8"))
        self.assertEqual(cached["check"]["status"], "fixed")
        self.assertEqual(usage.summary()["ocr_fix_calls"], 2)
        # 再跑：全部读缓存，不再调用
        fm2 = B.ForbiddenModels()
        res2, _ = run_extract(pdf, fm2, work)
        self.assertEqual(res2[2]["lines"], res[2]["lines"])

    def test_retry_fixes_coords(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        fm = Scripted(pages, ocr_seq={3: [COORDS]})                          # 首次输出坐标，重试（换渲染尺寸）正常
        res, _ = run_extract(pdf, fm, work)
        self.assertEqual(fm.calls["ocr"].count(3), 2)
        self.assertEqual(fm.calls["plus"], [])
        self.assertEqual(res[2]["check"]["was"], "coords")
        self.assertFalse(any(E.COORD_LINE_RE.fullmatch(t) for t in res[2]["lines"]))

    def test_failed_not_cached_and_retried_next_time(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        fm = Scripted(pages, ocr_seq={3: ["", ""]}, plus={3: ""})
        res, _ = run_extract(pdf, fm, work)
        self.assertEqual(res[2]["check"]["status"], "failed")
        self.assertEqual(res[2]["check"]["reason"], "这一页没有识别出文字")
        self.assertFalse((work / "pages" / "p003.json").exists())            # 识别失败不写缓存
        self.assertTrue((work / "pages" / "p003.fail.json").exists())
        # 重新处理：失败页以上次输出为起点直接补识别（不重复首次调用），这次补识别成功
        fm2 = Scripted(pages, ocr_seq={3: [""]})
        res2, _ = run_extract(pdf, fm2, work)
        self.assertEqual(fm2.calls["ocr"], [3])                              # 只有重试一次
        self.assertEqual(fm2.calls["plus"], [3])
        self.assertEqual(res2[2]["check"]["status"], "fixed")
        self.assertTrue((work / "pages" / "p003.json").exists())
        self.assertFalse((work / "pages" / "p003.fail.json").exists())

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单")
    def test_few_outside_body_not_judged(self):
        """11/07：正文范围以外的页（目次之前、条文说明起点之后）不做"文字过少"判定，
        不补识别、不标识别失败；正文范围内的过少页照常补识别。夹具：第 1 页封面，第 2 页目次，第 3–4 页正文，第 5 页起条文说明。"""
        pages = B.pages_text()
        filler = ["本页为测试用的说明文字，内容较多以保证墨迹面积达到判定条件，不涉及任何条文。"] * 14
        pages[0] = pages[0] + filler                                          # 封面（目次之前）
        pages[5] = pages[5] + filler                                          # 条文说明内
        pdf = Path(tempfile.mkdtemp(dir=_tmp)) / "扫描.pdf"
        B.make_scanned(pdf, pages)
        work = Path(tempfile.mkdtemp(dir=_tmp))
        few = "一行"                                                         # 远少于墨迹对应的字数
        doc = pymupdf.open(pdf)
        for pno in (1, 4, 6):                                                # 三页的首次识别都会被判为"过少"
            self.assertEqual(E.check_ocr(few, [few], E.page_ink(doc[pno - 1]))[0], "few", pno)
        fm = Scripted(pages, ocr_seq={1: [few], 4: [few], 6: [few]})
        res = pipeline.process(pdf, work, "Pfew", "U001", "few", models=fm, stop_if_duplicate=False)
        self.assertEqual(pipeline.body_range([json.loads((work / "pages" / f"p{i:03d}.json").read_text(encoding="utf-8"))
                                              for i in range(1, 7)]), (2, 5))
        self.assertEqual(fm.calls["ocr"].count(1), 1)                        # 目次之前：只有首次识别
        self.assertEqual(fm.calls["ocr"].count(6), 1)                        # 条文说明内：只有首次识别
        self.assertEqual(fm.calls["ocr"].count(4), 2)                        # 正文内：换尺寸重试补识别
        for pno in (1, 6):
            p = json.loads((work / "pages" / f"p{pno:03d}.json").read_text(encoding="utf-8"))
            self.assertEqual((p["check"]["status"], p["check"]["was"]), ("ok", "few"))
            self.assertIn("正文范围以外", p["check"]["note"])
            self.assertFalse((work / "pages" / f"p{pno:03d}.fail.json").exists())
        fixed = {p["page"]: p["status"] for p in res["report"]["ocr_fix"]["pages"]}
        self.assertEqual(fixed, {4: "fixed"})                                # 报告中只有正文内补识别的页
        self.assertTrue(any(t.startswith("2.2.2") for t in json.loads(
            (work / "pages" / "p004.json").read_text(encoding="utf-8"))["lines"]))
        # 再处理一次：全部读缓存，不调用模型
        fm2 = B.ForbiddenModels()
        pipeline.process(pdf, work, "Pfew", "U001", "few", models=fm2, stop_if_duplicate=False)

    def test_budget_limit_marks_failed_without_calls(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_FIX_MAX_PAGES": "1", "PERSONAL_OCR_FIX_MAX_CALLS": "3"}):
            fm = Scripted(pages, ocr_seq={3: ["", ""], 4: [""]}, plus={3: "", 4: ""})
            res, _ = run_extract(pdf, fm, work)
        self.assertEqual(res[2]["check"]["status"], "failed")
        self.assertEqual(res[3]["check"]["status"], "failed")                 # 页数上限 1：第 4 页不再补识别
        self.assertEqual(fm.calls["ocr"].count(4), 1)
        self.assertIn("次数已用完", res[3]["check"]["reason"])
        self.assertEqual(json.loads((work / "ocr_fix.json").read_text(encoding="utf-8")), {"pages": [3], "calls": 2})
        # 再处理：上限累计，第 4 页仍直接判失败，不调用模型
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_FIX_MAX_PAGES": "1", "PERSONAL_OCR_FIX_MAX_CALLS": "3"}):
            fm2 = Scripted(pages, ocr_seq={3: [""]}, plus={3: ""})
            res2, _ = run_extract(pdf, fm2, work)
        self.assertNotIn(4, fm2.calls["ocr"] + fm2.calls["plus"])
        self.assertEqual(fm2.calls["ocr"].count(3), 1)                       # 第 3 页还剩 1 次调用
        self.assertEqual(res2[2]["check"]["status"], "failed")

    def test_old_cache_revalidated(self):
        """11/06 之前的缓存（没有 check 字段）按新规则复查：坏结果重识别，好结果只补记 check。"""
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        (work / "pages").mkdir(parents=True)
        for i, lines in enumerate(pages):
            raw = "" if i == 2 else "\n".join(lines)
            ls = E.ocr_text_lines(raw)
            (work / "pages" / f"p{i + 1:03d}.json").write_text(json.dumps(
                {"page": i + 1, "source": "ocr", "lines": ls, "chars": E.count_chars(ls), "garbled": 0, "raw": raw},
                ensure_ascii=False), encoding="utf-8")
        fm = Scripted(pages)
        res, _ = run_extract(pdf, fm, work)
        self.assertEqual(fm.calls["ocr"], [3])                               # 只有坏页重识别（重试一次即成功）
        self.assertEqual(res[2]["check"]["status"], "fixed")
        self.assertEqual(res[0]["check"]["status"], "ok")
        self.assertIn("check", json.loads((work / "pages" / "p001.json").read_text(encoding="utf-8")))

    def test_table_only_plus_adopted_only_when_adds_text(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        table3 = "<table><tr><td>" + "</td></tr><tr><td>".join(pages[2]) + "</td></tr></table>"
        table4 = "<table><tr><td>" + "</td></tr><tr><td>".join(pages[3]) + "</td></tr></table>"
        plus4 = "\n".join(pages[3])                                          # 第 4 页补识别没有多出文字 → 保留原结果
        fm = Scripted(pages, ocr_seq={3: [table3.replace(pages[2][1], "")], 4: [table4]},
                      plus={3: "\n".join(pages[2]), 4: plus4})
        res, _ = run_extract(pdf, fm, work)
        self.assertEqual(fm.calls["plus"], [3, 4])
        self.assertEqual(res[2]["check"]["status"], "fixed")
        self.assertEqual(res[3]["check"]["status"], "kept")
        self.assertEqual(fm.calls["ocr"].count(3), 1)                        # 可疑结果不做 qwen-vl-ocr 重试
        fm2 = B.ForbiddenModels()                                            # 已校验过：重跑不再补识别
        run_extract(pdf, fm2, work)


class TestNormIds(unittest.TestCase):
    def test_only_id_positions(self):
        self.assertEqual(C.norm_ids("附录Ⅰ常用外窗热工性能参数"), "附录 I常用外窗热工性能参数")
        self.assertEqual(C.norm_ids("Ⅰ.0.1外窗玻璃的性能参数"), "I.0.1外窗玻璃的性能参数")
        self.assertEqual(C.norm_ids("4. 2. 4 居住建筑"), "4.2.4 居住建筑")
        self.assertEqual(C.norm_ids("４．２．４居住建筑"), "4.2.4居住建筑")
        self.assertEqual(C.norm_ids("Ⅰ类场所应设置"), "Ⅰ类场所应设置")             # 正文的罗马数字不动
        self.assertEqual(C.norm_ids("耐火等级为Ⅱ级的建筑"), "耐火等级为Ⅱ级的建筑")
        self.assertEqual(C.norm_ids("Ⅱ 一般规定"), "Ⅱ 一般规定")


def L(*texts, page=10):
    return [(page, k + 1, t) for k, t in enumerate(texts)]


BODY = ["1 总则", "1.0.1 第一条。", "2 术语", "2.0.1 术语一。", "2.0.2 术语二。"]


class TestSegment(unittest.TestCase):
    def cids(self, recs):
        return [r.get("cid") or ("H:" + r["lines"][0]) for r in recs if r["type"] in ("规范条文", "附录条文", "章节标题")]

    def test_chapter_jump_confirmed_by_next_line(self):
        recs, _ = C.segment(L(*BODY, "4 建筑设计", "4.1 一般规定", "4.1.1 第一条。", "4.2 热工", "4.2.1 第一条。",
                              "5 综合评价", "5.0.1 第一条。"), "P1")
        self.assertEqual(self.cids(recs), ["H:1 总则", "1.0.1", "H:2 术语", "2.0.1", "2.0.2", "H:4 建筑设计", "H:4.1 一般规定",
                                           "4.1.1", "H:4.2 热工", "4.2.1", "H:5 综合评价", "5.0.1"])

    def test_chapter_jump_by_toc_only(self):
        toc = {"chapters": {"4": "建筑设计"}, "appendices": {}}
        lines = L(*BODY, "4 建筑设计", "说明文字一行。", "4.0.1 第一条。")
        self.assertIn("H:4 建筑设计", self.cids(C.segment(lines, "P1", toc)[0]))
        self.assertNotIn("H:4 建筑设计", self.cids(C.segment(lines, "P1")[0]))   # 没有目次、其后也不是本章第一条：不认

    def test_missing_heading_gets_placeholder(self):
        recs, _ = C.segment(L(*BODY, "3.0.1 第一条。", "3.0.2 第二条。"), "P1", {"chapters": {"3": "一般规定"}, "appendices": {}})
        self.assertEqual(self.cids(recs)[5:], ["H:3 一般规定（章名取自目次）", "3.0.1", "3.0.2"])
        recs, _ = C.segment(L(*BODY, "3.0.1 第一条。"), "P1")
        self.assertIn("H:3 章名未识别", self.cids(recs))

    def test_appendix_table_rows_not_headings(self):
        recs, _ = C.segment(L(*BODY, "附录 A 材料参数", "A.0.1 材料参数按下表。", "3 热绝缘材料", "3.1 纤维材料", "矿棉板 | 0.05"), "P1")
        self.assertNotIn("H:3 热绝缘材料", self.cids(recs))
        self.assertNotIn("H:3.1 纤维材料", self.cids(recs))

    def test_roman_appendix(self):
        recs, _ = C.segment(L(*BODY, "附录Ⅰ常用外窗热工性能参数", "Ⅰ.0.1外窗玻璃按表选用。", "I.0.2常用外窗按表选用。"), "P1")
        self.assertEqual(self.cids(recs)[5:], ["H:附录 I常用外窗热工性能参数", "I.0.1", "I.0.2"])

    def test_appendix_title_continuation(self):
        lines = L(*BODY, "附录 E 反射隔热饰面太阳辐射", "吸收系数的修正系数", "E.0.1 节能计算时应修正。")
        recs, _ = C.segment(lines, "P1")
        self.assertEqual(self.cids(recs)[5:], ["H:附录 E 反射隔热饰面太阳辐射吸收系数的修正系数", "E.0.1"])
        # 下一行是条文号或第一条：不并入
        recs, _ = C.segment(L(*BODY, "附录 E 反射隔热饰面太阳辐射", "E.0.1 节能计算时应修正。"), "P1")
        self.assertEqual(self.cids(recs)[5:], ["H:附录 E 反射隔热饰面太阳辐射", "E.0.1"])
        recs, _ = C.segment(L(*BODY, "附录 E 反射隔热饰面太阳辐射", "节能计算时应修正，并按下式计算", "E.0.1 应修正。"), "P1")
        self.assertEqual(self.cids(recs)[5], "H:附录 E 反射隔热饰面太阳辐射")
        # 有目次时，并入后须与目次一致
        toc = {"chapters": {}, "appendices": {"E": "反射隔热饰面太阳辐射吸收系数"}}
        recs, _ = C.segment(lines, "P1", toc)
        self.assertEqual(self.cids(recs)[5], "H:附录 E 反射隔热饰面太阳辐射")

    def test_repeated_appendix_heading_from_duplicate_page(self):
        recs, _ = C.segment(L(*BODY, "附录 K 照明产品", "表K.0.1 灯具效率", "附录 K 照明产品", "表K.0.2 灯具效率"), "P1")
        self.assertEqual([x for x in self.cids(recs) if x.startswith("H:附录")], ["H:附录 K 照明产品"])

    def test_excluded_pages_include_empty_pages(self):
        pages = [{"page": p, "source": "ocr", "lines": ["x"] * 3, "chars": 300, "garbled": 0} for p in range(1, 7)]
        pages[4]["lines"], pages[4]["chars"] = [], 0
        lines = [(1, 1, "1 总则"), (1, 2, "1.0.1 第一条。"), (4, 1, "条文说明"), (6, 1, "说明文字")]
        segs, note = C.segment(lines, "P1")
        self.assertEqual(sorted(C.excluded_pages(pages, note)), [4, 5, 6])


def rec(cid, page, kind="规范条文"):
    return {"资料类型": kind, "条文号": cid, "PDF文件页码": str(page), "附图": "无", "原文文字": cid}


def head(text, page):
    return {"资料类型": "章节标题", "条文号": "无", "PDF文件页码": str(page), "附图": "无", "原文文字": text}


class TestQualityGaps(unittest.TestCase):
    def reasons(self, recs):
        rs = {f"r{i}": r for i, r in enumerate(recs)}
        q = C.quality([], rs, {"start_page": 1})
        return {x["page"]: x["reasons"] for x in q["suspect_pages"]}

    def test_gaps(self):
        sp = self.reasons([head("1 总则", 9), rec("1.0.1", 9), head("2 术语", 10), rec("2.0.1", 10), rec("4.1.1", 18),
                           rec("4.1.2", 18), rec("4.3.1", 23), rec("4.3.2", 23), rec("4.3.7", 24), rec("7.2.11", 33)])
        self.assertIn("第 2 章之后直接是第 4 章，第 3 章可能整章漏识别", sp[18])
        self.assertIn("4.1 节之后直接是 4.3 节，4.2 节可能漏识别", sp[23])
        self.assertIn("4.3.2 之后直接是 4.3.7，中间 4 条可能漏识别", sp[24])
        self.assertIn("第 4 章之后直接是第 7 章，第 5、6 章可能整章漏识别", sp[33])
        self.assertIn("7.2 节从 7.2.11 开始，7.2.1–7.2.10 可能漏识别", sp[33])

    def test_chapter_without_clauses_and_page_reasons(self):
        rs = {"a": head("1 总则", 9), "b": rec("1.0.1", 9), "c": head("2 术语", 10)}
        pages = [{"page": 9, "source": "ocr", "chars": 400, "garbled": 0, "lines": []},
                 {"page": 10, "source": "ocr", "chars": 0, "garbled": 0, "lines": [],
                  "check": {"status": "failed", "reason": "这一页没有识别出文字"}}]
        q = C.quality(pages, rs, {"start_page": 9})
        sp = {x["page"]: x for x in q["suspect_pages"]}
        self.assertEqual(sp[10]["reasons"], ["这一页没有识别出文字", "第 2 章没有识别出条文"])
        self.assertEqual(sp[10]["kinds"], ["ocr_failed", "gap"])
        self.assertEqual(q["counts"]["pages_ocr_failed"], 1)


TOC_PAGE = ["目 次", "1 总则 ………………………… 1", "2 术语、符号 ………………………… 2", "3 一般规定 ………………… 9",
            "4 建筑设计 ………………… 10", "4.1 居住区设计 ……………… 10", "4.2 围护结构 ……………… 10",
            "附录 A 统计方法 ……………… 27", "附录 B 外墙构造的热工 ……", "性能指标 …………………… 29",
            "附录Ⅰ 常用外窗 ……………… 60", "本标准用词说明 ……………… 70"]


class TestToc(unittest.TestCase):
    def pages(self):
        return [{"page": 1, "lines": ["封面"]}, {"page": 6, "lines": TOC_PAGE}, {"page": 7, "lines": ["Contents", "1 General ... 1"]}]

    def test_parse(self):
        t = T.parse(self.pages())
        self.assertEqual(t["pages"], [6])
        self.assertEqual([(e["kind"], e["id"], e["page"]) for e in t["entries"]],
                         [("章", "1", 1), ("章", "2", 2), ("章", "3", 9), ("章", "4", 10), ("节", "4.1", 10), ("节", "4.2", 10),
                          ("附录", "A", 27), ("附录", "B", 29), ("附录", "I", 60)])
        self.assertEqual(t["appendices"]["B"], "外墙构造的热工性能指标")       # 折行的标题接上
        self.assertEqual(t["chapters"]["2"], "术语、符号")

    def test_no_toc(self):
        t = T.parse([{"page": 1, "lines": ["封面"]}, {"page": 2, "lines": ["1 总则", "1.0.1 第一条"]}])
        self.assertEqual(t["entries"], [])
        self.assertFalse(T.check(t, {})["has_toc"])

    def test_check_missing_with_offset_shift(self):
        t = T.parse(self.pages())
        recs = {"h1": head("1 总则", 9), "c1": rec("1.0.1", 9), "h2": head("2 术语、符号", 10), "c2": rec("2.0.1", 10),
                "h4": head("4 建筑设计", 18), "h41": head("4.1 居住区设计", 18), "c41": rec("4.1.1", 18),
                "ha": head("附录 A 统计方法", 35), "ca": rec("A.0.1", 35, "附录条文"),
                "ci": rec("I.0.2", 70, "附录条文")}                              # 附录 I 标题没识别，条文在；第 60 页后偏移变为 10
        c = T.check(t, recs)
        self.assertTrue(c["has_toc"])
        miss = {m["id"]: m for m in c["missing"]}
        self.assertEqual(set(miss), {"3", "4.2", "B"})
        self.assertEqual(miss["3"]["text"], "目次有第 3 章（一般规定），正文未识别，大约在第 17 页")
        self.assertEqual(miss["4.2"]["page_est"], 18)
        self.assertEqual(miss["B"]["page_est"], 37)                           # 用前面最近一个已找到项（附录 A）的偏移 8
        self.assertEqual(c["incomplete"], ["第 3 章", "附录 B"])
        self.assertTrue(any("附录 I的标题在正文中没有识别出来" in x["text"] for x in c["title_mismatch"]))
        per = {x["id"]: x for x in c["per_chapter"]}
        self.assertEqual((per["4"]["clauses"], per["3"]["in_body"], per["I"]["clauses"]), (1, False, 1))
        self.assertEqual(c["offsets"], [8, 10])

    def test_title_truncated(self):
        t = {"pages": [6], "entries": [{"kind": "附录", "id": "E", "title": "反射隔热饰面太阳辐射吸收系数的修正系数", "page": 46}],
             "chapters": {}, "appendices": {}}
        c = T.check(t, {"he": head("附录 E 反射隔热饰面太阳辐射", 54), "ce": rec("E.0.1", 54, "附录条文")})
        self.assertIn("标题可能不完整", c["title_mismatch"][0]["text"])


class TestReocrPage(unittest.TestCase):
    def test_reocr_page_adopts_better_result(self):
        pdf, pages = scanned()
        work = Path(tempfile.mkdtemp(dir=_tmp))
        fm = Scripted(pages, ocr_seq={3: ["", ""]}, plus={3: ""})
        run_extract(pdf, fm, work)
        self.assertFalse((work / "pages" / "p003.json").exists())
        fm2 = Scripted(pages)
        res = pipeline.reocr(pdf, work, 3, models=fm2, reasons=["这一页没有识别出文字"])
        self.assertEqual(fm2.calls["plus"], [3])
        self.assertTrue(res["adopted"])
        self.assertEqual(res["before"], 0)
        self.assertTrue((work / "pages" / "p003.json").exists())
        self.assertEqual(pipeline.reocr_log(work)["used"], 1)
        # 新结果不比原结果完整：保留原结果
        res2 = pipeline.reocr(pdf, work, 3, models=Scripted(pages, plus={3: "2.1.1"}))
        self.assertFalse(res2["adopted"])
        self.assertEqual(pipeline.reocr_log(work)["used"], 2)


if __name__ == "__main__":
    unittest.main()
