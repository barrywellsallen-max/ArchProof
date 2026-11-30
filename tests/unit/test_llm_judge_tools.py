"""离线工具测试：合成数据与指定旧包重建，不读取真实人工判定。"""
import copy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eval.llm_judge import agree, inject, numeric, prepare, score as score_module
from eval.llm_judge.prepare import (LEGACY_VERSION, VERSION, check_paths, clean_templates,
                                    digest, make_packet, split_items, template_texts)
from eval.llm_judge.score import score, verify
from tests.unit.test_llm_judge import fixture, getter


class PreparationCompatibilityTests(unittest.TestCase):
    def test_get_clause_raw_text_is_completeness_only(self):
        result = {"status": "找到", "text": "历史回答原文，宽度1.10m。", "standard_code": "GB12345", "clause_id": "1.2.3",
                  "answer": "1. 不得改用渲染正文 [c1]", "replacements": [{"text": "不得拼入替代条文"}]}
        packet = make_packet({"id": "Q合成"}, {"tool": "get_clause", "result": result}, getter)
        self.assertEqual(packet["answer_items"], [{"n": "原文", "text": result["text"], "refs": ["c1"]}])
        self.assertEqual(packet["completeness_item_ids"], ["原文"])
        self.assertEqual(packet["faithfulness_item_ids"], [])
        self.assertFalse(packet["skip"]["completeness"])
        self.assertTrue(packet["skip"]["faithfulness"])
        self.assertEqual(packet["clauses"]["c1"]["text"], getter("", "")["text"])

    def test_get_clause_missing_text_never_fabricates_item(self):
        for result in ({}, {"text": ""}, {"text": "  "}, {"text": None}, {"text": []}, {"status": None, "text": "无找到状态"},
                       {"status": "条文不存在", "text": "错误提示不是原文"}):
            packet = make_packet({"id": "Q合成"}, {"tool": "get_clause", "result": {"status": "找到", **result,
                                 "answer": "1. 不得回退 [c1]", "replacements": [{"text": "也不得借用"}]}}, getter)
            self.assertEqual(packet["answer_items"], [])
            self.assertEqual(packet["completeness_item_ids"], [])
            self.assertIn("不生成原文回答条目", "；".join(packet["preparation_notes"]))

    def test_get_clause_only_final_turn_and_reference_isolation(self):
        result = {"status": "找到", "text": "末轮原文", "standard_code": "GB12345", "clause_id": "1.2.3"}
        packet = make_packet({"id": "Q合成"}, {"turns": [
            {"tool": "regulation_qa", "result": {"answer": "1. 首轮 [c1]"}},
            {"tool": "get_clause", "result": result}]}, getter)
        self.assertEqual(packet["completeness_item_ids"], ["原文"])
        self.assertEqual(packet["faithfulness_item_ids"], ["1-1"])
        self.assertEqual(packet["answer_items"][-1], {"n": "原文", "text": "末轮原文", "refs": ["2-c1"]})
        self.assertFalse(packet["clauses"]["1-c1"]["found"])
        self.assertTrue(packet["clauses"]["2-c1"]["found"])
        checked = {"qid": "Q合成", "valid": True, "completeness": [{"idx": 1, "verdict": "覆盖"}], "faithfulness": []}
        human = {"completeness": [human_row(idx="2-1")], "faithfulness": []}
        self.assertEqual(agree.compare([checked], human, [packet])["completeness"]["comparable_rows"], 1)
        human["completeness"][0]["id"] = "1-1"
        self.assertEqual(agree.compare([checked], human, [packet])["completeness"]["comparable_rows"], 0)
        packet = make_packet({"id": "Q合成"}, {"turns": [{"tool": "get_clause", "result": result},
            {"tool": "get_clause", "result": {}}]}, getter)
        self.assertEqual(packet["answer_items"], [])

    def test_get_clause_reference_does_not_overwrite_existing_citation(self):
        result = {"status": "找到", "text": "原文", "standard_code": "GB12345", "clause_id": "1.2.3",
                  "citations": [{"citation_id": "c1", "standard_code": "GB54321", "clause_id": "2.3.4"}]}
        packet = make_packet({"id": "Q合成"}, {"tool": "get_clause", "result": result}, getter)
        self.assertEqual(packet["answer_items"][0]["refs"], ["c2"])
        self.assertEqual(packet["clauses"]["c1"]["clause_id"], "2.3.4")
        self.assertEqual(packet["clauses"]["c2"]["clause_id"], "1.2.3")

    def test_get_clause_text_without_identity_kept_without_guessing_basis(self):
        packet = make_packet({"id": "Q合成"}, {"tool": "get_clause", "result": {"status": "找到", "text": "历史原文"}}, getter)
        self.assertEqual(packet["answer_items"], [{"n": "原文", "text": "历史原文", "refs": []}])
        self.assertIn("无法建立依据映射", packet["preparation_notes"][0])

    def test_original_item_evidence_requires_existing_final_item(self):
        p, j = fixture()
        p["answer_items"][0]["n"] = "原文"
        p["completeness_item_ids"] = ["原文"]
        p["faithfulness_item_ids"] = []
        p["skip"]["faithfulness"] = True
        j["completeness"][0]["answer_items"] = ["原文"]
        j["faithfulness"] = []
        self.assertEqual(verify(p, j)["completeness"][0]["verdict"], "覆盖")
        for missing in ("answer_items", "completeness_item_ids"):
            incomplete = copy.deepcopy(p)
            incomplete[missing] = []
            checked = verify(incomplete, j)
            self.assertTrue(checked["valid"])
            self.assertEqual(checked["completeness"][0]["verdict"], "未覆盖")

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "eval/results/LLM评分输入_agent_eval_raw_20261020_1549_20261024_165741.jsonl").is_file(), "公开仓库不含历史评测档案")
    def test_legacy_archived_packet_and_meta_rebuild_byte_for_byte(self):
        # 该历史存档生成于项目开发者 11/29 确认内部库 13 处笔误勘误之前，第 16 条所引 D09.C.4.2.1 当时为“增加2mo”；
        # 仅在本测试内把该条恢复为历史写法后再做完整逐字节及元数据校验，不改动冻结档案或评分生成工具。
        root = prepare.ROOT
        archive = root / "eval/results/LLM评分输入_agent_eval_raw_20261020_1549_20261024_165741.jsonl"
        orig_get_clause = prepare.get_clause
        orig_make_packet = prepare.make_packet
        restored = {"count": 0}

        def legacy_get_clause(code, cid):
            res = orig_get_clause(code, cid)
            if isinstance(res, dict) and res.get("record_id") == "D09.C.4.2.1":
                text = res.get("text", "")
                self.assertEqual(text.count("增加2m。"), 1)
                res = {**res, "text": text.replace("增加2m。", "增加2mo", 1)}
                restored["count"] += 1
            return res

        def legacy_make_packet(q, rec, getter=orig_get_clause, **kw):
            return orig_make_packet(q, rec, getter=legacy_get_clause, **kw)

        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "重建.jsonl"
            argv = ["prepare", "--legacy", "--sheet", str(root / "eval/results/LLM评分人工标注表_20261023_1812.xlsx"),
                    "--devset", str(root / "tests/devset/devset_v2.0.json"),
                    "--raw", str(root / "eval/results/agent_eval_raw_20261020_1549.jsonl"), "--output", str(output)]
            with patch("sys.argv", argv), patch.object(prepare, "make_packet", side_effect=legacy_make_packet), redirect_stdout(io.StringIO()):
                prepare.main()
            self.assertEqual(restored["count"], 1)
            self.assertEqual(output.read_bytes(), archive.read_bytes())
            self.assertEqual(output.with_suffix(".meta.json").read_bytes(), archive.with_suffix(".meta.json").read_bytes())

    def test_score_and_agree_cli_accept_v11_through_v13_and_reject_mismatch(self):
        from openpyxl import Workbook
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            sheet = directory / "合成人工表.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "要点完整性"
            ws.append(["题号", "要点序号", "参考要点", "对应回答条目编号", "判定【填写】"])
            ws.append(["Q合成", 1, "宽度下限", "全文", "覆盖"])
            wf = wb.create_sheet("忠实度")
            wf.append(["题号", "条目编号", "回答条目", "判定【填写】"])
            wb.save(sheet)
            for version in prepare.SUPPORTED_VERSIONS:
                with self.subTest(version=version):
                    folder = directory / version
                    folder.mkdir()
                    p, j = fixture()
                    p["answer_items"][0]["n"] = "原文"
                    p["completeness_item_ids"] = ["原文"]
                    p["faithfulness_item_ids"] = []
                    p["skip"]["faithfulness"] = True
                    j["completeness"][0]["answer_items"] = ["原文"]
                    j.update(standard_version=version, faithfulness=[])
                    packet, judgments = folder / "输入.jsonl", folder / "判定.jsonl"
                    prepare.write_jsonl(packet, [p])
                    prepare.write_jsonl(judgments, [j])
                    meta = {"standard_version": version, "input_sha256": digest(packet), "raw": "合成.jsonl"}
                    packet.with_suffix(".meta.json").write_text(json.dumps(meta), encoding="utf-8")
                    with patch("sys.argv", ["score", "--input", str(packet), "--judgments", str(judgments), "--output-dir", str(folder)]), redirect_stdout(io.StringIO()):
                        score_module.main()
                    checked = next(folder.glob("LLM评分核对_*.jsonl"))
                    args = ["agree", "--checked", str(checked), "--sheet", str(sheet), "--input", str(packet), "--output-dir", str(folder)]
                    with patch("sys.argv", args), redirect_stdout(io.StringIO()):
                        agree.main()
                    agreement = json.loads(next(folder.glob("LLM评分一致性_*.json")).read_text(encoding="utf-8"))
                    self.assertEqual(agreement["completeness"]["comparable_rows"], 1)
                    self.assertEqual(agreement["completeness"]["agree_rows"], 1)
                    # 人工“全文”是证据栏写法，比对只使用要点序号与档位。
                    meta["standard_version"] = "评分标准 v1.2" if version == VERSION else VERSION
                    packet.with_suffix(".meta.json").write_text(json.dumps(meta), encoding="utf-8")
                    with patch("sys.argv", args), self.assertRaisesRegex(ValueError, "版本"):
                        agree.main()
                    self.assertFalse(verify(p, j, meta["standard_version"])["valid"])

    def test_exclude_known_inline_templates_keep_claim(self):
        text = "1. 宽度不应小于1.20m。 [c1]（依据为你上传的文件，未经校对，请核对原文）（待验证：部分依据未通过校对；待验证：要点中的数值未见于条文的非表格文字，请对照附图核对）"
        self.assertEqual(split_items(text), [{"n": 1, "text": "宽度不应小于1.20m。", "refs": ["c1"]}])

    def test_legacy_keeps_original_template_behavior(self):
        text = "1. 保留 [c1]（依据为你上传的文件，未经校对，请核对原文）"
        self.assertIn("未经校对", split_items(text, legacy=True)[0]["text"])
        self.assertNotIn("未经校对", split_items(text)[0]["text"])

    def test_dynamic_template_fields_never_quote(self):
        result = {"citations": [{"verification_warning": "本条识别结果与校对版的数值或用词不一致，请对照 PDF 第 40,41 页核对", "quote": "必须保留的陈述"}], "library_notice": "示例库固定提示"}
        templates = template_texts(result)
        self.assertNotIn("必须保留的陈述", templates)
        self.assertEqual(split_items("1. 必须保留的陈述 [c1]（示例库固定提示）", templates)[0]["text"], "必须保留的陈述")

    def test_warning_and_unavailable_without_structured_fields(self):
        text = "本条识别结果与校对版的数值或用词不一致，请对照 PDF 第 40,41 页核对\n本地规范库未包含《合成规范》（GB 12345），原文请查阅该规范\n1. 原陈述 [c1]"
        self.assertEqual(clean_templates(text).strip(), "1. 原陈述 [c1]")

    def test_modern_devset_raw(self):
        packet = make_packet({"id": "Q合成", "question": "问题", "answer_points": []},
                             {"tool": "regulation_qa", "mode": "FULL", "result": {"answer": "1. 宽度 [c1]", "citations": [{"citation_id": "c1", "standard_code": "GB12345", "clause_id": "1.2.3"}]}}, getter)
        self.assertEqual(packet["faithfulness_item_ids"], [1])
        self.assertTrue(packet["clauses"]["c1"]["found"])

    def test_modern_multiturn_results_are_isolated(self):
        result = {"answer": "1. 宽度 [c1]", "citations": [{"citation_id": "c1", "standard_code": "GB12345", "clause_id": "1.2.3"}]}
        packet = make_packet({"id": "Q合成"}, {"turns": [{"tool": "regulation_qa", "result": result}, {"tool": "regulation_qa", "result": result}]}, getter)
        self.assertEqual(packet["completeness_item_ids"], ["2-1"])
        self.assertEqual(set(packet["clauses"]), {"1-c1", "2-c1"})

    def test_empty_answer_does_not_fallback_to_outer_answer(self):
        packet = make_packet({"id": "Q合成"}, {"answer": "1. 不得借用 [c1]", "result": {"answer": ""}}, getter)
        self.assertEqual(packet["answer_items"], [])

    def test_private_citation_cannot_use_official_homonym(self):
        def forbidden(*_):
            raise AssertionError("不得借用官方原文")
        packet = make_packet({"id": "Q合成"}, {"result": {"answer": "1. 内容 [c1]", "citations": [{"citation_id": "c1", "tier": "personal", "standard_code": "GB12345", "clause_id": "1.2.3"}]}}, forbidden)
        self.assertFalse(packet["clauses"]["c1"]["found"])

    def test_read_boundary_before_io(self):
        with self.assertRaisesRegex(ValueError, "禁止"):
            check_paths(Path("testset") / "不存在.json")

    def test_legacy_judgment_version_and_explicit_version_check(self):
        p, j = fixture()
        j["standard_version"] = LEGACY_VERSION
        self.assertTrue(verify(p, j)["valid"])
        self.assertFalse(verify(p, j, VERSION)["valid"])
        self.assertEqual(score([p], [j], LEGACY_VERSION)[0]["faithfulness"], 1)


