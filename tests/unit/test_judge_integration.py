"""本机路径和离线评分汇总；仅用虚构题目，模型与规范原文均用替身。"""
import contextlib
import copy
import io
import json
import os
import sqlite3
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eval.llm_judge import prepare, score, numeric, summary
from scripts import run_eval


def synthetic(qid="虚构题号甲"):
    packet = {"qid": qid, "question": "虚构问题甲不得交回", "skip": {"completeness": False, "faithfulness": False, "reason": ""},
              "points": [{"idx": 1, "text": "虚构要点甲", "basis_record_ids": ["D01.C.1.2.3"]}],
              "answer_items": [{"n": 1, "text": "虚构宽度1.20m。", "refs": ["c1"]}],
              "completeness_item_ids": [1], "faithfulness_item_ids": [1],
              "clauses": {"c1": {"found": True, "record_id": "D01.C.1.2.3", "text": "虚构宽度1.20m。", "clause_id": "1.2.3"}},
              "acceptable_citations": []}
    judgment = {"qid": qid, "standard_version": prepare.VERSION, "judge": "虚构AI 编程助手（虚构模型）",
                "completeness": [{"idx": 1, "verdict": "覆盖", "answer_items": [1], "reason": "虚构理由"}],
                "faithfulness": [{"item": 1, "verdict": "支持", "quote": "虚构宽度1.20m。", "involves_number": True,
                                  "involves_time": False, "reason": ""}]}
    return packet, judgment


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_files(self, name="一次", partial=False, test=False, no_faith=False):
        packet, judgment = synthetic()
        if partial:
            judgment["completeness"][0]["verdict"] = "部分覆盖"
            judgment["faithfulness"][0]["verdict"] = "部分支持"
            judgment["faithfulness"][0]["reason"] = "虚构差异理由"
        if no_faith:
            packet["skip"]["faithfulness"] = True
            judgment["faithfulness"] = []
        inp, checked, scores, numbers = [self.root / (name + s) for s in (".jsonl", "核对.jsonl", "汇总.json", "数值.json")]
        prepare.write_jsonl(inp, [packet])
        meta = {"standard_version": prepare.VERSION, "input_sha256": prepare.digest(inp), "devset_sha256": "虚构题库哈希",
                "set_kind": "test" if test else "dev"}
        self.write(inp.with_suffix(".meta.json"), meta)
        values, rows = score.score([packet], [judgment], prepare.VERSION)
        prepare.write_jsonl(checked, rows)
        self.write(scores, {"metadata": {**meta, "checked_sha256": prepare.digest(checked), "judge": judgment["judge"]}, "metrics": values})
        result = numeric.check([packet], None)
        result["metadata"] = {**meta, "source": "输入包 get_clause 快照"}
        self.write(numbers, result)
        return inp, checked, scores, numbers

    def test_local_and_docker_defaults(self):
        with mock.patch.dict(os.environ, {"EVAL_RESULTS_DIR": "", "EVAL_DB": ""}), mock.patch.object(run_eval, "in_docker", return_value=False):
            result, db = run_eval.default_paths()
            self.assertEqual(result, run_eval.ROOT.parent / "建筑Agent-评测结果")
            self.assertEqual(db, result / "eval.db")
        with mock.patch.dict(os.environ, {"EVAL_RESULTS_DIR": "", "EVAL_DB": ""}), mock.patch.object(run_eval, "in_docker", return_value=True):
            self.assertEqual(tuple(map(str, run_eval.default_paths())), tuple(map(str, (Path('/data/eval_results'), Path('/data/eval/eval.db')))))

    def test_env_and_cli_precedence(self):
        with mock.patch.dict(os.environ, {"EVAL_RESULTS_DIR": str(self.root), "EVAL_DB": str(self.root / "评测.db")}):
            args = run_eval.parse_args(["--set", "dev", "--results-dir", str(self.root / "指定"), "--db", str(self.root / "指定.db")])
            self.assertEqual(args.results_dir, str(self.root / "指定"))
            self.assertEqual(args.db, str(self.root / "指定.db"))

    def test_protection_precedes_read_and_database(self):
        for flag, value in (("--file", run_eval.ROOT / "虚构题库.json"), ("--results-dir", run_eval.ROOT / "产物"), ("--db", run_eval.ROOT / "评测.db"),
                            ("--resume", run_eval.ROOT / "断点")):
            args = {"--file": str(self.root / "虚构输入.json"), "--results-dir": str(self.root), "--db": str(self.root / "库.db")}
            args[flag] = str(value)
            with mock.patch.object(run_eval, "isolate") as isolate, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run_eval.main(["--set", "test", *[s for item in args.items() for s in item]])
            isolate.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 路径语义")
    def test_windows_case_and_parent_traversal(self):
        for path in (str(run_eval.ROOT).upper() + "\\子目录\\..\\题目.json", str(run_eval.ROOT / ".." / run_eval.ROOT.name / "题目.json")):
            with self.assertRaises(ValueError):
                run_eval.protect_test_paths(path)
        run_eval.protect_test_paths(str(run_eval.ROOT) + "-外部\\题目.json")

    def test_test_mode_path_gate(self):
        with self.assertRaises(ValueError):
            prepare.check_paths(prepare.ROOT / "虚构题目.json", test_set=True)
        with self.assertRaises(ValueError):
            prepare.check_paths(self.root / "testset" / "虚构.json")
        prepare.check_paths(self.root / "testset" / "虚构.json", test_set=True)

    def test_raw_formats_and_runs(self):
        rec = {"id": "虚构甲", "result": {"answer": "虚构"}}
        self.assertEqual(prepare.select_raw([rec]), ({"虚构甲": rec}, None))
        wrapper = [{"run": r, "id": rec["id"], "rec": rec} for r in ("qa", "agent1", "agent2")]
        self.assertEqual(prepare.select_raw(wrapper, "agent2"), ({"虚构甲": rec}, "agent2"))
        for rows, run in ((wrapper, None), ([rec, rec], None), (wrapper, "agent3"), ([rec], "agent1"), ([], None)):
            with self.assertRaises(ValueError):
                prepare.select_raw(rows, run)

    def test_two_runs_average_and_denominators(self):
        first, second = self.run_files(), self.run_files("二次", partial=True)
        result = summary.summarize([first, second])
        self.assertEqual(result["average"]["accuracy"], .75)
        self.assertEqual(result["average"]["faithfulness_strict"], .5)
        self.assertEqual(result["average"]["faithfulness_wide"], .75)
        self.assertEqual(result["runs"][0]["metrics"]["basis_correct"], summary.metric(1, 1, 1))
        self.assertIn("details", result)

    def test_average_is_not_pooled(self):
        first, second = self.run_files(), self.run_files("二次", partial=True)
        # 第二次增加一个未覆盖要点，证明按运行比例平均而非合并要点。
        packets = prepare.read_jsonl(second[0])
        packets[0]["points"].append({"idx": 2, "text": "虚构第二要点", "basis_record_ids": []})
        _, judgment = synthetic()
        judgment["completeness"] += [{"idx": 2, "verdict": "未覆盖", "answer_items": [], "reason": "虚构"}]
        second[0].unlink()
        prepare.write_jsonl(second[0], packets)
        values, checked = score.score(packets, [judgment], prepare.VERSION)
        second[1].unlink()
        prepare.write_jsonl(second[1], checked)
        meta = json.loads(second[0].with_suffix(".meta.json").read_text(encoding="utf-8"))
        meta["input_sha256"] = prepare.digest(second[0])
        self.write(second[0].with_suffix(".meta.json"), meta)
        self.write(second[2], {"metadata": {**meta, "checked_sha256": prepare.digest(second[1]), "judge": judgment["judge"]}, "metrics": values})
        numbers = numeric.check(packets, None)
        numbers["metadata"] = {**meta, "source": "输入包 get_clause 快照"}
        self.write(second[3], numbers)
        self.assertEqual(summary.summarize([first, second])["average"]["accuracy"], .75)

    def test_aggregate_cli_no_question_or_identifier_leak(self):
        files = self.run_files(test=True)
        dest = self.root / "交回"
        args = [s for flag, p in zip(("--input", "--checked", "--scores", "--numeric"), files) for s in (flag, str(p))]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(summary.main([*args, "--aggregate-only", "--output-dir", str(dest)]), 0)
        text = stdout.getvalue() + "".join(p.read_text(encoding="utf-8") for p in dest.iterdir())
        for word in ("虚构题号甲", "虚构问题甲不得交回", "虚构要点甲", "虚构宽度", "虚构理由", "qid", "details"):
            self.assertNotIn(word, text)
        self.assertIn("虚构AI 编程助手（虚构模型）", text)

    def test_aggregate_output_must_be_external(self):
        files = self.run_files(test=True)
        args = [s for flag, p in zip(("--input", "--checked", "--scores", "--numeric"), files) for s in (flag, str(p))]
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            summary.main([*args, "--aggregate-only", "--output-dir", str(prepare.ROOT / "虚构产物")])

    def test_test_packet_requires_aggregate(self):
        with self.assertRaises(ValueError):
            summary.summarize([self.run_files(test=True)])

    def test_hash_and_version_mismatch(self):
        for key in ("standard_version", "input_sha256", "checked_sha256"):
            files = self.run_files(key)
            data = json.loads(files[2].read_text(encoding="utf-8"))
            data["metadata"][key] = "不一致"
            self.write(files[2], data)
            with self.assertRaises(ValueError):
                summary.summarize([files])

    def test_mismatched_numeric_and_score_metrics(self):
        for name in ("数值", "得分"):
            files = self.run_files(name)
            target = files[3] if name == "数值" else files[2]
            data = json.loads(target.read_text(encoding="utf-8"))
            if name == "数值":
                data["metadata"]["input_sha256"] = "不一致"
            else:
                data["metrics"]["completeness"] = 0
            self.write(target, data)
            with self.assertRaises(ValueError):
                summary.summarize([files])

    def test_versions_differ_across_runs(self):
        first, second = self.run_files(), self.run_files("二次")
        for path in (second[0].with_suffix(".meta.json"), second[2], second[3]):
            data = json.loads(path.read_text(encoding="utf-8"))
            target = data.get("metadata", data)
            target["standard_version"] = "评分标准 v1.2"
            self.write(path, data)
        # 核对文件版本不同也须报错，不能把两个版本混进平均。
        with self.assertRaises(ValueError):
            summary.summarize([first, second])

    def test_zero_denominator_not_treated_as_full_score(self):
        result = summary.summarize([self.run_files(no_faith=True)])
        self.assertIsNone(result["average"]["faithfulness_strict"])
        self.assertIsNone(result["average"]["numeric"])

    def test_invalid_run_refused(self):
        files = self.run_files()
        values, checked = score.score([synthetic()[0]], [], prepare.VERSION)
        files[1].unlink()
        prepare.write_jsonl(files[1], checked)
        data = json.loads(files[2].read_text(encoding="utf-8"))
        data["metrics"] = values
        data["metadata"]["checked_sha256"] = prepare.digest(files[1])
        self.write(files[2], data)
        with self.assertRaises(ValueError):
            summary.summarize([files])

    def test_cli_chain_run_eval_raw_with_fake_clause(self):
        raw, question = self.root / "raw.jsonl", self.root / "虚构题库.json"
        self.write(question, {"questions": [{"id": "虚构题号甲", "question": "虚构问题甲不得交回",
                   "answer_points": [{"要点": "虚构要点甲", "依据": [{"记录ID": "D01.C.1.2.3"}]}]}]})
        rec = {"id": "虚构题号甲", "tool": "regulation_qa", "mode": "FULL", "result": {
            "answer": "1. 虚构宽度1.20m。 [c1]", "citations": [{"citation_id": "c1", "standard_code": "虚构编号", "clause_id": "1.2.3"}]}}
        prepare.write_jsonl(raw, [{"id": rec["id"], "run": "agent1", "time": "虚构时间", "rec": rec}])
        packet = self.root / "输入.jsonl"
        original = prepare.make_packet
        getter = lambda *_: {"status": "找到", "record_id": "D01.C.1.2.3", "text": "虚构宽度1.20m。"}
        def cli(module, args):
            with mock.patch.object(sys, "argv", ["虚构命令", *args]), contextlib.redirect_stdout(io.StringIO()):
                module.main()
        with mock.patch.object(prepare, "make_packet", side_effect=lambda q, r, **kw: original(q, r, getter, **kw)):
            cli(prepare, ["--raw", str(raw), "--devset", str(question), "--run", "agent1", "--output", str(packet), "--test-set"])
        verdict = self.root / "判定.jsonl"
        prepare.write_jsonl(verdict, [synthetic()[1]])
        cli(score, ["--input", str(packet), "--judgments", str(verdict), "--output-dir", str(self.root), "--test-set"])
        cli(numeric, ["--input", str(packet), "--snapshot", "--output-dir", str(self.root), "--test-set"])
        files = (packet, next(self.root.glob("LLM评分核对_*.jsonl")), next(self.root.glob("LLM评分汇总_*.json")), next(self.root.glob("LLM评分数值忠实_*.json")))
        result = summary.summarize([files], aggregate_only=True)
        self.assertEqual(result["average"]["accuracy"], 1)
        self.assertEqual(result["average"]["numeric"], 1)

    def test_resume_rejects_repo_set_file_before_reading_it(self):
        out = self.root / "断点"
        out.mkdir()
        self.write(out / "state.json", {"set_kind": "test", "set_file": str(run_eval.ROOT / "虚构不能读取.json")})
        with mock.patch.object(run_eval, "isolate") as isolate, mock.patch.object(run_eval, "sha256") as sha, contextlib.redirect_stdout(io.StringIO()):
            code = run_eval.main(["--set", "test", "--resume", str(out), "--results-dir", str(self.root), "--db", str(self.root / "库.db")])
        self.assertEqual(code, 2)
        isolate.assert_not_called()
        sha.assert_not_called()

    def test_aggregate_failure_sanitized(self):
        files = self.run_files(test=True)
        files[2].write_text('{"虚构题号甲": 无效JSON}', encoding="utf-8")
        args = [s for flag, p in zip(("--input", "--checked", "--scores", "--numeric"), files) for s in (flag, str(p))]
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            summary.main([*args, "--aggregate-only", "--output-dir", str(self.root / "交回")])
        self.assertNotIn("虚构题号甲", stderr.getvalue())

    def test_library_source_record_has_no_path(self):
        # 沿用端到端测试的替身；验证报告保存健康检查同名来源与本数。
        from tests.unit.test_run_eval import Env
        case = Env()
        case.setUp()
        try:
            source = {"source": "本地生成", "books_total": 13, "books_ready": 12, "本机私密路径": "不得进入报告"}
            with mock.patch("retrieval.library.get_library", return_value=mock.Mock(regulations=source)), contextlib.redirect_stdout(io.StringIO()):
                code = case.run_main(case.args("--set", "test", "--file", str(case.fake), "--only", "qa", "--yes"))
            self.assertEqual(code, 0)
            out = next(case.results.glob("*_test"))
            data = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(data["regulations"], {k: source[k] for k in ("source", "books_total", "books_ready")})
            text = (out / "结论.md").read_text(encoding="utf-8")
            self.assertIn("已就绪 12/13", text)
            self.assertNotIn("不得进入报告", text)
        finally:
            case.doCleanups()

    def test_online_database_uri_and_close_after_failure(self):
        path = self.root / "中文 #数据库.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE turns (created_at REAL)")
            db.execute("INSERT INTO turns VALUES (?)", (time.time(),))
            db.commit()
        self.assertEqual(run_eval.online_recent_turns(path), 1)
        connection = mock.Mock()
        connection.execute.side_effect = sqlite3.OperationalError("虚构失败")
        with mock.patch.object(sqlite3, "connect", return_value=connection):
            self.assertEqual(run_eval.online_recent_turns(path), 0)
        connection.close.assert_called_once()

    def test_duplicate_run_refused(self):
        files = self.run_files()
        with self.assertRaises(ValueError):
            summary.summarize([files, files])


if __name__ == "__main__":
    unittest.main()
