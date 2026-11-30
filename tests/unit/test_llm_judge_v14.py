"""v1.4 只测条目范围、引用隔离与数值标签，不执行真实评分。"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from eval.llm_judge import prepare, numeric, score
from tests.unit.test_llm_judge import fixture, getter

Q = {"id": "Q合成", "answer_points": []}
C = {"citation_id": "c1", "standard_code": "GB 12345-2020", "clause_id": "1.2.3"}


class V14Tests(unittest.TestCase):
    def test_notice_lines_and_basis(self):
        answer = "1. 正文 [c1]\n【废止提示】\n- GB 12345-2020 第 1.2.3 条已废止，现行条文为 GB 54321-2025 第 4.5.6 条。\n- GB 12345-2020 第 2.3.4 条已废止。\n  附表截图：x.png\n【规范依据】忽略"
        p = prepare.make_packet(Q, {"tool": "regulation_qa", "result": {"answer": answer, "citations": [C]}}, getter)
        self.assertEqual(p["completeness_item_ids"], [1, "废止-1", "废止-2"])
        self.assertEqual(p["faithfulness_item_ids"], [1])
        refs = p["answer_items"][1]["refs"]
        self.assertEqual({p["clauses"][r]["record_id"] for r in refs}, {"D01.C.1.2.3", "D01.C.4.5.6"})

    def test_deprecated_unumbered_explanation(self):
        p = prepare.make_packet(Q, {"mode": "DEPRECATED", "result": {"answer": "【回答】\n整本规范已废止，不作现行依据。"}}, getter)
        self.assertEqual(p["answer_items"][0]["text"], "整本规范已废止，不作现行依据。")
        self.assertEqual(p["faithfulness_item_ids"], [])

    def test_get_clause_replacement_mapping(self):
        r = {"tool": "get_clause", "result": {"status": "找到", "text": "旧正文", **{k: C[k] for k in ("standard_code", "clause_id")},
             "deprecation": {"deprecated": True, "scope": "全条", "basis": "GB 54321-2025", "date": "2025-05-01"},
             "replacements": [{"standard_code": "GB 54321-2025", "clause_id": "4.5.6", "text": "展示正文"}]}}
        p = prepare.make_packet(Q, r, getter)
        self.assertEqual(p["completeness_item_ids"], ["原文", "废止-1", "替代原文-1"])
        self.assertEqual(p["answer_items"][-1]["text"], getter("", "")["text"])
        self.assertEqual(p["clauses"][p["answer_items"][-1]["refs"][0]]["record_id"], "D01.C.4.5.6")
        self.assertEqual(p["faithfulness_item_ids"], [])

    def test_clarify_skips_only_completeness(self):
        r = {"mode": "CLARIFY", "result": {"answer": "1. 已答 [c1]"}}
        p = prepare.make_packet(Q, r, getter)
        self.assertTrue(p["skip"]["completeness"])
        self.assertIn("CLARIFY", p["skip"]["reason"])
        self.assertFalse(p["skip"]["faithfulness"])
        self.assertFalse(prepare.make_packet(Q, r, getter, standard=prepare.V13_VERSION)["skip"]["completeness"])

    def test_first_turn_citations_are_recorded(self):
        r = {"turns": [{"tool": "regulation_qa", "answer": "1. 首轮 [c1]", "citations": [C]}, {"tool": "regulation_qa"}],
             "result": {"answer": "1. 末轮 [c1]", "citations": [{**C, "clause_id": "4.5.6"}]}}
        p = prepare.make_packet(Q, r, getter)
        self.assertEqual(p["clauses"]["1-c1"]["record_id"], "D01.C.1.2.3")
        self.assertEqual(p["clauses"]["2-c1"]["record_id"], "D01.C.4.5.6")
        self.assertEqual(p["completeness_item_ids"], ["2-1"])
        self.assertFalse(prepare.make_packet(Q, r, getter, standard=prepare.V13_VERSION)["clauses"]["1-c1"]["found"])

    def test_missing_old_turn_citation_remains_unknown(self):
        r = {"turns": [{"tool": "regulation_qa", "answer": "1. 首轮 [c1]"}, {"tool": "get_clause", "standard_code": C["standard_code"], "clause_id": C["clause_id"]}], "result": {}}
        p = prepare.make_packet(Q, r, getter)
        self.assertFalse(p["clauses"]["1-c1"]["found"])

    def test_numeric_standard_identifiers(self):
        for code in ("GB 55037-2022", "GB/T 50123-2020", "JGJ 100-2015", "JGJ/T 200-2020"):
            p, _ = fixture()
            p["answer_items"][0]["text"] = code + " 第 7.3.5 条，自 2023-06-01 起，宽度不应小于1.20m。"
            self.assertEqual(numeric.check_packet(p, None)[0]["status"], "通过")
        self.assertEqual(numeric.numeric_tokens("5.4.4B 第 7.3.5 条 自2023年6月1日起 2m"), {"2"})

    def test_numeric_real_error_still_fails(self):
        p, _ = fixture()
        p["answer_items"][0]["text"] = "GB 55037-2022 第 7.3.5 条，宽度不应小于1.30m。"
        self.assertEqual(numeric.check_packet(p, None)[0]["extra_tokens"], ["1.30"])

    def test_whole_deprecated_query_has_original_and_notice(self):
        r = {"tool": "get_clause", "mode": "DEPRECATED", "result": {"status": "整本规范已废止", "text": "旧正文", "message": "整本已废止", **C}}
        p = prepare.make_packet(Q, r, lambda *_: {"status": "整本规范已废止", "text": "旧正文", "record_id": "D01.C.1.2.3"})
        self.assertEqual(p["completeness_item_ids"], ["原文", "废止-1"])
        self.assertTrue(p["clauses"]["c1"]["found"])
        self.assertTrue(p["skip"]["faithfulness"])

    def test_run_one_adds_turn_fields_without_score_change(self):
        from eval import agent_eval
        raw = {"citations": [C], "standard_code": C["standard_code"], "clause_id": C["clause_id"]}
        def chat(sid, message):
            agent_eval.core._last_raw[sid] = ("regulation_qa", raw)
            return {"answer_mode": "FULL", "answer": "1. 内容 [c1]"}
        with patch.object(agent_eval.core, "chat", side_effect=chat), patch.object(agent_eval, "tool_record", return_value={"tool": "regulation_qa"}):
            rec = agent_eval.run_one({"id": "Q合成", "dialog": ["首轮", "末轮"], "type": "合成"})
        self.assertEqual(len(rec["turns"]), 2)
        self.assertEqual(rec["turns"][0]["citations"], [C])
        self.assertEqual(rec["turns"][0]["standard_code"], C["standard_code"])
        self.assertEqual(rec["turns"][0]["clause_id"], C["clause_id"])
        self.assertEqual(rec["turns"][0]["answer"], "1. 内容 [c1]")

    def test_v13_numeric_keeps_original_tokens(self):
        # 以下哈希来自改前 origin/main ac074c8 的合成夹具输出，不随实现重写。
        def sha(value):
            return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()
        p, j = fixture()
        j["standard_version"] = prepare.V13_VERSION
        metrics, checked = score.score([p], [j], prepare.V13_VERSION)
        self.assertEqual(sha([metrics, checked]), "60ae087d53662e62582456a6417e5731469d90fc416c15b63c4187ab24b08fcc")
        meta = dict(standard_version=prepare.V13_VERSION, judge="合成", raw="raw.jsonl", input="out.jsonl", judgments="合成.jsonl", judgment_sha256="j", input_sha256="p")
        report = score.render_report([p], checked, metrics, meta)
        self.assertEqual(hashlib.sha256(report.encode()).hexdigest(), "0d3b174942a97ed20b209435a1d3838ce795c3cae2beceea9b225572712a4467")
        p["answer_items"][0]["text"] = "GB 55037-2022 第 7.3.5 条 自2023-06-01起 宽度1.20m"
        self.assertEqual(sha(numeric.check([p], None, False)), "e755ce58f3930f01ec50a266e7c8eba86b0e3fee810dc670eabc6c8894fa392a")
        self.assertEqual(numeric.numeric_tokens("GB 55037-2022", False), {"55037", "2022"})

    def test_v13_cli_rebuild_version_and_hash(self):
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d) / "raw.jsonl"
            dev = Path(d) / "dev.json"
            out = Path(d) / "out.jsonl"
            rec = {"id": Q["id"], "mode": "CLARIFY", "result": {"answer": "1. 条目 [c1]", "citations": [C]}}
            raw.write_text(json.dumps(rec), encoding="utf-8")
            dev.write_text(json.dumps({"questions": [Q]}), encoding="utf-8")
            with patch("sys.argv", ["prepare", "--raw", str(raw), "--devset", str(dev), "--standard", "v1.3", "--output", str(out)]), patch.object(prepare, "make_packet", wraps=lambda q, r, **kw: prepare_packet(q, r, getter, **kw)):
                prepare.main()
            self.assertEqual(prepare.read_jsonl(out), [prepare_packet(Q, rec, getter, standard=prepare.V13_VERSION)])
            meta = json.loads(out.with_suffix(".meta.json").read_text(encoding="utf-8"))
            self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), "9288ec25a99e2201b87b2b9004c206ca4d73dd2b9b9b6c0a402bcc638fb550cd")
            self.assertEqual(meta["standard_version"], prepare.V13_VERSION)
            self.assertEqual(meta["input_sha256"], prepare.digest(out))
            self.assertEqual(hashlib.sha256(out.with_suffix(".meta.json").read_bytes()).hexdigest(), "ea8153f57bc60a9ad83bf10c5a0f8e0af9d2603bb503545851dda43cc7b4923d")


prepare_packet = prepare.make_packet
