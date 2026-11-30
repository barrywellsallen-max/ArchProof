# -*- coding: utf-8 -*-
"""检索召回改法单元测试：
1. 要点超 10 条折叠后【规范依据】保留全部通过校对要点（含折叠要点）的引用，结构化 citations.used 同步；要点 ≤ 10 条时逐字节不变；
2. "只给目录"代码守卫：路由判为 OUTLINE 但问题已并列列举多个具体维度时，改走正常检索；真正的宽泛目录题与非 OUTLINE 路由题逐字节不变；
3. 跨规范"确认无对应"已废止强条的废止提示：证据中出现替代对照表标为"确认无对应"的已废止强条时，【废止提示】按固定写法列出"已废止……未找到直接对应条文"；"待项目开发者确认"的仍只写已废止；与 #159 反向说明不重复；无相关废止条文时逐字节不变；
4. 辅助指标"送证据判定召回"（judge_recall）：节点 18 的 evidence_catalog 召回，与检索召回、引用召回并列展示在 summary.json 与 结论.md，原指标与达标线对照一字不改；旧 raw 重新计分原有指标逐字节不变；
5. 拆分路由（DECOMPOSE）每个子问题保留 8 条开关（RETRIEVAL_DECOMPOSE_TOP8 / config.DECOMPOSE_TOP8）：默认关闭、不改变默认行为；开启时 DECOMPOSE 子问题按 top_k=8 检索，DIRECT_RETRIEVAL 仍为 6 条。

全部使用替身或迷你规范库，不调用模型。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from eval import devset_eval, evalkit
from retrieval import clients, config, library
from retrieval.qa import audit, judge as judge_mod, llm, outline as outline_mod, pipeline, router, summary
from retrieval.retriever import Retriever
from tests.unit.test_abolish_reverse import _make_mini_library

ROOT = Path(__file__).resolve().parents[2]
_FULL_DATA = (ROOT / "retrieval_migration/v2/build/data/chunks.json").is_file()


class TestFoldedCitationsInBasis(unittest.TestCase):
    """第 1 项：要点超 10 条折叠后【规范依据】包含全部通过校对要点（含折叠要点）所引条文；≤ 10 条时逐字节不变。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = _make_mini_library(self.tmp.name, include_old_records=False)

    def _make_cites_and_checks(self, n):
        cites, checks = [], []
        for i in range(1, n + 1):
            cid = f"c{i}"
            clause_no = f"3.1.{i}" if i <= 10 else f"4.2.{i - 10}"
            std_code = "GB 95002-2020" if i <= 10 else "GB 95001-2025"
            std_name = "旧普通现行规范" if i <= 10 else "现行测试规范"
            cites.append({
                "citation_id": cid,
                "standard_name": std_name,
                "standard_code": std_code,
                "clause_id": clause_no,
                "quote": f"条文 {clause_no} 原文内容。",
            })
            checks.append({
                "citation_id": cid,
                "passed": True,
                "source_exists": True,
                "record_id": f"D03.C.{clause_no}",
                "pdf_page": "10",
                "figures": [],
                "layout": False,
            })
        return cites, checks

    def test_over_10_items_keeps_folded_citations_in_basis_and_used(self):
        cites, checks = self._make_cites_and_checks(12)
        judge_obj = {
            "answer_mode": "FULL",
            "missing_aspects": [],
            "answer_items": [
                {"item_id": f"a{i}", "text": f"第 {i} 条规定内容。", "citation_ids": [f"c{i}"]}
                for i in range(1, 13)
            ],
        }
        with mock.patch.object(summary, "get_library", return_value=self.lib), \
                mock.patch.object(pipeline, "get_library", return_value=self.lib):
            out = summary.summarize(judge_obj, cites, [], checks)
            cview = pipeline._citations_view(cites, checks, set(out["audit"]["used_citation_ids"]))

        # 展示要点仍为前 10 条，第 11、12 条在 folded_items 中
        self.assertEqual(len(out["items"]), 10)
        self.assertEqual([x["item_id"] for x in out["folded_items"]], ["a11", "a12"])
        body_part, basis_part = out["answer"].split("【规范依据】", 1)
        self.assertIn("10. 第 10 条规定内容。 [c10]", body_part)
        self.assertNotIn("第 11 条规定内容。", body_part)
        # 【规范依据】包含折叠要点的引用 [c11]、[c12]
        self.assertIn("[c11]《现行测试规范》GB 95001-2025，条文 4.2.1", basis_part)
        self.assertIn("[c12]《现行测试规范》GB 95001-2025，条文 4.2.2", basis_part)
        # 结构化 citations 中全部 12 条的 used 均为 True，且 basis_cited 能完整提取
        self.assertEqual(out["audit"]["used_citation_ids"], [f"c{i}" for i in range(1, 13)])
        self.assertTrue(all(c["used"] for c in cview))
        basis = devset_eval.basis_cited({"result": {"answer": out["answer"], "citations": cview}})
        self.assertIn(("GB95001", "4.2.1"), basis)
        self.assertIn(("GB95001", "4.2.2"), basis)

    def test_not_over_10_items_byte_for_byte_unchanged(self):
        cites, checks = self._make_cites_and_checks(2)
        judge_obj = {
            "answer_mode": "FULL",
            "missing_aspects": [],
            "answer_items": [
                {"item_id": "a1", "text": "第 1 条规定内容。", "citation_ids": ["c1"]},
                {"item_id": "a2", "text": "第 2 条规定内容。", "citation_ids": ["c2"]},
            ],
        }
        with mock.patch.object(summary, "get_library", return_value=self.lib):
            out = summary.summarize(judge_obj, cites, [], checks)
        expected_answer = (
            "【简要回答】\n\n"
            "1. 第 1 条规定内容。 [c1]\n\n"
            "2. 第 2 条规定内容。 [c2]\n\n"
            "【规范依据】\n\n"
            "[c1]《旧普通现行规范》GB 95002-2020，条文 3.1.1\n"
            "“条文 3.1.1 原文内容。”\n"
            "原文定位：D03.C.3.1.1；PDF文件页码：10\n\n"
            "[c2]《旧普通现行规范》GB 95002-2020，条文 3.1.2\n"
            "“条文 3.1.2 原文内容。”\n"
            "原文定位：D03.C.3.1.2；PDF文件页码：10"
        )
        self.assertEqual(out["answer"], expected_answer)
        self.assertEqual(out["folded_items"], [])
        self.assertEqual(out["folded_groups"], [])


