"""识别结果标题前缀与矢量正文页回归：现场构造 PDF，所有模型调用使用替身。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from retrieval.personal import clauses, extract as E


class TestOcrMarkdown(unittest.TestCase):
    def test_heading_levels(self):
        for level in range(1, 7):
            with self.subTest(level=level):
                self.assertEqual(E.ocr_text_lines("#" * level + " \t2.0.1 缘石坡道"),
                                 ["2.0.1缘石坡道"])

    def test_hash_in_body_unchanged(self):
        self.assertEqual(E.ocr_text_lines("#楼\n2.0.1 位于#楼，正文 # 仍保留"),
                         ["#楼", "2.0.1位于#楼，正文 # 仍保留"])

    def test_non_heading_hashes_unchanged(self):
        self.assertEqual(E.ocr_text_lines("####### 标题\n##2.0.1 正文"),
                         ["####### 标题", "##2.0.1 正文"])

    def test_qwen_plain_text_unchanged(self):
        lines = ["1 总则", "1.0.1 正文应保留。", "房间 | 面积", "2.0.1 缘石坡道"]
        # 与改动前相同：既有 norm_line 会去掉条文号后的空白。
        self.assertEqual(E.ocr_text_lines("\n".join(lines)),
                         ["1 总则", "1.0.1正文应保留。", "房间 | 面积", "2.0.1缘石坡道"])

    def test_indented_heading(self):
        self.assertEqual(E.ocr_text_lines("  ## 前言\n\t### 8.2 安全疏散"),
                         ["前言", "8.2 安全疏散"])

    def test_heading_preserves_inline_hash(self):
        self.assertEqual(E.ocr_text_lines("## 2.0.1 #楼 # 正文"), ["2.0.1#楼 # 正文"])

    def test_existing_formula_and_table_cleanup(self):
        self.assertEqual(E.ocr_text_lines("## 2.0.1 面积 $9.0\\mathrm{m}^{2}$\n|房间|面积|"),
                         ["2.0.1面积 9.0m²", "房间 | 面积"])

    def test_section_is_not_appended_to_previous_clause(self):
        raw = "## 1 总则\n## 1.0.1 第一条正文。\n## 2 基本规定\n## 2.1 一般规定\n## 2.1.1 第二条正文。"
        lines = [(1, n, t) for n, t in enumerate(E.ocr_text_lines(raw), 1)]
        segs, _ = clauses.segment(lines, "TEST")
        texts = {s["id"]: "\n".join(s["lines"]) for s in segs}
        self.assertIn("C.2.1.1", texts)
        self.assertNotIn("2.1", texts["C.1.0.1"])

    def test_cached_raw_is_cleaned_without_model_calls(self):
        with tempfile.TemporaryDirectory() as tmp, pymupdf.open() as doc:
            doc.new_page()
            cache = Path(tmp)
            raw = "## 2.0.1 缘石坡道"
            original = {"page": 1, "source": "ocr", "raw": raw, "lines": [raw],
                        "check": {"status": "ok", "ink": 0.03}}
            path = cache / "p001.json"
            path.write_text(json.dumps(original), encoding="utf-8")
            before = path.read_bytes()
            models = mock.Mock(spec=E.Models)
            usage = E.Usage(cache / "usage.jsonl")
            out = E.extract_page(doc, 1, models, cache, usage)
            self.assertEqual(out["lines"], ["2.0.1缘石坡道"])
            self.assertEqual(out["raw"], raw)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(models.mock_calls, [])
            self.assertEqual(usage.summary()["models"], {})


class TestVectorPages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.doc = pymupdf.open()
        self.addCleanup(self.doc.close)
        self.page = self.doc.new_page(width=595, height=842)
        self.page.insert_text((120, 380), "住房城乡建设部信息公开", fontname="china-s", fontsize=12)
        self.page.insert_text((240, 420), "浏览专用", fontname="china-s", fontsize=12)
        self.models = mock.Mock(spec=E.Models)
        self.models.ocr.return_value = ("## 1.0.1 这是替身返回的测试文字，应保持识别结果。\n" * 20, {})
        self.usage = E.Usage(self.work / "usage.jsonl")
        patch = mock.patch.object(E.ocr, "get_provider", return_value="glm")
        patch.start()
        self.addCleanup(patch.stop)

    def extract(self):
        return E.extract_page(self.doc, 1, self.models, self.work / "pages", self.usage)

    def test_vector_body_with_watermarks_uses_ocr_and_cache(self):
        for y in range(80, 750, 8):
            self.page.draw_line((60, y), (530, y), width=1)
        self.assertFalse(self.page.get_images())
        self.assertLess(E.count_chars(E.text_layer_lines(self.page)), E.TEXT_MIN_CHARS)
        self.assertGreaterEqual(E.page_ink(self.page), E.INK_MIN)
        out = self.extract()
        self.assertEqual(out["source"], "ocr")
        self.models.ocr.assert_called_once()
        self.assertEqual(self.usage.summary()["ocr_pages"], 1)
        self.assertTrue(out["lines"][0].startswith("1.0.1"))
        self.models.reset_mock()
        self.assertEqual(self.extract(), out)
        self.assertEqual(self.models.mock_calls, [])

    def test_watermark_only_page_skips_ocr(self):
        self.assertLess(E.page_ink(self.page), E.INK_MIN)
        self.assertEqual(self.extract()["source"], "text")
        self.assertEqual(self.models.mock_calls, [])

    def test_normal_text_layer_skips_ink_check_and_ocr(self):
        self.page.insert_text((60, 80), "1.0.1 这是正常文字层的测试内容。" * 4,
                              fontname="china-s", fontsize=10)
        with mock.patch.object(E, "page_ink", side_effect=AssertionError("正常文字页不应测墨迹")):
            self.assertEqual(self.extract()["source"], "text")
        self.assertEqual(self.models.mock_calls, [])

    def test_empty_page_remains_blank(self):
        self.doc.new_page()
        self.doc.delete_page(0)
        self.assertEqual(self.extract()["source"], "blank")
        self.assertEqual(self.models.mock_calls, [])

    def test_ink_threshold_is_inclusive(self):
        with mock.patch.object(E, "page_ink", return_value=E.INK_MIN):
            self.assertEqual(self.extract()["source"], "ocr")
        self.models.ocr.assert_called_once()

    def test_below_ink_threshold_skips_ocr(self):
        with mock.patch.object(E, "page_ink", return_value=E.INK_MIN - 0.0001):
            self.assertEqual(self.extract()["source"], "text")
        self.assertEqual(self.models.mock_calls, [])

    def test_failed_cache_with_zero_fix_budget_never_calls_models(self):
        cache = self.work / "pages"
        cache.mkdir()
        (cache / "p001.fail.json").write_text(json.dumps({"raw": "1.0.1很短"}), encoding="utf-8")
        (self.work / "ocr_fix.json").write_text(json.dumps({"pages": [1], "calls": 4}), encoding="utf-8")
        with mock.patch.dict("os.environ", {"PERSONAL_OCR_FIX_MAX_PAGES": "0",
                                            "PERSONAL_OCR_FIX_MAX_CALLS": "0"}), \
                mock.patch.object(E, "page_ink", return_value=0.0734):
            out = self.extract()
        self.assertEqual(out["check"]["status"], "failed")
        self.assertEqual(out["check"]["attempts"], [{"model": None, "verdict": "limit"}])
        self.assertEqual(self.models.mock_calls, [])
        self.assertEqual(self.usage.summary()["models"], {})


if __name__ == "__main__":
    unittest.main()
