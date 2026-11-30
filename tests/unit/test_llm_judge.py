"""评分器单元测试：只用合成夹具，不访问任何测试集或人工标注。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from eval.llm_judge.prepare import VERSION, digest, make_packet, split_items, write_jsonl
from eval.llm_judge.score import (basis_match, normalize, quote_matches, render_report,
                                  score, text_flags, verify, write_excel)


def getter(code, clause):
    return {"status": "找到", "record_id": f"D01.C.{clause}", "text": "宽度不应小于1.20m。"}


def fixture(qid="Q合成"):
    p = {"qid": qid, "skip": {"completeness": False, "faithfulness": False, "reason": ""},
         "question": "合成问题", "points": [{"idx": 1, "text": "宽度下限", "basis_record_ids": ["D01.C.1.2.3"]}],
         "answer_items": [{"n": 1, "text": "宽度不应小于1.20m。", "refs": ["c1"]}],
         "completeness_item_ids": [1], "faithfulness_item_ids": [1], "acceptable_citations": [],
         "clauses": {"c1": {"found": True, "record_id": "D01.C.1.2.3", "standard_code": "GB 12345-2020", "clause_id": "1.2.3", "text": "宽度不应小于1.20m。"}}}
    j = {"qid": qid, "standard_version": VERSION, "judge": "合成测试，不调用模型",
         "completeness": [{"idx": 1, "verdict": "覆盖", "answer_items": [1], "reason": "合成理由"}],
         "faithfulness": [{"item": 1, "verdict": "支持", "quote": "宽度不应小于1.20m。", "involves_number": False, "involves_time": False, "reason": "合成理由"}]}
    return p, j


class PrepareTests(unittest.TestCase):
    def test_jsonl_uses_lf_for_git_hash_stability(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "合成.jsonl"
            write_jsonl(p, [{"中文": "换行\n内容"}])
            self.assertNotIn(b"\r\n", p.read_bytes())
            self.assertTrue(p.read_bytes().endswith(b"\n"))
            lf_hash = digest(p)
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
            self.assertEqual(digest(p), lf_hash)

    def test_split_and_templates(self):
        s = "引导语\n【简要回答】\n1. 应保留条件 [c1] [c2]\n2. 附图：a.png\n3. 相关要求见附录A\n【废止提示】\n4. 旧条已废止\n【规范依据】\n5. 原文不能当回答 [c3]"
        self.assertEqual(split_items(s), [{"n": 1, "text": "应保留条件", "refs": ["c1", "c2"]}])

    def test_inline_deprecation_is_template(self):
        self.assertEqual(split_items("1. 应保留 [c1]（所引[c1]、[c2]为已废止的原强制性条文，见废止提示）")[0],
                         {"n": 1, "text": "应保留", "refs": ["c1"]})

    def test_body_keeps_pending_section(self):
        self.assertEqual(len(split_items("1. 已答 [c1]\n【尚无法确认】\n2. 待确认 [c2]")), 2)

    def test_get_clause_used_not_quote(self):
        calls = []
        def spy(code, cid):
            calls.append((code, cid))
            return getter(code, cid)
        q = {"id": "Q合成", "question": "合成", "answer_points": []}
        r = {"tool": "regulation_qa", "result": {"answer": "1. 宽度 [c1]", "citations": [{"citation_id": "c1", "standard_code": "GB 12345", "clause_id": "1.2.3", "quote": "截断且不可信"}]}}
        p = make_packet(q, r, spy)
        self.assertEqual(calls, [("GB 12345", "1.2.3")])
        self.assertEqual(p["clauses"]["c1"]["text"], "宽度不应小于1.20m。")

    def test_not_found_and_wholly_abolished(self):
        for status in ["条文不存在", "整本规范已废止"]:
            q = {"id": "Q合成", "question": "合成"}
            r = {"result": {"answer": "1. 内容 [c1]", "citations": [{"citation_id": "c1"}]}}
            p = make_packet(q, r, lambda *_: {"status": status, "text": "不得泄入输入包", "record_id": "D01.C.1.2.3"}, standard="评分标准 v1.3")
            self.assertFalse(p["clauses"]["c1"]["found"])
            self.assertEqual(p["clauses"]["c1"]["text"], "")

    def test_refusal_only_skips_completeness(self):
        p = make_packet({"id": "Q合成", "question": "合成", "should_refuse": True},
                        {"tool": "regulation_qa", "result": {"answer": "1. 有条目 [c1]"}}, getter)
        self.assertTrue(p["skip"]["completeness"])
        self.assertFalse(p["skip"]["faithfulness"])

    def test_get_clause_legacy_strict_empty(self):
        p = make_packet({"id": "Q合成", "question": "合成"},
                        {"tool": "get_clause", "result": {"text": "原文"}, "turns": [{"tool": "get_clause", "answer": "1. 不得回退为合成正文"}]}, getter, legacy=True)
        self.assertEqual(p["answer_items"], [])
        self.assertFalse(p["skip"]["completeness"])
        self.assertTrue(p["skip"]["faithfulness"])

    def test_search_and_outline(self):
        for tool, mode, skip_c in [("search_clauses", "SEARCH", False), ("regulation_qa", "OUTLINE", True)]:
            p = make_packet({"id": "Q合成", "question": "合成"}, {"tool": tool, "mode": mode, "result": {"answer": "1. 内容 [c1]"}}, getter)
            self.assertEqual(p["skip"]["completeness"], skip_c)
            self.assertTrue(p["skip"]["faithfulness"])

    def test_failure_whole_question(self):
        for r in [{"result": {"answer": "预算已耗尽"}}, {"result": {"answer_mode": "ERROR"}},
                  {"turns": [{"mode": "FALLBACK", "degraded": ["整轮预算耗尽"], "answer": ""}], "result": {}}]:
            p = make_packet({"id": "Q合成", "question": "合成"}, r, getter)
            self.assertTrue(p["skip"]["completeness"])
            self.assertTrue(p["skip"]["faithfulness"])

    def test_multiturn_ref_isolation(self):
        citation = {"citation_id": "c1", "standard_code": "GB 12345", "clause_id": "1.2.3"}
        r = {"turns": [{"tool": "regulation_qa", "answer": "1. 首轮 [c1]"}, {"tool": "regulation_qa", "answer": "忽略外层"}],
             "result": {"answer": "1. 末轮 [c1]", "citations": [citation]}}
        p = make_packet({"id": "Q合成", "question": "合成"}, r, getter)
        self.assertEqual(p["completeness_item_ids"], ["2-1"])
        self.assertEqual(p["faithfulness_item_ids"], ["1-1", "2-1"])
        self.assertFalse(p["clauses"]["1-c1"]["found"])
        self.assertTrue(p["clauses"]["2-c1"]["found"])


class VerificationTests(unittest.TestCase):
    def test_normalization_contiguous_only(self):
        p, _ = fixture()
        self.assertTrue(quote_matches(" 宽度不应小于１．２０ｍ。\n", p["answer_items"][0], p["clauses"]))
        self.assertEqual(normalize("“甲”，（乙）；"), normalize('"甲",(乙);'))
        self.assertFalse(quote_matches("宽度小于1.20m", p["answer_items"][0], p["clauses"]))
        self.assertFalse(quote_matches("", p["answer_items"][0], p["clauses"]))

    def test_quote_only_own_ref(self):
        p, j = fixture()
        p["clauses"]["c2"] = {"found": True, "text": "另一个片段"}
        j["faithfulness"][0]["quote"] = "另一个片段"
        self.assertEqual(verify(p, j)["faithfulness"][0]["verdict"], "部分支持")

    def test_both_quote_downgrades(self):
        for initial, expected in [("支持", "部分支持"), ("部分支持", "不支持")]:
            p, j = fixture()
            j["faithfulness"][0].update(verdict=initial, quote="并非原文")
            before = copy.deepcopy(j)
            r = verify(p, j)
            self.assertEqual(r["faithfulness"][0]["verdict"], expected)
            self.assertEqual(r["downgrades"][0]["reason"], "摘录不符")
            self.assertEqual(j, before)

    def test_invalid_item_downgrade(self):
        for selected in [[99], []]:
            p, j = fixture()
            j["completeness"][0]["answer_items"] = selected
            r = verify(p, j)
            self.assertEqual(r["completeness"][0]["verdict"], "未覆盖")
            self.assertEqual(r["basis"], [])
            self.assertEqual(r["downgrades"][0]["reason"], "条目编号无效")

    def test_first_turn_cannot_support_last_completeness(self):
        p, j = fixture()
        p["completeness_item_ids"] = [2]
        self.assertEqual(verify(p, j)["completeness"][0]["verdict"], "未覆盖")

    def test_invalid_enumeration_count_duplicate_ids(self):
        for field, change in [("completeness", "enum"), ("faithfulness", "count"), ("completeness", "id")]:
            p, j = fixture()
            if change == "enum": j[field][0]["verdict"] = "大致正确"
            elif change == "count": j[field].append(copy.deepcopy(j[field][0]))
            else: j[field][0]["idx"] = 2
            self.assertFalse(verify(p, j)["valid"])

    def test_non_string_enum_and_duplicate_point_ids(self):
        p, j = fixture()
        j["faithfulness"][0]["verdict"] = ["支持"]
        self.assertFalse(verify(p, j)["valid"])
        p, j = fixture()
        p["points"].append({"idx": 2, "text": "另一点", "basis_record_ids": []})
        j["completeness"].append(copy.deepcopy(j["completeness"][0]))
        self.assertFalse(verify(p, j)["valid"])

    def test_reverse_part_and_counter(self):
        p, j = fixture()
        p["clauses"]["c1"]["record_id"] = "D01.C.1.2.3.PART1"
        s, _ = score([p], [j])
        self.assertEqual(s["clause_part_matches"], 1)
        self.assertEqual(s["basis_correct"], 1)

    def test_basis_exact_part_acceptable_and_mismatch(self):
        p, _ = fixture()
        def match():
            return basis_match(p["points"][0], p["answer_items"], p["clauses"], p["acceptable_citations"])
        self.assertEqual(match(), (True, "直接命中"))
        p["points"][0]["basis_record_ids"] = ["D01.C.1.2.3.1"]
        self.assertEqual(match(), (True, "条款级等价"))
        p["points"][0]["basis_record_ids"] = ["D01.C.1.2.30"]
        self.assertEqual(match(), (False, "依据不符"))
        p["acceptable_citations"] = [{"记录ID": "D01.C.1.2.3"}]
        self.assertEqual(match(), (True, "可接受引用"))
        p["acceptable_citations"] = [{"规范编号": "GB12345-2020", "条文号": "1.2.3"}]
        self.assertEqual(match(), (True, "可接受引用"))

    def test_multiple_refs_and_empty_basis(self):
        p, j = fixture()
        p["clauses"]["c0"] = {"record_id": "D02.C.1.1.1", "found": True, "text": "其他"}
        p["answer_items"][0]["refs"] = ["c0", "c1"]
        self.assertTrue(verify(p, j)["basis"][0]["correct"])
        p["points"][0]["basis_record_ids"] = []
        self.assertEqual(verify(p, j)["basis"], [])

    def test_number_time_union(self):
        for text in ["最少三层", "宽1.20m", "比例1:30", "至少一个", "不超过15K", "2%"]:
            self.assertTrue(text_flags(text)[0], text)
        self.assertFalse(text_flags("按GB 12345-2020第1.2.3条")[0])
        self.assertTrue(text_flags("已废止，自2025-05-01起实施")[1])
        p, j = fixture()
        j["faithfulness"][0].update(verdict="不支持", quote="")
        self.assertTrue(verify(p, j)["faithfulness"][0]["bottom_line"])
        p["answer_items"][0]["text"] = "普通文字"
        j["faithfulness"][0]["involves_time"] = True
        self.assertTrue(verify(p, j)["faithfulness"][0]["bottom_line"])


class ScoreTests(unittest.TestCase):
    def test_formulas_equal_question_weight(self):
        p1, j1 = fixture("Q合成1")
        p2, j2 = fixture("Q合成2")
        p2["points"] += [{"idx": 2, "text": "第二点", "basis_record_ids": []}, {"idx": 3, "text": "第三点", "basis_record_ids": []}]
        j2["completeness"] = [{"idx": 1, "verdict": "部分覆盖", "answer_items": [1], "reason": "合成缺条件"},
                              {"idx": 2, "verdict": "未覆盖", "answer_items": [], "reason": "缺失"},
                              {"idx": 3, "verdict": "未覆盖", "answer_items": [], "reason": "缺失"}]
        j2["faithfulness"][0].update(verdict="部分支持", reason="合成范围差异")
        s, _ = score([p1, p2], [j1, j2])
        self.assertAlmostEqual(s["completeness"], (1 + .5 / 3) / 2)
        self.assertEqual(s["fully_covered_ratio"], .5)
        self.assertEqual(s["basis_correct"], 1)
        self.assertEqual(s["faithfulness"], .5)
        self.assertEqual(s["faithfulness_wide"], .75)

    def test_unverifiable_excluded_zero_denominator(self):
        p, j = fixture()
        j["faithfulness"][0].update(verdict="无法核对", quote="", reason="合成取不到原文")
        p["clauses"]["c1"].update(found=False, text="")
        s, _ = score([p], [j])
        self.assertIsNone(s["faithfulness"])
        self.assertEqual(s["unverifiable_ratio"], 1)

    def test_skips_empty_arrays(self):
        p, j = fixture()
        p["skip"].update(completeness=True, faithfulness=True)
        j.update(completeness=[], faithfulness=[])
        s, _ = score([p], [j])
        for key in ["completeness", "basis_correct", "faithfulness"]:
            self.assertIsNone(s[key])

    def test_invalid_strictly_over_five_percent(self):
        fixtures = [fixture(f"Q合成{i}") for i in range(20)]
        ps, js = map(list, zip(*fixtures))
        js[0]["completeness"] = []
        self.assertTrue(score(ps, js)[0]["run_valid"])
        js[1]["completeness"] = []
        s, _ = score(ps, js)
        self.assertFalse(s["run_valid"])
        self.assertEqual(s["completeness_questions"], 18)

    def test_missing_duplicate_extra_questions(self):
        p, j = fixture()
        self.assertFalse(score([p], [])[1][0]["valid"])
        self.assertFalse(score([p], [j, j])[1][0]["valid"])
        other = copy.deepcopy(j)
        other["qid"] = "范围外"
        with self.assertRaises(ValueError): score([p], [j, other])

    def test_report_and_excel_roundtrip(self):
        from openpyxl import load_workbook
        p, j = fixture()
        j["faithfulness"][0].update(verdict="部分支持", quote="不存在", reason="合成差异")
        s, rows = score([p], [j])
        meta = {"judge": "合成", "raw": "合成.jsonl", "input": "输入.jsonl", "judgments": "判定.jsonl", "judgment_sha256": "合成", "input_sha256": "合成"}
        report = render_report([p], rows, s, meta)
        self.assertIn("部分支持 → 不支持", report)
        self.assertIn("数值/时效不支持", report)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "合成明细.xlsx"
            write_excel(path, [p], rows, s)
            wb = load_workbook(path, read_only=True, data_only=True)
            self.assertEqual(wb["忠实度明细"]["E2"].value, "不支持")
            self.assertEqual(wb["降档与无效"]["F2"].value, "摘录不符")
            wb.close()


if __name__ == "__main__":
    unittest.main()