class TestCombinedNonTriggerInvariance(unittest.TestCase):
    """硬性规则 4：未命中触发条件时，回答正文与结构化字段与改前逐字节一致。"""

    def _build_fake_retriever(self, n_sec1=3, n_sec2=3):
        children = []
        p0_cids, p1_cids = [], []
        for i in range(1, n_sec1 + 1):
            cid = len(children)
            clause_id = f"6.8.{i}"
            content = f"【规范】测试规范（GB 95001-2025）｜【层级】6 章 > 6.8 节｜【条文】{clause_id}｜【属性】时效=有效｜性质=强制｜页=10｜【正文】正文{clause_id}"
            children.append({
                "id": cid, "parent_id": 0, "content": content, "body": f"正文{clause_id}",
                "standard_name": "测试规范", "standard_code": "GB 95001-2025",
                "clause_id": clause_id, "status": "有效", "mandatory": "强制",
            })
            p0_cids.append(cid)
        for i in range(1, n_sec2 + 1):
            cid = len(children)
            clause_id = f"7.1.{i}"
            content = f"【规范】测试规范（GB 95001-2025）｜【层级】7 章 > 7.1 节｜【条文】{clause_id}｜【属性】时效=有效｜性质=强制｜页=20｜【正文】正文{clause_id}"
            children.append({
                "id": cid, "parent_id": 1, "content": content, "body": f"正文{clause_id}",
                "standard_name": "测试规范", "standard_code": "GB 95001-2025",
                "clause_id": clause_id, "status": "有效", "mandatory": "强制",
            })
            p1_cids.append(cid)
        parents = [
            {"id": 0, "content": "\n".join(children[i]["content"] for i in p0_cids), "child_ids": p0_cids},
            {"id": 1, "content": "\n".join(children[i]["content"] for i in p1_cids), "child_ids": p1_cids},
        ]
        retr = Retriever.__new__(Retriever)
        retr.children = children
        retr.parents = parents
        retr.vectors = np.ones((len(children), 4), dtype=np.float32)
        return retr

    def test_combined_non_trigger_byte_for_byte_invariance(self):
        """硬性规则 4：要点不超 10 条、未判 OUTLINE、无相关废止条文时，回答正文与结构化字段逐字节不变。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mini_lib = _make_mini_library(tmp.name, include_old_records=False)
        retr = self._build_fake_retriever(n_sec1=3, n_sec2=3)
        qu_dir = {
            "route": "DIRECT_RETRIEVAL", "normalized_query": "普通现行条文要求",
            "missing_information": [], "clarification_message": "", "sub_queries": [], "routing_reason": "直查",
        }
        rt = {"ms": 1, "tokens": 5, "errors": [], "llm_calls": [], "prompt_version": "v5"}
        fake_judge_out = (
            {
                "judge": {"answer_mode": "FULL", "missing_aspects": [],
                          "answer_items": [{"item_id": "a1", "text": "应符合普通现行条文。", "citation_ids": ["c1"]}]},
                "citations": [{"citation_id": "c1", "standard_name": "旧普通现行规范",
                               "standard_code": "GB 95002-2020", "clause_id": "3.0.1", "quote": "普通现行条文要求。"}],
                "binding_errors": [],
            },
            {"ms": 2, "tokens": 10, "attempts": 1, "errors": [], "degraded": False, "llm_calls": []},
        )
        with mock.patch.object(pipeline, "get_library", return_value=mini_lib), \
                mock.patch.object(summary, "get_library", return_value=mini_lib), \
                mock.patch.object(router, "route", return_value=(qu_dir, rt)), \
                mock.patch.object(pipeline, "get_retriever", return_value=retr), \
                mock.patch.object(clients, "embed", return_value=[[1.0, 1.0, 1.0, 1.0]]), \
                mock.patch.object(clients, "rerank", return_value=[(0, 0.95), (3, 0.90)]), \
                mock.patch.object(judge_mod, "judge", return_value=fake_judge_out), \
                mock.patch.object(audit, "check_citation", return_value={"citation_id": "c1", "passed": True, "source_exists": True,
                                                                         "record_id": "D03.C.3.0.1", "pdf_page": "5", "figures": [], "layout": False}), \
                mock.patch.object(pipeline, "_log"):
            res = pipeline.regulation_qa("普通现行条文有什么要求？")
        structured_view = {k: res[k] for k in ("status", "route", "answer_mode", "answer", "clarification",
                                               "citations", "missing_aspects", "outline", "deprecation_notices",
                                               "folded_items", "folded_groups", "project_context", "error")}
        expected_view = {
            "status": "ok",
            "route": "DIRECT_RETRIEVAL",
            "answer_mode": "FULL",
            "answer": (
                "【简要回答】\n\n"
                "1. 应符合普通现行条文。 [c1]\n\n"
                "【规范依据】\n\n"
                "[c1]《旧普通现行规范》GB 95002-2020，条文 3.0.1\n"
                "“普通现行条文要求。”\n"
                "原文定位：D03.C.3.0.1；PDF文件页码：5"
            ),
            "clarification": {"message": "", "missing_information": []},
            "citations": [{
                "tier": "official", "doc_id": "", "tier_labels": [],
                "citation_id": "c1", "standard_code": "GB 95002-2020", "standard_name": "旧普通现行规范",
                "clause_id": "3.0.1", "quote": "普通现行条文要求。", "status": "现行有效",
                "mandatory": "全部条文强制",
                "deprecation": {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""},
                "figures": [], "related_appendices": [], "page": "5",
                "audit": "passed", "audit_reason": "", "audit_note": "", "used": True,
            }],
            "missing_aspects": [],
            "outline": [],
            "deprecation_notices": [],
            "folded_items": [],
            "folded_groups": [],
            "project_context": {},
            "error": "",
        }
        self.assertEqual(
            json.dumps(structured_view, ensure_ascii=False, sort_keys=True),
            json.dumps(expected_view, ensure_ascii=False, sort_keys=True),
        )


class TestOutlineCodeGuard(unittest.TestCase):
    """第 3 项："只给目录"代码守卫（已并列列举多个具体维度时改走直接检索，真正宽泛题仍为 OUTLINE）。"""

    def test_has_enumerated_dimensions_detection(self):
        # 已并列列举多个具体维度 → True
        self.assertTrue(pipeline.has_enumerated_dimensions("民用建筑在使用空间、选址和设备设施方面有哪些通用要求？"))
        self.assertTrue(pipeline.has_enumerated_dimensions("数据中心在建筑布局、结构荷载和抗震设计方面分别有哪些要求？"))
        self.assertTrue(pipeline.has_enumerated_dimensions("历史文化名镇名村在道路格局、过境交通、停车设施方面分别有什么要求？"))
        self.assertTrue(pipeline.has_enumerated_dimensions("公共建筑中，无障碍设计在出入口、电梯和停车位方面分别有什么要求？"))
        self.assertTrue(pipeline.has_enumerated_dimensions("住宅户门、疏散走道和疏散楼梯的最小净宽是多少？"))

        # 5 道真正的宽泛目录题及目录衔接首轮 → False
        for broad_q in (
            "我在设计旅馆，想问一下旅馆项目必须满足哪些基本要求？",
            "数据中心的设计需要满足哪些基本要求？",
            "我在做建筑防火设计，需要了解哪些基本要求？",
            "设计一个汽车库，防火方面都要满足哪些规定？",
            "做历史文化街区的保护利用项目，规范上有哪些要求？",
            "旅馆项目有哪些规范要求？",
            "宿舍项目有哪些规范要求？",
        ):
            self.assertFalse(pipeline.has_enumerated_dimensions(broad_q), broad_q)

        # 书名号内含顿号（如《宿舍、旅馆建筑项目规范》）但只问单一宽泛要求 → False
        self.assertFalse(pipeline.has_enumerated_dimensions("《宿舍、旅馆建筑项目规范》在防火方面有哪些基本要求？"))

    def test_pipeline_switches_enumerated_outline_to_direct_retrieval(self):
        qu_outline = {
            "route": "OUTLINE",
            "normalized_query": "民用建筑使用空间、选址和设备设施的通用要求",
            "missing_information": [],
            "clarification_message": "",
            "sub_queries": [],
            "routing_reason": "涉及多个章节",
        }
        rt = {"ms": 1, "tokens": 5, "errors": [], "llm_calls": [], "prompt_version": "v5"}
        fake_retr = SimpleNamespace(
            children=[{
                "id": 0, "parent_id": 0,
                "content": "【规范】民用建筑通用规范（GB 55031-2022）｜【层级】2 基本规定｜【条文】2.1.1｜【属性】时效=有效｜性质=强制｜页=1｜【正文】正文",
                "body": "正文", "standard_name": "民用建筑通用规范", "standard_code": "GB 55031-2022",
                "clause_id": "2.1.1", "status": "有效", "mandatory": "强制",
            }],
            parents=[{
                "id": 0,
                "content": "【规范】民用建筑通用规范（GB 55031-2022）｜【层级】2 基本规定｜【条文】2.1.1｜【属性】时效=有效｜性质=强制｜页=1｜【正文】正文",
                "child_ids": [0],
            }],
            search=lambda q, **kw: {
                "query": q,
                "children": [{"child_id": 0, "parent_id": 0, "score": 0.9, "standard_code": "GB 55031-2022", "clause_id": "2.1.1"}],
                "parents": [{"parent_id": 0, "rank": 1, "score": 0.9,
                             "content": "【规范】民用建筑通用规范（GB 55031-2022）｜【层级】2 基本规定｜【条文】2.1.1｜【属性】时效=有效｜性质=强制｜页=1｜【正文】正文",
                             "matched_child_ids": [0]}],
            },
        )
        fake_judge_out = (
            {
                "judge": {"answer_mode": "FULL", "missing_aspects": [],
                          "answer_items": [{"item_id": "a1", "text": "应符合基本规定。", "citation_ids": ["c1"]}]},
                "citations": [{"citation_id": "c1", "standard_name": "民用建筑通用规范",
                               "standard_code": "GB 55031-2022", "clause_id": "2.1.1", "quote": "正文"}],
                "binding_errors": [],
            },
            {"ms": 2, "tokens": 10, "attempts": 1, "errors": [], "degraded": False, "llm_calls": []},
        )
        with mock.patch.object(router, "route", return_value=(qu_outline, rt)), \
                mock.patch.object(outline_mod, "outline", side_effect=AssertionError("多维度并列题不应走目录生成")), \
                mock.patch.object(pipeline, "get_retriever", return_value=fake_retr), \
                mock.patch.object(judge_mod, "judge", return_value=fake_judge_out), \
                mock.patch.object(audit, "check_citation", return_value={"citation_id": "c1", "passed": True, "source_exists": True,
                                                                         "record_id": "D08.C.2.1.1", "pdf_page": "1", "figures": [], "layout": False}), \
                mock.patch.object(pipeline, "_log"):
            res = pipeline.regulation_qa("民用建筑在使用空间、选址和设备设施方面有哪些通用要求？")
        self.assertEqual(res["route"], "DIRECT_RETRIEVAL")
        self.assertEqual(res["answer_mode"], "FULL")
        self.assertTrue(any("已并列列举多个具体维度" in d for d in res["trace"]["degraded"]))

        # 真正宽泛题判 OUTLINE 时仍正常走目录，不触发守卫
        fake_groups = [{"standard_name": "宿舍、旅馆建筑项目规范", "standard_code": "GB 55025-2022",
                        "chapter": "4 旅馆", "sections": ["4.1 一般规定"], "score": 20.0}]
        with mock.patch.object(router, "route", return_value=(qu_outline, rt)), \
                mock.patch.object(outline_mod, "outline", return_value=fake_groups) as out_fn, \
                mock.patch.object(pipeline, "_log"):
            res_broad = pipeline.regulation_qa("我在设计旅馆，想问一下旅馆项目必须满足哪些基本要求？")
        out_fn.assert_called_once()
        self.assertEqual(res_broad["route"], "OUTLINE")
        self.assertEqual(res_broad["answer_mode"], "OUTLINE")
        self.assertEqual(res_broad["trace"]["degraded"], [])


class TestCrossStandardNoMatchDeprecationNotice(unittest.TestCase):
    """第 4 项：跨规范"确认无对应"已废止强条的废止提示（Q059 类），"待项目开发者确认"仍只写已废止，与反向说明不重复。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # include_old_records=True：库中含旧规范 GB 90001-2011 的已废止强条：
        # 1.0.1/1.0.2 -> 有对应条文（GB 95001-2025 2.0.1）；1.0.4 -> 待项目开发者确认；1.0.6 -> 确认无对应
        self.lib = _make_mini_library(self.tmp.name, include_old_records=True)

    def test_cross_standard_confirmed_no_match_in_evidence_generates_notice(self):
        # 回答只引用了另一本现行规范 GB 95002-2020 3.0.1，但检索证据中命中了 GB 90001-2011 1.0.6（确认无对应）
        cites = [{
            "citation_id": "c1",
            "standard_name": "旧普通现行规范",
            "standard_code": "GB 95002-2020",
            "clause_id": "3.0.1",
            "quote": "普通现行条文要求。",
        }]
        checks = [{
            "citation_id": "c1", "passed": True, "source_exists": True,
            "record_id": "D03.C.3.0.1", "pdf_page": "5", "figures": [], "layout": False,
        }]
        judge_obj = {
            "answer_mode": "FULL", "missing_aspects": [],
            "answer_items": [{"item_id": "a1", "text": "应符合现行规定。", "citation_ids": ["c1"]}],
        }
        with mock.patch.object(summary, "get_library", return_value=self.lib):
            out = summary.summarize(judge_obj, cites, [], checks, evidence_clauses=[("GB 90001-2011", "1.0.6")])

        self.assertEqual(len(out["deprecation_notices"]), 1)
        n = out["deprecation_notices"][0]
        self.assertEqual(n["standard_code"], "GB 90001-2011")
        self.assertEqual(n["clause_ids"], ["1.0.6"])
        self.assertTrue(n["no_direct_match"])
        self.assertEqual(
            n["text"],
            "旧测试规范 GB 90001-2011 第 1.0.6 条已废止（依据 GB 95001-2025，自 2025-05-01 起）；该强制性条文已废止，新规范中未找到直接对应条文。",
        )
        self.assertIn("【废止提示】", out["answer"])
        self.assertIn(n["text"], out["answer"])

    def test_pending_student_confirm_still_only_abolished_and_not_auto_added_across_standards(self):
        # 待项目开发者确认的 1.0.4：跨规范未引用且不同节时不按"确认无对应"补出；直接引用时仍只写"已废止"，不写"未找到直接对应条文"
        cites_other = [{
            "citation_id": "c1", "standard_name": "旧普通现行规范",
            "standard_code": "GB 95002-2020", "clause_id": "3.0.1", "quote": "普通现行条文要求。",
        }]
        notices_cross = summary.deprecation_notices(cites_other, self.lib, evidence_clauses=[("GB 90001-2011", "1.0.4")])
        self.assertEqual(notices_cross, [])

        cites_direct = [{
            "citation_id": "c1", "standard_name": "旧测试规范",
            "standard_code": "GB 90001-2011", "clause_id": "1.0.4", "quote": "旧条文 1.0.4。",
        }]
        notices_direct = summary.deprecation_notices(cites_direct, self.lib)
        self.assertEqual(len(notices_direct), 1)
        self.assertEqual(notices_direct[0]["text"], "旧测试规范 GB 90001-2011 第 1.0.4 条已废止（依据 GB 95001-2025，自 2025-05-01 起）。")
        self.assertNotIn("未找到直接对应条文", notices_direct[0]["text"])

    def test_no_duplicate_with_reverse_notice(self):
        # 同时引用有反向替代的现行条文 GB 95001-2025 2.0.1，且证据中命中"确认无对应"的 GB 90001-2011 1.0.6：两者各司其职、互不重复
        cites = [{
            "citation_id": "c1", "standard_name": "现行测试规范",
            "standard_code": "GB 95001-2025", "clause_id": "2.0.1", "quote": "现行要求 2.0.1。",
        }]
        notices = summary.deprecation_notices(cites, self.lib, evidence_clauses=[("GB 90001-2011", "1.0.6")])
        self.assertEqual(len(notices), 2)
        self.assertEqual(notices[0]["clause_ids"], ["1.0.1", "1.0.2"])
        self.assertEqual(notices[1]["clause_ids"], ["1.0.6"])
        self.assertTrue(notices[1]["no_direct_match"])