class NumericTests(unittest.TestCase):
    def test_changed_value_fails(self):
        p, _ = fixture()
        p["answer_items"][0]["text"] = "宽度1.40m"
        self.assertEqual(numeric.check_packet(p, None)[0]["extra_tokens"], ["1.40"])

    def test_original_value_passes(self):
        p, _ = fixture()
        self.assertEqual(numeric.check_packet(p, None)[0]["status"], "通过")

    def test_clause_number_not_false_alarm(self):
        p, _ = fixture()
        p["answer_items"][0]["text"] = "第 1.2.3 条宽度1.20m"
        self.assertEqual(numeric.check_packet(p, None)[0]["status"], "通过")

    def test_multiple_citations_union(self):
        p, _ = fixture()
        p["clauses"]["c2"] = {"found": True, "text": "高2.50m", "clause_id": "2.0.1"}
        p["answer_items"][0].update(text="宽1.20m、高2.50m", refs=["c1", "c2"])
        self.assertEqual(numeric.check_packet(p, None)[0]["status"], "通过")

    def test_missing_one_source_is_unknown(self):
        p, _ = fixture()
        p["answer_items"][0]["refs"].append("c2")
        self.assertEqual(numeric.check_packet(p, None)[0]["status"], "无法核对")

    def test_getter_failure_is_unknown(self):
        p, _ = fixture()
        def fail(*_):
            raise RuntimeError("取不到")
        self.assertEqual(numeric.check_packet(p, fail)[0]["status"], "无法核对")

    def test_arabic_only_reuses_recipe_comparators(self):
        self.assertEqual(numeric.numeric_tokens("甲类、三层、不宜、≥1.20、≤2、±3%、5‰"), {"≥1.20", "≤2", "±3%", "5‰"})

    def test_summary_denominator_includes_unknown(self):
        p1, _ = fixture("Q1")
        p2, _ = fixture("Q2")
        p2["clauses"]["c1"]["found"] = False
        result = numeric.check([p1, p2], None)
        self.assertEqual((result["passed_items"], result["participating_items"], result["unverifiable_items"], result["ratio"]), (1, 2, 1, .5))


