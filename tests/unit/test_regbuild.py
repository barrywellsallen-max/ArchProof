"""规范重建的虚构 PDF 集成测试；不访问真实识别或嵌入接口。"""
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import openpyxl
import pymupdf

from retrieval import build_kb, config
from retrieval.library import GRADE_EXACT, GRADE_MISMATCH, GRADE_TEXT, Library, missing_clause_message
from retrieval.personal import extract as personal_extract
from retrieval.regbuild import boundary, recipe
from retrieval.regbuild.__main__ import align, main, run, validate_out, write_book
from retrieval.regbuild.readers import NoRecognition, save
from retrieval.v2tools import figures, store


TEXT = ["1 总则", "1.0.1 虚构通道应大于2m。", "1.0.2 虚构设施应保持干燥。",
        "1.0.3 虚构表格应按表1.0.3确定。", "表1.0.3 虚构表", "名称 | 数值", "甲 | 99",
        "1.0.4 虚构前段应大于3m。", "虚构后段不得小于4m。", "1.0.5 虚构末项宜设标识。"]


def record(rid, cid, text, rtype="规范条文", part="1/1"):
    return {"记录ID": rid, "规范名称": "虚构测试规范", "规范编号": "GB 99901-2020", "资料类型": rtype,
            "条文号": cid, "PDF文件页码": "2", "分段": part, "文字差异待复核": "0处", "表格或公式版面": "普通文字",
            "源文件状态": "现行有效", "状态来源": "虚构测试", "实施日期": "2020-01-01",
            "强制性标注": "所附Word未将本条列为强制性条文", "替代条文": "无", "附图": "无", "原文文字": text}


def entry(rec):
    fp, n = recipe.fingerprint(rec["原文文字"], rec["条文号"])
    return {"骨架": recipe._record_skeleton(rec), "正文指纹": fp, "归一化字数": n,
            "分段数": recipe._part_count(rec["分段"]), "数值与用词序列": recipe.tokens(rec["原文文字"], rec["条文号"])}


def pdf(path, code="GB 99901-2020", lines=None):
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((40, 50), code, fontsize=12)
        p.insert_text((40, 80), "虚构测试规范", fontname="china-s", fontsize=12)
        p = doc.new_page()
        for n, text in enumerate(TEXT if lines is None else lines):
            p.insert_text((40, 50 + 24 * n), text, fontname="china-s", fontsize=12)
        doc.save(path)
    return path


class Models:
    def ocr(self, *args):
        raise AssertionError("文字层 PDF 不应调用 OCR")

    ocr_plus = ocr
    locate = ocr

    def scan_figures(self, png, page):
        return json.dumps([{"编号": "表1.0.3", "名称": "虚构表", "类型": "表格", "bbox_2d": [50, 120, 850, 230],
                            "列表头": [], "行表头": []}], ensure_ascii=False), {"total_tokens": 12}