class TestJudgeCatalogRecallMetric(unittest.TestCase):
    """第 5 项：辅助指标"送证据判定召回"（judge_recall）及旧 raw 重新计分验证原指标逐字节不变。"""

    def test_judge_recall_in_score_and_evalkit_report(self):
        q = evalkit.normalize({
            "id": "Q999",
            "type": "业务语言",
            "question": "测试问题",
            "expect_tool": "regulation_qa",
            "expect_routes": ["DIRECT_RETRIEVAL"],
            "expect_modes": ["FULL"],
            "required_citation_groups": [[
                {"规范编号": "GB 55031-2022", "条文号": "6.8.1"},
                {"规范编号": "GB 55031-2022", "条文号": "6.8.3"},
            ]],
        })
        qa_out = {
            "status": "ok",
            "route": "DIRECT_RETRIEVAL",
            "answer_mode": "FULL",
            "answer": "【简要回答】\n\n1. 规定内容。 [c1] [c2]\n\n【规范依据】\n\n[c1]《民用建筑通用规范》GB 55031-2022，条文 6.8.1\n“原文1”\n\n[c2]《民用建筑通用规范》GB 55031-2022，条文 6.8.3\n“原文2”",
            "citations": [
                {"citation_id": "c1", "standard_code": "GB 55031-2022", "standard_name": "民用建筑通用规范",
                 "clause_id": "6.8.1", "quote": "原文1", "used": True, "audit": "passed",
                 "deprecation": {"deprecated": False}, "figures": [], "related_appendices": []},
                {"citation_id": "c2", "standard_code": "GB 55031-2022", "standard_name": "民用建筑通用规范",
                 "clause_id": "6.8.3", "quote": "原文2", "used": True, "audit": "passed",
                 "deprecation": {"deprecated": False}, "figures": [], "related_appendices": []},
            ],
            "deprecation_notices": [],
            "outline": [],
            "folded_items": [],
            "folded_groups": [],
            "error": "",
            "trace": {
                "retrieved_evidence": [{"standard_code": "GB 55031-2022", "clause_id": "6.8.1"}],
                "evidence_catalog": [
                    {"standard_code": "GB 55031-2022", "clause_id": "6.8.1"},
                    {"standard_code": "GB 55031-2022", "clause_id": "6.8.3"},
                ],
                "citation_audit": {"item_passed_count": 1, "item_pending_count": 0},
            },
        }
        rec = devset_eval.qa_record(qa_out)
        rec["agent_tool"] = "regulation_qa"
        s = evalkit.score_record(q, rec, agent=True)
        # 检索召回 50%（仅 6.8.1），送证据判定召回 100%（6.8.1 + 父块带入的 6.8.3），引用召回 100%
        self.assertEqual(s["recall"], 0.5)
        self.assertEqual(s["judge_recall"], 1.0)
        self.assertEqual(s["cite_recall"], 1.0)

        m = evalkit.metrics([{"id": "Q999", "score": s}])
        self.assertEqual(m["recall"]["value"], 0.5)
        self.assertEqual(m["judge_recall"]["value"], 1.0)
        self.assertEqual(m["cite_recall"]["value"], 1.0)

        # 达标线对照不因 judge_recall 改变
        base = {"metrics": {"route_ok": {"value": 1.0}, "mode_ok": {"value": 1.0}, "cite_recall": {"value": 1.0}}}
        j = evalkit.judge("dev", [{"metrics": m, "validity": {"valid": True}}, {"metrics": m, "validity": {"valid": True}}], base)
        self.assertEqual(j["verdict"], "pass")
        self.assertFalse(any("送证据判定召回" in c["item"] for c in j["checks"]))

    @unittest.skipUnless(_FULL_DATA, "公开仓库不含规范全文与旧评测 raw")
    def test_rescore_old_raw_preserves_all_original_metrics_byte_for_byte(self):
        raw_path = ROOT / "eval/results/agent_eval_raw_20261116_1953.jsonl"
        if not raw_path.exists():
            self.skipTest("旧 raw 文件不存在")
        doc = json.loads(devset_eval.DEFAULT.read_text(encoding="utf-8"))
        by_id = {q["id"]: evalkit.normalize(q) for q in doc["questions"]}
        rows = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 94)
        for r in rows:
            q = by_id[r["id"]]
            old_score = r["score"]
            new_score = evalkit.score_record(q, r, agent=True)
            # 原有全部计分项与旧 raw 中记录的值逐项完全一致
            for k, old_val in old_score.items():
                self.assertEqual(new_score.get(k), old_val, f"{r['id']} 指标 {k} 发生变化: {new_score.get(k)} != {old_val}")
            if "recall" in old_score:
                self.assertIn("judge_recall", new_score)
                self.assertGreaterEqual(new_score["judge_recall"], new_score["recall"])