class InjectTests(unittest.TestCase):
    def test_numeric_skips_q002_style_list_markers(self):
        for separator in ("；", ";", "。", ".", "\n"):
            for marker in (".", "、", "．"):
                text = f"1{marker} 达到设计工作年限{separator} 2{marker} 改建"
                self.assertIsNone(inject.mutate(text, [{"text": text}], "改数值"), text)

    def test_numeric_skips_markers_but_changes_real_limit(self):
        text = "1. 达到设计工作年限；2、改建；3. 宽度不应小于1.10m。"
        after, evidence = inject.mutate(text, [{"text": text}], "改数值")
        self.assertTrue(after.startswith("1. 达到设计工作年限；2、改建；3. 宽度不应小于"))
        self.assertEqual(evidence["before_fragment"], "1.10")

    def test_numeric_skips_clause_item_and_nonlimit_labels(self):
        for text in ("第 2 款规定。", "第 5.3.3 条第 2 款规定。", "依据GB 50096-2011。", "见表5.3.3。", "方案编号123。"):
            self.assertIsNone(inject.mutate(text, [{"text": text}], "改数值"), text)
        text = "第 2 款规定宽度1.10m。"
        after, evidence = inject.mutate(text, [{"text": text}], "改数值")
        self.assertTrue(after.startswith("第 2 款规定宽度"))
        self.assertEqual(evidence["before_fragment"], "1.10")

    def test_numeric_retains_units_comparators_percent_and_limit_words(self):
        for text in ("宽度1.10m", "宽度1100mm", "面积5m²", "比例20%", "系数≥2", "人数至少2", "不应大于3", "耐火时间2h"):
            with self.subTest(text=text):
                self.assertIsNotNone(inject.mutate(text, [{"text": text}], "改数值"))

    def test_each_mutation_and_confirmation(self):
        cases = {"改数值": "宽度不应小于1.10m。", "应改宜": "门应向外开启。", "不得改不宜": "门不得向内开启。",
                 "不应改应": "门不应向内开启。", "加条件": "宽度不应小于1.10m。", "改条文号": "应按第 5.3.3 条执行。"}
        for kind, text in cases.items():
            with self.subTest(kind=kind):
                clauses = [{"found": True, "text": text, "clause_id": "5.3.3"}]
                change = inject.mutate(text, clauses, kind)
                self.assertIsNotNone(change)
                after, evidence = change
                self.assertNotEqual(after, text)
                self.assertTrue(evidence["confirmation"])
                self.assertNotIn(after, text)

    def test_numeric_avoids_values_present_in_other_citation(self):
        clauses = [{"text": "宽1.10m，宽1.40m", "clause_id": "1.2.3"}]
        changed, _ = inject.mutate("宽1.10m", clauses, "改数值")
        self.assertTrue(numeric.numeric_tokens(changed) - numeric.allowed_tokens(clauses))

    def test_strength_requires_original_context_and_novel_changed_context(self):
        self.assertIsNone(inject.mutate("门应向外开启。", [{"text": "门应向外开启；门宜向外开启"}], "应改宜"))
        self.assertIsNone(inject.mutate("门应向外开启。", [{"text": "窗应设置"}], "应改宜"))

    def test_negative_should_not_modified_by_positive_rule(self):
        self.assertIsNone(inject.mutate("门不应向内开启。", [{"text": "门不应向内开启。"}], "应改宜"))

    def test_condition_avoids_existing_conditions(self):
        text = "；".join(inject.CONDITIONS)
        self.assertIsNone(inject.mutate("原陈述", [{"text": text}], "加条件"))

    def test_deterministic_default_and_unchanged_items_preserved(self):
        packets = [fixture(f"Q{i}")[0] for i in range(8)]
        before = copy.deepcopy(packets)
        result, truth = inject.inject(packets)
        self.assertEqual((result, truth), inject.inject(packets))
        self.assertEqual(truth["injected_items"], 2)
        self.assertEqual(packets, before)
        keys = {row["qid"] for row in truth["changes"]}
        for original, changed in zip(packets, result):
            self.assertEqual(original["qid"], changed["qid"])
            if original["qid"] not in keys:
                self.assertEqual(original, changed)
            self.assertEqual(set(original), set(changed))

    def test_impossible_count_is_explicit_error(self):
        p, _ = fixture()
        p["clauses"]["c1"]["found"] = False
        with self.assertRaisesRegex(ValueError, "无法确认"):
            inject.inject([p], count=1)

    def test_zero_count_no_changes(self):
        p, _ = fixture()
        result, truth = inject.inject([p], count=0)
        self.assertEqual(result, [p])
        self.assertEqual(truth["injected_items"], 0)

    def test_round_robin_covers_all_available_mutation_types(self):
        texts = ["宽度不应小于1.10m。", "门应向外开启。", "门不得向内开启。", "门不应向内开启。", "普通陈述。", "应按第 5.3.3 条执行。"]
        packets = []
        for i, text in enumerate(texts):
            p, _ = fixture(f"Q{i}")
            p["answer_items"][0]["text"] = text
            p["clauses"]["c1"].update(text=text, clause_id="5.3.3")
            packets.append(p)
        _, truth = inject.inject(packets, count=6)
        self.assertEqual({r["kind"] for r in truth["changes"]}, set(inject.KINDS))


