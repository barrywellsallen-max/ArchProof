# -*- coding: utf-8 -*-
"""可配置官方库：虚构正文、小库建索引、缺本、分档与代码渲染；不调用模型。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from retrieval import build_kb, clause_tools, config, library
from retrieval.qa import audit, pipeline, summary
from retrieval.v2tools import common, store
from agent import render, tools


def book(n, **extra):
    return {"规范名称": f"虚构{n}规范", "规范编号": f"GB 9000{n}-2099", "目录": f"GB9000{n}-2099",
            "记录ID前缀": f"D0{n}", "状态": "现行有效", "是否参与问答检索": True,
            "页码说明": "", "章节目录": [], **extra}


def record(std, cid, grade="0处", kind="规范条文", text=None):
    r = {k: "无" for k in common.FIELDS}
    r.update({"记录ID": f"{std['记录ID前缀']}.C.{cid}", "规范名称": std["规范名称"], "规范编号": std["规范编号"],
              "资料类型": kind, "条文号": cid, "PDF文件页码": "7", "分段": "1/1", "文字差异待复核": grade,
              "表格或公式版面": "普通文字", "源文件状态": "现行有效", "强制性标注": "非强制性条文",
              "原文文字": text or f"{cid} 虚构测试设备应设置蓝色标记。"})
    return r


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class TestRegulationPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.docker = self.root / "docker"
        self.paths = [self.root / "explicit", self.root / "retrieval_migration" / "v2", self.docker,
                      self.root / "data" / "regulations", self.root / "regulations" / "示例"]

    def resolve(self, env=None):
        return config.resolve_regulation_dir(self.root, env or {}, self.docker)

    def install(self, paths):
        for p in paths:
            write_json(p / "规范库" / "规范清单.json", [])

    def test_all_five_priorities(self):
        self.install(self.paths)
        self.assertEqual(self.resolve({"REGULATION_DIR": str(self.paths[0])}), self.paths[0])
        for path in self.paths[1:]:
            self.assertEqual(self.resolve(), path)
            (path / "规范库" / "规范清单.json").unlink()

    def test_relative_path(self):
        self.install(self.paths[:1])
        self.assertEqual(self.resolve({"REGULATION_DIR": "explicit"}), self.paths[0])

    def test_explicit_missing_never_falls_back(self):
        self.install(self.paths[1:])
        for raw in ("absent", "explicit"):
            (self.root / "explicit").mkdir(exist_ok=True)
            with self.assertRaisesRegex(ValueError, "REGULATION_DIR=.*规范库/规范清单.json.*regulations/README.md"):
                self.resolve({"REGULATION_DIR": raw})

    def test_missing_all_reports_every_candidate(self):
        with self.assertRaises(ValueError) as error:
            self.resolve()
        for path in self.paths[1:]:
            self.assertIn(str(path), str(error.exception))
        self.assertIn("REGULATION_DIR", str(error.exception))

    def test_v1_does_not_resolve(self):
        self.assertIsNone(self.resolve({"RETRIEVAL_DATA": "v1"}))
        with self.assertRaisesRegex(ValueError, "不能同时设置"):
            self.resolve({"RETRIEVAL_DATA": "v1", "REGULATION_DIR": "explicit"})

    def test_invalid_version_reports_original_error(self):
        with self.assertRaisesRegex(ValueError, "RETRIEVAL_DATA 只能是 v1 或 v2"):
            self.resolve({"RETRIEVAL_DATA": "v3"})

    def test_environment_overrides_file(self):
        self.install(self.paths)
        with mock.patch.object(config, "file_env", return_value={"REGULATION_DIR": str(self.paths[0])}), \
                mock.patch.dict(os.environ, {"REGULATION_DIR": str(self.paths[2])}, clear=True):
            self.assertEqual(config.resolve_regulation_dir(self.root, docker_dir=self.docker), self.paths[2])

    def test_file_configuration(self):
        self.install(self.paths[:1])
        with mock.patch.object(config, "ROOT", self.root), mock.patch.dict(os.environ, {}, clear=True):
            (self.root / ".env").write_text('REGULATION_DIR="explicit"\n', encoding="utf-8")
            self.assertEqual(config.resolve_regulation_dir(self.root), self.paths[0])

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单，该内部清单不公开")
    def test_internal_default_constants(self):
        original = config.MIGRATION_DIR / "v2"
        self.assertEqual(config.resolve_regulation_dir(config.ROOT, {}, self.docker), original)
        self.assertEqual(config.LIB_DIR, original / "规范库")
        self.assertEqual(library.LIB_DIR, original / "规范库")
        self.assertEqual(config.KB_MD, original / "build" / "知识库_父子分段.md")
        self.assertEqual(config.SOURCE_TXT, original / "build" / "原文校对库_合并.txt")
        self.assertEqual(config.DATA_DIR, original / "build" / "data")
        self.assertEqual(config.TOC_CACHE_DIR, original / "build")
        self.assertEqual(build_kb.DEFAULT_OUT, original / "build")
        self.assertEqual(store.LIB, original / "规范库")
        from agent.app import FIGURE_DIR
        self.assertEqual(FIGURE_DIR, library.LIB_DIR)

    def test_build_override_does_not_change_library_or_source(self):
        before = (config.LIB_DIR, config.SOURCE_TXT, config.DATA_DIR)
        previous = config.BUILD_DIR
        self.addCleanup(config.set_build_dir, previous)
        config.set_build_dir(self.root)
        self.assertEqual((config.LIB_DIR, config.SOURCE_TXT, config.DATA_DIR), before)
        self.assertEqual(config.CHUNKS_JSON, self.root / "data" / "chunks.json")
        self.assertEqual(config.TOC_CACHE_DIR, self.root)


class TestLocalRegulations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.libdir = self.root / "规范库"
        self.catalog = [book(1, 生成方式="本地生成"), book(2, 本地已生成=False), book(3, 页码说明="非官方页码")]
        write_json(self.libdir / "规范清单.json", self.catalog)
        write_json(self.libdir / "替代对照表.json", [])
        self.records = {}
        for std in (self.catalog[0], self.catalog[2]):
            recs = [record(std, "无", kind="章节标题", text="1 虚构测试章")]
            recs += [record(std, f"1.0.{n}", g) for n, g in enumerate(library.GRADES, 1)]
            recs += [record(std, "1.0.4")]
            rows = {r["记录ID"]: r for r in recs}
            self.records.update(rows)
            p = store.std_path(std, self.libdir) / "校对库.txt"
            p.parent.mkdir(parents=True)
            p.write_text(store.merged_text(rows), encoding="utf-8")
        self.source = self.root / "source.txt"
        self.source.write_text(store.merged_text(self.records), encoding="utf-8")
        for p in (mock.patch.object(library, "LIB_DIR", self.libdir), mock.patch.object(config, "SOURCE_TXT", self.source)):
            p.start()
            self.addCleanup(p.stop)
        self.lib = library.Library()
        for p in (mock.patch.object(clause_tools, "get_library", return_value=self.lib),
                  mock.patch.object(library, "get_library", return_value=self.lib),
                  mock.patch.object(pipeline, "get_library", return_value=self.lib),
                  mock.patch.object(summary, "get_library", return_value=self.lib)):
            p.start()
            self.addCleanup(p.stop)

    def clause(self, n=1, cid="1.0.2"):
        return clause_tools.get_clause(self.catalog[n - 1]["规范编号"], cid)

    def citation(self, cid="1.0.2"):
        return {"citation_id": "c1", "standard_name": self.catalog[0]["规范名称"],
                "standard_code": self.catalog[0]["规范编号"], "clause_id": cid,
                "quote": "虚构测试设备应设置蓝色标记。"}

    def test_store_keeps_missing_catalog_without_reading(self):
        catalog, records = store.load_library(lib=self.libdir)
        self.assertEqual(catalog, self.catalog)
        self.assertEqual(records, self.records)
        self.assertFalse(store.std_path(catalog[1], self.libdir).exists())

    def test_missing_book_recognized_and_rendered(self):
        r = self.clause(2)
        self.assertEqual(r["status"], "本地规范缺失")
        expected = "本地规范库未包含《虚构2规范》（GB 90002-2099）：未提供该规范的 PDF，生成方法见 regulations/README.md"
        self.assertEqual(r["message"], expected)
        self.assertIn(expected, render.render_clause(r))
        self.assertTrue(tools.is_terminal("get_clause", r))
        self.assertNotIn("规范未收录", render.render_clause(r))

    def test_missing_book_stale_source_filtered(self):
        stale = record(self.catalog[1], "1.0.1")
        self.source.write_text(store.merged_text({**self.records, stale["记录ID"]: stale}), encoding="utf-8")
        lib = library.Library()
        self.assertNotIn(stale["记录ID"], lib.records)
        self.assertIsNone(lib.clause_record(self.catalog[1], "1.0.1"))

    def test_build_children_excludes_mismatch_and_missing(self):
        kids = build_kb.build_children(self.catalog, self.records, self.libdir)
        self.assertEqual(len(kids), 6)
        self.assertFalse(any(k.endswith("1.0.3") or k.startswith("D02") for k, _, _ in kids))

    def test_build_cli_custom_root_no_embed(self):
        env = {**os.environ, "REGULATION_DIR": str(self.root)}
        env.pop("RETRIEVAL_BUILD_DIR", None)
        env.pop("RETRIEVAL_DATA", None)
        result = subprocess.run([sys.executable, "-m", "retrieval.build_kb", "--no-embed"],
                                cwd=config.ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("数值或用词不一致、退出问答检索的记录 2 条", result.stdout)
        data = self.root / "build" / "data"
        chunks = json.loads((data / "chunks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(chunks["children"]), 6)
        self.assertEqual(len(json.loads((data / "source_records.json").read_text(encoding="utf-8"))), 10)

    def test_mismatch_warning_before_original(self):
        r = self.clause(cid="1.0.3")
        expected = "本条识别结果与校对版的数值或用词不一致，请对照 PDF 第 7 页核对"
        self.assertEqual(r["verification_warning"], expected)
        rendered = render.render_clause(r)
        self.assertLess(rendered.index(expected), rendered.index('“'))

    def test_nonofficial_page_warning_has_no_number(self):
        r = self.clause(3, "1.0.3")
        self.assertEqual(r["page"], "")
        self.assertEqual(r["verification_warning"], "本条识别结果与校对版的数值或用词不一致，请对照 PDF 核对")

    def test_numeric_match_note_and_clean_exact_internal(self):
        self.assertEqual(self.clause()["verification_note"], "本条文字由机器识别，未逐字校对")
        for cid in ("1.0.1", "1.0.4"):
            self.assertFalse(any(k in self.clause(cid=cid) for k in ("verification_note", "verification_warning", "library_notice")))

    def test_split_mismatch_blocks_whole_clause(self):
        a = record(self.catalog[0], "1.0.9", library.GRADE_EXACT)
        b = record(self.catalog[0], "1.0.9", library.GRADE_MISMATCH)
        a["记录ID"] += ".PART01"
        b["记录ID"] += ".PART02"
        self.lib.records.update({a["记录ID"]: a, b["记录ID"]: b})
        self.assertIn("verification_warning", self.clause(cid="1.0.9"))
        kids = build_kb.build_children(self.catalog, self.lib.records, self.libdir)
        self.assertFalse(any("1.0.9" in k for k, _, _ in kids))

    def test_audit_accepts_numeric_match_and_exact(self):
        for cid in ("1.0.1", "1.0.2", "1.0.4"):
            checked = audit.check_citation(self.citation(cid))
            self.assertTrue(checked["passed"], checked)
            self.assertEqual("verification_note" in checked, cid == "1.0.2")

    def test_audit_never_accepts_mismatch(self):
        checked = audit.check_citation(self.citation("1.0.3"))
        self.assertFalse(checked["passed"])
        self.assertFalse(checked["source_exists"])

    def test_qa_citation_and_answer_note(self):
        cite = self.citation()
        check = audit.check_citation(cite)
        view = pipeline._citations_view([cite], [check], {"c1"})
        self.assertEqual(view[0]["verification_note"], "本条文字由机器识别，未逐字校对")
        judge = {"answer_mode": "FULL", "answer_items": [
            {"item_id": "i1", "text": "虚构设备应设置蓝色标记。", "citation_ids": ["c1"]}]}
        result = summary.summarize(judge, [cite], [], [check])
        self.assertEqual(result["answer_mode"], "FULL")
        self.assertIn("本条文字由机器识别，未逐字校对", result["answer"])

    def test_search_note_and_missing_not_returned(self):
        hit = {"standard_code": self.catalog[0]["规范编号"], "clause_id": "1.0.2", "score": 1.0}
        with mock.patch.object(pipeline, "get_retriever") as retriever:
            retriever.return_value.search.return_value = {"children": [hit]}
            result = clause_tools.search_clauses("虚构")
        self.assertEqual(len(result["results"]), 1)
        self.assertIn("verification_note", result["results"][0])
        self.assertIn("本条文字由机器识别，未逐字校对", render.render_search(result))

    def test_stale_search_index_does_not_return_mismatch(self):
        hit = {"standard_code": self.catalog[0]["规范编号"], "clause_id": "1.0.3", "score": 1.0}
        with mock.patch.object(pipeline, "get_retriever") as retriever:
            retriever.return_value.search.return_value = {"children": [hit]}
            self.assertEqual(clause_tools.search_clauses("虚构")["results"], [])

    def test_sample_note_on_clause_search_and_qa(self):
        self.lib.catalog[0]["生成方式"] = "示例"
        r = self.clause()
        self.assertEqual(r["library_notice"], library.SAMPLE_NOTE)
        self.assertTrue(render.render_clause(r).endswith(library.SAMPLE_NOTE))
        with mock.patch.object(pipeline, "get_retriever") as retriever:
            retriever.return_value.search.return_value = {"children": []}
            search = clause_tools.search_clauses("虚构")
        self.assertEqual(search["library_notice"], library.SAMPLE_NOTE)
        self.assertTrue(render.render_search(search).endswith(library.SAMPLE_NOTE))
        def fake_run(question, result, *args, **kwargs):
            result.update(answer="虚构回答", answer_mode="FALLBACK")
        with mock.patch.object(pipeline, "_run", side_effect=fake_run), mock.patch.object(pipeline, "_log"):
            qa = pipeline.regulation_qa("虚构")
        self.assertEqual(qa["library_notice"], library.SAMPLE_NOTE)
        self.assertTrue(qa["answer"].endswith(library.SAMPLE_NOTE))

    def test_personal_records_never_inherit_official_notices(self):
        self.lib.catalog[0]["生成方式"] = "示例"
        personal = {**self.catalog[0], "来源": "个人"}
        self.assertEqual(library.sample_fields(self.lib, personal), {})
        self.assertEqual(library.verification_fields(personal, self.records["D01.C.1.0.2"]), {})

    def test_health_counts_and_no_paths(self):
        from agent import app as app_module
        with mock.patch.object(app_module, "get_library", return_value=self.lib), \
                mock.patch.object(app_module, "tools_warm"), TestClient(app_module.app) as client:
            result = client.get("/api/health").json()["regulations"]
        self.assertEqual(result, {"source": "本地生成", "books_total": 3, "books_ready": 2,
                                 "missing": ["GB 90002-2099"], "missing_names": ["虚构2规范"],
                                 "grades": dict.fromkeys(library.GRADES, 2)})
        self.assertNotIn(str(self.root), json.dumps(result))

    def test_sample_source_priority(self):
        self.lib.catalog[2]["生成方式"] = "示例"
        self.assertEqual(self.lib.regulations["source"], "示例")

    def test_internal_health_has_zero_grades(self):
        for c in self.lib.catalog:
            c.pop("生成方式", None)
        for rec in self.lib.records.values():
            rec["文字差异待复核"] = "0处"
        self.assertEqual(self.lib.regulations["source"], "内部已校对")
        self.assertEqual(self.lib.regulations["grades"], dict.fromkeys(library.GRADES, 0))

    def test_selfcheck_accepts_declared_missing(self):
        from scripts import selfcheck
        self.assertEqual(selfcheck.library_counts(self.lib), (3, 2, []))
        with mock.patch.object(library, "get_library", return_value=self.lib):
            self.assertIn("当前规范库 0 张截图", selfcheck.figures())
            self.assertIn("跳过", selfcheck.table_clause_audit())

    def test_missing_book_not_in_toc(self):
        self.lib.catalog[1]["章节目录"] = [{"编号": "1", "标题": "不可用章", "节": []}]
        self.assertEqual(self.lib.toc_entries, [])


if __name__ == "__main__":
    unittest.main()