class TestGrade(unittest.TestCase):
    def setUp(self):
        self.text = "1.0.1 虚构通道应大于2m。"
        self.entry = entry(record("T01.C.1.0.1", "1.0.1", self.text))

    def test_exact_and_punctuation(self):
        self.assertEqual(recipe.grade(self.text, "1.0.1", self.entry), "一致")
        self.assertEqual(recipe.grade(self.text.replace("2m", "２m"), "1.0.1", self.entry), "一致")
        self.assertEqual(recipe.grade(self.text.replace("。", "."), "1.0.1", self.entry), "数值一致")

    def test_word_change(self):
        self.assertEqual(recipe.grade(self.text.replace("通道", "走道"), "1.0.1", self.entry), "数值一致")

    def test_numeric_change(self):
        self.assertEqual(recipe.grade(self.text.replace("2m", "3m"), "1.0.1", self.entry), "数值不一致")

    def test_normative_word_change(self):
        self.assertEqual(recipe.grade(self.text.replace("应", "宜"), "1.0.1", self.entry), "数值不一致")

    def test_reference_change(self):
        text = self.text + "见表3.1.1。"
        e = entry(record("T01.C.1.0.1", "1.0.1", text))
        self.assertEqual(recipe.grade(text.replace("3.1.1", "3.1.2"), "1.0.1", e), "数值不一致")

    def test_table_only_non_table_text(self):
        text = "1.0.1 虚构尺寸应按表1.0.1确定。\n表1.0.1 虚构表\n甲 | 21"
        ntt = figures.non_table_text({"原文文字": text, "条文号": "1.0.1"})
        fig = {"非表格文字指纹": recipe.fingerprint(ntt)[0], "非表格文字序列": recipe.tokens(ntt)}
        self.assertEqual(recipe.grade(text.replace("21", "99"), "1.0.1", self.entry, fig), "一致")
        self.assertEqual(recipe.grade(text.replace("应", "宜"), "1.0.1", self.entry, fig), "数值不一致")

    def test_merged_parts(self):
        parts = [record("T01.C.B.0.2.PART01", "B.0.2", "B.0.2 虚构前段应为2。", part="1/2"),
                 record("T01.C.B.0.2.PART02", "B.0.2", "虚构后段不得小于3。", part="2/2")]
        records = {r["记录ID"]: r for r in parts}
        entries = recipe.add_merged_fingerprints([entry(r) for r in parts], records)
        self.assertEqual(recipe.grade("\n".join(r["原文文字"] for r in parts), "B.0.2", entries[0]), "一致")
        self.assertEqual(recipe.grade(parts[0]["原文文字"], "B.0.2", entries[0]), "数值不一致")


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.public = self.root / "public"
        self.out = self.root / "output"
        self.source = pdf(self.root / "source.pdf")
        std = {"规范名称": "虚构测试规范", "规范编号": "GB 99901-2020", "记录ID前缀": "T01", "目录": "GB99901-2020",
               "状态": "现行有效", "是否参与问答检索": True, "页码说明": "虚构旧页码说明", "记录数": 8,
               "章节目录": [{"编号": "1", "标题": "总则", "记录ID": "T01.HEADING.H1", "节": []}]}
        recs = [record("T01.HEADING.H1", "无", "1总则", "章节标题")]
        for cid, text in [("1.0.1", TEXT[1]), ("1.0.2", TEXT[2]), ("1.0.3", "\n".join(TEXT[3:7]))]:
            recs.append(record("T01.C." + cid, cid, text))
        recs += [record("T01.C.1.0.4.PART01", "1.0.4", TEXT[7], part="1/2"),
                 record("T01.C.1.0.4.PART02", "1.0.4", TEXT[8], part="2/2"),
                 record("T01.C.1.0.5", "1.0.5", TEXT[9])]
        entries = [entry(r) for r in recs]
        entries[0]["标题文字"] = "1总则"
        recipe.add_merged_fingerprints(entries, {r["记录ID"]: r for r in recs})
        ntt = figures.non_table_text(recs[3])
        fig = {"记录ID": "T01.C.1.0.3", "条文号": "1.0.3", "资料类型": "规范条文", "页码": "2",
               "需结合原页": True, "版面": "含表格", "非表格文字指纹": recipe.fingerprint(ntt)[0],
               "非表格文字序列": recipe.tokens(ntt), "图表": [{"编号": "表1.0.3", "名称": "虚构表", "类型": "表格",
               "所属条文": "1.0.3", "列表头": ["名称", "数值"], "行表头": ["甲"],
               "截图": [{"路径": "图表/T01.C.1.0.3_1.png", "页": 2, "整页": False, "需定位": False,
                         "截图框": [30, 130, 330, 220]}]}]}
        self.spec = {"规范信息": std, "参考PDF": {"SHA256": hashlib.sha256(self.source.read_bytes()).hexdigest()},
                     "记录": entries, "图表": {"T01.C.1.0.3": fig}}
        missing = {**std, "记录ID前缀": "T02", "规范编号": "GB 99902-2020", "目录": "GB99902-2020"}
        save(self.public / "规范清单.json", [std, missing])
        save(self.public / "替代对照表.json", [])
        save(self.public / "配方" / "GB99901-2020.json", self.spec)
        second = json.loads(json.dumps(self.spec, ensure_ascii=False).replace("T01", "T02"))
        save(self.public / "配方" / "GB99902-2020.json", {**second, "规范信息": missing, "参考PDF": {"SHA256": None}})

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, inputs=None, **kwargs):
        with redirect_stdout(io.StringIO()):
            res = run([self.source] if inputs is None else inputs, self.out, public_dir=self.public,
                      no_embed=True, models=Models(), **kwargs)
        self.assertFalse(res["errors"], res["errors"])
        return res

    def test_reference_roundtrip_and_reports(self):
        res = self.build()
        b = res["books"][0]
        self.assertEqual(b["四档"], {"一致": 5, "数值一致": 0, "数值不一致": 0, "缺失": 0})
        self.assertEqual(b["认定方式"], "参考 PDF")
        self.assertEqual(b["截图"], {"直接截": 1, "模型定位": 0, "失败": 0})
        cat, records = store.load_library(lib=self.out / "规范库")
        self.assertEqual(cat[0]["生成方式"], "本地生成")
        self.assertEqual(cat[0]["页码说明"], "")
        self.assertFalse(cat[1]["本地已生成"])
        self.assertEqual(cat[0]["记录数"], len(records))
        self.assertIn("T01.C.1.0.4", records)
        self.assertNotIn("99", records["T01.C.1.0.3"]["原文文字"])
        self.assertIn("（见附图）", records["T01.C.1.0.3"]["原文文字"])
        self.assertTrue((self.out / "build" / "data" / "chunks.json").is_file())
        self.assertTrue(all(p.is_file() for p in res["reports"]))
        wb = openpyxl.load_workbook(res["reports"][1])
        self.assertEqual(wb.active.max_row, 1)
        wb.close()

    def test_cover_and_four_grades(self):
        lines = [t.replace("2m", "8m").replace("保持干燥", "保持清洁") for t in TEXT if "1.0.5" not in t]
        other = pdf(self.root / "other.pdf", lines=lines + ["1.0.6 虚构多余条文宜删除。"])
        res = self.build([other])
        b = res["books"][0]
        self.assertEqual(b["认定方式"], "封面编号")
        self.assertEqual(b["四档"], {"一致": 2, "数值一致": 1, "数值不一致": 1, "缺失": 1})
        self.assertIn("T01.C.1.0.6", b["多出"])
        chunks = json.loads((self.out / "build" / "data" / "chunks.json").read_text(encoding="utf-8"))
        self.assertFalse(any(c["clause_id"] == "1.0.1" for c in chunks["children"]))
        wb = openpyxl.load_workbook(res["reports"][1])
        values = list(wb.active.values)
        wb.close()
        self.assertEqual(len(values), 4)
        self.assertNotIn("虚构通道", str(values))
        self.assertIn("2", str(values))
        self.assertNotIn("8m", str(values))

    def test_manual_correction_and_verify_only_no_models(self):
        lines = [t.replace("应大于2m", "宜大于8m") for t in TEXT if "1.0.5" not in t]
        self.build([pdf(self.root / "wrong.pdf", lines=lines)])
        correction = self.out / "规范库" / "GB99901-2020" / "人工修正.json"
        save(correction, {"1.0.1": TEXT[1], "1.0.5": TEXT[9]})
        content = correction.read_bytes()
        with patch("retrieval.personal.extract.Models", side_effect=AssertionError("禁止识别")), \
                patch("retrieval.personal.figures.make", side_effect=AssertionError("禁止定位")), \
                patch("retrieval.regbuild.__main__.read_records", side_effect=AssertionError("禁止重新取文字")):
            res = self.build([], verify_only=True)
        self.assertEqual(res["books"][0]["四档"]["一致"], 5)
        self.assertEqual(correction.read_bytes(), content)
        _, records = store.load_library(lib=self.out / "规范库")
        self.assertEqual(records["T01.C.1.0.5"]["PDF文件页码"], "")

    def test_duplicate_pdf_first_wins(self):
        duplicate = pdf(self.root / "duplicate.pdf", lines=[t.replace("2m", "9m") for t in TEXT])
        res = self.build([self.source, duplicate])
        self.assertEqual(len(res["books"]), 1)
        self.assertIn("只使用第一份", res["skipped"][0])

    def test_wrong_edition_and_unknown(self):
        wrong = pdf(self.root / "old.pdf", code="GB 99901-2019")
        unknown = pdf(self.root / "unknown.pdf", code="GB 88888-2020")
        res = self.build([wrong, unknown])
        self.assertFalse(res["books"])
        self.assertIn("版次与配方不同", res["skipped"][0])
        self.assertIn("不在 13 本清单内", res["skipped"][1])

    def test_rebuild_keeps_other_book(self):
        self.build()
        old = (self.out / "规范库" / "GB99901-2020" / "校对库.txt").read_bytes()
        self.build([pdf(self.root / "second.pdf", code="GB 99902-2020")])
        self.assertEqual((self.out / "规范库" / "GB99901-2020" / "校对库.txt").read_bytes(), old)
        self.assertTrue(all(s["本地已生成"] for s in store.load_catalog(self.out / "规范库")))

    def test_out_protection(self):
        for p in (config.ROOT / "retrieval_migration", config.ROOT / "retrieval_migration" / "v2", config.ROOT / "regulations",
                  config.ROOT / "regulations" / "配方"):
            with self.assertRaises(ValueError):
                validate_out(p)

    def test_verify_without_cache_fails(self):
        with self.assertRaisesRegex(ValueError, "没有可复核"):
            self.build([], verify_only=True)

    def test_only_filter(self):
        self.assertFalse(self.build(only="GB99902-2020")["books"])
        other = pdf(self.root / "without_location.pdf")
        with patch("retrieval.personal.figures.make", side_effect=RuntimeError("虚构定位失败")):
            res = self.build([other])
        self.assertEqual(res["books"][0]["截图"]["失败"], 1)
        self.assertEqual(res["books"][0]["四档"]["一致"], 5)

    def test_missing_screenshot_does_not_trigger_recognition_in_verify(self):
        self.build()
        p = self.out / "规范库" / "GB99901-2020" / "图表" / "T01.C.1.0.3_1.png"
        p.unlink()
        res = self.build([], verify_only=True)
        self.assertEqual(res["books"][0]["截图"]["失败"], 1)
        self.assertEqual(res["books"][0]["截图"]["直接截"], 0)
        self.assertEqual(self.build()["books"][0]["截图"]["直接截"], 1)

    def test_duplicate_clause_is_missing_without_manual_choice(self):
        raw = {"a": record("a", "1.0.1", TEXT[1]), "b": record("b", "1.0.1", TEXT[1])}
        _, rows, _, _ = align(self.spec, raw, {})
        self.assertEqual(next(r for r in rows if r["条文号"] == "1.0.1")["档位"], "缺失")

    def test_grade_negative_missing_item_and_swapped_items(self):
        # 反例：漏掉一个款、相邻条文互换款必须判数值不一致
        ref_a = "1.0.1 虚构条文应符合：\n1 第一款不应小于2m。\n2 第二款不应小于3m。"
        e_a = entry(record("T01.C.1.0.1", "1.0.1", ref_a))
        self.assertEqual(recipe.grade("1.0.1 虚构条文应符合：\n1 第一款不应小于2m。", "1.0.1", e_a), "数值不一致")
        ref_b = "1.0.2 虚构另一条应符合：\n1 另一第一款宜设4m。\n2 另一第二款可设5m。"
        e_b = entry(record("T01.C.1.0.2", "1.0.2", ref_b))
        swapped_a = "1.0.1 虚构条文应符合：\n1 第一款不应小于2m。\n2 另一第二款可设5m。"
        swapped_b = "1.0.2 虚构另一条应符合：\n1 另一第一款宜设4m。\n2 第二款不应小于3m。"
        self.assertEqual(recipe.grade(swapped_a, "1.0.1", e_a), "数值不一致")
        self.assertEqual(recipe.grade(swapped_b, "1.0.2", e_b), "数值不一致")

    def test_boundary_preprocess_glued_and_reordered_lines(self):
        spec = {
            "记录": [
                {"骨架": record("T01.C.1.0.1", "1.0.1", "")},
                {"骨架": record("T01.C.1.0.2", "1.0.2", "")},
                {"骨架": record("T01.C.1.0.3", "1.0.3", "")},
                {"骨架": record("T01.C.1.0.4", "1.0.4", "")},
                {"骨架": record("T01.C.1.0.9", "1.0.9", "")},
                {"骨架": record("T01.C.1.0.10", "1.0.10", "")},
            ]
        }
        raw_lines = [
            (1, 1, "1.0.1 虚构甲。"),
            (1, 2, "1 虚构首款。"),
            (1, 3, "1.0.2 虚构乙。"),
            (1, 4, "2 虚构甲末款。"),
            (1, 5, "1 虚构乙首款。"),
            (1, 6, "1.1.0.3 虚构丙。"),
            (1, 7, "6 1.0.4 虚构丁应符合第1.0.9条。 1.0.9 虚构戊。"),
            (1, 8, "1.0.101层应设标识。"),
        ]
        out = [t for _, _, t in boundary.preprocess_lines(raw_lines, spec)]
        # 1.0.2 的第 2 款（实为 1.0.1 的末款）归回 1.0.1 末尾
        self.assertLess(out.index("2 虚构甲末款。"), out.index("1.0.2 虚构乙。"))
        # 1.1.0.3 与 6 1.0.4 剥离前缀粘连
        self.assertIn("1.0.3 虚构丙。", out)
        self.assertIn("1.0.4 虚构丁应符合第1.0.9条。", out)
        # 句末同行 1.0.9 拆出，而句中“第1.0.9条”不被误拆
        self.assertIn("1.0.9 虚构戊。", out)
        # 1.0.101层 优先拆为 1.0.10 1层（而不是 1.0.1）
        self.assertIn("1.0.10 1层应设标识。", out)

    def test_write_book_figure_two_tier_and_stored_latex(self):
        ref_fig = (
            "1.0.3 虚构电阻应符合10⁴Ω、表1.0.3与ψ1，auxiliary/exit及B1保持。\n"
            "表1.0.3 虚构表\n"
            "名称 | 数值\n"
            "甲 | 99\n"
            "注：1 第一条表注不应小于10m。\n"
            "2 第二条表注可增加25%。"
        )
        r_ref = record("T01.C.1.0.3", "1.0.3", ref_fig)
        ntt_notes = recipe.non_table_text(r_ref, include_notes=True)
        ntt_plain = recipe.non_table_text(r_ref, include_notes=False)
        fig_entry = {
            "记录ID": "T01.C.1.0.3", "条文号": "1.0.3", "资料类型": "规范条文",
            "页码": "2", "需结合原页": True, "版面": "含表格",
            "非表格文字指纹": recipe.fingerprint(ntt_plain, "无")[0],
            "非表格文字归一化字数": len(ntt_plain),
            "非表格文字序列": recipe.tokens(ntt_plain, "无"),
            "含表注非表格文字指纹": recipe.fingerprint(ntt_notes, "无")[0],
            "含表注非表格文字归一化字数": len(ntt_notes),
            "含表注非表格文字序列": recipe.tokens(ntt_notes, "无"),
            "图表": [{"编号": "表1.0.3", "名称": "虚构表", "类型": "表格", "所属条文": "1.0.3",
                      "列表头": [], "行表头": [], "截图": []}],
        }
        spec_fig = {"记录": [entry(r_ref)], "图表": {"T01.C.1.0.3": fig_entry}}
        charts = {"T01.C.1.0.3": [{"截图": []}]}

        # 场景 A：① 含表注“一致”，写库把 10^4Omega / psi1 转为 10⁴Ω / ψ1，校对库与图表清单完全同步
        raw_ok = {"T01.C.1.0.3": record("T01.C.1.0.3", "1.0.3", ref_fig.replace("10⁴Ω", "10^4Omega").replace("ψ1", "psi1"))}
        t_a = self.root / "wb_a"
        write_book(spec_fig, raw_ok, {}, charts, t_a)
        from retrieval.v2tools import common as v2common
        recs_a = v2common.kb.build_source_records((t_a / "校对库.txt").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        man_a = json.loads((t_a / "图表" / "图表清单.json").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        self.assertEqual(recs_a["文字差异待复核"], GRADE_EXACT)
        self.assertIn("注：1 第一条表注不应小于10m。2 第二条表注可增加25%。", recs_a["原文文字"])
        self.assertIn("10⁴Ω", recs_a["原文文字"])
        self.assertIn("ψ1", recs_a["原文文字"])
        self.assertIn("auxiliary/exit及B1", recs_a["原文文字"])
        self.assertNotIn("10^4Omega", recs_a["原文文字"])
        self.assertEqual(man_a["非表格文字"], ntt_notes)
        self.assertEqual(
            "\n".join(ln for ln in recs_a["原文文字"].splitlines() if not ln.endswith("（见附图）")).strip(),
            man_a["非表格文字"],
        )

        # 场景 B：① 仅“数值一致”、②“一致” → 选 ② 不含表注，档位保为一致（只改表注内非记号字）
        raw_b = {"T01.C.1.0.3": record("T01.C.1.0.3", "1.0.3", ref_fig.replace("条表注", "条附注"))}
        t_b = self.root / "wb_b"
        write_book(spec_fig, raw_b, {}, charts, t_b)
        recs_b = v2common.kb.build_source_records((t_b / "校对库.txt").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        man_b = json.loads((t_b / "图表" / "图表清单.json").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        self.assertEqual(recs_b["文字差异待复核"], GRADE_EXACT)
        self.assertEqual(man_b["非表格文字"], ntt_plain)
        self.assertNotIn("第一条", recs_b["原文文字"])
        self.assertEqual(
            "\n".join(ln for ln in recs_b["原文文字"].splitlines() if not ln.endswith("（见附图）")).strip(),
            man_b["非表格文字"],
        )

        # 场景 C：①② 都只有“数值一致” → 选 ① 含表注
        raw_c = {"T01.C.1.0.3": record(
            "T01.C.1.0.3", "1.0.3",
            ref_fig.replace("虚构电阻", "假想电阻").replace("条表注", "条附注"),
        )}
        t_c = self.root / "wb_c"
        write_book(spec_fig, raw_c, {}, charts, t_c)
        recs_c = v2common.kb.build_source_records((t_c / "校对库.txt").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        man_c = json.loads((t_c / "图表" / "图表清单.json").read_text(encoding="utf-8"))["T01.C.1.0.3"]
        self.assertEqual(recs_c["文字差异待复核"], GRADE_TEXT)
        self.assertIn("注：1", man_c["非表格文字"])
        self.assertEqual(
            "\n".join(ln for ln in recs_c["原文文字"].splitlines() if not ln.endswith("（见附图）")).strip(),
            man_c["非表格文字"],
        )

    def test_secondary_recognition_adopts_only_valid_and_survives_failures(self):
        # 构造扫描件 PDF：每页文字层为空，走 OCR 替身路径
        scanned = self.root / "scanned.pdf"
        with pymupdf.open() as doc:
            doc.new_page()
            doc.new_page()
            doc.save(scanned)
        spec_scanned = deepcopy(self.spec)
        spec_scanned["参考PDF"] = {"SHA256": None}
        save(self.public / "配方" / "GB99901-2020.json", spec_scanned)

        class ScannedModels:
            def __init__(self, plus_fn):
                self.ocr_calls = 0
                self.plus_calls = 0
                self.plus_fn = plus_fn

            def ocr(self, png, page_no):
                self.ocr_calls += 1
                if page_no == 1:
                    return (
                        "中华人民共和国国家标准\nGB 99901-2020\n虚构测试规范\n"
                        + "本规范依据工程建设标准编制要求制定，供测试封面与正文识别使用。\n" * 4,
                        {"total_tokens": 10},
                    )
                # 第 2 页：1.0.1 把 2m 错识别成 9m（数值不一致）；1.0.2 把 干燥 错识别成 干爽（数值一致）；1.0.5 缺失
                return (
                    "1 总则\n"
                    "1.0.1 虚构通道应大于9m。\n"
                    "1.0.2 虚构设施应保持干爽。\n"
                    "1.0.3 虚构表格应按表1.0.3确定。\n表1.0.3 虚构表\n名称 | 数值\n甲 | 99\n"
                    "1.0.4 虚构前段应大于3m。\n虚构后段不得小于4m。",
                    {"total_tokens": 20},
                )

            def ocr_plus(self, png, page_no):
                self.plus_calls += 1
                return self.plus_fn(page_no)

            def scan_figures(self, png, page_no):
                return json.dumps(
                    [{"编号": "表1.0.3", "名称": "虚构表", "类型": "表格", "bbox_2d": [50, 120, 850, 230], "列表头": [], "行表头": []}],
                    ensure_ascii=False,
                ), {"total_tokens": 5}

            def locate(self, *args):
                return "{}", {}

        # 场景 1：二次识别仅修正 1.0.1（1.0.5 仍未通过校验不采用）；验证缓存与报告，且 --verify-only 不触发
        def plus_partial(page_no):
            return (
                "1 总则\n"
                "1.0.1 虚构通道应大于2m。\n"
                "1.0.2 虚构设施应保持干爽。\n"
                "1.0.3 虚构表格应按表1.0.3确定。\n"
                "1.0.4 虚构前段应大于3m。\n虚构后段不得小于4m。\n"
                "1.0.5 虚构末项宜设2处标识。",  # 多出数字 2，校验仍不通过，不得采用
                {"total_tokens": 30},
            )

        out1 = self.root / "out1"
        m1 = ScannedModels(plus_partial)
        with patch.object(personal_extract, "page_ink", return_value=0.05):
            with redirect_stdout(io.StringIO()):
                res1 = run([scanned], out1, public_dir=self.public, no_embed=True, models=m1)
        self.assertFalse(res1["errors"])
        b1 = res1["books"][0]
        self.assertEqual(b1["四档"], {"一致": 3, "数值一致": 1, "数值不一致": 0, "缺失": 1})
        self.assertEqual(b1["二次识别"]["触发条数"], 2)
        self.assertEqual(b1["二次识别"]["采用条数"], 1)
        self.assertEqual(b1["二次识别"]["未采用条数"], 1)
        self.assertEqual(m1.plus_calls, 1)  # 同页缓存复用，只调用 1 次 ocr_plus
        md1 = res1["reports"][0].read_text(encoding="utf-8")
        self.assertIn("二次识别：触发 2 条", md1)

        # --verify-only 不得触发二次识别
        with patch.object(personal_extract, "page_ink", return_value=0.05):
            with redirect_stdout(io.StringIO()):
                res_ver = run([], out1, verify_only=True, public_dir=self.public, no_embed=True)
        self.assertEqual(res_ver["books"][0]["二次识别"]["触发条数"], 0)
        self.assertEqual(res_ver["books"][0]["四档"], {"一致": 3, "数值一致": 1, "数值不一致": 0, "缺失": 1})

        # 场景 2：二次识别抛出异常失败时，不中断整本生成，保留原结果与原档位
        out2 = self.root / "out2"
        def plus_boom(page_no):
            raise RuntimeError("模拟补识别超时")

        m2 = ScannedModels(plus_boom)
        with patch.object(personal_extract, "page_ink", return_value=0.05):
            with redirect_stdout(io.StringIO()):
                res2 = run([scanned], out2, public_dir=self.public, no_embed=True, models=m2)
        self.assertFalse(res2["errors"])
        b2 = res2["books"][0]
        self.assertEqual(b2["四档"], {"一致": 2, "数值一致": 1, "数值不一致": 1, "缺失": 1})
        self.assertGreaterEqual(b2["二次识别"]["失败次数"], 1)


class TestRuntimeChanges(unittest.TestCase):
    def library(self, missing=False):
        lib = object.__new__(Library)
        a = {"规范编号": "GB 99901-2020", "规范名称": "虚构甲规范", "状态": "现行有效", "记录ID前缀": "T01"}
        b = {"规范编号": "GB 99902-2020", "规范名称": "虚构乙规范", "状态": "现行有效", "记录ID前缀": "T02"}
        if missing:
            b["本地已生成"] = False
        lib.catalog, lib.by_code = [a, b], {"GB99901": a, "GB99902": b}
        old = record("T01.C.1.0.1", "1.0.1", "1.0.1 虚构旧条文。")
        old["强制性标注"] = "原强制性条文已废止；依据GB 99902-2020，自2021-01-01起"
        lib.records = {old["记录ID"]: old, "T02.C.1.0.2": record("T02.C.1.0.2", "1.0.2", "虚构新条文。")}
        lib.figures = {}
        lib.replacement = {("GB99901", "1.0.1"): {"对应条文": [{"规范编号": b["规范编号"], "条文号": "1.0.2"}]}}
        return lib

    def test_missing_clause_wording_only_generated(self):
        std = {"目录": "GB50016-2014", "生成方式": "示例", "规范编号": "GB 50016-2014"}
        self.assertEqual(missing_clause_message(std, "5.1.1"), "示例规范库只含第 1–3 章，未收录第 5.1.1 条")
        self.assertEqual(missing_clause_message(std, "99.99.99"), "")
        self.assertEqual(missing_clause_message({**std, "生成方式": ""}, "5.1.1"), "")
        self.assertIn("人工修正.json", missing_clause_message({**std, "生成方式": "本地生成"}, "5.1.1"))

    def test_replacement_unavailable_note_and_renderer(self):
        from agent.render import render_clause
        from retrieval.clause_tools import _get_clause
        lib = self.library(missing=True)
        res = _get_clause("GB99901", "1.0.1", lib)
        self.assertIn("unavailable_note", res["replacements"][0])
        self.assertIn("原文请查阅该规范", render_clause(res))
        self.assertNotIn("“”", render_clause(res))

    def test_internal_clause_has_no_new_fields(self):
        from retrieval.clause_tools import _get_clause
        lib = self.library()
        res = _get_clause("GB99901", "1.0.1", lib)
        self.assertFalse(any("unavailable_note" in r for r in res["replacements"]))
        self.assertIn("不代表该规范对此没有要求", _get_clause("GB99901", "99.99.99", lib)["message"])

    def test_retired_statistics_ignore_missing_book(self):
        with tempfile.TemporaryDirectory() as temp:
            lib = Path(temp)
            catalog = [{"规范编号": "GB 99901-2020", "记录ID前缀": "T01", "本地已生成": False}]
            save(lib / "替代对照表.json", [{"状态": "已确认", "废止范围": "全条", "原规范编号": "GB 99901-2020",
                 "原条文号": "1.0.1", "对应条文": [{"规范编号": "GB 99902-2020", "条文号": "1.0.2"}]}])
            self.assertEqual(build_kb.retired_from_qa(catalog, lib), set())

    def test_empty_vector_index(self):
        with tempfile.TemporaryDirectory() as temp, patch("retrieval.clients.embed", side_effect=AssertionError("不应嵌入")):
            arr, stats = build_kb.update_vectors(Path(temp), [])
        self.assertEqual(arr.shape, (0, config.EMBED_DIM))
        self.assertEqual(stats["计算向量"], 0)


if __name__ == "__main__":
    unittest.main()
