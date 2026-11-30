# -*- coding: utf-8 -*-
"""检索第 3 步单元测试：get_clause、search_clauses、引用校对各分支、校对汇总、audit_citations、OUTLINE。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_step3 -v
不调用任何网络接口（search_clauses 用替身检索器）。数据为 v2 规范库（默认数据）。
"""
import unittest
from pathlib import Path
from unittest import mock

from retrieval import kb
from retrieval.clause_tools import get_clause, search_clauses
from retrieval.qa import audit, router
from retrieval.qa import outline as outline_mod
from retrieval.qa.prompts_loader import load
from retrieval.qa.summary import audit_citations, summarize

CLAUSE_FIELDS = {"status", "message", "standard_name", "standard_code", "standard_status", "clause_id", "record_id",
                 "text", "page", "page_note", "mandatory", "deprecation", "replacements", "replacement_note",
                 "figures", "related_appendices",
                 "tier", "doc_id", "tier_labels"}        # 个人规范库（10/28）：来源层级字段，官方库为 official / "" / []
_children = None
_FULL_DATA = (Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/data/chunks.json").is_file()


def chunk(code, cid):
    global _children
    if _children is None:
        _children = kb.load_chunks()["children"]
    cs = [c for c in _children if c["standard_code"] == code and c["clause_id"] == cid]
    return cs[0]["standard_name"], "".join(c["body"] for c in cs)


def cite(cid, code, clause, quote=None):
    name, body = chunk(code, clause)
    return {"citation_id": cid, "standard_name": name, "standard_code": code, "clause_id": clause,
            "quote": body if quote is None else quote}


def no_none(d):
    if d is None:
        return False
    if isinstance(d, dict):
        return all(no_none(v) for v in d.values())
    if isinstance(d, list):
        return all(no_none(v) for v in d)
    return True


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestGetClause(unittest.TestCase):
    def test_code_variants(self):
        for s, c in [("GB50096", "6.3.1"), ("GB 50096-2011", "6.3.1"), ("ＧＢ５００９６", "第６．３．１条"),
                     ("住宅设计规范", "6.3.1"), ("《住宅设计规范》", "6.3.1")]:
            r = get_clause(s, c)
            self.assertEqual(r["status"], "找到", (s, c))
            self.assertEqual((r["standard_code"], r["clause_id"]), ("GB 50096-2011", "6.3.1"))
            self.assertEqual(set(r), CLAUSE_FIELDS)
            self.assertTrue(no_none(r))

    def test_not_collected(self):
        r = get_clause("GB 50011", "5.1.1")   # 11/05 起 GB 50016 已收录（D13），改用未收录的 GB 50011
        self.assertEqual(r["status"], "规范未收录")
        r = get_clause("GB 50096-1999", "5.1.1")
        self.assertEqual(r["status"], "规范未收录")
        self.assertIn("GB 50096-2011", r["message"])
        r = get_clause("民用建筑", "3.1.1")  # 名称对应多本
        self.assertEqual(r["status"], "规范未收录")
        self.assertTrue(no_none(r))

    def test_clause_missing(self):
        r = get_clause("GB 50174-2017", "99.9.9")
        self.assertEqual(r["status"], "条文不存在")
        self.assertEqual(r["text"], "")

    def test_whole_standard_abolished(self):
        r = get_clause("GB 50340-2016", "4.2.1")
        self.assertEqual(r["status"], "整本规范已废止")
        self.assertTrue(r["text"])
        self.assertEqual(r["deprecation"]["scope"], "整本规范")
        self.assertIn("整本已废止", r["message"])

    def test_whole_clause_abolished_with_replacement(self):
        r = get_clause("GB 50096", "6.3.1")
        self.assertEqual(r["deprecation"]["scope"], "全条")
        self.assertEqual(r["deprecation"]["basis"], "GB 55038-2025")
        self.assertEqual(r["deprecation"]["date"], "2025-05-01")
        self.assertEqual([(x["standard_code"], x["clause_id"]) for x in r["replacements"]], [("GB 55038-2025", "4.2.2")])
        self.assertTrue(r["replacements"][0]["text"].startswith("4.2.2"))

    def test_partial_abolished(self):
        r = get_clause("GB 50096", "8.1.4")
        self.assertEqual(r["deprecation"]["scope"], "第1、3、4款")
        self.assertEqual(r["replacements"][0]["clause_id"], "7.4.2")

    def test_no_direct_replacement(self):
        r = get_clause("GB 50096", "6.2.1")
        self.assertTrue(r["deprecation"]["deprecated"])
        self.assertEqual(r["replacements"], [])
        self.assertEqual(r["replacement_note"], "该强制性条文已废止，新规范中未找到直接对应条文")

    def test_table_clause_figures(self):
        r = get_clause("GB 50067", "5.1.1")
        self.assertEqual(r["figures"], ["GB50067-2014/图表/D09.C.5.1.1_1.png"])

    def test_appendix_reference(self):
        r = get_clause("GB 50174", "8.1.1")
        self.assertEqual(r["figures"], [])
        self.assertEqual(len(r["related_appendices"]), 1)
        a = r["related_appendices"][0]
        self.assertEqual((a["appendix"], a["note"]), ("附录A", "相关要求见附录A"))
        self.assertEqual(len(a["figures"]), 11)

    def test_d12_no_page(self):
        self.assertEqual(get_clause("GB 50096", "5.1.1")["page"], "")
        self.assertTrue(get_clause("GB 50096", "5.1.1")["page_note"])
        self.assertEqual(get_clause("GB 50174", "8.1.1")["page"], "28")


class FakeRetriever:
    def search(self, query, top_k=6, deadline=None):
        return {"children": [
            {"standard_code": "GB 50096-2011", "clause_id": "6.3.1", "score": 0.9},
            {"standard_code": "GB 55038-2025", "clause_id": "4.2.2", "score": 0.8},
            {"standard_code": "GB 50096-2011", "clause_id": "8.1.4", "score": 0.7},
            {"standard_code": "GB 50174-2017", "clause_id": "7.3.1", "score": 0.6}][:top_k]}


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestSearchClauses(unittest.TestCase):
    def test_current_only_and_fields(self):
        with mock.patch("retrieval.qa.pipeline.get_retriever", return_value=FakeRetriever()):
            r = search_clauses("住宅楼梯")
            ids = [(x["standard_code"], x["clause_id"]) for x in r["results"]]
            self.assertNotIn(("GB 50096-2011", "6.3.1"), ids)            # 全条废止：默认过滤
            self.assertIn(("GB 50096-2011", "8.1.4"), ids)               # 部分废止：保留并标注
            self.assertEqual(r["filtered"][0]["clause_id"], "6.3.1")
            x = [x for x in r["results"] if x["clause_id"] == "7.3.1"][0]
            self.assertEqual(x["figures"], ["GB50174-2017/图表/D04.C.7.3.1_1.png"])
            for x in r["results"]:
                self.assertEqual(set(x), {"standard_name", "standard_code", "clause_id", "record_id", "text", "score",
                                          "standard_status", "mandatory", "deprecation", "page", "figures",
                                          "tier", "doc_id", "tier_labels"})      # 个人规范库（10/28）：来源层级字段
                self.assertEqual((x["tier"], x["doc_id"], x["tier_labels"]), ("official", "", []))
            r = search_clauses("住宅楼梯", current_only=False)
            self.assertIn("6.3.1", [x["clause_id"] for x in r["results"]])
            self.assertEqual(len(search_clauses("住宅楼梯", top_k=2, current_only=False)["results"]), 2)


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestCheckCitation(unittest.TestCase):
    def test_plain_pass(self):
        r = audit.check_citation(cite("c1", "GB 55038-2025", "4.2.4"))
        self.assertTrue(r["passed"])
        self.assertFalse(r["layout"])

    def test_text_mismatch_source_exists(self):
        r = audit.check_citation(cite("c1", "GB 50174-2017", "6.1.1", "建筑和结构设计应根据数据中心的等级确定"))
        self.assertFalse(r["passed"])
        self.assertEqual(r["reason_code"], "TEXT_MISMATCH")
        self.assertTrue(r["source_exists"])
        self.assertIn("附录A", r["source_text"])

    def test_clause_not_exist(self):
        c = cite("c1", "GB 50174-2017", "6.1.1")
        r = audit.check_citation({**c, "clause_id": "66.1.1"})
        self.assertFalse(r["passed"])
        self.assertFalse(r["source_exists"])

    def test_layout_table_and_formula_pass(self):
        for code, clause in [("GB 50174-2017", "13.2.2"), ("GB 50174-2017", "4.2.2"), ("GB 55021-2021", "5.3.3"),
                             ("GB 55021-2021", "A.0.1"), ("GB 55021-2021", "B.0.2"), ("GB 50096-2011", "5.8.7")]:
            r = audit.check_citation(cite("c1", code, clause))
            self.assertTrue(r["passed"], (code, clause, r["reason_code"]))
            self.assertTrue(r["layout"])
            self.assertTrue(r["figures"])
            self.assertNotEqual(r["reason_code"], "LAYOUT_REVIEW_REQUIRED")
        self.assertEqual(audit.check_citation(cite("c1", "GB 50096-2011", "5.8.7"))["pdf_page"], "")  # D12 不给页码


def judge(items, mode="FULL", missing=()):
    return {"answer_mode": mode, "missing_aspects": list(missing),
            "answer_items": [{"item_id": f"a{i}", "text": t, "citation_ids": c} for i, (t, c) in enumerate(items, 1)]}


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestSummarize(unittest.TestCase):
    def run_sum(self, items, cites, mode="FULL"):
        checks = [audit.check_citation(c) for c in cites]
        return summarize(judge(items, mode), cites, [], checks)

    def test_all_pass_full(self):
        out = self.run_sum([("套内楼梯净宽不应小于0.75m。", ["c1"])], [cite("c1", "GB 50096-2011", "5.7.3")])
        self.assertEqual(out["answer_mode"], "FULL")
        self.assertEqual(out["audit"]["item_pending_count"], 0)

    def test_partial_pass_pending_and_mismatch_shown(self):
        cites = [cite("c1", "GB 50096-2011", "5.7.3"), cite("c2", "GB 50174-2017", "6.1.1", "摘录写错了")]
        out = self.run_sum([("套内楼梯净宽不应小于0.75m。", ["c1", "c2"])], cites)
        self.assertEqual(out["answer_mode"], "LIMITED")
        self.assertIn("待验证：部分依据未通过校对", out["answer"])
        self.assertIn("以校对库原文为准，请核对", out["answer"])
        self.assertEqual(out["audit"]["mismatch_ids"], ["c2"])
        self.assertIn("[c2]", out["answer"].split("【规范依据】")[1])

    def test_partial_pass_not_exist_dropped(self):
        cites = [cite("c1", "GB 50096-2011", "5.7.3"), {**cite("c2", "GB 50096-2011", "5.7.3"), "clause_id": "55.7.3"}]
        out = self.run_sum([("套内楼梯净宽不应小于0.75m。", ["c1", "c2"])], cites)
        self.assertEqual(out["audit"]["dropped_ids"], ["c2"])
        self.assertNotIn("[c2]", out["answer"].split("【尚无法确认】")[0])
        self.assertNotIn("[c2]《", out["answer"].split("【规范依据】")[1])
        self.assertEqual(out["answer_mode"], "LIMITED")

    def test_none_pass_fallback(self):
        out = self.run_sum([("x", ["c1"])], [cite("c1", "GB 50174-2017", "6.1.1", "摘录写错了")])
        self.assertEqual(out["answer_mode"], "FALLBACK")

    def test_layout_number_pending(self):
        cites = [cite("c1", "GB 50067-2014", "5.1.1")]
        ok = self.run_sum([("汽车库防火分区的最大允许建筑面积见表5.1.1（见附图）。", ["c1"])], cites)
        self.assertEqual(ok["audit"]["item_pending_count"], 0)
        self.assertIn("附图：GB50067-2014/图表/D09.C.5.1.1_1.png", ok["answer"])
        bad = self.run_sum([("一、二级耐火等级的单层汽车库防火分区最大允许建筑面积为3000m²。", ["c1"])], cites)
        self.assertEqual(bad["audit"]["item_pending_count"], 1)
        self.assertIn("待验证：要点中的数值未见于条文的非表格文字", bad["answer"])
        self.assertEqual(bad["answer_mode"], "LIMITED")

    def test_deprecation_notice(self):
        out = self.run_sum([("住宅公共楼梯梯段净宽不应小于1.00m。", ["c1"])], [cite("c1", "GB 50096-2011", "6.3.1")])
        self.assertIn("【废止提示】", out["answer"])
        self.assertIn("已废止（依据 GB 55038-2025，自 2025-05-01 起）", out["answer"])
        self.assertIn("为已废止的原强制性条文", out["answer"])
        self.assertEqual(out["deprecation_notices"][0]["replacements"][0]["clause_id"], "4.2.2")

        out = self.run_sum([("x 1.00m", ["c1"])], [cite("c1", "GB 55038-2025", "4.2.2")])  # 只引用替代条文
        self.assertEqual(len(out["deprecation_notices"]), 1)  # 6.3.1、6.3.2、6.3.5 替代条文相同，合并为一行
        self.assertIn("第 6.3.1、6.3.2、6.3.5 条", out["answer"].split("【废止提示】")[1])
        out = self.run_sum([("y", ["c1"])], [cite("c1", "GB 50096-2011", "6.2.1")])  # 无直接对应
        self.assertIn("该强制性条文已废止", out["answer"])
        self.assertIn("新规范中未找到直接对应条文", out["answer"])


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestSummarizeEvidenceAndAppendix(unittest.TestCase):
    def test_notice_from_evidence_hits(self):
        """检索命中的已废止强制性条文即使未被引用，也给废止提示（无直接对应时用规定的提示语）。"""
        cites = [cite("c1", "GB 50067-2014", "4.2.3")]
        checks = [audit.check_citation(c) for c in cites]
        out = summarize(judge([("停车场与相邻建筑之间防火间距可不限的情形。", ["c1"])]), cites, [], checks,
                        evidence_clauses=[("GB 50067-2014", "4.2.1")])
        self.assertIn("第 4.2.1 条已废止", out["answer"])
        self.assertIn("该强制性条文已废止", out["answer"])
        self.assertIn("新规范中未找到直接对应条文", out["answer"])

    def test_unrelated_evidence_no_notice(self):
        """检索命中但与引用条文不在同一节的已废止条文，不生成提示。"""
        cites = [cite("c1", "GB 50174-2017", "8.1.3")]
        checks = [audit.check_citation(c) for c in cites]
        out = summarize(judge([("供配电系统应预留备用容量。", ["c1"])]), cites, [], checks,
                        evidence_clauses=[("GB 50096-2011", "6.3.1")])
        self.assertNotIn("【废止提示】", out["answer"])

    def test_appendix_hint(self):
        cites = [cite("c1", "GB 50174-2017", "8.1.1")]
        checks = [audit.check_citation(c) for c in cites]
        out = summarize(judge([("用电负荷等级及供电要求应按附录A执行。", ["c1"])]), cites, [], checks)
        self.assertIn("相关要求见附录A（附录截图 11 张", out["answer"])

    def test_formula_line_not_in_compared_text(self):
        r = audit.check_citation(cite("c1", "GB 50174-2017", "8.1.7"))
        self.assertTrue(r["passed"])
        self.assertNotIn("1.2P", r["compared_text"])


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestFoldAndAbolishedTable(unittest.TestCase):
    def test_fold_over_ten(self):
        """要点超过 10 条：只展示前 10 条，其余按所引条文所在的节折叠；被折叠的要点同样经过校对。"""
        clauses = ["8.1.1", "8.1.2", "8.1.3", "8.1.4", "8.1.5", "8.1.6", "8.1.8", "8.1.9", "8.1.10", "8.1.11",
                   "8.1.12", "8.1.13", "8.3.1"]
        cites = [cite(f"c{i}", "GB 50174-2017", c) for i, c in enumerate(clauses, 1)]
        checks = [audit.check_citation(c) for c in cites]
        out = summarize(judge([(f"要点{i}", [f"c{i}"]) for i in range(1, 14)]), cites, [], checks)
        self.assertEqual(len(out["items"]), 10)
        self.assertEqual([x["item_id"] for x in out["folded_items"]], ["a11", "a12", "a13"])
        self.assertEqual([(g["section"], g["count"]) for g in out["folded_groups"]], [("8.1", 2), ("8.3", 1)])
        self.assertIn("另有 3 条相关规定（已折叠，可继续追问）", out["answer"])
        self.assertNotIn("要点11", out["answer"])
        self.assertIn("[c11]《", out["answer"])             # 【规范依据】包含全部通过校对的要点（含折叠要点）所引条文
        self.assertEqual(out["audit"]["item_passed_count"], 13)

    def test_abolished_no_match_table_figure(self):
        """已废止且无直接对应的表格条文：废止提示下附原表截图与规定标注。"""
        cites = [cite("c1", "GB 50067-2014", "4.2.2")]
        checks = [audit.check_citation(c) for c in cites]
        out = summarize(judge([("防火间距可适当减少的情形。", ["c1"])]), cites, [], checks,
                        evidence_clauses=[("GB 50067-2014", "4.2.1")])
        n = [x for x in out["deprecation_notices"] if "4.2.1" in x["clause_ids"]][0]
        self.assertEqual(n["figures"], ["GB50067-2014/图表/D09.C.4.2.1_1.png"])
        self.assertIn("表中数值仅供参考，不作为现行要求", out["answer"])


@unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与真实索引")
class TestAuditCitations(unittest.TestCase):
    TEXT = ("【简要回答】\n\n1. 有引用的要点 [c1]\n\n2. 没有引用的要点\n\n3. 引用不存在的编号 [c9]\n\n4. 另一个要点 [c2]\n\n"
            "【尚无法确认】\n\n- 这里的项目符号不检查\n\n【规范依据】\n\n[c1]《某规范》")

    def test_remove_uncited(self):
        r = audit_citations(self.TEXT, ["c1", "c2"])
        self.assertEqual(r["checked"], 4)
        self.assertEqual(len(r["removed"]), 2)
        self.assertIn("1. 有引用的要点 [c1]", r["answer"])
        self.assertIn("2. 另一个要点 [c2]", r["answer"])        # 编号顺延
        self.assertIn("- 这里的项目符号不检查", r["answer"])
        self.assertNotIn("没有引用的要点", r["answer"])

    def test_without_id_list(self):
        r = audit_citations(self.TEXT)
        self.assertEqual(len(r["removed"]), 1)                     # 不检查编号是否存在时，只删无引用的
        self.assertEqual(audit_citations("")["checked"], 0)


class TestOutlineRoute(unittest.TestCase):
    def test_router_accepts_outline(self):
        qu = {"route": "OUTLINE", "normalized_query": "建筑防火设计的基本要求", "missing_information": [],
              "clarification_message": "", "sub_queries": [], "routing_reason": "宽泛"}
        self.assertEqual(router._validate(qu)["route"], "OUTLINE")
        with self.assertRaises(ValueError):
            router._validate({**qu, "normalized_query": ""})

    def test_prompt_versions(self):
        self.assertIn("OUTLINE", load("router")["schema"]["properties"]["route"]["enum"])
        self.assertNotIn("OUTLINE", load("router", "v2")["schema"]["properties"]["route"]["enum"])
        self.assertIn("版面=含表格", load("judge")["system"])

    def test_outline_answer(self):
        groups = [{"standard_name": "建筑防火通用规范", "standard_code": "GB 55037-2022", "chapter": "7 安全疏散与避难设施",
                   "sections": ["7.1 一般规定"], "score": 0.9},
                  {"standard_name": "建筑防火通用规范", "standard_code": "GB 55037-2022", "chapter": "2 基本规定",
                   "sections": [], "score": 0.8}]
        text = outline_mod.outline_answer(groups)
        self.assertTrue(text.startswith("【目录】"))
        self.assertLess(text.index("2 基本规定"), text.index("7 安全疏散与避难设施"))  # 同一规范内按章号排列
        self.assertIn("请选择要了解的方向", text)


if __name__ == "__main__":
    unittest.main()