def human_row(qid="Q合成", idx="1", verdict="覆盖", row=2, text=""):
    return {"qid": qid, "id": idx, "verdict": verdict, "row": row, "sheet": "合成", "text": text}


class AgreementTests(unittest.TestCase):
    def test_read_merged_qid_only_without_modifying_workbook(self):
        from openpyxl import Workbook
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "合成.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "要点完整性"
            ws.append(["题号", "要点序号", "参考要点", "判定【填写】"])
            ws.append(["Q001", 1, "第一点", "覆盖"])
            ws.append([None, 2, "第二点", "未覆盖"])
            ws.merge_cells("A2:A3")
            ws.append([None, 3, "不继承", "覆盖"])
            wf = wb.create_sheet("忠实度")
            wf.append(["题号", "条目编号", "回答条目", "判定【填写】"])
            wf.append(["Q001", "2-1", "内容", "支持"])
            wb.save(path)
            before = digest(path)
            result = agree.read_human(path)
            self.assertEqual([r["qid"] for r in result["completeness"]], ["Q001", "Q001", ""])
            self.assertEqual(digest(path), before)

    def test_normalize_identifiers(self):
        for value in [1, 1.0, "01", "1.0"]:
            self.assertEqual(agree.identifier(value), "1")
        for value in ["2-1", "第2轮第1条", "2轮-1"]:
            self.assertEqual(agree.identifier(value), "2-1")

    def test_kappa_and_matrix_known_values(self):
        pairs = [{"human": "覆盖", "judge": "覆盖"}, {"human": "未覆盖", "judge": "未覆盖"},
                 {"human": "覆盖", "judge": "未覆盖"}, {"human": "未覆盖", "judge": "覆盖"}]
        result = agree.metrics(pairs, agree.LABELS["completeness"])
        self.assertEqual(result["agreement"], .5)
        self.assertEqual(result["kappa"], 0)
        self.assertEqual(sum(sum(r.values()) for r in result["confusion_matrix"].values()), 4)

    def test_degenerate_kappa_not_reported_as_one(self):
        result = agree.metrics([{"human": "支持", "judge": "支持"}], agree.LABELS["faithfulness"])
        self.assertIsNone(result["kappa"])

    def test_multiturn_plain_ids_uniquely_resolve(self):
        p, j = fixture()
        j["valid"] = True
        j["faithfulness"][0]["item"] = "2-1"
        human = {"completeness": [human_row()], "faithfulness": [human_row(verdict="支持")]}
        result = agree.compare([j], human)
        self.assertEqual(result["faithfulness"]["comparable_rows"], 1)
        self.assertEqual(result["faithfulness"]["pairs"][0]["id"], "2-1")

    def test_ambiguous_turn_not_guessed_and_text_can_disambiguate(self):
        p, j = fixture()
        j["valid"] = True
        j["faithfulness"] = [{"item": "1-1", "verdict": "支持"}, {"item": "2-1", "verdict": "不支持"}]
        human = {"completeness": [], "faithfulness": [human_row(verdict="支持", text="首轮") ]}
        self.assertEqual(agree.compare([j], human)["faithfulness"]["comparable_rows"], 0)
        p["answer_items"] = [{"n": "1-1", "text": "首轮", "refs": []}, {"n": "2-1", "text": "末轮", "refs": []}]
        self.assertEqual(agree.compare([j], human, [p])["faithfulness"]["pairs"][0]["id"], "1-1")

    def test_all_exclusions_and_unmatched_rows_are_visible(self):
        p, j = fixture()
        j["valid"] = True
        human = {"completeness": [human_row(verdict="")], "faithfulness": [human_row(idx="9", verdict="支持")]}
        result = agree.compare([j], human, [p])
        self.assertEqual(result["completeness"]["comparable_rows"], 0)
        self.assertEqual(len(result["completeness"]["excluded"]), 2)
        self.assertEqual(len(result["faithfulness"]["excluded"]), 2)

    def test_duplicate_human_rows_not_silently_collapsed(self):
        p, j = fixture()
        j["valid"] = True
        human = {"completeness": [human_row(), human_row(row=3)], "faithfulness": []}
        result = agree.compare([j], human)
        self.assertEqual(result["completeness"]["comparable_rows"], 0)
        self.assertEqual(len(result["completeness"]["excluded"]), 3)

    def test_unchecked_question_is_excluded(self):
        _, j = fixture()
        human = {"completeness": [human_row()], "faithfulness": []}
        result = agree.compare([j], human)
        self.assertEqual(result["completeness"]["comparable_rows"], 0)

    def test_injection_missing_scores_remain_in_detection_denominator(self):
        truth = {"changes": [{"qid": "Q1", "item": 1, "numeric_or_time": True}, {"qid": "Q2", "item": 1, "numeric_or_time": False}]}
        result = agree.compare_injected([{"qid": "Q1", "valid": True, "faithfulness": [{"item": 1, "verdict": "部分支持"}]}], truth)
        self.assertEqual(result["detection_rate"], .5)
        self.assertEqual(len(result["missing"]), 1)
        self.assertTrue(result["unchanged_note"])

    def test_unchanged_item_judgment_change_reported(self):
        baseline = [{"qid": "Q1", "valid": True, "faithfulness": [{"item": 1, "verdict": "支持"}, {"item": 2, "verdict": "支持"}]}]
        changed = copy.deepcopy(baseline)
        changed[0]["faithfulness"][1]["verdict"] = "不支持"
        result = agree.compare_injected(changed, {"changes": [{"qid": "Q1", "item": 1, "numeric_or_time": True}]}, baseline)
        self.assertEqual(result["numeric_or_time_supported"], 1)
        self.assertEqual(result["unchanged_items"], [{"qid": "Q1", "item": "2", "before": "支持", "after": "不支持", "changed": True, "reason": ""}])

    def test_original_human_labels_do_not_score_injected_statements(self):
        p, j = fixture()
        j["valid"] = True
        human = {"completeness": [human_row()], "faithfulness": [human_row(verdict="支持")]}
        result = agree.compare([j], human, [p], {"changes": [{"qid": p["qid"], "item": 1}]})
        for dimension in agree.LABELS:
            self.assertEqual(result[dimension]["comparable_rows"], 0)
            self.assertIn("造错", result[dimension]["excluded"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
