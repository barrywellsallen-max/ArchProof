"""页规则版本与整页附录回归：现场构造 PDF，禁止真实模型调用。"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import openpyxl
import pymupdf

from retrieval.library import GRADE_EXACT, GRADE_MISMATCH, GRADE_TEXT, Library
from retrieval.personal import extract as E
from retrieval.regbuild import appendices, recipe
from retrieval.regbuild.readers import save
from retrieval.v2tools import figures, store
from tests.unit import test_regbuild as fixtures
from tests.unit.test_regbuild import entry, record


class TestPageRuleVersion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.cache = self.work / "pages"
        self.doc = pymupdf.open()
        self.addCleanup(self.doc.close)
        self.page = self.doc.new_page()
        self.models = Mock(spec=E.Models)
        self.models.ocr.return_value = ("## 1.0.1 虚构识别文字应完整保留。\n" * 20, {})
        self.usage = E.Usage(self.work / "usage.jsonl")

    def cached(self, source, version=None, **extra):
        out = {"page": 1, "source": source, "raw": None, "lines": ["旧文字"], "chars": 3, "garbled": 0}
        if version is not None:
            out["rule_version"] = version
        save(self.cache / "p001.json", {**out, **extra})

    def extract(self):
        return E.extract_page(self.doc, 1, self.models, self.cache, self.usage)

    def test_old_text_vector_page_recognized(self):
        self.cached("text")
        with patch.object(E, "page_ink", return_value=0.05):
            out = self.extract()
        self.assertEqual(out["source"], "ocr")
        self.models.ocr.assert_called_once()
        self.assertEqual(self.usage.summary()["ocr_pages"], 1)
        self.assertEqual(out["rule_version"], E.PAGE_RULE_VERSION)

    def test_lower_version_text_reextracted_without_model(self):
        self.cached("text", 1)
        self.page.insert_text((40, 60), "虚构当前文字层应重新提取。" * 4, fontname="china-s")
        with patch.object(E, "PAGE_RULE_VERSION", 2):
            out = self.extract()
        self.assertEqual(out["lines"], E.text_layer_lines(self.doc[0]))
        self.assertEqual(out["rule_version"], 2)
        self.assertEqual(self.models.mock_calls, [])

    def test_old_blank_with_ink_recognized(self):
        self.cached("blank", 0)
        with patch.object(E, "page_ink", return_value=0.05):
            self.assertEqual(self.extract()["source"], "ocr")
        self.models.ocr.assert_called_once()

    def test_old_blank_without_ink_rewritten(self):
        self.cached("blank")
        out = self.extract()
        self.assertEqual((out["source"], out["lines"]), ("blank", []))
        self.assertEqual(out["rule_version"], E.PAGE_RULE_VERSION)
        self.assertEqual(self.models.mock_calls, [])

    def test_current_and_future_text_cache_reused(self):
        for version in (E.PAGE_RULE_VERSION, E.PAGE_RULE_VERSION + 1):
            with self.subTest(version=version):
                self.cached("text", version)
                before = (self.cache / "p001.json").read_bytes()
                with patch.object(E, "text_layer_lines", side_effect=AssertionError("不应重读")):
                    self.assertEqual(self.extract()["lines"], ["旧文字"])
                self.assertEqual((self.cache / "p001.json").read_bytes(), before)
        self.assertEqual(self.models.mock_calls, [])

    def test_ocr_all_versions_recleaned_without_calls(self):
        for version in (None, 0, E.PAGE_RULE_VERSION, E.PAGE_RULE_VERSION + 1):
            with self.subTest(version=version):
                raw = "## 附录 A 虚构测试"
                self.cached("ocr", version, raw=raw, check={"status": "ok", "ink": 0.05})
                before = (self.cache / "p001.json").read_bytes()
                with patch.object(E, "text_layer_lines", side_effect=AssertionError("OCR 不重读文字层")):
                    self.assertEqual(self.extract()["lines"], E.ocr_text_lines(raw))
                self.assertEqual((self.cache / "p001.json").read_bytes(), before)
        self.assertEqual(self.models.mock_calls, [])

    def test_new_text_and_blank_caches_have_version(self):
        for source, lines in (("text", ["虚构文字" * 12]), ("blank", [])):
            with self.subTest(source=source):
                (self.cache / "p001.json").unlink(missing_ok=True)
                with patch.object(E, "text_layer_lines", return_value=lines):
                    out = self.extract()
                cached = json.loads((self.cache / "p001.json").read_text(encoding="utf-8"))
                self.assertEqual((cached["source"], cached["rule_version"]), (source, E.PAGE_RULE_VERSION))
                self.assertEqual(cached, out)
        self.assertEqual(self.models.mock_calls, [])

    def test_manual_ocr_cache_has_version(self):
        self.models.ocr_plus.return_value = self.models.ocr.return_value
        self.assertTrue(E.reocr_page(self.doc, 1, self.models, self.cache, self.usage)["adopted"])
        out = json.loads((self.cache / "p001.json").read_text(encoding="utf-8"))
        self.assertEqual(out["rule_version"], E.PAGE_RULE_VERSION)


class TestWholePageAppendices(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TestBuild("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        f = self.fixture
        appended = f.root / "appendix.pdf"
        self.lines = ["附录 A 虚构构件要求", "虚构构件应设置2处标记并保持完整。", "表A 虚构表", "名称 | 数值", "甲 | 99"]
        with pymupdf.open(f.source) as doc:
            p = doc.new_page()
            for n, text in enumerate(self.lines):
                p.insert_text((40, 65 + 24 * n), text, fontname="china-s", fontsize=12)
            p.insert_text((40, 780), "GB 99901-2020")
            p.insert_text((40, 800), "3")
            doc.save(appended)
        f.source = appended
        f.spec["参考PDF"]["SHA256"] = hashlib.sha256(appended.read_bytes()).hexdigest()
        self.rid = "T01.APPENDIX.P003"
        with pymupdf.open(appended) as doc:
            page = {"page": 3, "lines": E.text_layer_lines(doc[2])}
        skel = record(self.rid, "无", "", "附录或文后资料")
        skel["PDF文件页码"] = "3"
        self.text = appendices.supplement({"规范信息": f.spec["规范信息"], "记录": [{"骨架": skel}]}, {}, [page], True)[self.rid]["原文文字"]
        rec = {**skel, "原文文字": self.text, "附图": "图表/T01.APPENDIX.P003_1.png", "表格或公式版面": "需结合原页"}
        f.spec["记录"].append(entry(rec))
        ntt = figures.non_table_text(rec)
        self.figure = {"记录ID": self.rid, "条文号": "无", "资料类型": "附录或文后资料", "页码": "3",
                       "需结合原页": True, "版面": "含表格", "非表格文字指纹": recipe.fingerprint(ntt)[0],
                       "非表格文字序列": recipe.tokens(ntt), "图表": [{"编号": "表A", "名称": "虚构表", "类型": "表格",
                       "所属条文": "无", "列表头": [], "行表头": [], "截图": [{"路径": "图表/T01.APPENDIX.P003_1.png",
                       "页": 3, "整页": True, "需定位": True, "截图框": None}]}]}
        f.spec["图表"][self.rid] = self.figure
        self.save_spec()

    def save_spec(self):
        f = self.fixture
        save(f.public / "配方" / "GB99901-2020.json", f.spec)

    def test_reference_supplement_and_appendix_link(self):
        res = self.fixture.build()
        b = res["books"][0]
        self.assertEqual(b["整页附录"], {"补齐": 1, "缺失": 0})
        self.assertEqual(b["四档"], {"一致": 5, "数值一致": 0, "数值不一致": 0, "缺失": 0})
        _, records = store.load_library(lib=self.fixture.out / "规范库")
        self.assertEqual(records[self.rid]["文字差异待复核"], GRADE_EXACT)
        self.assertNotIn("99", records[self.rid]["原文文字"])
        self.assertNotIn("GB 99901", records[self.rid]["原文文字"])
        manifest = json.loads((self.fixture.out / "规范库/GB99901-2020/图表/图表清单.json").read_text(encoding="utf-8"))
        lib = object.__new__(Library)
        lib.figures = {rid: {**e, "_dir": "GB99901-2020"} for rid, e in manifest.items()}
        paths = lib.related_appendices(self.fixture.spec["规范信息"], {"原文文字": "应按本规范附录A执行。"})[0]["figures"]
        self.assertEqual(len(paths), 1)
        self.assertTrue((self.fixture.out / "规范库" / paths[0]).is_file())
        self.assertEqual(manifest[self.rid]["非表格文字"], figures.non_table_text({"原文文字": self.text, "条文号": "无"}))

    def test_reference_crop_box(self):
        shot = self.figure["图表"][0]["截图"][0]
        shot.update({"整页": False, "需定位": False, "截图框": [30, 40, 300, 200]})
        self.save_spec()
        b = self.fixture.build()["books"][0]
        self.assertEqual(b["截图"], {"直接截": 2, "模型定位": 0, "失败": 0})
        # 参考附录缺少可用截图框时报告失败，不猜位置或补调定位模型。
        shot.update({"需定位": True, "截图框": None})
        self.save_spec()
        (self.fixture.out / "_work/GB99901-2020/screenshots.json").unlink()
        (self.fixture.out / "规范库/GB99901-2020/图表/T01.APPENDIX.P003_1.png").unlink()
        self.assertEqual(self.fixture.build()["books"][0]["截图"]["失败"], 1)

    def test_reference_fingerprint_differences_not_automatically_exact(self):
        for text, grade in ((self.text.replace("构件", "设施"), GRADE_TEXT), (self.text.replace("2处", "3处"), GRADE_MISMATCH)):
            with self.subTest(grade=grade):
                ntt = figures.non_table_text({"原文文字": text, "条文号": "无"})
                self.figure.update({"非表格文字指纹": recipe.fingerprint(ntt)[0], "非表格文字序列": recipe.tokens(ntt)})
                self.save_spec()
                b = self.fixture.build()["books"][0]
                _, records = store.load_library(lib=self.fixture.out / "规范库")
                self.assertEqual(records[self.rid]["文字差异待复核"], grade)
                self.assertEqual(b["四档"]["一致"], 5)

    def test_non_reference_missing_is_separate(self):
        self.fixture.spec["参考PDF"]["SHA256"] = "different"
        self.save_spec()
        res = self.fixture.build()
        b = res["books"][0]
        self.assertEqual(b["整页附录"], {"补齐": 0, "缺失": 1})
        self.assertNotIn(self.rid, b["缺失"])
        self.assertEqual(b["整页附录缺失"], [self.rid])
        md = res["reports"][0].read_text(encoding="utf-8")
        self.assertIn("整页附录（非参考 PDF 无法按页对应）", md)
        wb = openpyxl.load_workbook(res["reports"][1])
        self.addCleanup(wb.close)
        self.assertIn("非参考 PDF 无法按页对应", str(list(wb.active.values)))
        self.assertEqual(b["四档"]["缺失"], 0)
        _, records = store.load_library(lib=self.fixture.out / "规范库")
        self.assertNotIn(self.rid, records)

    def test_cached_screenshots_do_not_hide_new_appendices(self):
        self.fixture.spec["记录"].pop()
        self.fixture.spec["图表"].pop(self.rid)
        self.save_spec()
        self.fixture.build()
        skel = record(self.rid, "无", self.text, "附录或文后资料")
        skel["PDF文件页码"] = "3"
        self.fixture.spec["记录"].append(entry(skel))
        self.fixture.spec["图表"][self.rid] = self.figure
        self.save_spec()
        self.assertEqual(self.fixture.build()["books"][0]["截图"]["直接截"], 2)

    def test_verify_only_reuses_cached_appendix_without_pdf(self):
        self.fixture.build()
        self.fixture.source.unlink()
        self.assertEqual(self.fixture.build([], verify_only=True)["books"][0]["整页附录"], {"补齐": 1, "缺失": 0})

    def test_unknown_page_and_failed_page_stay_missing(self):
        spec = deepcopy(self.fixture.spec)
        skel = spec["记录"][-1]["骨架"]
        for page_str in ("", "3,4", "0", "999"):
            with self.subTest(page=page_str):
                skel["PDF文件页码"] = page_str
                self.assertNotIn(self.rid, appendices.supplement(spec, {}, [], True))
        skel["PDF文件页码"] = "3"
        self.assertNotIn(self.rid, appendices.supplement(spec, {}, [{"page": 3, "lines": ["虚构正文"], "check": {"status": "failed"}}], True))

    def test_non_reference_matching_id_is_not_page_evidence(self):
        existing = {self.rid: {**self.fixture.spec["记录"][-1]["骨架"], "原文文字": self.text}}
        self.assertNotIn(self.rid, appendices.supplement(self.fixture.spec, existing, [], False))


if __name__ == "__main__":
    unittest.main()