class TestDecomposeTop8Switch(unittest.TestCase):
    """第 6 项：拆分路由（DECOMPOSE）每个子问题保留 8 条的可选开关（默认关闭，开启时传 top_k=8）。"""

    def test_switch_default_off_and_env_toggle(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RETRIEVAL_DECOMPOSE_TOP8", None)
            self.assertFalse(config.DECOMPOSE_TOP8)
            self.assertFalse(config.decompose_top8_enabled())
        with mock.patch.dict(os.environ, {"RETRIEVAL_DECOMPOSE_TOP8": "1"}):
            self.assertTrue(config.decompose_top8_enabled())
        with mock.patch.dict(os.environ, {"RETRIEVAL_DECOMPOSE_TOP8": "0"}):
            self.assertFalse(config.decompose_top8_enabled())

    def test_pipeline_passes_top8_only_for_decompose_when_enabled(self):
        qu_dec = {
            "route": "DECOMPOSE",
            "normalized_query": "主问题",
            "missing_information": [],
            "clarification_message": "",
            "sub_queries": ["子问题1", "子问题2"],
            "routing_reason": "拆分",
        }
        rt = {"ms": 1, "tokens": 5, "errors": [], "llm_calls": [], "prompt_version": "v5"}
        call_kwargs = []

        class SpyRetriever:
            children = [{
                "id": 0, "parent_id": 0,
                "content": "【规范】民用建筑通用规范（GB 55031-2022）｜【层级】2 基本规定｜【条文】2.1.1｜【属性】时效=有效｜性质=强制｜页=1｜【正文】正文",
                "body": "正文", "standard_name": "民用建筑通用规范", "standard_code": "GB 55031-2022",
                "clause_id": "2.1.1", "status": "有效", "mandatory": "强制",
            }]
            parents = [{
                "id": 0,
                "content": "【规范】民用建筑通用规范（GB 55031-2022）｜【层级】2 基本规定｜【条文】2.1.1｜【属性】时效=有效｜性质=强制｜页=1｜【正文】正文",
                "child_ids": [0],
            }]

            def search(self_inner, q, **kw):
                call_kwargs.append((q, dict(kw)))
                return {
                    "query": q,
                    "children": [{"child_id": 0, "parent_id": 0, "score": 0.9, "standard_code": "GB 55031-2022", "clause_id": "2.1.1"}],
                    "parents": [{"parent_id": 0, "rank": 1, "score": 0.9,
                                 "content": SpyRetriever.parents[0]["content"], "matched_child_ids": [0]}],
                }

        fake_judge_out = (
            {
                "judge": {"answer_mode": "FULL", "missing_aspects": [],
                          "answer_items": [{"item_id": "a1", "text": "应符合基本规定。", "citation_ids": ["c1"]}]},
                "citations": [{"citation_id": "c1", "standard_name": "民用建筑通用规范",
                               "standard_code": "GB 55031-2022", "clause_id": "2.1.1", "quote": "正文"}],
                "binding_errors": [],
            },
            {"ms": 2, "tokens": 10, "attempts": 1, "errors": [], "degraded": False, "llm_calls": []},
        )

        # 默认关闭：不传 top_k，不写 trace["decompose_top_k"]
        with mock.patch.dict(os.environ, {"RETRIEVAL_DECOMPOSE_TOP8": "0"}), \
                mock.patch.object(router, "route", return_value=(qu_dec, rt)), \
                mock.patch.object(pipeline, "get_retriever", return_value=SpyRetriever()), \
                mock.patch.object(judge_mod, "judge", return_value=fake_judge_out), \
                mock.patch.object(audit, "check_citation", return_value={"citation_id": "c1", "passed": True, "source_exists": True,
                                                                         "record_id": "D08.C.2.1.1", "pdf_page": "1", "figures": [], "layout": False}), \
                mock.patch.object(pipeline, "_log"):
            res_off = pipeline.regulation_qa("主问题")
        self.assertTrue(all("top_k" not in kw for _, kw in call_kwargs))
        self.assertNotIn("decompose_top_k", res_off["trace"])

        # 开关开启：DECOMPOSE 每个子问题传 top_k=8，并记入 trace["decompose_top_k"]
        call_kwargs.clear()
        with mock.patch.dict(os.environ, {"RETRIEVAL_DECOMPOSE_TOP8": "1"}), \
                mock.patch.object(router, "route", return_value=(qu_dec, rt)), \
                mock.patch.object(pipeline, "get_retriever", return_value=SpyRetriever()), \
                mock.patch.object(judge_mod, "judge", return_value=fake_judge_out), \
                mock.patch.object(audit, "check_citation", return_value={"citation_id": "c1", "passed": True, "source_exists": True,
                                                                         "record_id": "D08.C.2.1.1", "pdf_page": "1", "figures": [], "layout": False}), \
                mock.patch.object(pipeline, "_log"):
            res_on = pipeline.regulation_qa("主问题")
        self.assertEqual([kw.get("top_k") for _, kw in call_kwargs], [8, 8])
        self.assertEqual(res_on["trace"]["decompose_top_k"], 8)


if __name__ == "__main__":
    unittest.main()
