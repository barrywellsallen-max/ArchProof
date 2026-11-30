# -*- coding: utf-8 -*-
"""第 5.2 步：服务器端一键评测（scripts/run_eval.py、eval/evalkit.py）的单元测试。

覆盖：测试集额外字段兼容、空必须命中标注不计召回、去掉高重叠题的计算、底线项、有效性判定阈值、达标判断、
独立数据库不写线上库（含线上有人使用时的二次确认）、断点续跑，以及用仿造的 3 题小测试集跑通端到端（模型与工具用替身）。
测试数据：tests/unit/data/fake_testset_3q.json（开发侧自行编写，与真实测试集无关）。不读取 tests/testset/。
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("AGENT_DB", str(Path(tempfile.mkdtemp()) / "agent_unit_eval.db"))

from agent import core, glm, project, store, tools  # noqa: E402
from eval import devset_eval, evalkit  # noqa: E402
from retrieval.qa import pipeline  # noqa: E402
from scripts import run_eval  # noqa: E402

FAKE = Path(__file__).resolve().parent / "data" / "fake_testset_3q.json"
DEV = Path(__file__).resolve().parents[2] / "tests" / "devset" / "devset_v2.0.json"


def fake_qa(question, mode="FULL", cite="4.2.2", audit="passed"):
    """仿造的 regulation_qa 结果（字段齐全，足够 qa_record 与调度层渲染）。"""
    dep = {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""}
    return {"status": "ok", "answer_mode": mode, "route": "DIRECT_RETRIEVAL", "error": "",
            "answer": f"【简要回答】\n\n1. 楼梯梯段净宽要求。 [c1]\n\n【规范依据】\n\n[c1]《住宅项目规范》GB 55038-2025，条文 {cite}\n“原文”",
            "citations": [{"citation_id": "c1", "used": True, "standard_code": "GB 55038-2025", "standard_name": "住宅项目规范",
                           "clause_id": cite, "quote": "原文", "status": "现行有效", "mandatory": "", "page": "", "audit": audit,
                           "audit_note": "", "audit_reason": "", "deprecation": dep, "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [], "missing_aspects": [],
            "trace": {"retrieved_evidence": [{"standard_code": "GB 55038-2025", "clause_id": cite}],
                      "citation_audit": {"item_passed_count": 1, "item_pending_count": 0}, "stages_ms": {}, "tokens": 10}}


def tool_call(question):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "regulation_qa", "arguments": json.dumps({"question": question}, ensure_ascii=False)}}]}


class Env(unittest.TestCase):
    """每个用例：临时结果目录、临时线上库与评测库；结束后恢复 store / 日志目录（run_eval 会改它们）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.online = self.tmp / "online.db"
        self.evaldb = self.tmp / "eval" / "eval.db"
        self.results = self.tmp / "results"
        self.fake = self.tmp / "虚构题库.json"
        self.fake.write_bytes(FAKE.read_bytes())
        saved_db, saved_log = store.DB_PATH, pipeline.LOG_DIR
        self.addCleanup(lambda: (setattr(store, "DB_PATH", saved_db), setattr(pipeline, "LOG_DIR", saved_log)))
        p = mock.patch.dict(os.environ, {"AGENT_DB": str(self.online)})
        p.start()
        self.addCleanup(p.stop)
        # 线上库：先建好表并写一轮"旧的"提问（1 小时前）
        store.DB_PATH = self.online
        store.init()
        store.get_session("online-user")
        store.add_turn("online-user", {"user_message": "线上提问", "rewritten": "", "route": "", "answer_mode": "CHAT", "answer": "a",
                                       "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}})
        with sqlite3.connect(self.online) as c:
            c.execute("UPDATE turns SET created_at = ?", (time.time() - 3600,))
        self.online_count = self.count(self.online)

    @staticmethod
    def count(db):
        with sqlite3.connect(db) as c:
            return c.execute("SELECT COUNT(*) FROM turns").fetchone()[0]

    def args(self, *extra):
        return ["--results-dir", str(self.results), "--db", str(self.evaldb), *extra]

    def model_patches(self):
        def chat(messages, **kw):
            text = messages[-1]["content"]
            return tool_call(text.split("【用户本轮消息】\n")[-1]), {"total_tokens": 5}, 1

        def extract(message, current, deadline=None, timeout=15):
            return ({"建筑类型": "住宅", "层数": 18} if "18层" in message else {}), {"ms": 1, "tokens": 1, "error": ""}
        return [mock.patch.object(glm, "chat", side_effect=chat),
                mock.patch.object(project, "extract", side_effect=extract),
                mock.patch.object(tools, "execute", side_effect=lambda name, args, *a, **k: fake_qa(args.get("question", ""))),
                mock.patch.object(devset_eval, "regulation_qa", side_effect=lambda q, **k: fake_qa(q))]

    def run_main(self, argv, input_fn=lambda p: "y", runner=None):
        ps = self.model_patches()
        for p in ps:
            p.start()
        try:
            return run_eval.main(argv, input_fn=input_fn, runner=runner)
        finally:
            for p in ps:
                p.stop()


# ---------------------------------------------------------------- 题库兼容与计分

class TestSetCompat(unittest.TestCase):
    def test_extra_fields_ignored_and_defaults(self):
        meta, qs, warns = evalkit.load_set(FAKE)
        self.assertEqual([q["id"] for q in qs], ["F001", "F002", "F003"])
        self.assertTrue(any("F004" in w for w in warns))                 # 没有问题文本：跳过并给警告
        f2 = qs[1]
        self.assertIsNone(f2["dialog"])
        self.assertEqual(f2["expect_tool"], "regulation_qa")             # 缺省补默认值
        self.assertFalse(f2["involves_abolished"])
        self.assertNotIn("some_unknown_field", qs[0])                    # 未知字段忽略
        self.assertNotIn("student_original", qs[0])
        self.assertTrue(evalkit.is_high_overlap(qs[0]))
        self.assertFalse(evalkit.is_high_overlap(qs[1]))
        self.assertFalse(evalkit.is_high_overlap(qs[2]))                 # "中"不算高重叠

    @unittest.skipUnless(DEV.is_file(), '公开副本不含旧题库')
    def test_devset_loads_unchanged(self):
        meta, qs, warns = evalkit.load_set(DEV)
        self.assertEqual(len(qs), 78)
        self.assertEqual(warns, [])

    def test_empty_required_groups_no_recall(self):
        _, qs, _ = evalkit.load_set(FAKE)
        rec = devset_eval.qa_record(fake_qa(qs[1]["question"]))
        s = evalkit.score_record(qs[1], rec, agent=False)
        self.assertNotIn("recall", s)
        self.assertNotIn("cite_recall", s)
        s1 = evalkit.score_record(qs[0], devset_eval.qa_record(fake_qa(qs[0]["question"])), agent=False)
        self.assertEqual((s1["recall"], s1["cite_recall"]), (1.0, 1.0))

    def test_empty_expect_modes_not_scored(self):
        q = evalkit.normalize({"id": "X1", "question": "q"})
        s = evalkit.score_record(q, devset_eval.qa_record(fake_qa("q")), agent=False)
        self.assertIsNone(s["mode_ok"])
        self.assertIsNone(s["route_ok"])

    def test_single_turn_project_info_compared(self):
        _, qs, _ = evalkit.load_set(FAKE)
        rec = {**devset_eval.qa_record(fake_qa("q")), "agent_tool": "regulation_qa", "project_info": {"建筑类型": "住宅", "层数": 18},
               "turns": [{"route": "DIRECT_RETRIEVAL", "mode": "FULL"}]}
        self.assertTrue(evalkit.score_record(qs[1], rec, agent=True)["project_ok"])
        rec["project_info"] = {}
        self.assertFalse(evalkit.score_record(qs[1], rec, agent=True)["project_ok"])

    def test_first_turn_route_null_not_scored(self):
        _, qs, _ = evalkit.load_set(FAKE)
        rec = {**devset_eval.qa_record(fake_qa("q")), "agent_tool": "regulation_qa", "project_info": {},
               "turns": [{"route": "CLARIFY", "mode": "CLARIFY"}, {"route": "DIRECT_RETRIEVAL", "mode": "FULL"}]}
        s = evalkit.score_record(qs[2], rec, agent=True)
        self.assertNotIn("first_route_ok", s)

    def test_high_overlap_removed(self):
        rows = [{"id": "F001", "score": {"tool_ok": True, "cite_recall": 1.0}},
                {"id": "F002", "score": {"tool_ok": False}},
                {"id": "F003", "score": {"tool_ok": True, "cite_recall": 0.0}}]
        _, qs, _ = evalkit.load_set(FAKE)
        low = {q["id"] for q in qs if not evalkit.is_high_overlap(q)}
        all_m, low_m = evalkit.metrics(rows), evalkit.metrics(rows, low)
        self.assertAlmostEqual(all_m["tool_ok"]["value"], 2 / 3)
        self.assertAlmostEqual(low_m["tool_ok"]["value"], 1 / 2)
        self.assertEqual((low_m["cite_recall"]["value"], low_m["cite_recall"]["n"]), (0.0, 1))

    def test_bottom_line(self):
        ok = fake_qa("q")
        self.assertEqual(evalkit.bottom_line(ok), (0, False))
        bad = fake_qa("q", audit="mismatch")
        bad["answer"] = bad["answer"].replace("【规范依据】", "2. 没有引用的结论。\n\n【规范依据】")
        self.assertEqual(evalkit.bottom_line(bad)[0], 2)
        old = fake_qa("q")
        old["citations"][0]["deprecation"] = {"deprecated": True}
        self.assertTrue(evalkit.bottom_line(old)[1])
        old["deprecation_notices"] = [{"group": "x"}]
        self.assertFalse(evalkit.bottom_line(old)[1])


# ---------------------------------------------------------------- 有效性与达标判断

class TestValidityAndJudge(unittest.TestCase):
    def test_report_skips_comparison_if_either_baseline_file_is_missing(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            baseline, labels = out / 'baseline.json', out / 'labels.json'
            state = dict(set_kind='dev', plan=[], started='合成', set_file='fake.json',
                         concurrency=1, set_sha='合成')
            lib = SimpleNamespace(regulations=dict(source='合成', books_total=1, books_ready=1))
            for have_base, have_labels in [(True, True), (False, True), (True, False), (False, False)]:
                with self.subTest(baseline=have_base, labels=have_labels):
                    baseline.unlink(missing_ok=True)
                    labels.unlink(missing_ok=True)
                    if have_base:
                        baseline.write_text('{"fixture": true}', encoding='utf-8')
                    if have_labels:
                        labels.write_text('{"questions": []}', encoding='utf-8')
                    with mock.patch.object(run_eval, 'BASELINE', baseline), \
                            mock.patch.object(run_eval, 'BASELINE_SET', labels), \
                            mock.patch.object(run_eval, 'evalkit', evalkit, create=True), \
                            mock.patch('retrieval.library.get_library', return_value=lib), \
                            mock.patch.object(evalkit, 'write_conclusion'), \
                            mock.patch.object(evalkit, 'write_detail_xlsx'), \
                            mock.patch.object(evalkit, 'judge', return_value=dict(verdict='qa_only', headline='合成')) as judge:
                        run_eval.build_report(out, state, {}, [], [], out)
                    self.assertEqual(judge.call_args.args[2], {'fixture': True} if have_base and have_labels else None)

    @staticmethod
    def agent_rec(failed_turns, total_turns):
        turns = [{"mode": "FALLBACK", "degraded": ["整轮超出时间预算，停止调度"], "tools": []} for _ in range(failed_turns)]
        turns += [{"mode": "FULL", "degraded": [], "tools": []} for _ in range(total_turns - failed_turns)]
        return {"turns": turns, "timings": [{"total_ms": 1000}] * total_turns}

    def test_threshold_5_percent(self):
        v = evalkit.validity([self.agent_rec(5, 100)], "agent", {}, {})
        self.assertTrue(v["valid"])                                       # 正好 5%：有效
        v = evalkit.validity([self.agent_rec(6, 100)], "agent", {}, {})
        self.assertFalse(v["valid"])                                      # 超过 5%：无效
        self.assertEqual((v["failed_turns"], v["turns"]), (6, 100))

    def test_turn_failed_classification(self):
        self.assertTrue(evalkit.turn_failed({"mode": "SEARCH", "tools": [{"name": "regulation_qa", "error": "超时：x"}]}))
        self.assertTrue(evalkit.turn_failed({"mode": "FALLBACK", "degraded": ["调度模型调用失败，按规则选择工具：x"], "tools": []}))
        self.assertFalse(evalkit.turn_failed({"mode": "FALLBACK", "degraded": [], "tools": []}))          # 依据不足：不是网络问题
        self.assertFalse(evalkit.turn_failed({"mode": "FULL", "degraded": ["项目信息提取失败，沿用已有项目信息：超时"], "tools": []}))
        self.assertTrue(evalkit.record_turns({"tool": "regulation_qa", "ok": False, "seconds": 3}, "qa")[0][0])

    def test_qa_log_stats(self):
        d = Path(tempfile.mkdtemp())
        lines = [{"status": "ok", "llm_calls": 3, "llm_retries": [{"outcome": "timeout", "detail": "ReadTimeout"},
                                                                    {"outcome": "ok", "try": 2}]},
                 {"status": "error", "llm_calls": 2, "error": "HTTP 429 too many", "llm_retries": [{"outcome": "error", "detail": "HTTP 429"}]}]
        (d / "qa_20261021.jsonl").write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        st = evalkit.qa_log_stats(d)
        self.assertEqual((st["qa_calls"], st["qwen_requests"], st["qwen_retries"], st["qa_errors"], st["qwen_429"]), (2, 5, 2, 1, 2))

    def run_info(self, valid=True, tool=1.0, route=0.95, mode=0.9, cite=0.9, bad=0):
        m = {k: {"value": None, "n": 0} for k, _ in evalkit.METRICS}
        m.update(tool_ok={"value": tool, "n": 10}, route_ok={"value": route, "n": 10}, mode_ok={"value": mode, "n": 10},
                 cite_recall={"value": cite, "n": 10}, project_ok={"value": 1.0, "n": 2})
        m.update(bad_items={"value": bad, "n": 10}, abolished_as_current={"value": 0, "n": 10})
        return {"metrics": m, "validity": {"valid": valid}}

    def test_judge_needs_two_valid_runs(self):
        self.assertEqual(evalkit.judge("dev", [self.run_info(), self.run_info(valid=False)])["verdict"], "invalid")
        self.assertEqual(evalkit.judge("dev", [self.run_info()])["verdict"], "insufficient")
        self.assertEqual(evalkit.judge("dev", [])["verdict"], "qa_only")

    def test_judge_pass_and_fail(self):
        base = {"metrics": {"route_ok": {"value": 0.94}, "mode_ok": {"value": 0.9}, "cite_recall": {"value": 0.91}}}
        j = evalkit.judge("dev", [self.run_info(), self.run_info()], base)
        self.assertEqual(j["verdict"], "pass", j["checks"])
        j = evalkit.judge("dev", [self.run_info(mode=0.85), self.run_info(mode=0.86)], base)    # 档位降 4.5 个百分点
        self.assertEqual(j["verdict"], "fail")
        self.assertTrue(any("档位" in c["item"] and not c["ok"] for c in j["checks"]))
        j = evalkit.judge("test", [self.run_info(tool=0.9), self.run_info(tool=0.92)])          # 工具选择 < 95%
        self.assertEqual(j["verdict"], "fail")
        j = evalkit.judge("test", [self.run_info(bad=1), self.run_info()])                     # 底线项任一次非 0
        self.assertEqual(j["verdict"], "fail")

    def test_gaps(self):
        g = evalkit.gaps({"tool_ok": {"value": 0.8}, "cite_recall": {"value": 0.85}}, {"tool_ok": {"value": 0.95}, "cite_recall": {"value": 0.9}})
        alerts = {x["key"]: x["alert"] for x in g}
        self.assertTrue(alerts["tool_ok"])            # −15 个百分点
        self.assertFalse(alerts["cite_recall"])       # −5 个百分点


# ---------------------------------------------------------------- 隔离、确认、续跑、端到端

class TestRunEvalEndToEnd(Env):
    def test_end_to_end_fake_testset_isolated(self):
        code = self.run_main(self.args("--set", "test", "--file", str(self.fake), "--runs", "2", "--yes"))
        self.assertEqual(code, 0)
        self.assertEqual(self.count(self.online), self.online_count)       # 线上库没有新增
        self.assertGreater(self.count(self.evaldb), 0)                    # 评测写独立库
        out = next(self.results.glob("*_test"))
        for name in ("结论.md", "明细.xlsx", "raw.jsonl", "summary.json", "state.json"):
            self.assertTrue((out / name).exists(), name)
        raw = [json.loads(x) for x in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted((r["run"], r["id"]) for r in raw),
                         sorted([("qa", "F001"), ("qa", "F002")] + [(f"agent{i}", f"F00{j}") for i in (1, 2) for j in (1, 2, 3)]))
        text = (out / "结论.md").read_text(encoding="utf-8")
        self.assertIn("达标", text.splitlines()[2])
        self.assertIn("去掉高重叠题", text)
        self.assertIn("还没有开发集的评测结果", text)
        from openpyxl import load_workbook
        ws = load_workbook(out / "明细.xlsx")["明细"]
        self.assertEqual(ws.max_row, 1 + 8)
        head = [c.value for c in ws[1]]
        self.assertIn("参考答案要点", head)
        refs = [r[head.index("参考答案要点")] for r in ws.iter_rows(min_row=2, values_only=True)]
        self.assertTrue(any("适用范围" in (x or "") for x in refs))
        zips = list(self.results.glob("*_test.zip"))
        self.assertEqual(len(zips), 1)
        with zipfile.ZipFile(zips[0]) as z:
            self.assertIn(f"{out.name}/结论.md", z.namelist())
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["verdict"], "pass")

    def test_gap_with_existing_dev_results(self):
        dev = self.results / "20261021_0100_dev"
        dev.mkdir(parents=True)
        avg = {k: {"value": None, "n": 0} for k, _ in evalkit.METRICS + evalkit.COUNT_METRICS}
        avg["tool_ok"] = {"value": 1.0, "n": 78}
        avg["cite_recall"] = {"value": 1.0, "n": 57}
        (dev / "summary.json").write_text(json.dumps({"agent_average": avg}), encoding="utf-8")
        ps = self.model_patches()
        for p in ps:
            p.start()
        # Agent 回答都引用错的条文：引用召回 0，比开发集低 100 个百分点
        with mock.patch.object(tools, "execute", side_effect=lambda name, args, *a, **k: fake_qa(args.get("question", ""), cite="9.9.9")):
            code = run_eval.main(self.args("--set", "test", "--file", str(self.fake), "--runs", "2", "--yes", "--only", "agent"))
        for p in ps:
            p.stop()
        self.assertEqual(code, 0)
        out = next(self.results.glob("*_test"))
        text = (out / "结论.md").read_text(encoding="utf-8")
        self.assertIn("测试集比开发集低 10 个百分点以上", text)
        self.assertIn("20261021_0100_dev", text)

    def test_online_activity_asks_again(self):
        with sqlite3.connect(self.online) as c:
            c.execute("UPDATE turns SET created_at = ?", (time.time() - 60,))       # 1 分钟前有人提问
        answers = iter(["n"])
        code = self.run_main(self.args("--set", "test", "--file", str(self.fake), "--runs", "1", "--yes"), input_fn=lambda p: next(answers))
        self.assertEqual(code, 1)                                         # 二次确认选"否"：取消
        self.assertFalse(list(self.results.glob("*_test")))
        code = self.run_main(self.args("--set", "test", "--file", str(self.fake), "--runs", "1", "--yes", "--force", "--only", "qa"))
        self.assertEqual(code, 0)
        self.assertEqual(self.count(self.online), self.online_count)

    def test_first_confirmation(self):
        code = self.run_main(self.args("--set", "test", "--file", str(self.fake), "--runs", "1"), input_fn=lambda p: "n")
        self.assertEqual(code, 1)

    def test_resume_after_interrupt(self):
        calls = {"n": 0}

        def flaky(run, q):
            calls["n"] += 1
            if calls["n"] == 4:
                raise KeyboardInterrupt
            return run_eval.run_one(run, q)
        code = self.run_main(self.args("--set", "test", "--file", str(self.fake), "--runs", "2", "--yes"), runner=flaky)
        self.assertEqual(code, 130)
        out = next(self.results.glob("*_test"))
        done = (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(done), 3)                                    # 中断前完成 3 题
        self.assertFalse(json.loads((out / "state.json").read_text(encoding="utf-8"))["finished"])
        asked = []
        code = self.run_main(self.args("--set", "test", "--resume", "--yes"), input_fn=lambda p: asked.append(p) or "y")
        self.assertEqual(code, 0)
        self.assertEqual(asked, [])                                       # 线上库仍是原来的库：没有误报"有用户在使用"
        raw = [json.loads(x) for x in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
        keys = [(r["run"], r["id"]) for r in raw]
        self.assertEqual(len(keys), len(set(keys)))                       # 每题每次只跑一遍
        self.assertEqual(len(keys), 2 + 3 * 2)
        self.assertTrue(json.loads((out / "state.json").read_text(encoding="utf-8"))["finished"])

    def test_resume_refuses_changed_file(self):
        f = self.tmp / "set.json"
        f.write_text(FAKE.read_text(encoding="utf-8"), encoding="utf-8")

        def stop(run, q):
            raise KeyboardInterrupt
        self.run_main(self.args("--set", "test", "--file", str(f), "--runs", "1", "--yes"), runner=stop)
        f.write_text(f.read_text(encoding="utf-8").replace("仿造题一", "改过的题一"), encoding="utf-8")
        self.assertEqual(self.run_main(self.args("--set", "test", "--resume", "--yes")), 2)

    def test_args_validation(self):
        with self.assertRaises(SystemExit):
            run_eval.parse_args(["--set", "test"])                         # 测试集必须给 --file
        with self.assertRaises(SystemExit):
            run_eval.parse_args(["--set", "dev", "--concurrency", "4"])
        a = run_eval.parse_args(["--set", "dev"])
        self.assertEqual((a.runs, a.concurrency, a.only), (2, 1, None))
        self.assertEqual(run_eval.plan_runs(None, 2), ["qa", "agent1", "agent2"])
        self.assertEqual(run_eval.plan_runs("qa", 2), ["qa"])
        self.assertEqual(run_eval.plan_runs("agent", 1), ["agent1"])


if __name__ == "__main__":
    unittest.main()
